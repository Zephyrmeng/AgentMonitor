package dev.agentmonitor

import java.io.DataOutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RelayTransportTest {
    @Test fun relayClientsUseSeparateRetryAndTimeoutPolicies() {
        val http = RelayStreamClient.http
        val ws = RelayStreamClient.wsHttp
        assertTrue(http.retryOnConnectionFailure)
        assertFalse(ws.retryOnConnectionFailure)
        assertFalse(http.followRedirects || ws.followRedirects)
        assertEquals(12_000, http.connectTimeoutMillis)
        assertEquals(12_000, ws.connectTimeoutMillis)
        assertEquals(12_000, http.callTimeoutMillis)
        assertEquals(0, ws.callTimeoutMillis)
        assertEquals(20_000, ws.pingIntervalMillis)
    }

    @Test fun snapshotHistoryAndWebSocketNegotiateAndDecodeChineseTitles() {
        val fields = """"project_name":"目录甲","task_title":"发布任务","run_title":"核对版本 🧪""""
        fun titled(json: String) = json.replace(Raw.identity, Raw.identity
            .replace(""""task_id":null,"task_id_confirmed":false""", """"task_id":"task","task_id_confirmed":true""") + "," + fields)
            .replace(Raw.project, """{"project_id":"p","project_name":"项目甲","tasks":[{"task_id":"task","task_title":"发布任务","run_ids":["r"]}],"independent_sessions":[]}""")
        fun checkSnapshot(snapshot: MonitorSnapshot) {
            assertEquals("项目甲", snapshot.projects.single().projectName)
            assertEquals("发布任务", snapshot.projects.single().tasks.single().taskTitle)
            val run = snapshot.runs.single()
            assertEquals(listOf("目录甲", "发布任务", "核对版本 🧪"), listOf(run.projectName, run.taskTitle, run.runTitle))
        }
        fun checkEvent(event: MonitorEvent) {
            val run = event.payload as RunPayload
            assertEquals(listOf("目录甲", "发布任务", "核对版本 🧪"), listOf(run.projectName, run.taskTitle, run.runTitle))
        }

        ServerSocket(0, 3, InetAddress.getByName("127.0.0.1")).use { relay ->
            relay.soTimeout = 5_000
            val worker = Executors.newSingleThreadExecutor()
            try {
                val served = worker.submit {
                    fun serve(path: String, response: Socket.(Map<String, String>) -> Unit) {
                        relay.accept().use { socket ->
                            val headers = socket.expectGet(path)
                            assertEquals("display_titles,live_telemetry", headers["x-agent-monitor-features"])
                            assertEquals("Bearer test", headers["authorization"])
                            socket.response(headers)
                        }
                    }
                    serve("/api/v1/snapshot") { respond(titled(Raw.snapshot(1, 1)), close = true) }
                    serve("/api/v1/events?after_cursor=0&limit=100&authority_id=A") {
                        respond(titled(Raw.page(1..1, 1)), close = true)
                    }
                    serve("/ws/v1/stream?after_cursor=1&authority_id=A") { headers ->
                        assertEquals("websocket", headers["upgrade"]?.lowercase())
                        upgradeWebSocket(headers.getValue("sec-websocket-key"))
                            .writeWebSocketText(titled(Raw.frame("critical_update", 2, 2)))
                    }
                }
                val config = requireNotNull(RelayConfig.parse("http://127.0.0.1:${relay.localPort}", "test"))
                runBlocking {
                    withTimeout(5_000L) {
                        checkSnapshot(RelayStreamClient.fetchSnapshot(config))
                        checkEvent(RelayStreamClient.fetchPage(config, HistoryRequest(0, "A")).events.single().event)
                        val message = CompletableDeferred<String>()
                        val socket = RelayStreamClient.openStream(config, Subscription(1, "A"), object : WebSocketListener() {
                            override fun onMessage(webSocket: WebSocket, text: String) { message.complete(text) }
                            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                                message.completeExceptionally(t)
                            }
                        })
                        try {
                            val frame = WireProtocol.frame(message.await()) as StreamFrame.Critical
                            checkSnapshot(frame.snapshot)
                            checkEvent(frame.event)
                        } finally {
                            socket.cancel()
                        }
                    }
                }
                served.get(5, TimeUnit.SECONDS)
            } finally {
                worker.shutdownNow()
            }
        }
    }

    @Test fun pooledGetRetriesOnANewConnectionWhenTheRelayClosesBeforeResponding() {
        ServerSocket(0, 2, InetAddress.getByName("127.0.0.1")).use { relay ->
            relay.soTimeout = 5_000
            val worker = Executors.newSingleThreadExecutor()
            try {
                val served = worker.submit {
                    relay.accept().use { pooled ->
                        pooled.expectGet("/api/v1/snapshot")
                        pooled.respond("baseline")
                        // Make the idle-close race deterministic. The GET reached the reused socket,
                        // but closing it here means the client reads EOF before any response headers.
                        pooled.expectGet("/api/v1/events")
                    }
                    relay.accept().use { fresh ->
                        fresh.expectGet("/api/v1/events")
                        fresh.respond("history")
                    }
                }
                fun get(path: String): String? {
                    val request = Request.Builder().url("http://127.0.0.1:${relay.localPort}$path").get().build()
                    return RelayStreamClient.http.newCall(request).execute().use { it.body?.string() }
                }
                assertEquals("baseline", get("/api/v1/snapshot"))
                assertEquals("history", get("/api/v1/events"))
                served.get(5, TimeUnit.SECONDS)
            } finally {
                worker.shutdownNow()
            }
        }
    }
}

internal fun Socket.upgradeWebSocket(key: String): DataOutputStream {
    val challenge = (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").toByteArray(Charsets.US_ASCII)
    val accept = Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-1").digest(challenge))
    val output = DataOutputStream(getOutputStream())
    output.writeBytes("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n")
    output.writeBytes("Sec-WebSocket-Accept: $accept\r\n\r\n")
    return output
}

internal fun DataOutputStream.writeWebSocketText(message: String) {
    val payload = message.toByteArray(Charsets.UTF_8)
    require(payload.size in 126..65535)
    writeByte(0x81)
    writeByte(126)
    writeShort(payload.size)
    write(payload)
}

internal fun Socket.expectGet(path: String): Map<String, String> {
    soTimeout = 5_000
    val headers = getInputStream().bufferedReader(Charsets.US_ASCII)
    assertEquals("GET $path HTTP/1.1", headers.readLine())
    return buildMap {
        for (line in generateSequence(headers::readLine).takeWhile { it.isNotEmpty() }) {
            put(line.substringBefore(':').lowercase(), line.substringAfter(':').trim())
        }
    }
}

internal fun Socket.respond(body: String, close: Boolean = false) {
    val connection = if (close) "Connection: close\r\n" else ""
    val response = "HTTP/1.1 200 OK\r\n${connection}Content-Length: ${body.toByteArray().size}\r\n\r\n$body"
    getOutputStream().write(response.toByteArray(Charsets.UTF_8))
}
