package dev.agentmonitor

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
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
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl
import okhttp3.Interceptor
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

@OptIn(ExperimentalCoroutinesApi::class)
internal class RelayStreamClient(
    context: Context,
    private val config: RelayConfig,
    private val onCritical: suspend (MonitorEvent) -> Unit,
    private val syncDispatcher: CoroutineDispatcher = Dispatchers.IO.limitedParallelism(1),
) {
    private val runtime = context.monitor
    private val connectivity = requireNotNull(context.getSystemService(ConnectivityManager::class.java))
    private val networkChanges = Channel<Unit>(Channel.CONFLATED)
    private val sync = SyncCoordinator(
        runtime.store, runtime::setConnection, runtime::record, runtime::mergeTimeline, runtime::markFirstAlert,
    )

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
                var countReconnect = false
                var waitMillis = 1_000L
                while (true) {
                    currentCoroutineContext().ensureActive()
                    if (countReconnect) runtime.addReconnect()
                    val attempt = async { connectOnce() }
                    val exit = select<AttemptExit> {
                        networkChanges.onReceive { AttemptExit.NETWORK_CHANGE }
                        attempt.onAwait { it }
                    }
                    val hadConnection = runtime.connection.value == TransportState.CONNECTED
                    attempt.cancelAndJoin()
                    countReconnect = exit != AttemptExit.CATCHING_UP
                    if (exit == AttemptExit.CATCHING_UP) {
                        waitForRetry(1_000L)
                        continue
                    }
                    if (exit != AttemptExit.RESET) runtime.setConnection(TransportState.DISCONNECTED)
                    if (exit == AttemptExit.NETWORK_CHANGE) {
                        runtime.record("默认网络已切换")
                        waitMillis = 1_000L
                        continue
                    }
                    if (hadConnection) waitMillis = 1_000L
                    waitForRetry(waitMillis)
                    waitMillis = (waitMillis * 2).coerceAtMost(30_000L)
                }
            } finally {
                connectivity.unregisterNetworkCallback(networkCallback)
                runtime.setConnection(TransportState.DISCONNECTED)
            }
        }
    }

    private suspend fun waitForRetry(delayMillis: Long) {
        select<Unit> {
            onTimeout(delayMillis) {}
            networkChanges.onReceive { runtime.record("默认网络已切换") }
        }
    }

    private enum class AttemptExit { DISCONNECTED, NETWORK_CHANGE, RESET, CATCHING_UP }

    private suspend fun connectOnce(): AttemptExit {
        try {
            val subscription = sync.prepareSubscription({ fetchSnapshot(config) }) { fetchPage(config, it) }
                ?: return AttemptExit.CATCHING_UP
            consumeStream(subscription)
        } catch (failure: CancellationException) {
            throw failure
        } catch (_: BaselineResetRequired) {
            // consumeStream's finally has closed the old socket before the next HTTP read.
            return AttemptExit.RESET
        } catch (_: IOException) {
            runtime.record("中继连接中断或请求失败")
        } catch (_: IllegalArgumentException) {
            runtime.record("收到无法解析的 V1 响应")
        }
        return AttemptExit.DISCONNECTED
    }

    private suspend fun consumeStream(subscription: Subscription) = coroutineScope {
        val messages = Channel<String>(64)
        val historyRefresh = Channel<Unit>(Channel.CONFLATED)
        val listener = object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                if (messages.trySend(text).isFailure) webSocket.cancel()
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                messages.close(IOException("Observation stream failed"))
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
                messages.close()
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                messages.close()
            }
        }
        val socket = openStream(config, subscription, listener)
        try {
            while (!sync.connected) {
                val text = withTimeoutOrNull(15_000L) { messages.receiveCatching().getOrNull() }
                    ?: throw IOException("Incomplete observation handoff")
                require(sync.frame(decodeFrame(text)) == null) { "Unexpected alert during handoff" }
            }
            // Page requests start only after handoff. A reset in either child cancels this
            // entire subscription, including its pending page read or buffered frames.
            val history = launch {
                sync.keepLiveHistoryUpdated(historyRefresh, { fetchPage(config, it) }, runtime::record)
            }
            try {
                for (text in messages) {
                    val alert = sync.frame(decodeFrame(text))
                    if (alert != null) onCritical(alert)
                    if (sync.hasUncoveredHistory()) historyRefresh.trySend(Unit)
                }
            } finally {
                history.cancelAndJoin()
            }
        } finally {
            socket.cancel()
            messages.cancel()
            historyRefresh.cancel()
        }
    }

    private suspend fun decodeFrame(text: String): StreamFrame = try {
        withContext(Dispatchers.Default) { WireProtocol.frame(text) }
    } catch (_: InitialEnvelopeMismatch) {
        sync.requestReset("交接帧与内含快照的权威或游标不一致，重新核实基线")
    }

    companion object {
        internal const val NEGOTIATED_FEATURES = "display_titles,live_telemetry"
        private const val RAW_RETRY_AFTER_HEADER = "X-AgentMonitor-Raw-Retry-After"

        private fun protectRetryAfter(chain: Interceptor.Chain): Response {
            val response = chain.proceed(chain.request())
                .newBuilder().removeHeader(RAW_RETRY_AFTER_HEADER).build()
            if (response.code != 408 && response.code != 503) return response
            val raw = response.header("Retry-After") ?: return response
            if (raw == "0") return response

            // OkHttp 4.12 parses retry delays before the application receives the response.
            // Preserve the wire value for the application, including non-ASCII digits.
            val headers = response.headers.newBuilder()
                .addUnsafeNonAscii(RAW_RETRY_AFTER_HEADER, raw)
                .set("Retry-After", Int.MAX_VALUE.toString())
                .build()
            return response.newBuilder().headers(headers).build()
        }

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

        suspend fun fetchPage(config: RelayConfig, page: HistoryRequest): EventsPageResponse {
            val url = config.origin.newBuilder().addPathSegments("api/v1/events").apply {
                for ((name, value) in page.parameters()) addQueryParameter(name, value)
            }.build()
            val body = fetch(request(config, url))
            return withContext(Dispatchers.Default) { WireProtocol.page(body) }
        }

        fun openStream(config: RelayConfig, subscription: Subscription, listener: WebSocketListener): WebSocket {
            val endpoint = config.origin.newBuilder().addPathSegments("ws/v1/stream")
                .addQueryParameter("after_cursor", subscription.afterCursor.toString())
                .apply { subscription.authorityId?.let { addQueryParameter("authority_id", it) } }.build()
            return wsHttp.newWebSocket(request(config, endpoint), listener)
        }

        suspend fun fetchSnapshot(config: RelayConfig): MonitorSnapshot {
            val url = config.origin.newBuilder().addPathSegments("api/v1/snapshot").build()
            val body = fetch(request(config, url))
            return withContext(Dispatchers.Default) {
                WireProtocol.snapshot(body, lenient = true)
            }
        }

        private fun request(config: RelayConfig, url: HttpUrl): Request = Request.Builder()
            .url(url)
            .header("X-Agent-Monitor-Features", NEGOTIATED_FEATURES)
            .header("Authorization", "Bearer ${config.viewerToken}")
            .build()

        private suspend fun fetch(request: Request): String = suspendCancellableCoroutine { result ->
            val call = http.newCall(request)
            result.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) {
                    result.resumeWithException(e)
                }

                override fun onResponse(call: Call, response: Response) {
                    val body = try {
                        response.use {
                            if (!it.isSuccessful) {
                                val raw = it.header(RAW_RETRY_AFTER_HEADER) ?: it.header("Retry-After")
                                throw HttpStatusException(it.code, parseRetryAfterSeconds(raw))
                            }
                            it.body?.string() ?: throw IOException("Empty observation response")
                        }
                    } catch (e: IOException) {
                        result.resumeWithException(e)
                        return
                    }
                    result.resume(body)
                }
            })
        }
    }
}

internal suspend fun SyncCoordinator.keepLiveHistoryUpdated(
    refreshes: ReceiveChannel<Unit>,
    fetch: suspend (HistoryRequest) -> EventsPageResponse,
    record: (String) -> Unit,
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
        retryMillis = refreshLiveHistory(fetch, record, backoff)
    }
}

// Only live history is best-effort. Establishing the initial baseline still requires a successful read.
internal suspend fun SyncCoordinator.refreshLiveHistory(
    fetch: suspend (HistoryRequest) -> EventsPageResponse,
    record: (String) -> Unit,
    backoff: HistoryBackoff = HistoryBackoff(),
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
        if (status?.isRetryable == false) throw failure
        val retryMillis = backoff.failed(status?.retryAfterSeconds)
        record(if (backoff.failures == 1) "增量时间线补齐暂失败，等待下次刷新"
            else "增量时间线补齐连续失败（${backoff.failures} 次），已退避重试")
        return retryMillis
    }
    return 0L
}
