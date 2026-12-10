package dev.agentmonitor

import java.io.IOException
import java.time.DateTimeException
import java.time.DayOfWeek
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.Month
import java.time.ZoneOffset
import java.time.format.TextStyle
import java.util.Locale
import okhttp3.Interceptor
import okhttp3.Response

internal class HttpStatusException(val code: Int, val retryAfterSeconds: Long?) : IOException("HTTP $code") {
    val requiresServerBackoff: Boolean get() = code == 429 || retryAfterSeconds != null
    val isRetryable: Boolean get() = code in 500..599 || code == 408 || code == 429
}

internal const val RAW_RETRY_AFTER_HEADER = "X-AgentMonitor-Raw-Retry-After"

internal fun protectRetryAfter(chain: Interceptor.Chain): Response {
    val response = chain.proceed(chain.request())
        .newBuilder().removeHeader(RAW_RETRY_AFTER_HEADER).build()
    if (response.code != 408 && response.code != 503) return response
    val raw = response.header("Retry-After") ?: return response

    // OkHttp 4.12 parses retry delays before the application receives the response.
    // Preserve the wire value for the application, including non-ASCII digits.
    val headers = response.headers.newBuilder()
        .addUnsafeNonAscii(RAW_RETRY_AFTER_HEADER, raw)
        .set("Retry-After", Int.MAX_VALUE.toString())
        .build()
    return response.newBuilder().headers(headers).build()
}

private object HttpDate {
    private const val SHORT_DOW = "(?<dow>[A-Z][a-z]{2})"
    private const val FULL_DOW = "(?<dow>[A-Z][a-z]{3,8})"
    private const val MONTH = "(?<month>[A-Z][a-z]{2})"
    private const val DAY = "(?<day>[0-9]{2})"
    private const val YEAR = "(?<year>[0-9]{4})"
    private const val TIME = "(?<hour>[0-9]{2}):(?<minute>[0-9]{2}):(?<second>[0-9]{2})"
    private val imf = Regex("$SHORT_DOW, $DAY $MONTH $YEAR $TIME GMT")
    private val rfc850 = Regex("$FULL_DOW, $DAY-$MONTH-(?<year>[0-9]{2}) $TIME GMT")
    private val asctime = Regex("$SHORT_DOW $MONTH (?<day> [0-9]|[0-9]{2}) $TIME $YEAR")
    private val months = Month.values().associateBy { it.getDisplayName(TextStyle.SHORT, Locale.US) }
    private val weekdays = DayOfWeek.values().associateBy { it.getDisplayName(TextStyle.SHORT, Locale.US) } +
        DayOfWeek.values().associateBy { it.getDisplayName(TextStyle.FULL, Locale.US) }

    fun parse(text: String, now: Instant): Instant? {
        val match = imf.matchEntire(text) ?: rfc850.matchEntire(text) ?: asctime.matchEntire(text) ?: return null
        fun field(name: String) = match.groups[name]!!.value
        val month = months[field("month")] ?: return null
        val expectedDow = weekdays[field("dow")] ?: return null
        val yearField = field("year")
        return try {
            val day = field("day").trimStart().toInt()
            val hour = field("hour").toInt()
            val minute = field("minute").toInt()
            val second = field("second").toInt()
            val year = if (yearField.length == 2) {
                val nowUtc = now.atZone(ZoneOffset.UTC)
                val threshold = nowUtc.plusYears(50)
                var candidateYear = (nowUtc.year / 100) * 100 + yearField.toInt()
                if (candidateYear < nowUtc.year) candidateYear += 100
                val beyondThreshold = when {
                    candidateYear != threshold.year -> candidateYear > threshold.year
                    month.value != threshold.monthValue -> month.value > threshold.monthValue
                    day != threshold.dayOfMonth -> day > threshold.dayOfMonth
                    hour != threshold.hour -> hour > threshold.hour
                    minute != threshold.minute -> minute > threshold.minute
                    else -> second > threshold.second
                }
                if (beyondThreshold) candidateYear - 100 else candidateYear
            } else yearField.toInt()
            if (year < 1900) return null
            val date = LocalDate.of(year, month, day)
            if (date.dayOfWeek != expectedDow) return null
            if (hour == 23 && minute == 59 && second == 60) {
                return date.atTime(23, 59, 59).toInstant(ZoneOffset.UTC).plusSeconds(1)
            }
            val time = LocalTime.of(hour, minute, second)
            date.atTime(time).toInstant(ZoneOffset.UTC)
        } catch (_: DateTimeException) {
            null
        }
    }
}

internal fun parseRetryAfterSeconds(raw: String?, now: Instant = Instant.now()): Long? {
    val trimmed = raw?.trim()?.takeIf { it.isNotEmpty() } ?: return null
    if (trimmed.all { it in '0'..'9' }) return trimmed.toLongOrNull() ?: Long.MAX_VALUE
    val target = HttpDate.parse(trimmed, now) ?: return null
    val diff = Duration.between(now, target)
    if (diff.isNegative || diff.isZero) return 0L
    if (diff.nano == 0 || diff.seconds == Long.MAX_VALUE) return diff.seconds
    return diff.seconds + 1L
}

internal fun retryAfterMillis(seconds: Long?): Long =
    (seconds ?: 0L).coerceIn(0L, Long.MAX_VALUE / 1_000L) * 1_000L

internal class HistoryBackoff {
    var failures = 0
        private set

    fun failed(retryAfterSeconds: Long?): Long {
        failures++
        val exponential = (1_000L shl minOf(failures - 1, 5)).coerceAtMost(30_000L)
        return maxOf(exponential, retryAfterMillis(retryAfterSeconds))
    }

    fun reset(): Boolean {
        val wasLagging = failures >= 2
        failures = 0
        return wasLagging
    }
}
