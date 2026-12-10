package dev.agentmonitor

import android.net.Network
import android.os.Looper
import java.io.IOException
import java.net.InetAddress
import java.net.Proxy
import java.net.UnknownHostException
import java.security.AlgorithmParameters
import java.security.GeneralSecurityException
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec
import java.security.spec.ECParameterSpec
import java.util.Base64
import java.util.concurrent.TimeUnit.MILLISECONDS
import java.util.concurrent.TimeUnit.SECONDS
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLPeerUnverifiedException
import javax.net.ssl.X509TrustManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okhttp3.ConnectionSpec
import okhttp3.Dns

import okhttp3.HttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.TlsVersion

internal class LanIdentityException(cause: Throwable? = null) :
    CertificateException("Desktop TLS identity validation failed", cause)

internal fun Throwable.isLanIdentityFailure(): Boolean = generateSequence(this) { it.cause }
    .any { it is LanIdentityException || it is SSLPeerUnverifiedException }

private val p256: ECParameterSpec by lazy {
    AlgorithmParameters.getInstance("EC").apply { init(ECGenParameterSpec("secp256r1")) }
        .getParameterSpec(ECParameterSpec::class.java)
}

internal class LanTrustManager(private val deviceId: String, fingerprint: String) : X509TrustManager {
    private val expectedDigest = Base64.getUrlDecoder().decode(fingerprint.removePrefix("sha256:"))

    init {
        require(deviceUuid.matches(deviceId) && spkiFingerprint.matches(fingerprint) && expectedDigest.size == 32)
    }

    fun checkLeaf(leaf: X509Certificate) {
        try {
            leaf.checkValidity()
            leaf.verify(leaf.publicKey)
            val key = leaf.publicKey as? ECPublicKey ?: throw LanIdentityException()
            val params = key.params
            if (params.order != p256.order || params.curve != p256.curve || params.generator != p256.generator ||
                params.cofactor != p256.cofactor || leaf.basicConstraints != -1 ||
                leaf.keyUsage?.getOrNull(0) != true || leaf.extendedKeyUsage?.contains(SERVER_AUTH) != true
            ) throw LanIdentityException()
            if (leaf.subjectAlternativeNames?.any { it.getOrNull(0) == 6 && it.getOrNull(1) == "urn:uuid:$deviceId" } != true) {
                throw LanIdentityException()
            }
            if (!MessageDigest.isEqual(MessageDigest.getInstance("SHA-256").digest(key.encoded), expectedDigest)) {
                throw LanIdentityException()
            }
        } catch (failure: GeneralSecurityException) {
            if (failure is LanIdentityException) throw failure
            throw LanIdentityException(failure)
        }
    }

    override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        if (chain?.size != 1) throw LanIdentityException()
        checkLeaf(chain[0])
    }

    override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        throw CertificateException("LAN client certificates are unsupported")
    }

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()

    private companion object {
        const val SERVER_AUTH = "1.3.6.1.5.5.7.3.1"
    }
}

internal class LanPinningClient(
    profileId: String,
    deviceId: String,
    fingerprint: String,
    private val endpoint: HttpUrl,
    network: Network?,
    resolvedAddress: InetAddress? = null,
    connectTimeoutMillis: Long = 12_000L,
    callTimeoutMillis: Long = 12_000L,
) {
    private val trust = LanTrustManager(deviceId, fingerprint)
    private val ssl = SSLContext.getInstance("TLS").apply { init(null, arrayOf(trust), null) }
    internal val client: OkHttpClient

    init {
        require(profileId.isNotBlank() && endpoint.isHttps && endpoint.encodedPath == "/" &&
            endpoint.username.isEmpty() && endpoint.password.isEmpty() && endpoint.query == null &&
            endpoint.fragment == null)
        client = OkHttpClient.Builder()
            .sslSocketFactory(ssl.socketFactory, trust)
            .hostnameVerifier(HostnameVerifier { hostname, session ->
                if (hostname != endpoint.host) return@HostnameVerifier false
                try {
                    val leaf = session.peerCertificates.firstOrNull() as? X509Certificate
                        ?: return@HostnameVerifier false
                    trust.checkLeaf(leaf)
                    true
                } catch (_: GeneralSecurityException) {
                    false
                } catch (_: SSLPeerUnverifiedException) {
                    false
                }
            })
            .connectionSpecs(listOf(ConnectionSpec.Builder(ConnectionSpec.MODERN_TLS)
                .tlsVersions(TlsVersion.TLS_1_3, TlsVersion.TLS_1_2).build()))
            .proxy(Proxy.NO_PROXY)
            .followRedirects(false)
            .followSslRedirects(false)
            .retryOnConnectionFailure(false)
            .connectTimeout(connectTimeoutMillis, MILLISECONDS)
            .callTimeout(callTimeoutMillis, MILLISECONDS)
            .pingInterval(20, SECONDS)
            .apply {
                if (network != null) socketFactory(network.socketFactory)
                if (resolvedAddress != null || network != null) dns(object : Dns {
                    override fun lookup(hostname: String): List<InetAddress> {
                        if (hostname != endpoint.host) throw UnknownHostException("Unexpected LAN endpoint")
                        return resolvedAddress?.let(::listOf) ?: requireNotNull(network).getAllByName(hostname).toList()
                    }
                })
            }
            .addNetworkInterceptor(::protectRetryAfter)
            .addInterceptor { chain ->
                val url = chain.request().url
                if (!url.isHttps || url.host != endpoint.host || url.port != endpoint.port) {
                    throw IOException("LAN request outside the selected endpoint")
                }
                try {
                    chain.proceed(chain.request())
                } catch (failure: NumberFormatException) {
                    throw IOException("Invalid numeric header from desktop", failure)
                }
            }
            .build()
    }

    fun close() {
        client.dispatcher.cancelAll()
        val mainThread = try {
            Looper.getMainLooper()?.thread
        } catch (_: RuntimeException) {
            null
        }
        if (mainThread != null && Thread.currentThread() === mainThread) {
            client.dispatcher.executorService.execute { client.connectionPool.evictAll() }
        } else {
            client.connectionPool.evictAll()
        }
    }
}

internal sealed interface RedeemResult {
    data class Success(val phoneId: String, val viewerToken: String) : RedeemResult {
        override fun toString() = "Pairing redeemed"
    }
    data object IdentityChanged : RedeemResult
    data object ExpiredOrUsed : RedeemResult
    data class RateLimited(val retryAfter: Long?) : RedeemResult
    data object Unreachable : RedeemResult
    data object InvalidResponse : RedeemResult
}

@Serializable
private data class RedeemPayload(val device_id: String, val secret: String)

@Serializable
private data class RedeemResponse(val phone_id: String, val viewer_token: String)

internal suspend fun redeemPairingOffer(
    draft: PairingDraft.Lan,
    resolvedHost: String,
    resolvedPort: Int,
    network: Network?,
    resolvedAddress: InetAddress? = null,
): RedeemResult = withContext(Dispatchers.IO) {
    if (draft.isExpired()) return@withContext RedeemResult.ExpiredOrUsed
    val endpoint = lanEndpoint(resolvedHost, resolvedPort) ?: return@withContext RedeemResult.Unreachable
    val transport = LanPinningClient(
        "pairing:${draft.deviceId}", draft.deviceId, draft.spkiFingerprint, endpoint, network, resolvedAddress,
    )
    val request = Request.Builder().url(endpoint.newBuilder().addPathSegments("api/v1/pair/redeem").build())
        .post(Json.encodeToString(RedeemPayload(draft.deviceId, draft.secret)).toRequestBody("application/json".toMediaType()))
        .build()
    try {
        transport.client.newCall(request).awaitResponse { response ->
            when (response.code) {
                401, 403, 409, 410 -> RedeemResult.ExpiredOrUsed
                429 -> RedeemResult.RateLimited(parseRetryAfterSeconds(response.header("Retry-After")))
                200, 201 -> {
                    val source = response.body?.source() ?: return@awaitResponse RedeemResult.InvalidResponse
                    if (source.request(4097)) return@awaitResponse RedeemResult.InvalidResponse
                    parseRedeemResponse(source.readUtf8())
                }
                else -> RedeemResult.InvalidResponse
            }
        }
    } catch (failure: IOException) {
        if (failure.isLanIdentityFailure()) RedeemResult.IdentityChanged else RedeemResult.Unreachable
    } finally {
        transport.close()
    }
}

private fun parseRedeemResponse(body: String): RedeemResult {
    val parsed = try {
        Json.decodeFromString<RedeemResponse>(body)
    } catch (_: IllegalArgumentException) {
        return RedeemResult.InvalidResponse
    }
    if (!SnapshotValidator.id.matches(parsed.phone_id) || !lanViewerToken.matches(parsed.viewer_token)) {
        return RedeemResult.InvalidResponse
    }
    return RedeemResult.Success(parsed.phone_id, parsed.viewer_token)
}
