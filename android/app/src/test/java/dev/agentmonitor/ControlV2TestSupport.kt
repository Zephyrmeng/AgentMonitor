package dev.agentmonitor

import java.io.IOException
import java.net.InetAddress
import java.net.Proxy
import java.net.ServerSocket
import java.net.Socket
import java.security.KeyStore
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit.MILLISECONDS
import java.util.concurrent.atomic.AtomicInteger
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLServerSocket
import javax.net.ssl.SSLSocket
import kotlin.concurrent.thread
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import org.junit.Assert.assertTrue

internal val CONTROL_TEST_VIEWER = "amv_" + "V".repeat(43)

internal class MemoryStringStorage : StringStorage {
    private val values = ConcurrentHashMap<String, String>()

    override fun read(key: String): String? = values[key]

    override fun write(changes: Map<String, String?>, durable: Boolean): Boolean {
        for ((key, value) in changes) {
            if (value == null) values.remove(key) else values[key] = value
        }
        return true
    }
}

internal data class ControlHttpRequest(
    val method: String,
    val path: String,
    val headers: Map<String, String>,
    val body: String,
) {
    fun header(name: String): String? = headers[name.lowercase()]
}

internal data class ControlHttpResponse(
    val status: Int = 200,
    val body: String = "",
    val delayMillis: Long = 0L,
    val drop: Boolean = false,
) {
    val reason: String
        get() = when (status) {
            200 -> "OK"
            403 -> "Forbidden"
            404 -> "Not Found"
            409 -> "Conflict"
            410 -> "Gone"
            503 -> "Service Unavailable"
            else -> "Fixture"
        }
}

/** Shared HTTP/1.1 request reader used by both the plaintext and the pinned TLS fixtures. */
private fun serveControlRequest(
    socket: Socket,
    handler: (ControlHttpRequest) -> ControlHttpResponse,
    record: (ControlHttpRequest) -> Unit,
) {
    try {
        socket.use { peer ->
            peer.soTimeout = 5_000
            val input = peer.getInputStream().bufferedReader(Charsets.ISO_8859_1)
            val requestLine = input.readLine() ?: return
            val parts = requestLine.split(' ')
            val headers = generateSequence { input.readLine()?.takeIf(String::isNotEmpty) }
                .map { line -> line.substringBefore(':').trim().lowercase() to line.substringAfter(':').trim() }
                .toMap()
            val length = headers["content-length"]?.toIntOrNull() ?: 0
            val payload = CharArray(length)
            var read = 0
            while (read < length) {
                val amount = input.read(payload, read, length - read)
                if (amount < 0) break
                read += amount
            }
            val request = ControlHttpRequest(
                method = parts[0].uppercase(),
                path = parts.getOrElse(1) { "/" },
                headers = headers,
                body = payload.concatToString(0, read),
            )
            record(request)
            val response = handler(request)
            if (response.delayMillis > 0L) Thread.sleep(response.delayMillis)
            if (response.drop) {
                peer.close()
                return
            }
            val bytes = response.body.toByteArray()
            val head = "HTTP/1.1 ${response.status} ${response.reason}\r\nContent-Type: application/json\r\n" +
                "Content-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
            peer.getOutputStream().apply {
                write(head.toByteArray())
                write(bytes)
                flush()
            }
        }
    } catch (_: IOException) {
        // Fixture peers are allowed to abort; assertions read the recorded requests instead.
    }
}

private class ControlRequestLog {
    val requests = LinkedBlockingQueue<ControlHttpRequest>()
    private val counters = ConcurrentHashMap<String, AtomicInteger>()
    val peers = CopyOnWriteArrayList<Thread>()

    fun record(request: ControlHttpRequest) {
        counters.computeIfAbsent("${request.method} ${request.path}") { AtomicInteger() }.incrementAndGet()
        requests.add(request)
    }

    fun count(method: String, path: String): Int =
        counters["${method.uppercase()} $path"]?.get() ?: 0
}

internal class ControlTestHttpServer(
    private val handler: (ControlHttpRequest) -> ControlHttpResponse,
) : AutoCloseable {
    private val listener = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
    private val log = ControlRequestLog()
    val port: Int = listener.localPort
    val baseUrl: HttpUrl = requireNotNull("http://127.0.0.1:$port/".toHttpUrlOrNull())
    val requests: LinkedBlockingQueue<ControlHttpRequest> get() = log.requests

    private val acceptor = thread(isDaemon = true, name = "control-http-accept") {
        while (true) {
            val socket = try {
                listener.accept()
            } catch (_: IOException) {
                return@thread
            }
            log.peers += thread(isDaemon = true, name = "control-http-peer") {
                serveControlRequest(socket, handler, log::record)
            }
        }
    }

    fun count(method: String, path: String): Int = log.count(method, path)

    fun client(callTimeoutMillis: Long = 5_000L): ControlClient = ControlClient(
        baseUrl,
        CONTROL_TEST_VIEWER,
        OkHttpClient.Builder()
            .proxy(Proxy.NO_PROXY)
            .callTimeout(callTimeoutMillis, MILLISECONDS)
            .connectTimeout(2_000L, MILLISECONDS)
            .build(),
    )

    override fun close() {
        listener.close()
        acceptor.join(2_000L)
    }
}

internal class ControlTestTlsServer(
    identity: TestIdentity,
    private val handler: (ControlHttpRequest) -> ControlHttpResponse,
) : AutoCloseable {
    private val keyStore = KeyStore.getInstance("PKCS12").apply {
        load(null)
        setKeyEntry("fixture", identity.pair.private, charArrayOf(), arrayOf(identity.certificate))
    }
    private val context = SSLContext.getInstance("TLS").apply {
        val keys = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm())
        keys.init(keyStore, charArrayOf())
        init(keys.keyManagers, null, null)
    }
    private val listener = context.serverSocketFactory
        .createServerSocket(0, 16, InetAddress.getByName("127.0.0.1")) as SSLServerSocket
    private val log = ControlRequestLog()
    val port: Int = listener.localPort
    val requests: LinkedBlockingQueue<ControlHttpRequest> get() = log.requests

    private val acceptor = thread(isDaemon = true, name = "control-tls-accept") {
        while (true) {
            val socket = try {
                listener.accept() as SSLSocket
            } catch (_: IOException) {
                return@thread
            }
            log.peers += thread(isDaemon = true, name = "control-tls-peer") {
                try {
                    socket.soTimeout = 5_000
                    socket.startHandshake()
                    serveControlRequest(socket, handler, log::record)
                } catch (_: IOException) {
                    socket.close()
                }
            }
        }
    }

    fun count(method: String, path: String): Int = log.count(method, path)

    override fun close() {
        listener.close()
        acceptor.join(2_000L)
    }
}

/** Captures the raw HTTP/1.1 upgrade request that OkHttp writes for a WebSocket handshake. */
internal class HandshakeCapture : AutoCloseable {
    private val listener = ServerSocket(0, 8, InetAddress.getByName("127.0.0.1"))
    val port: Int = listener.localPort
    val requests = LinkedBlockingQueue<String>()

    private val acceptor = thread(isDaemon = true, name = "control-ws-accept") {
        while (true) {
            val socket = try {
                listener.accept()
            } catch (_: IOException) {
                return@thread
            }
            try {
                socket.use { peer ->
                    peer.soTimeout = 3_000
                    val input = peer.getInputStream().bufferedReader(Charsets.ISO_8859_1)
                    val lines = generateSequence { input.readLine()?.takeIf(String::isNotEmpty) }.toList()
                    if (lines.isNotEmpty()) requests.add(lines.joinToString("\n"))
                }
            } catch (_: IOException) {
                // The client aborts once the listener refuses to complete the upgrade.
            }
        }
    }

    override fun close() {
        listener.close()
        acceptor.join(2_000L)
    }
}

internal fun pinnedEndpoint(port: Int, fingerprint: String, deviceId: String): DirectControlEndpoint =
    DirectControlEndpoint(
        profileId = "profile-fixture",
        endpoint = requireNotNull(lanEndpoint("127.0.0.1", port)),
        viewerToken = CONTROL_TEST_VIEWER,
        deviceId = deviceId,
        spkiFingerprint = fingerprint,
    )

internal class FakeControlTransport(
    var submit: ControlSubmitResult,
    var query: ControlQueryResult = ControlQueryResult.NotFound,
    var state: ControlStateFetchResult = ControlStateFetchResult.Unavailable("fake transport"),
) : ControlTransport {
    val submitCount = AtomicInteger()
    val queryCount = AtomicInteger()
    val submitted = CopyOnWriteArrayList<ControlCommandRequest>()
    val queried = CopyOnWriteArrayList<String>()

    override suspend fun fetchState(): ControlStateFetchResult = state

    override suspend fun submitCommand(request: ControlCommandRequest): ControlSubmitResult {
        submitted += request
        submitCount.incrementAndGet()
        return submit
    }

    override suspend fun queryCommand(commandId: String): ControlQueryResult {
        queried += commandId
        queryCount.incrementAndGet()
        return query
    }
}

internal const val CONTROL_ACTION_ID = "act-1"
internal const val CONTROL_RUN_ID = "run-9"
internal const val CONTROL_CREATED_AT = "2026-12-04T00:00:00Z"
internal const val CONTROL_EXPIRES_AT = "2026-12-04T00:05:00Z"
internal const val CONTROL_DEVICE_ID = "0f1e2d3c-4b5a-4c6d-8e7f-001122334455"
internal const val CONTROL_COMMAND_ID = "cmd-1"
internal const val CONTROL_ALLOWED_ALL = "\"approve\",\"deny\",\"cancel\""

internal inline fun <reified T : Any> assertIs(value: Any?, note: String = ""): T {
    assertTrue("$note: expected ${T::class.simpleName}, got $value", value is T)
    return value as T
}

internal fun actionJson(
    createdAt: String = CONTROL_CREATED_AT,
    kind: String = "approval",
    allowed: String = CONTROL_ALLOWED_ALL,
): String = """
    {"action_id":"$CONTROL_ACTION_ID","run_id":"$CONTROL_RUN_ID","source":"codex_cli","action_kind":"$kind",
     "title":"批准写入文件","created_at":"$createdAt","expires_at":"$CONTROL_EXPIRES_AT","request_id":"req-7",
     "tool_name":"shell","summary":"写入 3 个文件","detail":"diff --stat 3 files",
     "options":["once","always"],"allowed_kinds":[$allowed],"risk_level":"high",
     "project_name":"AgentMonitor","can_fallback_local":false}
""".trimIndent()

internal fun controlStateFields(
    enabled: Boolean = true,
    scope: String = "control",
    actions: List<String> = listOf(actionJson()),
): String = """
    "control_enabled":$enabled,"device_scope":"$scope","online_controllable_clients":3,
    "in_resume_grace":true,"pending_actions":[${actions.joinToString(",")}]
""".trimIndent()

internal fun controlStateFrame(
    enabled: Boolean = true,
    scope: String = "control",
    actions: List<String> = listOf(actionJson()),
) = """{"type":"control_state",${controlStateFields(enabled, scope, actions)}}"""

internal fun controlStateResponse(actions: List<String> = listOf(actionJson())) =
    "{${controlStateFields(actions = actions)}}"

internal fun minimalControlStateFrame() =
    """{"type":"control_state","control_enabled":false,"device_scope":"answer_only","pending_actions":[""" +
        """{"action_id":"act-2","run_id":"$CONTROL_RUN_ID","source":"codex_cli","action_kind":"question",""" +
        """"title":"需要回复","created_at":"$CONTROL_CREATED_AT","expires_at":"$CONTROL_EXPIRES_AT"}]}"""

internal fun appliedRecord() =
    """{"command_id":"$CONTROL_COMMAND_ID","action_id":"$CONTROL_ACTION_ID",""" +
        """"kind":"approve","status":"applied","delivered":"confirmed"}"""

internal fun actionFor(
    kind: ControlActionKind = ControlActionKind.APPROVAL,
    allowed: List<ControlKind> = listOf(ControlKind.APPROVE, ControlKind.DENY, ControlKind.CANCEL),
    createdAt: String = CONTROL_CREATED_AT,
) = PendingControlAction(
    actionId = CONTROL_ACTION_ID,
    runId = CONTROL_RUN_ID,
    source = "codex_cli",
    actionKind = kind,
    title = "批准写入文件",
    createdAt = createdAt,
    expiresAt = CONTROL_EXPIRES_AT,
    requestId = "req-7",
    toolName = "shell",
    summary = "写入 3 个文件",
    detail = "diff --stat 3 files",
    options = listOf("once", "always"),
    allowedKinds = allowed,
    riskLevel = ControlRiskLevel.HIGH,
    projectName = "AgentMonitor",
    canFallbackLocal = false,
)

internal fun controlState(
    actions: List<PendingControlAction> = listOf(actionFor()),
    enabled: Boolean = true,
    scope: ControlScope = ControlScope.CONTROL,
) = ControlState(
    controlEnabled = enabled,
    deviceScope = scope,
    onlineControllableClients = 3,
    inResumeGrace = true,
    pendingActions = actions,
)

internal fun commandRequest(kind: ControlKind = ControlKind.APPROVE, answerText: String? = null) =
    ControlCommandRequest(CONTROL_COMMAND_ID, CONTROL_ACTION_ID, kind, CONTROL_CREATED_AT, answerText)

internal fun recordFor(status: ControlCommandStatus) = ControlCommandRecord(
    commandId = CONTROL_COMMAND_ID,
    actionId = CONTROL_ACTION_ID,
    kind = ControlKind.APPROVE,
    status = status,
    delivered = ControlDeliveryState.CONFIRMED,
)

internal fun endpointFor(port: Int, fingerprint: String = "sha256:" + "A".repeat(43)) =
    pinnedEndpoint(port, fingerprint, CONTROL_DEVICE_ID)

internal const val QUICK_PROFILE_ID = "direct-desktop"

internal fun quickHandler(
    journal: ControlJournalStore,
    enabled: () -> Boolean = { true },
    online: () -> Boolean = { true },
    locked: () -> Boolean = { false },
    profile: () -> String? = { QUICK_PROFILE_ID },
    delays: MutableList<Long> = mutableListOf(),
    refresh: () -> Unit = {},
    onState: (ControlState) -> Unit = {},
    fetch: suspend () -> ControlStateFetchResult,
    submit: suspend (ControlCommandRequest) -> ControlSubmitResult = {
        ControlSubmitResult.Applied(CONTROL_COMMAND_ID)
    },
    query: suspend (String) -> ControlQueryResult = { ControlQueryResult.NotFound },
) = ControlNotificationActionHandler(
    isQuickApprovalEnabled = enabled,
    isLiveDirectOnline = online,
    isDeviceLocked = locked,
    currentProfileId = profile,
    journal = journal,
    fetchLatestState = fetch,
    submitCommand = submit,
    queryCommand = query,
    onStateSynced = onState,
    onRefreshNotifications = refresh,
    delayFn = { delays += it },
)

internal suspend fun ControlNotificationActionHandler.quickApprove(): NotificationControlOutcome =
    execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE, QUICK_PROFILE_ID)
