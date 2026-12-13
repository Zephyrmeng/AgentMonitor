package dev.agentmonitor

import androidx.compose.runtime.Immutable
import androidx.compose.ui.graphics.Color
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import kotlin.math.abs
import kotlin.math.round
import kotlin.math.roundToInt
import kotlin.math.roundToLong

internal enum class QuotaColorTier {
    ABUNDANT, MODERATE, LOW, CRITICAL, PENDING;

    companion object {
        fun fromRemainingPct(remainingPct: Int?): QuotaColorTier = when {
            remainingPct == null -> PENDING
            remainingPct <= 10 -> CRITICAL
            remainingPct <= 25 -> LOW
            remainingPct < 60 -> MODERATE
            else -> ABUNDANT
        }
    }
}

@Immutable
internal data class QuotaTierPalette(
    val textColor: Color, val ringColor: Color, val trackColor: Color, val cellSoftBg: Color,
)

internal fun quotaTierPalette(tier: QuotaColorTier, colors: SoftGlassColors, dark: Boolean): QuotaTierPalette = when (tier) {
    QuotaColorTier.ABUNDANT -> QuotaTierPalette(colors.ended, colors.ended, colors.ended.copy(alpha = if (dark) 0.18f else 0.14f), Color.Transparent)
    QuotaColorTier.MODERATE -> QuotaTierPalette(colors.running, colors.running, colors.running.copy(alpha = if (dark) 0.18f else 0.14f), Color.Transparent)
    QuotaColorTier.LOW -> QuotaTierPalette(colors.attention, colors.attention, colors.attention.copy(alpha = if (dark) 0.20f else 0.16f), colors.attentionSoft)
    QuotaColorTier.CRITICAL -> QuotaTierPalette(colors.failed, colors.failed, colors.failed.copy(alpha = if (dark) 0.22f else 0.18f), colors.failedSoft)
    QuotaColorTier.PENDING -> QuotaTierPalette(colors.stale, colors.stale.copy(alpha = if (dark) 0.64f else 0.60f), Color.Transparent, Color.Transparent)
}

private val SPLIT_BUCKET_ID_SUFFIX_RE = Regex("(?i).+[_.:-](?:5h|7d|daily|monthly|weekly|credits)$")
private val WINDOW_5H_TEXT_RE = Regex("(?i)(?:^|\\b)(?:5\\s*[-_]?\\s*h(?:our)?s?|five[\\s_-]+hours?)(?:\\b|$)")
private val WINDOW_7D_TEXT_RE = Regex("(?i)(?:^|\\b)(?:7\\s*[-_]?\\s*d(?:ay)?s?|week(?:ly)?|seven[\\s_-]+days?)(?:\\b|$)")
private val WINDOW_DAILY_TEXT_RE = Regex("(?i)(?:^|\\b)(?:daily|24\\s*h)(?:\\b|$)")
private val WINDOW_MONTHLY_TEXT_RE = Regex("(?i)(?:^|\\b)(?:monthly|30\\s*d)(?:\\b|$)")
private val WINDOW_ONLY_TOKEN_RE = Regex(
    "(?i)(?:\\d+\\s*[-_]?\\s*(?:h|hr|hrs|hour|hours|d|day|days|w|wk|week|weeks|m|mo|month|months)\\b|\\b(?:weekly|week|7d|seven|five|5h|5-hour|hourly|hour|hours|day|days|daily|monthly|rolling|limit|limits|quota|remaining|left|window|credits?)\\b)",
)
private val TRAILING_POOL_NOISE_RE = Regex("(?i)\\s+(?:models?|pools?|buckets?)$")

internal data class ParsedAntigravityBucket(
    val poolKey: String?, val poolDisplayLabel: String?, val inferredWindowKind: String,
    val hasExplicitSplitId: Boolean, val hasExplicitLabelWindowSuffix: Boolean, val isWindowOnlyLabel: Boolean,
)

internal fun inferQuotaWindowKind(rawWindowKind: String?, hintText: String): String {
    val norm = rawWindowKind?.trim()?.lowercase(Locale.ROOT).orEmpty()
    if (norm in setOf("5h", "7d", "daily", "monthly", "credits")) return norm
    if (norm == "weekly") return "7d"
    return when {
        WINDOW_5H_TEXT_RE.containsMatchIn(hintText) || "5小时" in hintText -> "5h"
        WINDOW_7D_TEXT_RE.containsMatchIn(hintText) || "7天" in hintText || "周度" in hintText -> "7d"
        WINDOW_DAILY_TEXT_RE.containsMatchIn(hintText) || "日度" in hintText -> "daily"
        WINDOW_MONTHLY_TEXT_RE.containsMatchIn(hintText) || "月度" in hintText -> "monthly"
        norm.isNotEmpty() -> norm
        else -> "rolling"
    }
}

private fun isPureWindowLabelText(text: String): Boolean {
    val trimmed = text.trim()
    if (trimmed.isEmpty()) return false
    if (trimmed in setOf("5h", "7d", "5小时", "7天", "5小时限额", "7天限额", "日度", "月度")) return true
    return WINDOW_ONLY_TOKEN_RE.replace(trimmed, "").replace(Regex("[\\s·|/:_()+-]+"), "").isEmpty()
}

internal fun normalizeAntigravityPoolDisplay(rawPool: String): Pair<String, String> {
    var cleaned = rawPool.trim()
    if (cleaned.length > 2 && cleaned.endsWith("池") && !cleaned.endsWith("主池")) cleaned = cleaned.removeSuffix("池").trim()
    cleaned = TRAILING_POOL_NOISE_RE.replace(cleaned, "").trim()
    return when (val low = cleaned.lowercase(Locale.ROOT)) {
        "gemini" -> "gemini" to "Gemini"
        "claude/gpt", "claude & gpt", "claude_gpt", "claude + gpt", "claude and gpt" -> "claude_gpt" to "Claude/GPT"
        "claude" -> "claude" to "Claude"
        "partner", "other", "third-party", "third party", "third_party" -> "partner" to "第三方模型"
        else -> low.replace(Regex("[^a-z0-9\\u4e00-\\u9fa5]+"), "_").trim('_').ifEmpty { "pool" } to cleaned.ifEmpty { rawPool.trim() }
    }
}

internal fun parseAntigravityBucket(bucket: UsageBucket): ParsedAntigravityBucket {
    val rawLabel = bucket.bucketLabel.trim()
    val sepIdx = rawLabel.lastIndexOf(" · ")
    var explicitLabelSuffix = false
    var poolCandidate: String? = null
    var windowHint = "${bucket.bucketId} $rawLabel"
    if (sepIdx > 0) {
        val left = rawLabel.substring(0, sepIdx).trim()
        val right = rawLabel.substring(sepIdx + 3).trim()
        if (left.isNotEmpty() && isPureWindowLabelText(right)) {
            poolCandidate = left; windowHint = right; explicitLabelSuffix = true
        }
    }
    val winKind = inferQuotaWindowKind(bucket.windowKind, windowHint)
    val windowOnly = poolCandidate == null && isPureWindowLabelText(rawLabel)
    val normalized = (if (windowOnly) null else (poolCandidate ?: rawLabel).takeIf { it.isNotEmpty() })?.let(::normalizeAntigravityPoolDisplay)
    val explicitSplit = explicitLabelSuffix || SPLIT_BUCKET_ID_SUFFIX_RE.matches(bucket.bucketId.trim())
    return ParsedAntigravityBucket(normalized?.first, normalized?.second, winKind, explicitSplit, explicitLabelSuffix, windowOnly)
}

internal fun quotaWindowShortLabel(windowKind: String?): String = when (windowKind?.lowercase(Locale.ROOT)) {
    "7d", "weekly" -> "7天"; "5h" -> "5小时"; "daily" -> "日度"; "monthly" -> "月度"
    "credits" -> "积分"; "rolling" -> "滚动"; else -> "周期"
}

internal fun quotaWindowFullLabel(windowKind: String?): String = when (windowKind?.lowercase(Locale.ROOT)) {
    "7d", "weekly" -> "7天限额"; "5h" -> "5小时限额"; "daily" -> "日度限额"; "monthly" -> "月度限额"
    "credits" -> "Credits 余量"; "rolling" -> "滚动限额"; else -> "周期限额"
}

internal fun quotaWindowSortRank(windowKind: String?): Int = when (windowKind?.lowercase(Locale.ROOT)) {
    "7d", "weekly" -> 0; "5h" -> 1; "daily" -> 2; "monthly" -> 3; "credits" -> 4; else -> 5
}

internal fun formatPoolNotificationPrefix(poolDisplay: String): String =
    if (poolDisplay.endsWith("池") || poolDisplay.startsWith("配额池")) poolDisplay else "$poolDisplay 池"

internal fun formatCompactQuotaReset(
    resetAt: String?, zone: ZoneId = ZoneId.systemDefault(), today: LocalDate = LocalDate.now(zone),
): String? = resetAt?.let { DisplayMapper.displayMinutes(it, zone, today) }?.takeIf { it != "—" }

internal fun formatQuotaRingValueText(remainingPct: Int?, severity: QuotaSeverity?, fallbackPendingText: String): String {
    if (remainingPct == null) return fallbackPendingText
    val clamped = remainingPct.coerceIn(0, 100)
    val prefix = severity?.symbolPrefix.orEmpty()
    return if (prefix.isEmpty()) "${clamped}%" else "$prefix${clamped}%"
}

internal fun formatRemainingChipText(remainingPct: Int, severity: QuotaSeverity = QuotaSeverity.fromRemainingPct(remainingPct)): String {
    val clamped = remainingPct.coerceIn(0, 100)
    return if (severity.symbolPrefix.isEmpty()) "${clamped}%" else "${severity.symbolPrefix}剩${clamped}%"
}

internal fun formatRemainingWindowMeta(
    remainingPct: Int, severity: QuotaSeverity, effectiveResetAt: String?,
    zone: ZoneId = ZoneId.systemDefault(), today: LocalDate = LocalDate.now(zone),
): String {
    val clamped = remainingPct.coerceIn(0, 100)
    val pctPart = if (severity.symbolPrefix.isEmpty()) "剩 ${clamped}%" else "${severity.symbolPrefix} 剩 ${clamped}%"
    val resetPart = effectiveResetAt?.let { DisplayMapper.displayMinutes(it, zone, today) }?.takeIf { it != "—" }
    return if (resetPart != null) "$pctPart · $resetPart" else pctPart
}

private fun String.trimTrailingZeroDecimal(): String = if ('.' in this) trimEnd('0').trimEnd('.') else this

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
        return if (k >= 99.95) "${round(k).toLong()}K" else "${String.format(Locale.US, "%.1f", k).trimTrailingZeroDecimal()}K"
    }
    if (value >= 99.95) return round(value).toLong().toString()
    return String.format(Locale.US, "%.1f", (round(value * 10.0) / 10.0).coerceAtLeast(0.0)).trimTrailingZeroDecimal()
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
    return if (abs(clamped - rounded) < 0.05) "${rounded.toInt()}%" else String.format(Locale.US, "%.1f%%", clamped)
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
    pct: Double?, resetAt: String?, zone: ZoneId = ZoneId.systemDefault(), today: LocalDate = LocalDate.now(zone),
): String {
    val pctText = formatQuotaPercent(pct)
    val resetText = resetAt?.let { DisplayMapper.displayMinutes(it, zone, today) }?.takeIf { it != "—" }
    return if (resetText != null) "$pctText · 重置 $resetText" else pctText
}
