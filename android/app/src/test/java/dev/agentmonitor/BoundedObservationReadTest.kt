package dev.agentmonitor

import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.nio.charset.StandardCharsets
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.SendChannel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.MediaType
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.ResponseBody
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.WebSocket
import okio.Buffer
import okio.BufferedSource
import okio.ByteString
import okio.Source as OkioSource
import okio.Timeout
import okio.buffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class BoundedObservationReadTest {

    private class StreamingTestBody(
        private val declaredLength: Long,
        private val mediaType: MediaType? = "application/json; charset=utf-8".toMediaType(),
        private val onReadChunk: (Buffer, Long) -> Long,
    ) : ResponseBody() {
        override fun contentType(): MediaType? = mediaType
        override fun contentLength(): Long = declaredLength
        override fun source(): BufferedSource = object : OkioSource {
            override fun read(sink: Buffer, byteCount: Long): Long = onReadChunk(sink, byteCount)
            override fun timeout(): Timeout = Timeout.NONE
            override fun close() = Unit
        }.buffer()
    }

    private class RecordingWebSocket(private val log: MutableList<String>) : WebSocket {
        private val req = Request.Builder().url("http://127.0.0.1/ws/v1/stream").build()
        override fun request(): Request = req
        override fun queueSize(): Long = 0L
        override fun send(text: String): Boolean = false
        override fun send(bytes: ByteString): Boolean = false
        override fun close(code: Int, reason: String?): Boolean {
            log.add("webSocket.close($code)")
            return true
        }
        override fun cancel() {
            log.add("webSocket.cancel")
        }
    }

    private class RecordingSendChannel(
        val delegate: Channel<String>,
        private val log: MutableList<String>,
    ) : SendChannel<String> by delegate {
        override fun close(cause: Throwable?): Boolean {
            log.add(if (cause != null) "messages.close(${cause::class.java.simpleName})" else "messages.close(null)")
            return delegate.close(cause)
        }
    }

    @Test
    fun readBoundedObservationBodyAcceptsExactCeilingAndUtf8BomAndRejectsEmpty() {
        assertThrows(IOException::class.java) {
            readBoundedObservationBody(null)
        }
        val exact = "a".repeat(1024)
        val okBody = exact.toResponseBody("application/json; charset=utf-8".toMediaType())
        assertEquals(exact, readBoundedObservationBody(okBody, maxBytes = 1024L))

        val withBom = "\uFEFF{\"ok\":\"中文🧪\"}".toByteArray(StandardCharsets.UTF_8)
            .toResponseBody("application/json; charset=utf-8".toMediaType())
        assertEquals("{\"ok\":\"中文🧪\"}", readBoundedObservationBody(withBom, maxBytes = 64L))
    }

    @Test
    fun readBoundedObservationBodyRejectsDeclaredContentLengthOver4MiBWithoutReadingStream() {
        var readCalls = 0
        val body = StreamingTestBody(declaredLength = MAX_OBSERVATION_RESPONSE_BYTES + 1L) { _, _ ->
            readCalls++
            -1L
        }
        val err = assertThrows(IOException::class.java) {
            readBoundedObservationBody(body)
        }
        assertTrue(err.message.orEmpty().contains("exceeds"))
        assertEquals(0, readCalls)
    }

    @Test
    fun readBoundedObservationBodyAbortsChunkedStreamImmediatelyOnOverflow() {
        val chunk = ByteArray(64 * 1024) { 'x'.code.toByte() }
        var emittedBytes = 0L
        val totalAvailable = 16L * 1024L * 1024L
        val body = StreamingTestBody(declaredLength = -1L) { sink, byteCount ->
            if (emittedBytes >= totalAvailable) {
                -1L
            } else {
                val n = minOf(chunk.size.toLong(), byteCount, totalAvailable - emittedBytes).toInt()
                sink.write(chunk, 0, n)
                emittedBytes += n
                n.toLong()
            }
        }
        assertThrows(IOException::class.java) {
            readBoundedObservationBody(body, maxBytes = MAX_OBSERVATION_RESPONSE_BYTES)
        }
        assertTrue(
            "Stream must abort right after 4 MiB ceiling, emitted=$emittedBytes",
            emittedBytes <= MAX_OBSERVATION_RESPONSE_BYTES + chunk.size,
        )
    }

    @Test
    fun exceedsUtf8ByteLimitHandlesAsciiCjkAndSurrogatePairsAccurately() {
        assertFalse(exceedsUtf8ByteLimit("a".repeat(100), maxBytes = 100L))
        assertTrue(exceedsUtf8ByteLimit("a".repeat(101), maxBytes = 100L))
        // Each '中' is 3 UTF-8 bytes; 34 chars = 102 bytes > 100 bytes even though length < 100.
        assertFalse(exceedsUtf8ByteLimit("中".repeat(33), maxBytes = 100L))
        assertTrue(exceedsUtf8ByteLimit("中".repeat(34), maxBytes = 100L))
        // Each '🧪' surrogate pair is 2 UTF-16 chars and 4 UTF-8 bytes; 25 * 4 = 100 bytes.
        assertFalse(exceedsUtf8ByteLimit("🧪".repeat(25), maxBytes = 100L))
        assertTrue(exceedsUtf8ByteLimit("🧪".repeat(26), maxBytes = 100L))
    }

    @Test
    fun deliverBoundedWsTextFrameClosesChannelWithIoExceptionBeforeCancellingWebSocket() = runBlocking {
        val orderLog = mutableListOf<String>()
        val ws = RecordingWebSocket(orderLog)
        val channel = RecordingSendChannel(Channel(64), orderLog)

        assertTrue(deliverBoundedWsTextFrame(ws, channel, """{"ok":true}""", maxBytes = 64L))
        assertEquals("""{"ok":true}""", channel.delegate.tryReceive().getOrNull())
        assertTrue(orderLog.isEmpty())

        // Multi-byte CJK frame exceeding 64 UTF-8 bytes must fail channel FIRST, then cancel WebSocket.
        val oversized = "中".repeat(25)
        assertFalse(deliverBoundedWsTextFrame(ws, channel, oversized, maxBytes = 64L))
        assertEquals(listOf("messages.close(OversizedObservationException)", "webSocket.cancel"), orderLog)

        val closedResult = channel.delegate.receiveCatching()
        assertTrue(closedResult.isClosed)
        assertTrue(closedResult.exceptionOrNull() is IOException)
    }

    @Test
    fun relayStreamClientFetchSnapshotRejectsOversizedHttpPayloadOverLoopback() {
        ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { server ->
            server.soTimeout = 5_000
            val executor = Executors.newSingleThreadExecutor()
            try {
                val future = executor.submit {
                    server.accept().use { sock ->
                        sock.expectGet("/api/v1/snapshot")
                        val declared = MAX_OBSERVATION_RESPONSE_BYTES + 1024L
                        val headers = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: $declared\r\nConnection: close\r\n\r\n{"
                        sock.getOutputStream().write(headers.toByteArray(StandardCharsets.US_ASCII))
                    }
                }
                val config = requireNotNull(RelayConfig.parse("http://127.0.0.1:${server.localPort}", "test"))
                assertThrows(IOException::class.java) {
                    runBlocking {
                        withTimeout(5_000L) {
                            RelayStreamClient.fetchSnapshot(config)
                        }
                    }
                }
                future.get(5, TimeUnit.SECONDS)
            } finally {
                executor.shutdownNow()
            }
        }
    }

    @Test
    fun staleSilenceHintApplies30MinRunningAnd2HourWaitingThresholdsAcrossScreens() {
        val baseSnap = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
        val t0 = Instant.parse("2026-12-05T10:00:00Z")
        val zone = ZoneId.of("Asia/Shanghai")
        val today = LocalDate.of(2026, 12, 5)
        fun at(sec: Long) = t0.plusSeconds(sec).toString()

        val runningRun = baseSnap.runs.first().copy(
            runId = "run-win-codex",
            source = Source.CODEX_CLI,
            workState = WorkState.RUNNING,
            stateObservedAt = at(0),
            activity = ActivityKind.THINKING,
            activityDetail = null,
        )
        assertNull(DisplayMapper.staleSilenceHint(WorkState.RUNNING, at(0), at(1799)))
        assertEquals(DisplayMapper.STALE_ACTIVITY_HINT, DisplayMapper.staleSilenceHint(WorkState.RUNNING, at(0), at(1800)))
        assertEquals("思考中", DisplayMapper.activityLine(runningRun, at(1799)))
        assertEquals("思考中 · 较久无更新，建议确认本机", DisplayMapper.activityLine(runningRun, at(1800)))

        val row = ProjectTreeRow.RunItem(runningRun, isLastChild = true, ancestorGuides = emptyList())
        val titles = SnapshotTitles(listOf(runningRun), emptyList())
        val overviewStale = buildOverviewRunUiModel(
            row = row, pending = null, dataAsOf = at(0), childCount = 0, titles = titles,
            highlight = null, today = today, zoneId = zone, referenceAt = at(1800),
        )
        assertEquals("思考中 · 较久无更新，建议确认本机", overviewStale.activityLine)
        assertEquals(WorkState.RUNNING, overviewStale.workState)

        val approvalRun = runningRun.copy(workState = WorkState.APPROVAL_REQUESTED)
        val pendingApproval = PendingItem(
            projectId = approvalRun.projectId,
            runId = approvalRun.runId,
            sessionId = approvalRun.sessionId,
            turnId = approvalRun.turnId,
            requestId = "req-1",
            workState = WorkState.APPROVAL_REQUESTED,
            waitingSince = at(0),
        )
        val entry = AttentionListEntry(approvalRun, PendingAttention(pendingApproval, approvalRun))
        assertFalse(attentionUrgentTimeLabel(entry, at(0), today, zone, referenceAt = at(7199)).contains("较久无更新"))
        assertTrue(attentionUrgentTimeLabel(entry, at(0), today, zone, referenceAt = at(7200)).contains("较久无更新，建议确认本机"))

        val heroFresh = detailHeroTimeLabel(approvalRun, pendingApproval, at(0), today, zone, referenceAt = at(7199))
        val heroStale = detailHeroTimeLabel(approvalRun, pendingApproval, at(0), today, zone, referenceAt = at(7200))
        assertFalse(heroFresh.label.contains("较久无更新"))
        assertTrue(heroStale.label.contains("较久无更新，建议确认本机"))
        assertNull(DisplayMapper.staleSilenceHint(WorkState.COMPLETED, at(0), at(86400)))
        assertNull(DisplayMapper.staleSilenceHint(WorkState.FAILED, at(0), at(86400)))
    }
}
