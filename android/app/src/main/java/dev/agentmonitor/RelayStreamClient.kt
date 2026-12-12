package dev.agentmonitor

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Build
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ReceiveChannel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.selects.onTimeout
import kotlinx.coroutines.selects.select
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

@OptIn(ExperimentalCoroutinesApi::class)
internal class RelayStreamClient(
    context: Context,
    private val profile: ConnectionProfile,
    private val token: String,
    private val onCritical: suspend (MonitorEvent) -> Unit,
    private val syncDispatcher: CoroutineDispatcher = Dispatchers.IO.limitedParallelism(1),
) {
    private val runtime = context.monitor
    private val connectivity = requireNotNull(context.getSystemService(ConnectivityManager::class.java))
    private val cooldowns = EndpointCooldowns()
    private val networkChanges = Channel<Unit>(Channel.CONFLATED)
    private val sync = SyncCoordinator(
        runtime.store, ::onTransport, runtime::record, runtime::mergeTimeline, runtime::markFirstAlert,
        invalidateCache = runtime::invalidateCacheBaseline,
    )

    private val lan = profile.mode == ConnectionMode.LAN

    private fun onTransport(state: TransportState) {
        runtime.setConnection(state)
        if (state == TransportState.CONNECTED) runtime.setPhase(ConnectionPhase.CONNECTED)
        if (state == TransportState.UNSYNCED) runtime.setPhase(ConnectionPhase.SYNCING)
    }

    suspend fun run() = withContext(syncDispatcher) {
        coroutineScope {
            val networkCallback = object : ConnectivityManager.NetworkCallback() {
                private var network: Network? = connectivity.activeNetwork

                override fun onAvailable(current: Network) {
                    if (current != network) {
                        network = current
                        networkChanges.trySend(Unit)
                    }
                }

                override fun onLost(previous: Network) {
                    if (previous == network) {
                        network = null
                        networkChanges.trySend(Unit)
                    }
                }
            }

            connectivity.registerDefaultNetworkCallback(networkCallback)
            try {
                drainManualRetryChannel(runtime.manualRetrySignal)
                var countReconnect = false
                var waitMillis = 1_000L
                while (true) {
                    currentCoroutineContext().ensureActive()
                    if (countReconnect) runtime.addReconnect()
                    val attempt = async { connectOnce() }
                    val exit = select<AttemptExit> {
                        attempt.onAwait { it }
                        networkChanges.onReceive { AttemptExit.NETWORK_CHANGE }
                        runtime.manualRetrySignal.onReceive { AttemptExit.MANUAL_RETRY }
                    }
                    val hadConnection = runtime.connection.value == TransportState.CONNECTED
                    attempt.cancelAndJoin()
                    if (exit == AttemptExit.TERMINAL || runtime.phase.value.requiresPairingAction) break
                    if (exit == AttemptExit.NETWORK_CHANGE || exit == AttemptExit.MANUAL_RETRY) cooldowns.clear()
                    if (exit == AttemptExit.ROUTE_UPGRADE) {
                        countReconnect = false
                        waitMillis = 1_000L
                        continue
                    }
                    countReconnect = exit != AttemptExit.CATCHING_UP
                    if (exit == AttemptExit.CATCHING_UP) {
                        waitForRetry(1_000L)
                        continue
                    }
                    if (exit != AttemptExit.RESET) runtime.setConnection(TransportState.DISCONNECTED)
                    when (exit) {
                        AttemptExit.DISCONNECTED, AttemptExit.OVERSIZED, is AttemptExit.ServerBackoff ->
                            runtime.setPhase(unreachablePhase(
                                profile.mode,
                                runtime.profiles.value.profiles.any { it.mode == ConnectionMode.REMOTE },
                                leftLan = lan && !hasLocalTransport(),
                                hasTailscale = profile.hasTailscaleCandidate,
                            ))
                        AttemptExit.NETWORK_CHANGE, AttemptExit.MANUAL_RETRY, AttemptExit.RETRY_ALTERNATE ->
                            runtime.setPhase(ConnectionPhase.RECONNECTING)
                        else -> Unit
                    }
                    if (exit in setOf(AttemptExit.NETWORK_CHANGE, AttemptExit.MANUAL_RETRY, AttemptExit.RETRY_ALTERNATE)) {
                        if (exit == AttemptExit.NETWORK_CHANGE) runtime.record("默认网络已切换")
                        waitMillis = 1_000L
                        continue
                    }
                    if (shouldResetReconnectBackoff(hadConnection, exit)) waitMillis = 1_000L
                    val wokenEarly = if (exit is AttemptExit.ServerBackoff) {
                        delay(exit.waitMillis(waitMillis))
                        false
                    } else waitForRetry(waitMillis)
                    waitMillis = nextReconnectWaitMillis(waitMillis, wokenEarly)
                }
            } finally {
                connectivity.unregisterNetworkCallback(networkCallback)
                runtime.directRoutes.clearForProfile(profile.profileId)
                runtime.control.onStreamDisconnected()
                runtime.setConnection(TransportState.DISCONNECTED)
            }
        }
    }

    private fun hasLocalTransport(): Boolean {
        val caps = connectivity.getNetworkCapabilities(connectivity.activeNetwork) ?: return false
        return caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
            caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
    }

    private suspend fun waitForRetry(delayMillis: Long): Boolean = select {
        onTimeout(delayMillis) { false }
        networkChanges.onReceive {
            runtime.record("默认网络已切换")
            true
        }
        runtime.manualRetrySignal.onReceive { true }
    }.also { if (it) cooldowns.clear() }

    private data class AttemptTransport(
        val config: RelayConfig,
        val pinned: LanPinningClient?,
        val serviceName: String?,
        val candidate: EndpointCandidate? = null,
        val usedNsdGrant: Boolean = false,
        val controlEndpoint: DirectControlEndpoint? = null,
    )

    private suspend fun transport(): AttemptTransport {
        if (!lan) {
            val stored = profile.endpoint.toHttpUrlOrNull() ?: throw IOException("Invalid saved endpoint")
            runtime.directRoutes.clearForProfile(profile.profileId)
            return AttemptTransport(RelayConfig(stored, token), null, null)
        }
        val resolved = resolveDirectAttemptTransport(runtime, profile, hasLocalTransport(), cooldowns)
        return AttemptTransport(
            config = RelayConfig(resolved.endpoint, token),
            pinned = resolved.pinned,
            serviceName = resolved.serviceName,
            candidate = resolved.candidate,
            usedNsdGrant = resolved.usedNsdGrant,
            controlEndpoint = controlEndpointFor(resolved),
        )
    }

    /** Remote relay never exposes control; direct LAN/Tailscale streams resolve a control endpoint. */
    private fun controlEndpointFor(resolved: ResolvedDirectTransport): DirectControlEndpoint? {
        val deviceId = profile.deviceId ?: return null
        val fingerprint = profile.spkiFingerprint ?: return null
        return DirectControlEndpoint(
            profileId = profile.profileId, endpoint = resolved.endpoint, viewerToken = token, deviceId = deviceId,
            spkiFingerprint = fingerprint, network = resolved.network, resolvedAddress = resolved.resolvedAddress,
        )
    }

    private suspend fun probeAlternate(selected: EndpointCandidate) = probeDirectAlternate(
        profile, selected, hasLocalTransport(), cooldowns, Build.VERSION.SDK_INT, runtime.lanDiscovery::rediscover,
    ) { target ->
        probeEndpointIdentity(profile.profileId, requireNotNull(profile.deviceId), requireNotNull(profile.spkiFingerprint), target)
    }

    private suspend fun connectOnce(): AttemptExit {
        var transport: AttemptTransport? = null
        var alternate: EndpointProbeOutcome.Matched? = null
        suspend fun hasReadyAlternate(): Boolean {
            val selected = transport?.candidate ?: return false
            if (alternate == null) alternate = probeAlternate(selected)
            return alternate != null
        }
        try {
            transport = transport()
            val active = transport
            val page: suspend (HistoryRequest) -> EventsPageResponse = {
                fetchPage(active.config, it, active.pinned?.client ?: http)
            }
            val subscription = sync.prepareSubscription({ fetchSnapshot(active.config, active.pinned?.client ?: http) }, page)
                ?: return AttemptExit.CATCHING_UP
            consumeStream(active, subscription, page, ::hasReadyAlternate)
        } catch (failure: CancellationException) {
            throw failure
        } catch (_: RouteUpgradeRequested) {
            return AttemptExit.ROUTE_UPGRADE
        } catch (_: BaselineResetRequired) {
            return AttemptExit.RESET
        } catch (failure: IOException) {
            runtime.record(if (failure is LanAuthorizationRequired) "局域网授权已失效" else "连接中断或请求失败")
            if (lan) {
                runtime.directRoutes.clearForProfile(profile.profileId)
                val exit = directAttemptFailure(failure, profile, transport?.candidate, cooldowns, runtime::setPhase, ::hasReadyAlternate) {
                    runtime.lanDiscovery.checkAuthorization(transport?.serviceName ?: profile.serviceName)
                }
                if (exit == AttemptExit.RETRY_ALTERNATE) {
                    runtime.directRoutes.stagePreferredUpgrade(profile.profileId, checkNotNull(alternate))
                }
                return exit
            } else if (failure is HttpStatusException && failure.requiresServerBackoff) {
                return AttemptExit.ServerBackoff(failure.retryAfterSeconds)
            } else if (failure is OversizedObservationException) {
                return AttemptExit.OVERSIZED
            }
        } catch (_: IllegalArgumentException) {
            runtime.record("收到无法解析的 V1 响应")
        } finally {
            transport?.pinned?.close()
            runtime.control.onStreamDisconnected()
        }
        if (runtime.connection.value == TransportState.CONNECTED) runtime.setPhase(ConnectionPhase.RECONNECTING)
        return AttemptExit.DISCONNECTED
    }

    private suspend fun consumeStream(
        transport: AttemptTransport,
        subscription: Subscription,
        fetchPage: suspend (HistoryRequest) -> EventsPageResponse,
        hasReadyAlternate: suspend () -> Boolean,
    ) = coroutineScope {
        val messages = Channel<String>(64)
        val historyRefresh = Channel<Unit>(Channel.CONFLATED)
        val listener = object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                deliverBoundedWsTextFrame(webSocket, messages, text)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                val retryAfter = response?.header("Retry-After")?.let { parseRetryAfterSeconds(it) }
                val failure = when {
                    lan && (response?.code == 401 || response?.code == 403) -> LanCredentialRevoked()
                    response != null && (response.code >= 400 || retryAfter != null) ->
                        HttpStatusException(response.code, retryAfter)
                    else -> IOException("Observation stream failed", t)
                }
                messages.close(failure)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
                messages.close(if (lan && code == 1008) LanCredentialRevoked() else null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                messages.close()
            }
        }
        val socket = openStream(
            transport.config, subscription, listener, transport.pinned?.client ?: wsHttp, includeControl = lan,
        )
        if (lan) transport.controlEndpoint?.let(runtime.control::onDirectStreamAttached)
        val grant = launch {
            if (lan && transport.usedNsdGrant && Build.VERSION.SDK_INT >= 37) {
                while (true) {
                    delay(10_000L)
                    val authorized = try {
                        runtime.lanDiscovery.checkAuthorization(transport.serviceName)
                    } catch (_: DiscoveryUnavailable) {
                        continue
                    }
                    if (!authorized) throw LanAuthorizationRequired()
                }
            }
        }
        try {
            while (!sync.connected) {
                val received = withTimeoutOrNull(15_000L) { messages.receiveCatching() }
                    ?: throw IOException("Incomplete observation handoff")
                val text = received.getOrNull()
                    ?: throw (received.exceptionOrNull() ?: IOException("Observation handoff closed"))
                if (handleControlFrameIfPresent(text)) continue
                require(sync.frame(decodeFrame(text)) == null) { "Unexpected alert during handoff" }
            }
            // Page requests start only after handoff. A reset in either child cancels this
            // entire subscription, including its pending page read or buffered frames.
            val history = launch {
                sync.keepLiveHistoryUpdated(
                    historyRefresh, fetchPage, runtime::record,
                    failoverOnIo = hasReadyAlternate,
                )
            }
            val lanUpgrade = launch {
                if (lan && transport.candidate?.isTailscale == true && profile.hasLanCandidate) {
                    drainManualRetryChannel(runtime.directRoutes.foregroundUpgradeSignal)
                    while (true) {
                        select<Unit> {
                            onTimeout(LAN_UPGRADE_PROBE_INTERVAL_MS) {}
                            runtime.directRoutes.foregroundUpgradeSignal.onReceive {}
                        }
                        val upgraded = probeAlternate(transport.candidate)
                        if (upgraded != null) {
                            runtime.record("检测到局域网直连可用，平滑切回局域网（${displayEndpoint(upgraded.endpoint)}）")
                            runtime.directRoutes.stagePreferredUpgrade(profile.profileId, upgraded)
                            throw RouteUpgradeRequested()
                        }
                    }
                }
            }
            try {
                for (text in messages) {
                    if (handleControlFrameIfPresent(text)) continue
                    val alert = sync.frame(decodeFrame(text))
                    if (alert != null) onCritical(alert)
                    if (sync.hasUncoveredHistory()) historyRefresh.trySend(Unit)
                }
                if (lan) throw IOException("Observation stream closed")
            } finally {
                lanUpgrade.cancel()
                history.cancelAndJoin()
            }
        } finally {
            grant.cancel()
            socket.cancel()
            messages.cancel()
            historyRefresh.cancel()
        }
    }

    /** Diverts LAN control-state frames away from the V1 snapshot pipeline. Returns true when consumed. */
    private fun handleControlFrameIfPresent(text: String): Boolean {
        if (!WireProtocol.isControlStateFrame(text)) return false
        if (lan) runCatching { ControlWireProtocol.parseControlStateFrame(text) }
            .onSuccess { runtime.control.onControlStateFrame(it) }
        return true
    }

    private suspend fun decodeFrame(text: String): StreamFrame = try {
        withContext(Dispatchers.Default) { WireProtocol.frame(text) }
    } catch (_: InitialEnvelopeMismatch) {
        sync.requestReset("交接帧与内含快照的权威或游标不一致，重新核实基线")
    }

    companion object {
        internal const val NEGOTIATED_FEATURES = "display_titles,live_telemetry"
        internal val http = OkHttpClient.Builder()
            .connectTimeout(12, TimeUnit.SECONDS)
            .callTimeout(12, TimeUnit.SECONDS)
            .followRedirects(false)
            .retryOnConnectionFailure(true)
            .addNetworkInterceptor(::protectRetryAfter)
            .build()

        internal val wsHttp = OkHttpClient.Builder()
            .connectTimeout(12, TimeUnit.SECONDS)
            .pingInterval(20, TimeUnit.SECONDS)
            .followRedirects(false)
            .retryOnConnectionFailure(false)
            .addNetworkInterceptor(::protectRetryAfter)
            .addInterceptor { chain ->
                // OkHttp 4.12 skips network interceptors for WebSocket upgrades, even on HTTP 503.
                try {
                    chain.proceed(chain.request())
                } catch (e: NumberFormatException) {
                    throw IOException("Invalid numeric header in WebSocket handshake", e)
                }
            }
            .build()

        suspend fun fetchPage(
            config: RelayConfig, page: HistoryRequest, client: OkHttpClient = http,
        ): EventsPageResponse {
            val url = config.origin.newBuilder().addPathSegments("api/v1/events").apply {
                for ((name, value) in page.parameters()) addQueryParameter(name, value)
            }.build()
            val body = fetch(client, request(config, url))
            return withContext(Dispatchers.Default) { WireProtocol.page(body) }
        }

        fun openStream(
            config: RelayConfig, subscription: Subscription, listener: WebSocketListener,
            client: OkHttpClient = wsHttp, includeControl: Boolean = false,
        ): WebSocket {
            val endpoint = config.origin.newBuilder().addPathSegments("ws/v1/stream")
                .addQueryParameter("after_cursor", subscription.afterCursor.toString())
                .apply { subscription.authorityId?.let { addQueryParameter("authority_id", it) } }.build()
            return client.newWebSocket(request(config, endpoint, includeControl), listener)
        }

        suspend fun fetchSnapshot(config: RelayConfig, client: OkHttpClient = http): MonitorSnapshot {
            val url = config.origin.newBuilder().addPathSegments("api/v1/snapshot").build()
            val body = fetch(client, request(config, url))
            return withContext(Dispatchers.Default) {
                WireProtocol.snapshot(body, lenient = true)
            }
        }

        private fun request(config: RelayConfig, url: HttpUrl, includeControl: Boolean = false): Request = Request.Builder()
            .url(url)
            .header("X-Agent-Monitor-Features", if (includeControl) LAN_NEGOTIATED_FEATURES else NEGOTIATED_FEATURES)
            .header("Authorization", "Bearer ${config.viewerToken}")
            .build()

        private suspend fun fetch(client: OkHttpClient, request: Request): String =
            client.newCall(request).awaitResponse { response ->
                if (!response.isSuccessful) {
                    val raw = response.header(RAW_RETRY_AFTER_HEADER) ?: response.header("Retry-After")
                    throw HttpStatusException(response.code, parseRetryAfterSeconds(raw))
                }
                readBoundedObservationBody(response.body)
            }

    }
}

internal suspend fun SyncCoordinator.keepLiveHistoryUpdated(
    refreshes: ReceiveChannel<Unit>,
    fetch: suspend (HistoryRequest) -> EventsPageResponse,
    record: (String) -> Unit,
    failoverOnIo: suspend () -> Boolean = { false },
    waitForRetry: suspend (Long) -> Unit = { delay(it) },
) {
    val backoff = HistoryBackoff()
    var retryMillis = 0L
    while (true) {
        if (retryMillis == 0L) {
            withTimeoutOrNull(30_000L) { refreshes.receive() }
        } else {
            // Frames coalesce while the timer runs. This retry serves the pending refresh.
            waitForRetry(retryMillis)
            refreshes.tryReceive()
        }
        retryMillis = refreshLiveHistory(fetch, record, backoff, failoverOnIo)
    }
}

// Only live history is best-effort. Establishing the initial baseline still requires a successful read.
internal suspend fun SyncCoordinator.refreshLiveHistory(
    fetch: suspend (HistoryRequest) -> EventsPageResponse,
    record: (String) -> Unit,
    backoff: HistoryBackoff = HistoryBackoff(),
    failoverOnIo: suspend () -> Boolean = { false },
): Long {
    try {
        refreshHistory(onPageMerged = {
            if (backoff.reset()) record("增量时间线补齐已恢复")
        }, fetch = fetch)
    } catch (failure: CancellationException) {
        throw failure
    } catch (reset: BaselineResetRequired) {
        throw reset
    } catch (failure: IOException) {
        val status = failure as? HttpStatusException
        if (status?.isRetryable == false || failure.isLanIdentityFailure()) throw failure
        // Keep server-directed backoff; a transport failure or unqualified 5xx can be route-specific.
        if (status?.requiresServerBackoff != true && failoverOnIo()) throw failure
        val retryMillis = backoff.failed(status?.retryAfterSeconds)
        record(if (backoff.failures == 1) "增量时间线补齐暂失败，等待下次刷新"
            else "增量时间线补齐连续失败（${backoff.failures} 次），已退避重试")
        return retryMillis
    }
    return 0L
}
