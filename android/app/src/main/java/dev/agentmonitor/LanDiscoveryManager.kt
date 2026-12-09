package dev.agentmonitor

import android.annotation.TargetApi
import android.content.Context
import android.net.Network
import android.net.nsd.DiscoveryRequest
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import android.os.PatternMatcher
import java.io.IOException
import java.net.Inet6Address
import java.net.InetAddress
import java.util.concurrent.Executor
import kotlin.coroutines.resume
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.firstOrNull
import kotlinx.coroutines.flow.flatMapMerge
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.mapNotNull
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.HttpUrl

internal data class LanService(
    val deviceId: String,
    val name: String,
    val serviceName: String,
    val endpoint: HttpUrl,
    val network: Network?,
    val address: InetAddress,
)

internal enum class LanDiscoveryBranch {
    LEGACY_NSD,
    API37_PICKER,
    API37_APPROVED_ONLY,
}

internal fun lanDiscoveryBranch(sdkInt: Int, interactive: Boolean): LanDiscoveryBranch = when {
    sdkInt < 37 -> LanDiscoveryBranch.LEGACY_NSD
    interactive -> LanDiscoveryBranch.API37_PICKER
    else -> LanDiscoveryBranch.API37_APPROVED_ONLY
}

internal fun mapDiscoveryFailure(sdkInt: Int, error: Int, picker: Boolean): IOException =
    if (sdkInt >= 37 && (error == NsdManager.FAILURE_PERMISSION_DENIED || picker)) {
        LanAuthorizationRequired()
    } else DiscoveryUnavailable()

internal class LanAuthorizationRequired : IOException()
internal class DiscoveryUnavailable : IOException()

// API 37 direct streams may use a LAN address only after approved rediscovery.
internal suspend fun approvedDirectTargets(
    profile: ConnectionProfile,
    hasLocalTransport: Boolean,
    rediscover: suspend (ConnectionProfile) -> LanService?,
): List<DirectProbeTarget> {
    val service = if (hasLocalTransport) {
        try {
            if (profile.serviceName.isNullOrBlank()) throw LanAuthorizationRequired()
            rediscover(profile)
        } catch (failure: IOException) {
            if (!profile.hasTailscaleCandidate) throw failure
            null
        }
    } else null
    return profile.buildDirectProbeTargets(service, requireNsdForLan = true)
}

internal class LanDiscoveryManager(context: Context) {
    private val nsd by lazy { context.getSystemService(NsdManager::class.java) ?: throw DiscoveryUnavailable() }
    private val executor: Executor = context.mainExecutor

    @OptIn(ExperimentalCoroutinesApi::class)
    fun discover(interactive: Boolean, deviceId: String? = null): Flow<LanService> {
        val found = discoverServices(interactive, deviceId)
        return found.flatMapMerge(concurrency = if (Build.VERSION.SDK_INT >= 34) 4 else 1) { service ->
            resolve(service, interactive, deviceId)
        }
    }

    suspend fun checkAuthorization(serviceName: String?): Boolean {
        if (Build.VERSION.SDK_INT < 37) return true
        if (serviceName.isNullOrBlank()) return false
        return try {
            withTimeoutOrNull(3_000L) { checkPermission37(serviceName) } ?: throw DiscoveryUnavailable()
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: IllegalStateException) {
            throw DiscoveryUnavailable()
        } catch (_: SecurityException) {
            false
        }
    }

    @TargetApi(37)
    private suspend fun checkPermission37(serviceName: String): Boolean = suspendCancellableCoroutine { result ->
        nsd.checkPermissionForService(serviceName, SERVICE_TYPE, executor) { permission ->
            result.resume(permission == NsdManager.SERVICE_PERMISSION_GRANTED)
        }
    }

    suspend fun rediscover(profile: ConnectionProfile): LanService? {
        if (!checkAuthorization(profile.serviceName)) throw LanAuthorizationRequired()
        return try {
            withTimeoutOrNull(5_000L) { discover(interactive = false, deviceId = profile.deviceId).firstOrNull() }
        } catch (_: SecurityException) {
            throw LanAuthorizationRequired()
        }
    }

    suspend fun rediscoverOptional(profile: ConnectionProfile): LanService? = try {
        rediscover(profile)
    } catch (_: IOException) {
        null
    }

    private fun discoverServices(interactive: Boolean, deviceId: String?): Flow<NsdServiceInfo> = callbackFlow {
        val picker = Build.VERSION.SDK_INT >= 37 && interactive
        val listener = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(type: String) = Unit
            override fun onDiscoveryStopped(type: String) {
                close()
            }

            override fun onServiceFound(service: NsdServiceInfo) {
                trySend(service)
            }

            override fun onServiceLost(service: NsdServiceInfo) = Unit
            override fun onStartDiscoveryFailed(type: String, error: Int) {
                close(discoveryFailure(error, picker))
            }

            override fun onStopDiscoveryFailed(type: String, error: Int) {
                close()
            }
        }
        try {
            when (lanDiscoveryBranch(Build.VERSION.SDK_INT, interactive)) {
                LanDiscoveryBranch.API37_PICKER, LanDiscoveryBranch.API37_APPROVED_ONLY ->
                    discover37(interactive, deviceId, listener)
                LanDiscoveryBranch.LEGACY_NSD ->
                    nsd.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, listener)
            }
        } catch (_: SecurityException) {
            close(LanAuthorizationRequired())
        } catch (_: IllegalStateException) {
            close(DiscoveryUnavailable())
        }
        awaitClose {
            // The picker can already have stopped discovery when it delivered the selection.
            try {
                nsd.stopServiceDiscovery(listener)
            } catch (_: IllegalArgumentException) {
                // The listener is no longer registered.
            }
        }
    }

    @TargetApi(37)
    private fun discover37(interactive: Boolean, deviceId: String?, listener: NsdManager.DiscoveryListener) {
        val request = DiscoveryRequest.Builder(SERVICE_TYPE)
            .setFlags(if (interactive) DiscoveryRequest.FLAG_SHOW_PICKER else DiscoveryRequest.FLAG_USER_APPROVED_ONLY)
            .setDisplayNameAttribute("name")
        if (!interactive && deviceId != null) {
            request.setAttributeFilters(mapOf("did" to PatternMatcher(deviceId, PatternMatcher.PATTERN_LITERAL)))
        }
        nsd.discoverServices(request.build(), executor, listener)
    }

    private fun resolve(service: NsdServiceInfo, interactive: Boolean, deviceId: String?): Flow<LanService> =
        flow {
            val result = try {
                withTimeoutOrNull(4_000L) {
                    if (Build.VERSION.SDK_INT >= 34) {
                        resolvedUpdates(service, interactive).mapNotNull { it.toLanService(deviceId) }.firstOrNull()
                    } else resolveLegacy(service)?.toLanService(deviceId)
                }
            } catch (_: DiscoveryUnavailable) {
                null
            }
            if (result != null) emit(result)
        }

    @TargetApi(34)
    private fun resolvedUpdates(service: NsdServiceInfo, picker: Boolean): Flow<NsdServiceInfo> = callbackFlow {
        val callback = object : NsdManager.ServiceInfoCallback {
            override fun onServiceUpdated(info: NsdServiceInfo) {
                trySend(info)
            }

            override fun onServiceLost() {
                close()
            }

            override fun onServiceInfoCallbackRegistrationFailed(error: Int) {
                close(discoveryFailure(error, picker))
            }

            override fun onServiceInfoCallbackUnregistered() {
                close()
            }
        }
        try {
            nsd.registerServiceInfoCallback(service, executor, callback)
        } catch (_: SecurityException) {
            close(LanAuthorizationRequired())
        } catch (_: IllegalStateException) {
            close(DiscoveryUnavailable())
        }
        awaitClose {
            try {
                nsd.unregisterServiceInfoCallback(callback)
            } catch (_: IllegalArgumentException) {
                // The system already removed the callback.
            }
        }
    }

    @Suppress("DEPRECATION")
    private suspend fun resolveLegacy(service: NsdServiceInfo): NsdServiceInfo? = suspendCancellableCoroutine { result ->
        val listener = object : NsdManager.ResolveListener {
            override fun onResolveFailed(info: NsdServiceInfo, error: Int) {
                result.resume(null)
            }

            override fun onServiceResolved(info: NsdServiceInfo) {
                result.resume(info)
            }
        }
        nsd.resolveService(service, listener)
    }

    @Suppress("DEPRECATION")
    private fun NsdServiceInfo.toLanService(expectedId: String?): LanService? {
        val did = attributes["did"]?.let { runCatching { it.decodeToString(throwOnInvalidSequence = true) }.getOrNull() }
            ?.takeIf(deviceUuid::matches) ?: return null
        if (expectedId != null && did != expectedId) return null
        val name = attributes["name"]?.let { runCatching { it.decodeToString(throwOnInvalidSequence = true) }.getOrNull() }
            ?.takeIf(::validComputerName) ?: return null
        val addresses = if (Build.VERSION.SDK_INT >= 34) hostAddresses else listOfNotNull(host)
        val candidates = addresses.filterNot {
            it.isAnyLocalAddress || it.isMulticastAddress || (it is Inet6Address && it.isLinkLocalAddress && it.scopeId == 0)
        }
        val address = candidates.firstOrNull { it.address.size == 4 } ?: candidates.firstOrNull() ?: return null
        // Keep the scoped InetAddress for the socket. The HTTPS origin carries the plain IP.
        val endpoint = lanEndpoint(address.hostAddress?.substringBefore('%') ?: return null, port) ?: return null
        val selectedNetwork = network
        if (Build.VERSION.SDK_INT >= 37 && selectedNetwork == null) return null
        val instance = serviceName?.takeIf(String::isNotBlank) ?: return null
        return LanService(did, name, instance, endpoint, selectedNetwork, address)
    }

    private fun discoveryFailure(error: Int, picker: Boolean): IOException =
        mapDiscoveryFailure(Build.VERSION.SDK_INT, error, picker)

    companion object {
        const val SERVICE_TYPE = "_agentmonitor._tcp"
    }
}
