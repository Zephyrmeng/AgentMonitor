package dev.agentmonitor

import java.io.IOException
import java.nio.charset.StandardCharsets
import kotlinx.coroutines.channels.SendChannel
import okhttp3.ResponseBody
import okhttp3.WebSocket
import okio.Buffer

internal const val MAX_OBSERVATION_RESPONSE_BYTES = 4L * 1024L * 1024L
internal const val MAX_OBSERVATION_WS_FRAME_BYTES = 4L * 1024L * 1024L

internal class OversizedObservationException(message: String) : IOException(message)

internal fun shouldResetReconnectBackoff(hadConnection: Boolean, exit: AttemptExit): Boolean =
    hadConnection && exit != AttemptExit.OVERSIZED

/**
 * Stream-read an observation HTTP response body with a hard byte ceiling (default 4 MiB).
 * Aborts immediately on Content-Length or chunked stream overflow before full AST parsing.
 */
internal fun readBoundedObservationBody(
    body: ResponseBody?,
    maxBytes: Long = MAX_OBSERVATION_RESPONSE_BYTES,
): String {
    if (body == null) throw IOException("Empty observation response")
    if (maxBytes < 0L) throw IOException("Invalid observation byte limit: $maxBytes")
    val declaredLength = body.contentLength()
    if (declaredLength > maxBytes) {
        throw OversizedObservationException(
            "Observation HTTP response exceeds $maxBytes bytes limit ($declaredLength bytes)",
        )
    }
    val charset = body.contentType()?.charset(StandardCharsets.UTF_8) ?: StandardCharsets.UTF_8
    val source = body.source()
    val buffer = Buffer()
    var totalBytes = 0L
    while (true) {
        val chunkLimit = (maxBytes + 1L - totalBytes).coerceAtLeast(1L)
        val read = source.read(buffer, chunkLimit)
        if (read == -1L) break
        totalBytes += read
        if (totalBytes > maxBytes) {
            buffer.clear()
            throw OversizedObservationException("Observation HTTP response exceeds $maxBytes bytes limit")
        }
    }
    if (charset == StandardCharsets.UTF_8 &&
        buffer.size >= 3L &&
        buffer[0] == 0xEF.toByte() &&
        buffer[1] == 0xBB.toByte() &&
        buffer[2] == 0xBF.toByte()
    ) {
        buffer.skip(3L)
    }
    return buffer.readString(charset)
}

/**
 * Check whether [text] encoded as UTF-8 exceeds [maxBytes] without allocating a ByteArray.
 */
internal fun exceedsUtf8ByteLimit(
    text: String,
    maxBytes: Long = MAX_OBSERVATION_WS_FRAME_BYTES,
): Boolean {
    if (maxBytes < 0L) return true
    val charLen = text.length.toLong()
    if (charLen > maxBytes) return true
    if (charLen * 3L <= maxBytes) return false
    var bytes = 0L
    var index = 0
    val end = text.length
    while (index < end) {
        val code = text[index].code
        bytes += when {
            code < 0x80 -> 1L
            code < 0x800 -> 2L
            code in 0xD800..0xDBFF && index + 1 < end && text[index + 1].code in 0xDC00..0xDFFF -> {
                index++
                4L
            }
            else -> 3L
        }
        if (bytes > maxBytes) return true
        index++
    }
    return false
}

/**
 * Enqueue a WebSocket text frame if within [maxBytes]; on overflow, fail the message channel
 * with [IOException] BEFORE cancelling [webSocket] so reconnect loops enter exponential backoff
 * instead of treating a normal close as a clean 1s retry.
 */
internal fun deliverBoundedWsTextFrame(
    webSocket: WebSocket,
    messages: SendChannel<String>,
    text: String,
    maxBytes: Long = MAX_OBSERVATION_WS_FRAME_BYTES,
): Boolean {
    if (exceedsUtf8ByteLimit(text, maxBytes)) {
        messages.close(OversizedObservationException("Observation WS frame exceeds $maxBytes bytes limit"))
        webSocket.cancel()
        return false
    }
    if (messages.trySend(text).isFailure) {
        webSocket.cancel()
        return false
    }
    return true
}
