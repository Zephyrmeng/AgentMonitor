package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import kotlin.math.abs
import kotlin.math.round
import kotlin.math.roundToInt
import kotlin.math.roundToLong

internal const val QUOTA_VISIBLE_CHIP_TARGET = 4

internal enum class QuotaSeverity(val symbolPrefix: String) {
    NORMAL(""),
    WARN("▲"),
    CRITICAL("!");

    companion object {
        fun fromRemainingPct(remainingPct: Int): QuotaSeverity = when {
            remainingPct <= 10 -> CRITICAL
            remainingPct <= 25 -> WARN
            else -> NORMAL
        }
    }
}

@Immutable
internal data class EffectiveRemainingWindow(
    val remainingPct: Int,
    val effectiveResetAt: String?,
    val wasExpiredReset: Boolean,
)

@Immutable
internal data class QuotaWindowUiModel(
    val id: String,
    val label: String,
    val remainingPct: Int,
    val severity: QuotaSeverity,
    val metaText: String,
    val progressFraction: Float,
    val isPrimaryPool: Boolean = false,
    val wasExpiredReset: Boolean = false,
    val resetAt: String? = null,
)

@Immutable
internal data class QuotaSourceUiModel(
    val key: String,
    val source: Source,
    val brand: WidgetAgentBrand,
    val displayName: String,
    val planLabel: String?,
    val primaryRemainingPct: Int?,
    val severity: QuotaSeverity?,
    val compactChipText: String,
    val showProgressBar: Boolean,
    val progressFraction: Float,
    val todayBadgeText: String?,
    val windows: List<QuotaWindowUiModel>,
    val detailLine: String?,
    val isAuthExpired: Boolean = false,
    val stateBadge: QuotaStateBadge? = null,
)

@Immutable
internal data class OverviewQuotaDockUiModel(
    val items: List<QuotaSourceUiModel>,
    val capturedTimeLabel: String,
    val overflowCount: Int,
)

internal fun UsageBucket.isPureGeminiBucket(): Boolean {
    val combined = "$bucketId $bucketLabel".lowercase(Locale.ROOT)
    return "gemini" in combined && "claude" !in combined && "gpt" !in combined
}

internal fun UsageBucket.antigravityPrimaryRank(): Int = when {
    isPureGeminiBucket() && (isPrimaryBucket || bucketId.equals("gemini", ignoreCase = true)) -> 3
    isPureGeminiBucket() -> 2
    isPrimaryBucket -> 1
    else -> 0
}

internal fun UsageBucket.isAntigravityGeminiOrPrimaryBucket(): Boolean =
    isPureGeminiBucket() || isPrimaryBucket

internal fun formatAntigravityBucketLabel(bucket: UsageBucket): String {
    val raw = bucket.bucketLabel.trim()
    if (raw.endsWith("池") || raw.contains("池 ") || raw.contains("主池")) return raw
    if (raw.equals("gemini", ignoreCase = true)) return "Gemini 池"
    if (raw.equals("claude/gpt", ignoreCase = true) ||
        raw.equals("claude & gpt", ignoreCase = true) ||
        raw.equals("claude_gpt", ignoreCase = true)
    ) {
        return "Claude/GPT 池"
    }
    return if (bucket.isAntigravityGeminiOrPrimaryBucket()) "$raw 池" else raw
}

internal fun orderBucketsForSource(source: Source, buckets: List<UsageBucket>): List<UsageBucket> =
    if (source == Source.ANTIGRAVITY) {
        buckets.sortedWith(compareByDescending<UsageBucket> { it.antigravityPrimaryRank() })
    } else {
        buckets
    }

internal fun quotaSourceDisplayName(source: Source): String = when (source) {
    Source.CODEX_CLI, Source.CODEX_DESKTOP -> "Codex"
    Source.DEEPSEEK_HARNESS -> "DeepSeek"
    else -> DisplayMapper.source(source)
}

internal fun computeEffectiveRemaining(
    usedPct: Double?,
    resetAt: String?,
    referenceNow: Instant?,
): EffectiveRemainingWindow? {
    if (usedPct == null || !usedPct.isFinite()) return null
    val resetInstant = DisplayMapper.instant(resetAt)
    if (referenceNow != null && resetInstant != null && !resetInstant.isAfter(referenceNow)) {
        return EffectiveRemainingWindow(remainingPct = 100, effectiveResetAt = null, wasExpiredReset = true)
    }
    val clampedUsed = usedPct.coerceIn(0.0, 100.0)
    val remaining = (100.0 - clampedUsed).roundToInt().coerceIn(0, 100)
    return EffectiveRemainingWindow(remainingPct = remaining, effectiveResetAt = resetAt, wasExpiredReset = false)
}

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

internal fun resolveQuotaReferenceNow(
    snapshot: MonitorSnapshot?,
    usage: UsageSummary? = snapshot?.usageSummary,
    wallNow: Instant? = null,
): Instant? = listOfNotNull(
    wallNow,
    DisplayMapper.instant(snapshot?.generatedAt),
    DisplayMapper.instant(snapshot?.dataAsOf),
    DisplayMapper.instant(usage?.capturedAt),
).maxOrNull()

internal fun isActiveQuotaSource(source: UsageSourceSummary): Boolean {
    val hasWindow = source.window5hUsedPct != null ||
        source.window7dUsedPct != null ||
        source.cycleUsedPct != null ||
        source.buckets?.any { it.usedPct != null } == true
    val hasCredits = source.creditsRemaining != null ||
        source.creditsTotal != null ||
        (source.todayUsedCredits != null && source.todayUsedCredits > 0.0)
    val tokenSum = (source.todayInputTokens ?: 0L) +
        (source.todayOutputTokens ?: 0L) +
        (source.todayCachedInputTokens ?: 0L)
    val hasTokens = (source.todayTotalTokens != null && source.todayTotalTokens > 0L) || tokenSum > 0L
    val hasStateNotice = source.quotaState == "auth_expired" ||
        source.quotaState == "probe_error" ||
        source.quotaState == "stale"
    return hasWindow || hasCredits || hasTokens || hasStateNotice
}

private fun buildWindowUiModel(
    id: String,
    label: String,
    effective: EffectiveRemainingWindow,
    zone: ZoneId,
    today: LocalDate,
    isPrimaryPool: Boolean = false,
    customMeta: String? = null,
): QuotaWindowUiModel {
    val rem = effective.remainingPct.coerceIn(0, 100)
    val severity = QuotaSeverity.fromRemainingPct(rem)
    val meta = customMeta ?: formatRemainingWindowMeta(rem, severity, effective.effectiveResetAt, zone, today)
    return QuotaWindowUiModel(
        id = id,
        label = label,
        remainingPct = rem,
        severity = severity,
        metaText = meta,
        progressFraction = (rem / 100f).coerceIn(0f, 1f),
        isPrimaryPool = isPrimaryPool,
        wasExpiredReset = effective.wasExpiredReset,
        resetAt = effective.effectiveResetAt,
    )
}

private fun cycleWindowLabel(cycleWindowKind: String?): String = when (cycleWindowKind) {
    "daily" -> "日度剩余"
    "weekly" -> "周度剩余"
    "monthly" -> "月度剩余"
    else -> "周期剩余"
}

internal fun extractQuotaWindows(
    item: UsageSourceSummary,
    referenceNow: Instant?,
    zone: ZoneId,
    today: LocalDate,
): List<QuotaWindowUiModel> {
    if (item.quotaKind == "local_usage_only") return emptyList()
    val rawBuckets = item.buckets.orEmpty()
    if (rawBuckets.isNotEmpty()) {
        val ordered = orderBucketsForSource(item.source, rawBuckets)
        val hasActiveGemini = item.source == Source.ANTIGRAVITY &&
            ordered.any { it.isPureGeminiBucket() && it.usedPct?.isFinite() == true }
        val bucketWindows = ordered.mapNotNull { bucket ->
            val effective = computeEffectiveRemaining(bucket.usedPct, bucket.resetAt, referenceNow) ?: return@mapNotNull null
            val label = if (item.source == Source.ANTIGRAVITY) formatAntigravityBucketLabel(bucket) else bucket.bucketLabel
            val isPrimary = when {
                item.source != Source.ANTIGRAVITY -> bucket.isPrimaryBucket
                hasActiveGemini -> bucket.isPureGeminiBucket()
                else -> bucket.isPrimaryBucket
            }
            buildWindowUiModel(
                id = bucket.bucketId,
                label = label,
                effective = effective,
                zone = zone,
                today = today,
                isPrimaryPool = isPrimary,
            )
        }
        if (bucketWindows.isNotEmpty()) return bucketWindows
    }

    val windows = mutableListOf<QuotaWindowUiModel>()
    computeEffectiveRemaining(item.window5hUsedPct, item.window5hResetAt, referenceNow)?.let {
        windows += buildWindowUiModel("5h", "5h 剩余", it, zone, today)
    }
    computeEffectiveRemaining(item.window7dUsedPct, item.window7dResetAt, referenceNow)?.let {
        windows += buildWindowUiModel("7d", "7d 剩余", it, zone, today)
    }
    computeEffectiveRemaining(item.cycleUsedPct, item.cycleResetAt, referenceNow)?.let {
        windows += buildWindowUiModel("cycle", cycleWindowLabel(item.cycleWindowKind), it, zone, today)
    }
    if (windows.isEmpty() && item.creditsRemaining != null && item.creditsTotal != null && item.creditsTotal > 0.0) {
        val usedPct = ((1.0 - (item.creditsRemaining / item.creditsTotal)) * 100.0).coerceIn(0.0, 100.0)
        computeEffectiveRemaining(usedPct, item.cycleResetAt, referenceNow)?.let { eff ->
            val meta = if (eff.wasExpiredReset) {
                null
            } else {
                val sev = QuotaSeverity.fromRemainingPct(eff.remainingPct)
                val pctText = if (sev.symbolPrefix.isEmpty()) "剩 ${eff.remainingPct}%" else "${sev.symbolPrefix} 剩 ${eff.remainingPct}%"
                "$pctText · ${formatCreditsAmount(item.creditsRemaining)}/${formatCreditsAmount(item.creditsTotal)}"
            }
            windows += buildWindowUiModel("credits", "Credits 余量", eff, zone, today, customMeta = meta)
        }
    }
    return windows
}

internal fun selectPrimaryRemainingPct(source: Source, windows: List<QuotaWindowUiModel>): Int? =
    windows.minOfOrNull { it.remainingPct }

private fun formatQuotaDetailLine(item: UsageSourceSummary, windows: List<QuotaWindowUiModel>): String? {
    val parts = buildList {
        val hasCreditsWindow = windows.any { it.id == "credits" }
        val cycleExpired = windows.any { (it.id == "cycle" || it.id == "credits") && it.wasExpiredReset }
        if (item.todayUsedCredits != null && item.todayUsedCredits > 0.0) {
            val unit = item.creditsUnit?.takeIf { it.isNotBlank() } ?: "Credits"
            add("今日已用 ${formatCreditsAmount(item.todayUsedCredits)} $unit")
        } else if (!hasCreditsWindow && item.creditsRemaining != null && item.creditsTotal != null) {
            if (!cycleExpired) {
                add("Credits ${formatCreditsAmount(item.creditsRemaining)} / ${formatCreditsAmount(item.creditsTotal)}")
            }
        } else if (!hasCreditsWindow && item.creditsRemaining != null) {
            val unit = item.creditsUnit?.takeIf { it.isNotBlank() } ?: "Credits"
            if (unit == "¥" || unit == "$") {
                add("余额 $unit${formatCreditsAmount(item.creditsRemaining)}")
            } else {
                add("$unit ${formatCreditsAmount(item.creditsRemaining)}")
            }
        }
        formatUsageTokenBreakdown(item)?.let(::add)
        when (item.quotaState) {
            "auth_expired" -> add("配额凭证已过期 · 请重新授权或检查长效 Key")
            "probe_error" -> add("配额采样暂不可用")
            "window_reset" -> add("窗口已重置")
            "stale" -> {
                if (windows.any { it.wasExpiredReset }) add("过期窗口已重置")
                add(if (windows.isNotEmpty()) "缓存余量 · 待下次会话刷新" else "OAuth 闲置已过期 · 下次对话或配置长效 Key 后自动刷新")
            }
            else -> if (windows.any { it.wasExpiredReset }) add("过期窗口已重置")
        }
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

private fun resolveEffectiveTotalTokens(item: UsageSourceSummary): Long? =
    item.todayTotalTokens ?: listOfNotNull(
        item.todayInputTokens,
        item.todayOutputTokens,
        item.todayCachedInputTokens,
    ).takeIf { it.isNotEmpty() }?.sum()

internal fun deriveQuotaSourceUiModel(
    item: UsageSourceSummary,
    referenceNow: Instant? = null,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
    keySuffix: String = item.source.wireName,
): QuotaSourceUiModel {
    val brand = WidgetAgentBrand.from(item.source)
    val displayName = quotaSourceDisplayName(item.source)
    val stateBadge = QuotaStateBadge.fromQuotaState(item.quotaState)
    val isAuthExpired = stateBadge == QuotaStateBadge.AUTH_EXPIRED
    val isProbeError = stateBadge == QuotaStateBadge.PROBE_ERROR
    val windows = if (isAuthExpired) emptyList() else extractQuotaWindows(item, referenceNow, zone, today)
    val primaryRemainingPct = selectPrimaryRemainingPct(item.source, windows)
    val severity = primaryRemainingPct?.let(QuotaSeverity::fromRemainingPct)
    val totalTokens = resolveEffectiveTotalTokens(item)
    val hasPositiveUsedCredits = item.todayUsedCredits != null && item.todayUsedCredits > 0.0
    val hasPositiveTokens = totalTokens != null && totalTokens > 0L

    val compactChipText = when {
        isAuthExpired -> QuotaStateBadge.AUTH_EXPIRED.label
        isProbeError && primaryRemainingPct == null -> QuotaStateBadge.PROBE_ERROR.label
        primaryRemainingPct != null && severity != null -> formatRemainingChipText(primaryRemainingPct, severity)
        hasPositiveUsedCredits -> "${formatChipCompactCredits(item.todayUsedCredits)}Cr"
        item.creditsRemaining != null -> {
            val unit = item.creditsUnit
            if (unit == "¥" || unit == "$") "$unit${formatChipCompactCredits(item.creditsRemaining)}"
            else "${formatChipCompactCredits(item.creditsRemaining)}Cr"
        }
        hasPositiveTokens -> formatChipCompactTokens(totalTokens)
        stateBadge == QuotaStateBadge.CACHED -> QuotaStateBadge.CACHED.label
        isProbeError -> QuotaStateBadge.PROBE_ERROR.label
        item.todayUsedCredits != null -> "${formatChipCompactCredits(item.todayUsedCredits)}Cr"
        totalTokens != null -> formatChipCompactTokens(totalTokens)
        else -> "—"
    }

    val todayPart = when {
        hasPositiveUsedCredits -> "今日 ${formatCreditsAmount(item.todayUsedCredits)} Cr"
        hasPositiveTokens -> "今日 ${formatExpandedBadgeTokens(totalTokens)}"
        else -> null
    }
    val planPart = item.planLabel?.trim()?.takeIf { it.isNotEmpty() }
    val todayBadgeText = listOfNotNull(planPart, todayPart).takeIf { it.isNotEmpty() }?.joinToString(" · ")

    return QuotaSourceUiModel(
        key = "quota/$keySuffix",
        source = item.source,
        brand = brand,
        displayName = displayName,
        planLabel = planPart,
        primaryRemainingPct = primaryRemainingPct,
        severity = severity,
        compactChipText = compactChipText,
        showProgressBar = primaryRemainingPct != null,
        progressFraction = if (primaryRemainingPct != null) (primaryRemainingPct / 100f).coerceIn(0f, 1f) else 0f,
        todayBadgeText = todayBadgeText,
        windows = windows,
        detailLine = formatQuotaDetailLine(item, windows),
        isAuthExpired = isAuthExpired,
        stateBadge = stateBadge,
    )
}

internal fun deduplicateQuotaSources(sources: List<UsageSourceSummary>): List<UsageSourceSummary> {
    val codexItems = sources.filter { it.source == Source.CODEX_CLI || it.source == Source.CODEX_DESKTOP }
    if (codexItems.size <= 1) return sources
    val bestCodex = codexItems.maxWith(
        compareBy<UsageSourceSummary> {
            it.window5hUsedPct != null || it.window7dUsedPct != null || !it.buckets.isNullOrEmpty()
        }.thenBy { it.todayTotalTokens ?: -1L },
    )
    var emittedCodex = false
    return buildList {
        for (src in sources) {
            if (src.source == Source.CODEX_CLI || src.source == Source.CODEX_DESKTOP) {
                if (!emittedCodex) {
                    add(bestCodex)
                    emittedCodex = true
                }
            } else {
                add(src)
            }
        }
    }
}

internal fun buildOverviewQuotaDockUiModel(
    usage: UsageSummary,
    referenceNow: Instant? = DisplayMapper.instant(usage.capturedAt),
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
): OverviewQuotaDockUiModel {
    val active = deduplicateQuotaSources(usage.sources).filter(::isActiveQuotaSource)
    val derived = active.mapIndexed { index, src ->
        val suffix = if (src.source == Source.UNKNOWN) "unknown-$index" else WidgetAgentBrand.from(src.source).name.lowercase(Locale.ROOT)
        src to deriveQuotaSourceUiModel(src, referenceNow, zone, today, keySuffix = suffix)
    }
    val sorted = derived.sortedWith(
        compareBy<Pair<UsageSourceSummary, QuotaSourceUiModel>> { it.second.primaryRemainingPct == null }
            .thenBy { it.second.primaryRemainingPct ?: Int.MAX_VALUE }
            .thenByDescending { resolveEffectiveTotalTokens(it.first) ?: -1L }
            .thenByDescending { it.first.todayUsedCredits ?: -1.0 },
    ).map { it.second }

    return OverviewQuotaDockUiModel(
        items = sorted,
        capturedTimeLabel = "采样 ${DisplayMapper.displayMinutes(usage.capturedAt, zone, today)}",
        overflowCount = (sorted.size - QUOTA_VISIBLE_CHIP_TARGET).coerceAtLeast(0),
    )
}

internal fun fitQuotaChipCount(
    chipWidthsPx: IntArray,
    availableWidthPx: Int,
    gapPx: Int,
    overflowBadgeWidthPx: (Int) -> Int,
): Int {
    val total = chipWidthsPx.size
    if (total == 0) return 0
    if (availableWidthPx <= 0) return 1
    val fullWidth = chipWidthsPx.sum() + gapPx * (total - 1)
    if (fullWidth <= availableWidthPx) return total
    var used = 0
    var best = 1
    for (count in 1 until total) {
        val chipW = chipWidthsPx[count - 1]
        used = if (count == 1) chipW else used + gapPx + chipW
        if (used + gapPx + overflowBadgeWidthPx(total - count) <= availableWidthPx) best = count else break
    }
    return best
}
