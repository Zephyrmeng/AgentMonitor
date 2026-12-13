package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import kotlin.math.roundToInt

internal const val QUOTA_VISIBLE_CHIP_TARGET = 4

internal enum class QuotaSeverity(val symbolPrefix: String) {
    NORMAL(""), WARN("▲"), CRITICAL("!");

    companion object {
        fun fromRemainingPct(remainingPct: Int): QuotaSeverity = when {
            remainingPct <= 10 -> CRITICAL
            remainingPct <= 25 -> WARN
            else -> NORMAL
        }
    }
}

@Immutable
internal data class QuotaWindowUiModel(
    val id: String,
    val label: String,
    val remainingPct: Int?,
    val severity: QuotaSeverity?,
    val metaText: String,
    val progressFraction: Float,
    val isPrimaryPool: Boolean = false,
    val resetAt: String? = null,
    val windowKind: String = id,
    val shortLabel: String = quotaWindowShortLabel(windowKind),
    val colorTier: QuotaColorTier = QuotaColorTier.fromRemainingPct(remainingPct),
    val compactResetText: String? = null,
    val poolKey: String? = null,
    val poolDisplayLabel: String? = null,
)

@Immutable
internal data class QuotaPoolGroupUiModel(
    val poolKey: String,
    val poolLabel: String?,
    val isPrimaryPool: Boolean,
    val windows: List<QuotaWindowUiModel>,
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
    val poolGroups: List<QuotaPoolGroupUiModel> = emptyList(),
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

internal fun UsageBucket.isAntigravityGeminiOrPrimaryBucket(): Boolean = isPureGeminiBucket() || isPrimaryBucket

internal fun formatAntigravityBucketLabel(bucket: UsageBucket): String {
    val raw = bucket.bucketLabel.trim()
    if (raw.endsWith("池") || raw.contains("池 ") || raw.contains("主池")) return raw
    if (raw.equals("gemini", ignoreCase = true)) return "Gemini 池"
    if (raw.equals("claude/gpt", ignoreCase = true) ||
        raw.equals("claude & gpt", ignoreCase = true) ||
        raw.equals("claude_gpt", ignoreCase = true)
    ) return "Claude/GPT 池"
    return if (bucket.isAntigravityGeminiOrPrimaryBucket()) "$raw 池" else raw
}

internal fun orderBucketsForSource(source: Source, buckets: List<UsageBucket>): List<UsageBucket> =
    if (source == Source.ANTIGRAVITY) buckets.sortedWith(compareByDescending<UsageBucket> { it.antigravityPrimaryRank() }) else buckets

internal fun quotaSourceDisplayName(source: Source): String = when (source) {
    Source.CODEX_CLI, Source.CODEX_DESKTOP -> "Codex"
    Source.DEEPSEEK_HARNESS -> "DeepSeek"
    else -> DisplayMapper.source(source)
}

internal fun resolveQuotaReferenceNow(
    snapshot: MonitorSnapshot?, usage: UsageSummary? = snapshot?.usageSummary, wallNow: Instant? = null,
): Instant? = listOfNotNull(
    wallNow, DisplayMapper.instant(snapshot?.generatedAt),
    DisplayMapper.instant(snapshot?.dataAsOf), DisplayMapper.instant(usage?.capturedAt),
).maxOrNull()

internal fun UsageSummary.nextQuotaResetAfter(now: Instant): Instant? =
    sources.asSequence().flatMap { source ->
        sequenceOf(source.window5hResetAt, source.window7dResetAt, source.cycleResetAt) +
            source.buckets.orEmpty().asSequence().map { it.resetAt }
    }.mapNotNull(DisplayMapper::instant).filter { it > now }.minOrNull()

internal fun isActiveQuotaSource(source: UsageSourceSummary): Boolean {
    val hasWindow = source.window5hUsedPct != null || source.window7dUsedPct != null ||
        source.cycleUsedPct != null || source.buckets?.any { it.usedPct != null } == true
    val hasCredits = source.creditsRemaining != null || source.creditsTotal != null ||
        (source.todayUsedCredits != null && source.todayUsedCredits > 0.0)
    val tokenSum = (source.todayInputTokens ?: 0L) + (source.todayOutputTokens ?: 0L) + (source.todayCachedInputTokens ?: 0L)
    val hasTokens = (source.todayTotalTokens != null && source.todayTotalTokens > 0L) || tokenSum > 0L
    return hasWindow || hasCredits || hasTokens || QuotaStateBadge.fromQuotaState(source.quotaState) != null
}

private fun cycleWindowKindKey(cycleWindowKind: String?): String = when (cycleWindowKind) {
    "daily" -> "daily"; "weekly" -> "7d"; "monthly" -> "monthly"; else -> "cycle"
}

private data class Quint(val id: String, val label: String, val poolKey: String, val poolLabel: String?, val isPrimary: Boolean)

internal fun extractQuotaWindows(
    item: UsageSourceSummary, referenceNow: Instant?, zone: ZoneId, today: LocalDate,
): List<QuotaWindowUiModel> {
    if (item.quotaKind == "local_usage_only") return emptyList()
    val probeFailed = item.quotaState == "probe_error"
    val resetReported = item.quotaState == "window_reset"
    val resetExplainedByExpiredBucket = referenceNow != null &&
        item.buckets?.any { b -> DisplayMapper.instant(b.resetAt)?.let { !it.isAfter(referenceNow) } == true } == true
    fun window(
        id: String, label: String, usedPct: Double?, resetAt: String?,
        isPrimary: Boolean = false, creditsCycle: Boolean = false,
        antigravityBucket: Boolean = false, explicitSplitBucket: Boolean = false,
        winKind: String = id, poolKey: String? = null, poolDisplay: String? = null,
    ): QuotaWindowUiModel? {
        val deadline = DisplayMapper.instant(resetAt)
        val expired = deadline != null && referenceNow != null && !deadline.isAfter(referenceNow)
        val unguardedExplicitSplit = explicitSplitBucket && (!resetReported || resetExplainedByExpiredBucket)
        val clearedWindow = deadline == null && usedPct == 0.0 &&
            ((!unguardedExplicitSplit && (antigravityBucket || resetReported)) || item.quotaState == "stale")
        val awaitingRefresh = expired || clearedWindow || (creditsCycle && resetReported)
        val remaining = when {
            probeFailed && (usedPct != null || resetAt != null || creditsCycle) -> null
            awaitingRefresh -> null
            usedPct != null && usedPct.isFinite() -> (100.0 - usedPct.coerceIn(0.0, 100.0)).roundToInt()
            else -> return null
        }
        val severity = remaining?.let(QuotaSeverity::fromRemainingPct)
        val meta = when {
            probeFailed -> QuotaStateBadge.PROBE_ERROR.label
            remaining == null || severity == null -> QuotaStateBadge.WINDOW_RESET.label
            id == "credits" -> formatRemainingWindowMeta(remaining, severity, null, zone, today) +
                " · ${formatCreditsAmount(item.creditsRemaining)}/${formatCreditsAmount(item.creditsTotal)}"
            else -> formatRemainingWindowMeta(remaining, severity, resetAt, zone, today)
        }
        val resetCompact = if (remaining != null) formatCompactQuotaReset(resetAt, zone, today) else null
        val subText = if (id == "credits" && remaining != null && item.creditsRemaining != null && item.creditsTotal != null) {
            val bal = "${formatCreditsAmount(item.creditsRemaining)}/${formatCreditsAmount(item.creditsTotal)}"
            if (resetCompact != null) "$bal · $resetCompact" else bal
        } else resetCompact
        return QuotaWindowUiModel(
            id, label, remaining, severity, meta, (remaining ?: 0) / 100f, isPrimary, resetAt,
            winKind, quotaWindowShortLabel(winKind), QuotaColorTier.fromRemainingPct(remaining), subText, poolKey, poolDisplay,
        )
    }

    val rawBuckets = item.buckets.orEmpty()
    if (rawBuckets.isNotEmpty()) {
        val ordered = orderBucketsForSource(item.source, rawBuckets)
        val isAg = item.source == Source.ANTIGRAVITY
        val hasActiveGemini = isAg && ordered.any { it.isPureGeminiBucket() && it.usedPct?.isFinite() == true }
        val parsedList = ordered.map { if (isAg) parseAntigravityBucket(it) else null }
        val idCounts = ordered.groupingBy { it.bucketId }.eachCount()
        val namedPoolCounts = parsedList.mapNotNull { it?.poolKey }.groupingBy { it }.eachCount()
        val multiWindowOnlyPools = parsedList.filter { it?.isWindowOnlyLabel == true }
            .groupingBy { it!!.inferredWindowKind }.eachCount().values.any { it > 1 }
        var winOnlyPoolIdx = 0
        val seenInCurPool = HashSet<String>()

        val bucketWindows = ordered.mapIndexedNotNull { idx, bucket ->
            val parsed = parsedList[idx]
            val basePrimary = when {
                !isAg -> bucket.isPrimaryBucket
                hasActiveGemini -> bucket.isPureGeminiBucket()
                else -> bucket.isPrimaryBucket
            }
            if (!isAg || parsed == null) {
                val wk = inferQuotaWindowKind(bucket.windowKind, "${bucket.bucketId} ${bucket.bucketLabel}")
                return@mapIndexedNotNull window(bucket.bucketId, bucket.bucketLabel, bucket.usedPct, bucket.resetAt, basePrimary,
                    winKind = wk, poolKey = bucket.bucketId, poolDisplay = bucket.bucketLabel)
            }
            val wk = parsed.inferredWindowKind
            val (effId, flatLabel, pKey, pLabel, effPrimary) = if (parsed.isWindowOnlyLabel) {
                if (multiWindowOnlyPools) {
                    if (!seenInCurPool.add(wk)) {
                        winOnlyPoolIdx += 1
                        seenInCurPool.clear()
                        seenInCurPool.add(wk)
                    }
                    val ch = ('A'.code + winOnlyPoolIdx).coerceAtMost('Z'.code).toChar()
                    val pk = if (winOnlyPoolIdx < 26) "pool_${ch.lowercaseChar()}" else "pool_${winOnlyPoolIdx + 1}"
                    val pl = if (winOnlyPoolIdx < 26) "配额池 $ch" else "配额池 ${winOnlyPoolIdx + 1}"
                    val wid = "${pk}_$wk"
                    val prim = basePrimary || (!hasActiveGemini && ordered.none { it.isPrimaryBucket } && winOnlyPoolIdx == 0)
                    Quint(wid, "$pl · ${quotaWindowFullLabel(wk)}", pk, pl, prim)
                } else Quint(bucket.bucketId, quotaWindowFullLabel(wk), "default", null, basePrimary)
            } else {
                val pk = parsed.poolKey ?: bucket.bucketId
                val pl = parsed.poolDisplayLabel ?: bucket.bucketLabel.trim()
                val multiInPool = (namedPoolCounts[pk] ?: 0) > 1 || parsed.hasExplicitLabelWindowSuffix || parsed.hasExplicitSplitId
                val wid = if ((idCounts[bucket.bucketId] ?: 0) > 1) "${pk}_$wk" else bucket.bucketId
                val fl = if (multiInPool) "${formatPoolNotificationPrefix(pl)} · ${quotaWindowFullLabel(wk)}" else formatAntigravityBucketLabel(bucket)
                Quint(wid, fl, pk, pl, basePrimary)
            }
            window(effId, flatLabel, bucket.usedPct, bucket.resetAt, effPrimary,
                antigravityBucket = true, explicitSplitBucket = parsed.hasExplicitSplitId,
                winKind = wk, poolKey = pKey, poolDisplay = pLabel)
        }
        if (bucketWindows.isNotEmpty()) return bucketWindows
    }

    val rolling = listOfNotNull(
        window("5h", "5小时", item.window5hUsedPct, item.window5hResetAt, winKind = "5h"),
        window("7d", "7天", item.window7dUsedPct, item.window7dResetAt, winKind = "7d"),
    )
    val creditsPool = item.quotaKind == "credits_pool" || item.creditsTotal != null
    val cycKind = cycleWindowKindKey(item.cycleWindowKind)
    val cycle = when {
        item.cycleUsedPct != null -> window("cycle", quotaWindowShortLabel(cycKind),
            item.cycleUsedPct, item.cycleResetAt, creditsCycle = creditsPool, winKind = cycKind)
        item.creditsRemaining != null && (rolling.isEmpty() || item.quotaKind == "credits_pool") -> {
            val used = item.creditsTotal?.takeIf { it > 0.0 }?.let { (1.0 - item.creditsRemaining / it) * 100.0 }
            window("credits", "积分", used, item.cycleResetAt, creditsCycle = true, winKind = "credits")
        }
        item.cycleResetAt != null -> window("cycle", quotaWindowShortLabel(cycKind),
            null, item.cycleResetAt, creditsCycle = creditsPool, winKind = cycKind)
        else -> null
    }
    return if (cycle == null) rolling else rolling + cycle
}

internal fun buildQuotaPoolGroups(windows: List<QuotaWindowUiModel>): List<QuotaPoolGroupUiModel> {
    if (windows.isEmpty()) return emptyList()
    if (windows.all { it.poolKey == null || (it.poolDisplayLabel == null && it.poolKey == "default") }) {
        return listOf(QuotaPoolGroupUiModel("default", null, true, windows.sortedBy { quotaWindowSortRank(it.windowKind) }))
    }
    val grouped = LinkedHashMap<String, MutableList<QuotaWindowUiModel>>()
    for (win in windows) grouped.getOrPut(win.poolKey ?: win.id) { mutableListOf() }.add(win)
    return grouped.map { (key, list) ->
        QuotaPoolGroupUiModel(
            poolKey = key, poolLabel = list.firstNotNullOfOrNull { it.poolDisplayLabel },
            isPrimaryPool = list.any { it.isPrimaryPool },
            windows = list.sortedBy { quotaWindowSortRank(it.windowKind) },
        )
    }
}

private fun formatQuotaDetailLine(item: UsageSourceSummary, windows: List<QuotaWindowUiModel>): String? {
    val parts = buildList {
        val hasCreditsWindow = windows.any { it.id == "credits" }
        val showCreditsBalance = item.quotaState != "probe_error" && !hasCreditsWindow &&
            windows.none { it.id == "cycle" && it.remainingPct == null }
        if (item.todayUsedCredits != null && item.todayUsedCredits > 0.0) {
            val unit = item.creditsUnit?.takeIf { it.isNotBlank() } ?: "Credits"
            add("今日已用 ${formatCreditsAmount(item.todayUsedCredits)} $unit")
        } else if (showCreditsBalance && item.creditsRemaining != null && item.creditsTotal != null) {
            add("Credits ${formatCreditsAmount(item.creditsRemaining)} / ${formatCreditsAmount(item.creditsTotal)}")
        } else if (showCreditsBalance && item.creditsRemaining != null) {
            val unit = item.creditsUnit?.takeIf { it.isNotBlank() } ?: "Credits"
            if (unit == "¥" || unit == "$") add("余额 $unit${formatCreditsAmount(item.creditsRemaining)}")
            else add("$unit ${formatCreditsAmount(item.creditsRemaining)}")
        }
        formatUsageTokenBreakdown(item)?.let(::add)
        when (item.quotaState) {
            "auth_expired" -> add("配额凭证已过期 · 请重新授权或检查长效 Key")
            "probe_error" -> add("配额采样暂不可用")
            "stale" -> add(if (windows.isNotEmpty()) "缓存余量 · 待下次会话刷新" else "OAuth 闲置已过期 · 下次对话或配置长效 Key 后自动刷新")
        }
        if (windows.isEmpty() && item.quotaState == "window_reset") add("窗口待刷新")
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

internal fun shouldRenderQuotaDetailLine(item: QuotaSourceUiModel): Boolean {
    val detail = item.detailLine?.takeIf { it.isNotBlank() } ?: return false
    return !(item.windows.isEmpty() && item.todayBadgeText != null && item.stateBadge == null &&
        !item.isAuthExpired && detail.startsWith("今日已用 ") && " · " !in detail)
}

private fun resolveEffectiveTotalTokens(item: UsageSourceSummary): Long? =
    item.todayTotalTokens ?: listOfNotNull(
        item.todayInputTokens, item.todayOutputTokens, item.todayCachedInputTokens,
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
    val reportedBadge = QuotaStateBadge.fromQuotaState(item.quotaState)
    val isAuthExpired = reportedBadge == QuotaStateBadge.AUTH_EXPIRED
    val windows = if (isAuthExpired) emptyList() else extractQuotaWindows(item, referenceNow, zone, today)
    val poolGroups = buildQuotaPoolGroups(windows)
    val primaryRemainingPct = windows.mapNotNull { it.remainingPct }.minOrNull()
    val awaitingRefresh = primaryRemainingPct == null && (windows.isNotEmpty() || reportedBadge == QuotaStateBadge.WINDOW_RESET)
    val stateBadge = reportedBadge ?: QuotaStateBadge.WINDOW_RESET.takeIf { awaitingRefresh }
    val severity = primaryRemainingPct?.let(QuotaSeverity::fromRemainingPct)
    val totalTokens = resolveEffectiveTotalTokens(item)
    val hasPositiveUsedCredits = item.todayUsedCredits != null && item.todayUsedCredits > 0.0
    val hasPositiveTokens = totalTokens != null && totalTokens > 0L

    val compactChipText = when {
        isAuthExpired -> QuotaStateBadge.AUTH_EXPIRED.label
        stateBadge == QuotaStateBadge.PROBE_ERROR -> stateBadge.label
        awaitingRefresh && stateBadge != null && stateBadge != QuotaStateBadge.WINDOW_RESET ->
            "${stateBadge.label}·${QuotaStateBadge.WINDOW_RESET.label}"
        awaitingRefresh -> QuotaStateBadge.WINDOW_RESET.label
        stateBadge == QuotaStateBadge.CACHED -> primaryRemainingPct?.let { "旧 $it%" } ?: stateBadge.label
        primaryRemainingPct != null && severity != null -> formatRemainingChipText(primaryRemainingPct, severity)
        hasPositiveUsedCredits -> "${formatChipCompactCredits(item.todayUsedCredits)}Cr"
        item.creditsRemaining != null -> {
            val unit = item.creditsUnit
            if (unit == "¥" || unit == "$") "$unit${formatChipCompactCredits(item.creditsRemaining)}"
            else "${formatChipCompactCredits(item.creditsRemaining)}Cr"
        }
        hasPositiveTokens -> formatChipCompactTokens(totalTokens)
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
        key = "quota/$keySuffix", source = item.source, brand = brand, displayName = displayName,
        planLabel = planPart, primaryRemainingPct = primaryRemainingPct, severity = severity,
        compactChipText = compactChipText, showProgressBar = primaryRemainingPct != null,
        progressFraction = if (primaryRemainingPct != null) (primaryRemainingPct / 100f).coerceIn(0f, 1f) else 0f,
        todayBadgeText = todayBadgeText, windows = windows, detailLine = formatQuotaDetailLine(item, windows),
        isAuthExpired = isAuthExpired, stateBadge = stateBadge, poolGroups = poolGroups,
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
                if (!emittedCodex) { add(bestCodex); emittedCodex = true }
            } else add(src)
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
    chipWidthsPx: IntArray, availableWidthPx: Int, gapPx: Int, overflowBadgeWidthPx: (Int) -> Int,
): Int {
    val total = chipWidthsPx.size
    if (total == 0) return 0
    if (availableWidthPx <= 0) return 1
    if (chipWidthsPx.sum() + gapPx * (total - 1) <= availableWidthPx) return total
    var used = 0
    var best = 1
    for (count in 1 until total) {
        val chipW = chipWidthsPx[count - 1]
        used = if (count == 1) chipW else used + gapPx + chipW
        if (used + gapPx + overflowBadgeWidthPx(total - count) <= availableWidthPx) best = count else break
    }
    return best
}
