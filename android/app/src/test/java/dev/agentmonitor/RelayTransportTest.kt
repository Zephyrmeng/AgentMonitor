package dev.agentmonitor

import java.io.DataOutputStream
import java.io.EOFException
import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.time.Duration
import java.time.Instant
import java.util.Base64
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.yield
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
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

    private fun Socket.upgradeWebSocket(key: String): DataOutputStream {
        val challenge = (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").toByteArray(Charsets.US_ASCII)
        val accept = Base64.getEncoder().encodeToString(MessageDigest.getInstance("SHA-1").digest(challenge))
        val output = DataOutputStream(getOutputStream())
        output.writeBytes("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n")
        output.writeBytes("Sec-WebSocket-Accept: $accept\r\n\r\n")
        return output
    }

    private fun DataOutputStream.writeWebSocketText(message: String) {
        val payload = message.toByteArray(Charsets.UTF_8)
        require(payload.size in 126..65535)
        writeByte(0x81)
        writeByte(126)
        writeShort(payload.size)
        write(payload)
    }

    @Test fun historyBackoffCapsExponentialDelayAndResetsOnSuccess() {
        val backoff = HistoryBackoff()
        assertEquals(listOf(1_000L, 2_000L, 4_000L, 8_000L, 16_000L, 30_000L, 30_000L),
            List(7) { backoff.failed(null) })
        assertTrue(backoff.reset())
        assertEquals(0, backoff.failures)

        assertEquals(12_000L, backoff.failed(parseRetryAfterSeconds("12")))
        assertEquals(2_000L, backoff.failed(parseRetryAfterSeconds("1")))
        assertTrue(backoff.reset())
        assertEquals(1_000L, backoff.failed(null))
        assertFalse(backoff.reset())
        assertEquals(0, backoff.failures)
    }

    @Test fun historyBackoffHonorsServerDelayWithTheSameOverflowLimitAsHandshake() {
        val backoff = HistoryBackoff()
        assertEquals(75_000L, backoff.failed(75L))
        assertEquals(300_000L, backoff.failed(300L))
        val now = Instant.parse("2026-12-04T04:00:00.500Z")
        assertEquals(76_000L, backoff.failed(parseRetryAfterSeconds("Fri, 04 Dec 2026 04:01:16 GMT", now)))

        val maxSafeSeconds = Long.MAX_VALUE / 1_000L
        for (seconds in listOf(maxSafeSeconds - 1, maxSafeSeconds, maxSafeSeconds + 1, Long.MAX_VALUE)) {
            val expected = minOf(seconds, maxSafeSeconds) * 1_000L
            assertEquals(expected, backoff.failed(seconds))
            assertEquals(expected, AttemptExit.ServerBackoff(seconds).waitMillis(2_000L))
        }
    }

    @Test fun retryAfterAcceptsDelaySecondsAndHttpDates() {
        val now = Instant.parse("2026-12-04T04:00:00Z")
        assertEquals(0L, parseRetryAfterSeconds("0", now))
        assertEquals(12L, parseRetryAfterSeconds(" 12 ", now))
        assertEquals(Long.MAX_VALUE, parseRetryAfterSeconds("9223372036854775808", now))
        for (date in listOf(" \tFri, 04 Dec 2026 04:00:20 GMT ", "Friday, 04-Dec-26 04:00:20 GMT",
            "Fri Dec  4 04:00:20 2026")) {
            assertEquals(date, 20L, parseRetryAfterSeconds(date, now))
        }
        assertEquals(864_020L, parseRetryAfterSeconds("Mon Dec 14 04:00:20 2026", now))
        assertEquals(20L, parseRetryAfterSeconds("Fri, 04 Dec 2026 04:00:20 GMT", now.plusMillis(500)))
        assertEquals(0L, parseRetryAfterSeconds("Fri, 04 Dec 2026 04:00:00 GMT", now))
        assertEquals(0L, parseRetryAfterSeconds("Fri, 04 Dec 2026 03:59:59 GMT", now))
    }

    @Test fun retryAfterRejectsMalformedDatesAndWeekdayMismatches() {
        val now = Instant.parse("2026-12-04T04:00:00Z")
        for (invalid in listOf(null, "", "-1", "+2", "1.5", "１２", "invalid date",
            "Wed, 30 Feb 2040 04:00:20 GMT", "04 Dec 2026 04:00:20 GMT", "Fri, 04 Dec 2026 04:00:20 UTC",
            "Fri, 04 Dec 2026 04:00:20 +0000", "Fri, 4 Dec 2026 04:00:20 GMT", "Fri, 04 Dec 2026 24:00:00 GMT",
            "Friday, 04-Dec-26 04:60:00 GMT", "Fri Dec  4 04:00:60 2026", "Fri Dec 4 04:00:20 2026",
            "Thu, 04 Dec 2026 04:00:20 GMT", "Thursday, 04-Dec-26 04:00:20 GMT", "Thu Dec  4 04:00:20 2026")) {
            assertEquals(invalid, null, parseRetryAfterSeconds(invalid, now))
        }
    }

    @Test fun rfc850ResolvesTwoDigitYearsAcrossTheFiftyYearBoundary() {
        val now = Instant.parse("2026-12-04T04:00:00Z")
        fun secondsUntil(year: Int, from: Instant) =
            Duration.between(from, Instant.parse("$year-12-04T04:00:00Z")).seconds
        assertEquals(secondsUntil(2076, now), parseRetryAfterSeconds("Friday, 04-Dec-76 04:00:00 GMT", now))
        assertEquals(0L, parseRetryAfterSeconds("Saturday, 04-Dec-76 04:00:01 GMT", now)) // 1976
        assertEquals(0L, parseRetryAfterSeconds("Sunday, 04-Dec-77 04:00:00 GMT", now)) // 1977

        val lateCentury = Instant.parse("2099-12-04T04:00:00Z")
        assertEquals(secondsUntil(2100, lateCentury),
            parseRetryAfterSeconds("Saturday, 04-Dec-00 04:00:00 GMT", lateCentury))
        assertEquals(secondsUntil(2149, lateCentury),
            parseRetryAfterSeconds("Thursday, 04-Dec-49 04:00:00 GMT", lateCentury))
        assertEquals(0L, parseRetryAfterSeconds("Sunday, 04-Dec-50 04:00:00 GMT", lateCentury)) // 2050
    }

    @Test fun retryAfterAcceptsUtcLeapSecondsAndRejectsYearsBefore1900() {
        val leapSecond = "Sat, 31 Dec 2016 23:59:60 GMT"
        assertEquals(10L, parseRetryAfterSeconds(leapSecond, Instant.parse("2016-12-31T23:59:50Z")))
        val nextDay = Instant.parse("2017-01-01T00:00:00Z")
        assertEquals(0L, parseRetryAfterSeconds(leapSecond, nextDay))
        assertNull(parseRetryAfterSeconds("Sun, 31 Dec 1899 00:00:00 GMT", nextDay))
    }

    @Test fun httpStatusPreservesRetryAfterFromTheWireThroughHistoryBackoff() {
        fun check(code: Int, raw: String, expectedSeconds: Long, expectedMillis: Long) {
            withRetryResponse("/api/v1/snapshot", code, raw) { config ->
                val failure = try {
                    runBlocking { withTimeout(5_000L) { RelayStreamClient.fetchSnapshot(config) } }
                    throw AssertionError("Expected HTTP $code")
                } catch (e: HttpStatusException) {
                    e
                }
                assertEquals(code, failure.code)
                assertEquals(expectedSeconds, failure.retryAfterSeconds)
                assertEquals(expectedMillis, HistoryBackoff().failed(failure.retryAfterSeconds))
            }
        }
        val maxMillis = Long.MAX_VALUE / 1_000L * 1_000L
        check(408, "9223372036854775808", Long.MAX_VALUE, maxMillis)
        check(503, "9223372036854775808", Long.MAX_VALUE, maxMillis)
        check(503, "2147483648", 2_147_483_648L, 2_147_483_648_000L)
        check(503, "5", 5L, 5_000L)
        check(429, "5", 5L, 5_000L)
    }

    @Test fun unicodeRetryAfterOn503IsRewrittenAndUsesExponentialBackoff() {
        val path = "/api/v1/snapshot"
        val raw = "２１４７４８３６４８"
        withRetryResponse(path, 503, raw) { config ->
            val request = Request.Builder().url(config.origin.resolve(path)!!).build()
            val call = RelayStreamClient.http.newCall(request)
            call.timeout().timeout(5, TimeUnit.SECONDS)
            call.execute().use { response ->
                assertEquals(503, response.code)
                assertNull(response.priorResponse)
                assertEquals(Int.MAX_VALUE.toString(), response.header("Retry-After"))
                val rawHeader = response.header("X-AgentMonitor-Raw-Retry-After")
                assertEquals(raw, rawHeader)
                val retryAfter = parseRetryAfterSeconds(rawHeader)
                assertNull(retryAfter)
                assertEquals(1_000L, HistoryBackoff().failed(retryAfter))
            }
        }
    }

    @Test fun oversizedRetryAfterDuringWebSocketUpgradeReportsAnIoFailure() {
        withRetryResponse("/ws/v1/stream", 503, "9223372036854775808") { config ->
            val failure = CompletableDeferred<Throwable>()
            val request = Request.Builder().url(config.origin.resolve("/ws/v1/stream")!!).build()
            val socket = RelayStreamClient.wsHttp.newWebSocket(request, object : WebSocketListener() {
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    failure.complete(t)
                }
            })
            try {
                val error = runBlocking { withTimeout(5_000L) { failure.await() } }
                assertTrue(error is IOException)
                assertTrue(error.cause is NumberFormatException)
            } finally {
                socket.cancel()
            }
        }
    }

    private fun withRetryResponse(path: String, code: Int, raw: String, check: (RelayConfig) -> Unit) {
        ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { relay ->
            relay.soTimeout = 5_000
            val worker = Executors.newSingleThreadExecutor()
            try {
                val served = worker.submit {
                    relay.accept().use { socket ->
                        socket.expectGet(path)
                        val response = "HTTP/1.1 $code Unavailable\r\nRetry-After: $raw\r\n" +
                            "X-AgentMonitor-Raw-Retry-After: 1\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"
                        socket.getOutputStream().write(response.toByteArray(Charsets.UTF_8))
                    }
                }
                check(requireNotNull(RelayConfig.parse("http://127.0.0.1:${relay.localPort}", "test")))
                served.get(5, TimeUnit.SECONDS)
            } finally {
                worker.shutdownNow()
            }
        }
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test fun liveHistoryWaitsForRetryAfterWhileTheWebSocketKeepsDeliveringFrames() = runBlocking {
        val store = SnapshotStore()
        val sync = SyncCoordinator(store, {}, {}, {}, { true })
        val subscription = requireNotNull(sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(1, 1)) }) {
            WireProtocol.page(Raw.page(1..1, 1))
        })
        sync.frame(WireProtocol.frame(Raw.replay(IntRange.EMPTY, 1)))
        sync.frame(WireProtocol.frame(Raw.frame("snapshot", 2, 1)))

        ServerSocket(0, 2, InetAddress.getByName("127.0.0.1")).use { relay ->
            relay.soTimeout = 5_000
            val worker = Executors.newSingleThreadExecutor()
            val served = worker.submit {
                relay.accept().use { stream ->
                    val upgrade = stream.expectGet("/ws/v1/stream?after_cursor=1&authority_id=A")
                    val frames = stream.upgradeWebSocket(upgrade.getValue("sec-websocket-key"))
                    frames.writeWebSocketText(Raw.frame("snapshot_update", 3, 2))

                    val historyPath = "/api/v1/events?after_cursor=1&limit=100&authority_id=A"
                    relay.accept().use { request ->
                        request.expectGet(historyPath)
                        request.getOutputStream().write(
                            ("HTTP/1.1 429 Too Many Requests\r\nRetry-After: 75\r\n" +
                                "Connection: close\r\nContent-Length: 0\r\n\r\n").toByteArray(),
                        )
                    }
                    frames.writeWebSocketText(Raw.frame("snapshot_update", 4, 3))
                    relay.accept().use { request ->
                        request.expectGet(historyPath)
                        request.respond(Raw.page(2..3, 3), close = true)
                    }
                }
            }
            val config = requireNotNull(RelayConfig.parse("http://127.0.0.1:${relay.localPort}", "test"))
            val messages = Channel<String>(Channel.UNLIMITED)
            val socket = RelayStreamClient.openStream(config, subscription, object : WebSocketListener() {
                override fun onMessage(webSocket: WebSocket, text: String) { messages.trySend(text) }
                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { messages.close(t) }
            })
            val refreshes = Channel<Unit>(Channel.CONFLATED)
            val testScope = TestScope()
            val clock = testScope.testScheduler
            val requestTimes = mutableListOf<Long>()
            var failures = 0
            var failovers = 0
            val history = testScope.launch {
                sync.keepLiveHistoryUpdated(refreshes, fetch = { request ->
                    requestTimes.add(clock.currentTime)
                    RelayStreamClient.fetchPage(config, request)
                }, record = { failures++ }, failoverOnIo = {
                    failovers++
                    true
                })
            }

            suspend fun receiveUpdate() {
                sync.frame(WireProtocol.frame(withTimeout(5_000L) { messages.receive() }))
                refreshes.trySend(Unit)
            }

            // Real loopback I/O runs independently of the delay under test.
            suspend fun pumpUntil(done: () -> Boolean) = withTimeout(5_000L) {
                while (!done()) {
                    clock.runCurrent()
                    delay(1)
                }
            }

            try {
                receiveUpdate()
                pumpUntil { failures == 1 }
                clock.advanceTimeBy(74_999L)
                clock.runCurrent()
                receiveUpdate()
                clock.runCurrent()
                assertEquals(listOf(0L), requestTimes)
                assertEquals(3L, store.current.value?.snapshot?.cursorSeq)
                assertEquals(1L, sync.historyCursor)
                assertTrue(sync.connected)
                assertTrue(history.isActive)
                assertEquals(0, failovers)

                clock.advanceTimeBy(1L)
                pumpUntil { sync.historyCursor == 3L }
                served.get(5, TimeUnit.SECONDS)
                assertEquals(listOf(0L, 75_000L), requestTimes)
                assertEquals(0, failovers)
            } finally {
                history.cancel()
                clock.runCurrent()
                socket.cancel()
                worker.shutdownNow()
            }
        }
    }

    @Test fun liveFramesStayPendingUntilRetryAndHistoryRecoversFromTheLastMergedCursor() = runBlocking {
        withTimeout(5_000L) {
            val logs = mutableListOf<String>()
            val caughtUp = CompletableDeferred<Unit>()
            val sync = SyncCoordinator(SnapshotStore(), {}, logs::add,
                { rows -> if (rows.lastOrNull()?.cursorSeq == 3L) caughtUp.complete(Unit) }, { true })
            sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(1, 1)) }) {
                WireProtocol.page(Raw.page(1..1, 1))
            }
            sync.frame(WireProtocol.frame(Raw.replay(IntRange.EMPTY, 1)))
            sync.frame(WireProtocol.frame(Raw.frame("snapshot", 2, 1)))

            val refreshes = Channel<Unit>(Channel.CONFLATED)
            val delays = Channel<Long>()
            val releaseRetry = Channel<Unit>()
            val requests = mutableListOf<Long?>()
            val history = launch {
                sync.keepLiveHistoryUpdated(refreshes, fetch = { request ->
                    requests.add(request.afterCursor)
                    when (requests.size) {
                        1 -> throw EOFException()
                        2 -> throw HttpStatusException(429, parseRetryAfterSeconds("7"))
                        3 -> WireProtocol.page(Raw.page(2..2, 3, more = true))
                        4 -> {
                            assertEquals("增量时间线补齐已恢复", logs.last())
                            throw EOFException()
                        }
                        5 -> WireProtocol.page(Raw.page(3..3, 3))
                        else -> error("Unexpected history request")
                    }
                }, record = { logs.add(it) }, waitForRetry = {
                    delays.send(it)
                    releaseRetry.receive()
                })
            }
            try {
                refreshes.send(Unit)
                assertEquals(1_000L, delays.receive())
                sync.frame(WireProtocol.frame(Raw.frame("snapshot_update", 3, 2)))
                repeat(3) { refreshes.send(Unit) }
                yield()
                assertEquals(listOf(1L), requests)
                assertTrue(sync.connected)
                releaseRetry.send(Unit)

                assertEquals(7_000L, delays.receive())
                assertEquals("增量时间线补齐连续失败（2 次），已退避重试", logs.last())
                sync.frame(WireProtocol.frame(Raw.frame("snapshot_update", 4, 3)))
                refreshes.send(Unit)
                yield()
                assertEquals(listOf(1L, 1L), requests)
                releaseRetry.send(Unit)

                assertEquals(1_000L, delays.receive())
                assertEquals(2L, sync.historyCursor)
                releaseRetry.send(Unit)
                caughtUp.await()
                assertEquals(listOf(1L, 1L, 1L, 2L, 2L), requests)
                assertEquals(3L, sync.historyCursor)
                assertEquals(1, logs.count { it == "增量时间线补齐已恢复" })
            } finally {
                history.cancelAndJoin()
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

    private fun Socket.expectGet(path: String): Map<String, String> {
        soTimeout = 5_000
        val headers = getInputStream().bufferedReader(Charsets.US_ASCII)
        assertEquals("GET $path HTTP/1.1", headers.readLine())
        return buildMap {
            for (line in generateSequence(headers::readLine).takeWhile { it.isNotEmpty() }) {
                put(line.substringBefore(':').lowercase(), line.substringAfter(':').trim())
            }
        }
    }

    private fun Socket.respond(body: String, close: Boolean = false) {
        val connection = if (close) "Connection: close\r\n" else ""
        val response = "HTTP/1.1 200 OK\r\n${connection}Content-Length: ${body.toByteArray().size}\r\n\r\n$body"
        getOutputStream().write(response.toByteArray(Charsets.UTF_8))
    }
}
