package dev.agentmonitor

import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import kotlin.math.abs
import kotlin.math.round
import kotlin.math.roundToInt
import kotlin.math.roundToLong

internal fun formatRemainingChipText(remainingPct: Int, severity: QuotaSeverity = QuotaSeverity.fromRemainingPct(remainingPct)): String {
    val clamped = remainingPct.coerceIn(0, 100)
    return if (severity.symbolPrefix.isEmpty()) "${clamped}%" else "${severity.symbolPrefix}剩${clamped}%"
}

internal fun formatRemainingWindowMeta(
    remainingPct: Int,
    severity: QuotaSeverity,
    effectiveResetAt: String?,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
): String {
    val clamped = remainingPct.coerceIn(0, 100)
    val pctPart = if (severity.symbolPrefix.isEmpty()) "剩 ${clamped}%" else "${severity.symbolPrefix} 剩 ${clamped}%"
    val resetPart = effectiveResetAt?.let { DisplayMapper.displayMinutes(it, zone, today) }?.takeIf { it != "—" }
    return if (resetPart != null) "$pctPart · $resetPart" else pctPart
}

private fun String.trimTrailingZeroDecimal(): String =
    if ('.' in this) trimEnd('0').trimEnd('.') else this

internal fun formatCreditsAmount(value: Double?): String {
    if (value == null || !value.isFinite() || value < 0.0) return "—"
    if (value >= 10_000.0) {
        val k = value / 1_000.0
        val rounded = round(k)
        return if (abs(k - rounded) < 0.05) "${rounded.toLong()}K" else String.format(Locale.US, "%.1fK", k)
    }
    val roundedInt = round(value)
    if (abs(value - roundedInt) < 0.005) return roundedInt.toLong().toString()
    val oneDecimal = round(value * 10.0) / 10.0
    if (abs(value - oneDecimal) < 0.005) return String.format(Locale.US, "%.1f", value)
    return String.format(Locale.US, "%.2f", value).trimTrailingZeroDecimal()
}

internal fun formatChipCompactCredits(value: Double?): String {
    if (value == null || !value.isFinite() || value < 0.0) return "—"
    if (value >= 10_000.0) {
        val k = value / 1_000.0
        return if (k >= 99.95) "${round(k).toLong()}K"
        else "${String.format(Locale.US, "%.1f", k).trimTrailingZeroDecimal()}K"
    }
    if (value >= 99.95) return round(value).toLong().toString()
    val tenths = (round(value * 10.0) / 10.0).coerceAtLeast(0.0)
    return String.format(Locale.US, "%.1f", tenths).trimTrailingZeroDecimal()
}

internal fun formatChipCompactTokens(tokens: Long?): String {
    if (tokens == null || tokens < 0L) return "—"
    return when {
        tokens < 1_000L -> tokens.toString()
        tokens < 99_950L -> "${String.format(Locale.US, "%.1f", tokens / 1_000.0).trimTrailingZeroDecimal()}K"
        tokens < 999_500L -> "${(tokens / 1_000.0).roundToInt()}K"
        tokens < 9_995_000L -> "${String.format(Locale.US, "%.2f", tokens / 1_000_000.0).trimTrailingZeroDecimal()}M"
        tokens < 99_950_000L -> "${String.format(Locale.US, "%.1f", tokens / 1_000_000.0).trimTrailingZeroDecimal()}M"
        tokens < 999_500_000L -> "${(tokens / 1_000_000.0).roundToInt()}M"
        tokens < 9_995_000_000L -> "${String.format(Locale.US, "%.2f", tokens / 1_000_000_000.0).trimTrailingZeroDecimal()}B"
        tokens < 99_950_000_000L -> "${String.format(Locale.US, "%.1f", tokens / 1_000_000_000.0).trimTrailingZeroDecimal()}B"
        else -> "${(tokens / 1_000_000_000.0).roundToLong()}B"
    }
}

internal fun formatExpandedBadgeTokens(tokens: Long?): String {
    if (tokens == null || tokens < 0L) return "—"
    return when {
        tokens < 1_000L -> tokens.toString()
        tokens < 99_950L -> "${String.format(Locale.US, "%.1f", tokens / 1_000.0).trimTrailingZeroDecimal()}K"
        tokens < 999_500L -> "${(tokens / 1_000.0).roundToInt()}K"
        tokens < 999_995_000L -> "${String.format(Locale.US, "%.2f", tokens / 1_000_000.0).trimTrailingZeroDecimal()}M"
        else -> "${String.format(Locale.US, "%.2f", tokens / 1_000_000_000.0).trimTrailingZeroDecimal()}B"
    }
}

internal fun formatCompactTokens(tokens: Long?): String {
    if (tokens == null || tokens < 0L) return "—"
    return when {
        tokens < 1_000L -> tokens.toString()
        tokens < 999_950L -> String.format(Locale.US, "%.1fK", tokens / 1_000.0)
        tokens < 999_995_000L -> String.format(Locale.US, "%.2fM", tokens / 1_000_000.0)
        else -> String.format(Locale.US, "%.2fB", tokens / 1_000_000_000.0)
    }
}

internal fun formatQuotaPercent(pct: Double?): String {
    if (pct == null || !pct.isFinite()) return "—"
    val clamped = pct.coerceIn(0.0, 100.0)
    val rounded = round(clamped)
    return if (abs(clamped - rounded) < 0.05) {
        "${rounded.toInt()}%"
    } else {
        String.format(Locale.US, "%.1f%%", clamped)
    }
}

internal fun quotaProgressFraction(pct: Double?): Float =
    if (pct == null || !pct.isFinite()) 0f else (pct / 100.0).toFloat().coerceIn(0f, 1f)

internal fun formatUsageTokenBreakdown(source: UsageSourceSummary): String? {
    val breakdownSum = (source.todayInputTokens ?: 0L) + (source.todayCachedInputTokens ?: 0L) + (source.todayOutputTokens ?: 0L)
    if (breakdownSum <= 0L && (source.todayTotalTokens ?: 0L) <= 0L) return null
    val parts = buildList {
        source.todayInputTokens?.let { add("输入 ${formatCompactTokens(it)}") }
        source.todayCachedInputTokens?.let { add("缓存 ${formatCompactTokens(it)}") }
        source.todayOutputTokens?.let { add("输出 ${formatCompactTokens(it)}") }
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

internal fun formatQuotaWindowMeta(
    pct: Double?,
    resetAt: String?,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
): String {
    val pctText = formatQuotaPercent(pct)
    val resetText = resetAt?.let { DisplayMapper.displayMinutes(it, zone, today) }?.takeIf { it != "—" }
    return if (resetText != null) "$pctText · 重置 $resetText" else pctText
}
