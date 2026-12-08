package dev.agentmonitor

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.luminance
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UsageQuotaModelsTest {
    private val shanghai = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 7)
    private val now = Instant.parse("2026-12-07T06:00:00Z") // 14:00 CST

    private fun contrastRatio(foreground: Color, background: Color): Float {
        val fg = foreground.compositeOver(background).luminance()
        val bg = background.luminance()
        return (maxOf(fg, bg) + 0.05f) / (minOf(fg, bg) + 0.05f)
    }

    @Test
    fun antigravityUsesBottleneckAcrossAllSubPoolsForCollapsedDockAndOrdersGeminiFirstInDrawer() {
        // v1.1.0: When Claude/GPT pool has lower remaining % (30% vs 85%), collapsed dock uses the lowest valid sub-pool (30%)
        // so low-remaining sub-pools are never masked by a 100% Gemini pool, while expanded drawer still lists Gemini first.
        val agDualBuckets = UsageSourceSummary(
            source = Source.ANTIGRAVITY,
            quotaKind = "multi_bucket",
            quotaState = "fresh",
            todayTotalTokens = 850_000L,
            buckets = listOf(
                UsageBucket(
                    bucketId = "claude_gpt",
                    bucketLabel = "Claude/GPT",
                    windowKind = "5h",
                    isPrimaryBucket = false,
                    usedPct = 70.0, // 30% remaining
                    resetAt = "2026-12-07T10:30:00Z",
                ),
                UsageBucket(
                    bucketId = "gemini",
                    bucketLabel = "Gemini",
                    windowKind = "5h",
                    isPrimaryBucket = true,
                    usedPct = 15.0, // 85% remaining
                    resetAt = "2026-12-07T10:30:00Z",
                ),
            ),
        )

        val model = deriveQuotaSourceUiModel(agDualBuckets, referenceNow = now, zone = shanghai, today = today)
        assertEquals("Antigravity", model.displayName)
        assertEquals(WidgetAgentBrand.ANTIGRAVITY, model.brand)
        assertEquals(30, model.primaryRemainingPct)
        assertEquals(QuotaSeverity.NORMAL, model.severity)
        assertEquals("30%", model.compactChipText)
        assertTrue(model.showProgressBar)
        assertEquals(0.30f, model.progressFraction, 0.001f)

        // Expanded windows: Gemini pool remains first and clearly labeled "Gemini 池".
        assertEquals(2, model.windows.size)
        assertEquals("Gemini 池", model.windows[0].label)
        assertEquals(85, model.windows[0].remainingPct)
        assertTrue(model.windows[0].isPrimaryPool)
        assertEquals("剩 85% · 18:30", model.windows[0].metaText)

        assertEquals("Claude/GPT 池", model.windows[1].label)
        assertEquals(30, model.windows[1].remainingPct)
        assertFalse(model.windows[1].isPrimaryPool)
        assertEquals("剩 30% · 18:30", model.windows[1].metaText)

        // Critical 8% Claude sub-pool surfaces immediately on collapsed chip ("!剩8%") while expanded drawer orders Gemini first.
        val agImplicitGemini = agDualBuckets.copy(
            buckets = listOf(
                UsageBucket("claude_sonnet", "Claude/GPT 池", "5h", isPrimaryBucket = false, usedPct = 92.0),
                UsageBucket("GEMINI-2.5", "Gemini Pro", "5h", isPrimaryBucket = false, usedPct = 15.0),
            ),
        )
        val implicitModel = deriveQuotaSourceUiModel(agImplicitGemini, referenceNow = now, zone = shanghai, today = today)
        assertEquals(8, implicitModel.primaryRemainingPct)
        assertEquals("!剩8%", implicitModel.compactChipText)
        assertEquals("Gemini Pro 池", implicitModel.windows[0].label)
        assertEquals("Claude/GPT 池", implicitModel.windows[1].label)

        // Pure Gemini bucket still leads expanded drawer ordering even if a non-Gemini bucket was mis-flagged isPrimaryBucket=true.
        val agMisflaggedNonGemini = agDualBuckets.copy(
            buckets = listOf(
                UsageBucket("claude_gpt", "Claude/GPT", "5h", isPrimaryBucket = true, usedPct = 70.0), // 30%
                UsageBucket("gemini_flash", "Gemini", "5h", isPrimaryBucket = false, usedPct = 15.0), // 85%
            ),
        )
        val pureGeminiWin = deriveQuotaSourceUiModel(agMisflaggedNonGemini, referenceNow = now, zone = shanghai, today = today)
        assertEquals(30, pureGeminiWin.primaryRemainingPct)
        assertEquals("Gemini 池", pureGeminiWin.windows[0].label)
        assertTrue(pureGeminiWin.windows[0].isPrimaryPool)
        assertFalse(pureGeminiWin.windows[1].isPrimaryPool)

        val agExplicitPrimaryFallback = agDualBuckets.copy(
            buckets = listOf(
                UsageBucket("tier_b", "Pool B", "5h", isPrimaryBucket = false, usedPct = 60.0), // 40%
                UsageBucket("tier_a", "Pool A", "5h", isPrimaryBucket = true, usedPct = 20.0), // 80%
            ),
        )
        val explicitPrimaryModel = deriveQuotaSourceUiModel(agExplicitPrimaryFallback, referenceNow = now, zone = shanghai, today = today)
        assertEquals(40, explicitPrimaryModel.primaryRemainingPct)
        assertEquals("Pool A 池", explicitPrimaryModel.windows[0].label)

        val agNoGemini = agDualBuckets.copy(
            buckets = listOf(
                UsageBucket("tier_a", "Pool A", "5h", isPrimaryBucket = false, usedPct = 30.0), // 70%
                UsageBucket("tier_b", "Pool B", "5h", isPrimaryBucket = false, usedPct = 60.0), // 40%
            ),
        )
        val fallbackModel = deriveQuotaSourceUiModel(agNoGemini, referenceNow = now, zone = shanghai, today = today)
        assertEquals(40, fallbackModel.primaryRemainingPct)
        assertEquals("40%", fallbackModel.compactChipText)
    }

    @Test
    fun codexTakesBottleneckRemainingGuardsExpiredResetAndAppliesThreeSeverityTiers() {
        // 1. Codex 5h (used 42% -> rem 58%) vs 7d (used 82% -> rem 18%) -> bottleneck 18% (WARN tier with ▲).
        val codexBottleneck = UsageSourceSummary(
            source = Source.CODEX_DESKTOP,
            window5hUsedPct = 42.0,
            window5hResetAt = "2026-12-07T09:00:00Z", // 17:00 CST
            window7dUsedPct = 82.0,
            window7dResetAt = "2026-12-10T00:00:00Z",
            todayTotalTokens = 1_240_000L,
            todayInputTokens = 310_000L,
            todayCachedInputTokens = 840_000L,
            todayOutputTokens = 90_000L,
            quotaKind = "rolling_windows",
            planLabel = "Plus",
            creditsRemaining = 120.0,
        )
        val bottleneckUi = deriveQuotaSourceUiModel(codexBottleneck, referenceNow = now, zone = shanghai, today = today)
        assertEquals("Codex", bottleneckUi.displayName)
        assertEquals(WidgetAgentBrand.CODEX, bottleneckUi.brand)
        assertEquals(18, bottleneckUi.primaryRemainingPct)
        assertEquals(QuotaSeverity.WARN, bottleneckUi.severity)
        assertEquals("▲剩18%", bottleneckUi.compactChipText)
        assertTrue(bottleneckUi.showProgressBar)
        assertEquals("Plus · 今日 1.24M", bottleneckUi.todayBadgeText)
        assertEquals(2, bottleneckUi.windows.size)
        assertEquals("剩 58% · 17:00", bottleneckUi.windows[0].metaText)
        assertEquals("▲ 剩 18% · 12-10 08:00", bottleneckUi.windows[1].metaText)
        assertTrue(bottleneckUi.detailLine.orEmpty().contains("Credits 120"))
        assertTrue(bottleneckUi.detailLine.orEmpty().contains("输入 310.0K"))

        // 2. Expired resetAt fallback: 5h had 95% used last night, resetAt is 01:00Z (earlier than now 06:00Z).
        // Client must treat 5h as reset (100% remaining) instead of false-alarming !剩5%!
        val codexStale5h = codexBottleneck.copy(
            source = Source.CODEX_CLI,
            window5hUsedPct = 95.0,
            window5hResetAt = "2026-12-07T01:00:00Z", // <= now (06:00Z) -> expired!
            window7dUsedPct = 26.0, // 74% remaining
            window7dResetAt = "2026-12-10T00:00:00Z",
        )
        val guardedUi = deriveQuotaSourceUiModel(codexStale5h, referenceNow = now, zone = shanghai, today = today)
        assertEquals("Codex", guardedUi.displayName)
        assertEquals(74, guardedUi.primaryRemainingPct)
        assertEquals(QuotaSeverity.NORMAL, guardedUi.severity)
        assertEquals("74%", guardedUi.compactChipText)
        assertEquals(100, guardedUi.windows[0].remainingPct)
        assertTrue(guardedUi.windows[0].wasExpiredReset)
        assertEquals("剩 100%", guardedUi.windows[0].metaText)

        // 3. Exact three-tier threshold boundaries (>25% NORMAL, 11%..25% WARN ▲剩, <=10% CRITICAL !剩).
        fun tierForUsed(used: Double) = deriveQuotaSourceUiModel(
            UsageSourceSummary(source = Source.CODEX_CLI, window5hUsedPct = used),
            referenceNow = now,
        )
        val tier26 = tierForUsed(74.0)
        assertEquals(26, tier26.primaryRemainingPct)
        assertEquals(QuotaSeverity.NORMAL, tier26.severity)
        assertEquals("26%", tier26.compactChipText)

        val tier25 = tierForUsed(75.0)
        assertEquals(25, tier25.primaryRemainingPct)
        assertEquals(QuotaSeverity.WARN, tier25.severity)
        assertEquals("▲剩25%", tier25.compactChipText)

        val tier11 = tierForUsed(89.0)
        assertEquals(11, tier11.primaryRemainingPct)
        assertEquals(QuotaSeverity.WARN, tier11.severity)
        assertEquals("▲剩11%", tier11.compactChipText)

        val tier10 = tierForUsed(90.0)
        assertEquals(10, tier10.primaryRemainingPct)
        assertEquals(QuotaSeverity.CRITICAL, tier10.severity)
        assertEquals("!剩10%", tier10.compactChipText)

        val tier0 = tierForUsed(100.0)
        assertEquals(0, tier0.primaryRemainingPct)
        assertEquals(QuotaSeverity.CRITICAL, tier0.severity)
        assertEquals("!剩0%", tier0.compactChipText)
    }

    @Test
    fun workBuddyCreditsAndLocalTokenOnlySourcesNeverRenderFakeProgressBars() {
        val workBuddy = UsageSourceSummary(source = Source.WORKBUDDY, quotaKind = "local_usage_only", quotaState = "fresh", todayUsedCredits = 12.5, creditsUnit = "Credits")
        val wbModel = deriveQuotaSourceUiModel(workBuddy, referenceNow = now, zone = shanghai, today = today)
        assertEquals("WorkBuddy", wbModel.displayName)
        assertEquals(WidgetAgentBrand.WORKBUDDY, wbModel.brand)
        assertEquals("12.5Cr", wbModel.compactChipText)
        assertNull(wbModel.primaryRemainingPct)
        assertNull(wbModel.severity)
        assertFalse("WorkBuddy local credits must never draw fake percentage bar", wbModel.showProgressBar)
        assertEquals(0f, wbModel.progressFraction, 0f)
        assertTrue(wbModel.windows.isEmpty())
        assertEquals("今日 12.5 Cr", wbModel.todayBadgeText)
        assertEquals("今日已用 12.5 Credits", wbModel.detailLine)

        val kimiLocal = UsageSourceSummary(
            source = Source.KIMI_CODE, quotaKind = "local_usage_only", todayTotalTokens = 420_000L,
            todayInputTokens = 290_000L, todayCachedInputTokens = 98_000L, todayOutputTokens = 32_000L,
        )
        val kimiModel = deriveQuotaSourceUiModel(kimiLocal, referenceNow = now, zone = shanghai, today = today)
        assertEquals("420K", kimiModel.compactChipText)
        assertFalse(kimiModel.showProgressBar)
        assertTrue(kimiModel.windows.isEmpty())
        assertEquals("今日 420K", kimiModel.todayBadgeText)

        assertEquals("CodeBuddy CLI", DisplayMapper.source(Source.CODEBUDDY))
        assertEquals("CodeBuddy CLI", quotaSourceDisplayName(Source.CODEBUDDY))
        val cbBrand = WidgetAgentBrand.from(Source.CODEBUDDY)
        assertEquals(WidgetAgentBrand.CODEBUDDY, cbBrand)
        assertEquals(R.drawable.ic_halo_agent_codebuddy, cbBrand.iconRes)
        assertTrue(cbBrand.iconRes != WidgetAgentBrand.WORKBUDDY.iconRes)
        val cbModel = deriveQuotaSourceUiModel(
            UsageSourceSummary(source = Source.CODEBUDDY, quotaKind = "local_usage_only", todayUsedCredits = 19.9, creditsUnit = "Credits"),
            referenceNow = now, zone = shanghai, today = today,
        )
        assertEquals("CodeBuddy CLI" to WidgetAgentBrand.CODEBUDDY, cbModel.displayName to cbModel.brand)
        assertFalse(cbModel.showProgressBar)
        assertNull(cbModel.primaryRemainingPct)
    }

    @Test
    fun dockModelSortsUrgentPercentageFirstFiltersInactiveAndComputesOverflowCount() {
        val usage = UsageSummary(
            capturedAt = "2026-12-07T05:45:00Z", // 13:45 CST
            sources = listOf(
                UsageSourceSummary(source = Source.QWEN_CODE, quotaKind = "local_usage_only", todayTotalTokens = 95_000L),
                UsageSourceSummary(
                    source = Source.ANTIGRAVITY,
                    quotaKind = "multi_bucket",
                    buckets = listOf(
                        UsageBucket("claude_gpt", "Claude/GPT", "5h", usedPct = 70.0),
                        UsageBucket("gemini", "Gemini", "5h", isPrimaryBucket = true, usedPct = 15.0),
                    ),
                ),
                UsageSourceSummary(source = Source.WORKBUDDY, quotaKind = "local_usage_only", todayUsedCredits = 12.5),
                UsageSourceSummary(source = Source.CODEX_CLI, window5hUsedPct = 42.0, window7dUsedPct = 26.0, todayTotalTokens = 1_240_000L),
                UsageSourceSummary(source = Source.CODEX_DESKTOP, todayTotalTokens = 200_000L), // deduplicated into Codex
                UsageSourceSummary(source = Source.CLAUDE_CODE, window5hUsedPct = 63.0, window7dUsedPct = 82.0), // 18% rem
                UsageSourceSummary(source = Source.QODER, quotaKind = "credits_pool", creditsRemaining = 900.0, creditsTotal = 2000.0), // 45% rem
                UsageSourceSummary(source = Source.KIMI_CODE, quotaKind = "local_usage_only", todayTotalTokens = 420_000L),
                UsageSourceSummary(source = Source.ZCODE, quotaKind = "local_usage_only", todayTotalTokens = 0L), // inactive 0 -> filtered out!
            ),
        )

        val dock = buildOverviewQuotaDockUiModel(usage, referenceNow = now, zone = shanghai, today = today)
        assertEquals("采样 13:45", dock.capturedTimeLabel)
        // 7 active unique brands (Codex deduplicated, ZCode 0-token filtered) -> overflow = 7 - 4 = 3
        assertEquals(7, dock.items.size)
        assertEquals(3, dock.overflowCount)
        assertEquals(
            listOf("Claude Code", "Antigravity", "Qoder", "Codex", "Kimi Code", "Qwen Code", "WorkBuddy"),
            dock.items.map { it.displayName },
        )
        assertEquals(listOf("▲剩18%", "30%", "45%", "58%", "420K", "95K", "12.5Cr"), dock.items.map { it.compactChipText })
    }

    @Test
    fun directionADeckTopBarModelsAndQuotaChipContrastMeetAccessibilityRules() {
        val lan = ConnectionProfile("lan-1", ConnectionMode.LAN, "Mac Studio", "https://192.168.1.8:8765/")
        assertEquals(DeckHostHeaderModel("Mac Studio", "局域网"), resolveDeckHostHeader(lan, LinkHealth.ONLINE))
        assertEquals(DeckHostHeaderModel("Mac Studio", "心跳过期"), resolveDeckHostHeader(lan, LinkHealth.COLLECTOR_STALE))
        assertEquals(DeckHostHeaderModel("Mac Studio", "连接断开"), resolveDeckHostHeader(lan, LinkHealth.RELAY_DISCONNECTED))
        assertEquals(DeckHostHeaderModel("电脑在线", null), resolveDeckHostHeader(null, LinkHealth.ONLINE))

        val base = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
        assertEquals("▲2 · ✕1 →", compactAttentionPillText(buildAttentionQueue(base)))
        val failOnly = base.copy(
            summary = MonitorSummary(0, 0, 5, 0, 5),
            pendingItems = emptyList(),
            runs = (1..5).map { idx -> base.runs.first().copy(runId = "f-$idx", workState = WorkState.FAILED) },
        )
        assertEquals("✕5 →", compactAttentionPillText(buildAttentionQueue(failOnly)))
        val calm = base.copy(
            summary = MonitorSummary(0, 2, 0, 0, 2),
            pendingItems = emptyList(),
            runs = base.runs.filter { it.workState == WorkState.RUNNING },
        )
        assertNull(compactAttentionPillText(buildAttentionQueue(calm)))

        for (dark in listOf(false, true)) {
            val colors = if (dark) darkColors else lightColors
            val deckSurface = colors.cardElevatedFill.compositeOver(colors.canvasBase)
            assertTrue(contrastRatio(colors.attention, colors.attentionSoft.compositeOver(deckSurface)) >= 4.5f)
            assertTrue(contrastRatio(colors.failed, colors.failedSoft.compositeOver(deckSurface)) >= 4.5f)
            assertTrue(contrastRatio(colors.textPrimary, deckSurface) >= 4.5f)
            assertTrue(contrastRatio(colors.textSecondary, deckSurface) >= 4.5f)
        }
    }

    @Test
    fun expiredCreditsPoolSuppressesStaleNumeratorAndOverflowBadgeRequiresRealScrollRange() {
        val expiredCreditsOnly = UsageSourceSummary(
            source = Source.QODER,
            quotaKind = "credits_pool",
            creditsRemaining = 120.0,
            creditsTotal = 2000.0,
            cycleResetAt = "2026-12-01T00:00:00Z", // <= now -> cycle reset!
        )
        val resetCreditsUi = deriveQuotaSourceUiModel(expiredCreditsOnly, referenceNow = now, zone = shanghai, today = today)
        assertEquals(100, resetCreditsUi.primaryRemainingPct)
        assertEquals("100%", resetCreditsUi.compactChipText)
        assertEquals("剩 100%", resetCreditsUi.windows.single().metaText)
        assertFalse(resetCreditsUi.windows.single().metaText.contains("120"))
        assertFalse(resetCreditsUi.detailLine.orEmpty().contains("120"))

        val expiredCycleWithCredits = expiredCreditsOnly.copy(cycleUsedPct = 94.0, cycleWindowKind = "monthly")
        val resetCycleUi = deriveQuotaSourceUiModel(expiredCycleWithCredits, referenceNow = now, zone = shanghai, today = today)
        assertEquals(100, resetCycleUi.primaryRemainingPct)
        assertEquals("剩 100%", resetCycleUi.windows.single().metaText)
        assertFalse(resetCycleUi.detailLine.orEmpty().contains("120"))

        // Wide screen without horizontal overflow (maxValue == 0) never shows +N badge.
        assertFalse(shouldShowQuotaOverflowBadge(overflowCount = 4, scrollMaxValue = 0, canScrollForward = false))
        assertFalse(shouldShowQuotaOverflowBadge(overflowCount = 4, scrollMaxValue = 0, canScrollForward = true))
        assertTrue(shouldShowQuotaOverflowBadge(overflowCount = 4, scrollMaxValue = 280, canScrollForward = true))
        assertFalse(shouldShowQuotaOverflowBadge(overflowCount = 4, scrollMaxValue = 280, canScrollForward = false))
        assertFalse(shouldShowQuotaOverflowBadge(overflowCount = 0, scrollMaxValue = 280, canScrollForward = true))
    }

    @Test
    fun deepSeekHarnessMappingsLocalUsageAndBalanceOnlyCurrencyRenderWithoutFakeProgressBar() {
        assertEquals("DeepSeek Harness", DisplayMapper.source(Source.DEEPSEEK_HARNESS))
        assertEquals("DeepSeek", quotaSourceDisplayName(Source.DEEPSEEK_HARNESS))
        val brand = WidgetAgentBrand.from(Source.DEEPSEEK_HARNESS)
        assertEquals(WidgetAgentBrand.DEEPSEEK_HARNESS, brand)
        assertEquals(R.drawable.ic_halo_agent_deepseek, brand.iconRes)
        assertEquals("DeepSeek", brand.label)

        val localOnly = UsageSourceSummary(
            source = Source.DEEPSEEK_HARNESS,
            quotaKind = "local_usage_only",
            todayTotalTokens = 420_000L,
            todayInputTokens = 300_000L,
            todayOutputTokens = 120_000L,
        )
        val localUi = deriveQuotaSourceUiModel(localOnly, referenceNow = now, zone = shanghai, today = today)
        assertEquals("DeepSeek", localUi.displayName)
        assertEquals("420K", localUi.compactChipText)
        assertFalse(localUi.showProgressBar)
        assertNull(localUi.primaryRemainingPct)

        val cnyBalance = UsageSourceSummary(
            source = Source.DEEPSEEK_HARNESS,
            quotaKind = "balance_only",
            creditsRemaining = 110.0,
            creditsUnit = "¥",
            todayTotalTokens = 420_000L,
        )
        val cnyUi = deriveQuotaSourceUiModel(cnyBalance, referenceNow = now, zone = shanghai, today = today)
        assertEquals("¥110", cnyUi.compactChipText)
        assertFalse(cnyUi.showProgressBar)
        assertNull(cnyUi.primaryRemainingPct)
        assertTrue(cnyUi.detailLine.orEmpty().contains("余额 ¥110"))

        val usdBalance = UsageSourceSummary(
            source = Source.DEEPSEEK_HARNESS,
            quotaKind = "balance_only",
            creditsRemaining = 15.5,
            creditsUnit = "$",
        )
        val usdUi = deriveQuotaSourceUiModel(usdBalance, referenceNow = now, zone = shanghai, today = today)
        assertEquals("$15.5", usdUi.compactChipText)
        assertFalse(usdUi.showProgressBar)
        assertNull(usdUi.primaryRemainingPct)
        assertEquals("余额 $15.5", usdUi.detailLine)
    }

    @Test
    fun collapsedCompactChipMetricsTrimWideDecimalsWhileExpandedDetailsKeepFullPrecision() {
        // Token tiers in collapsed chip: >=100M integer, 10M..99.9M <=1 decimal, <10M <=2 decimals / K.
        assertEquals("617M", formatChipCompactTokens(616_520_000L))
        assertEquals("100M", formatChipCompactTokens(99_960_000L))
        assertEquals("12.5M", formatChipCompactTokens(12_540_000L))
        assertEquals("15M", formatChipCompactTokens(15_020_000L))
        assertEquals("10M", formatChipCompactTokens(9_996_000L))
        assertEquals("1.12M", formatChipCompactTokens(1_120_000L))
        assertEquals("1.2M", formatChipCompactTokens(1_200_000L))
        assertEquals("420K", formatChipCompactTokens(420_000L))

        // Credit tiers in collapsed chip: >=100 integer, 10..99.9 <=1 decimal, <10 <=1 decimal without .0.
        assertEquals("190", formatChipCompactCredits(190.26))
        assertEquals("100", formatChipCompactCredits(99.96))
        assertEquals("12.5", formatChipCompactCredits(12.54))
        assertEquals("12", formatChipCompactCredits(12.02))
        assertEquals("3.3", formatChipCompactCredits(3.26))
        assertEquals("3", formatChipCompactCredits(3.02))

        // Verify collapsed chip vs expanded detail separation on real Xiaomi screenshot values (616.52M & 190.26Cr).
        val heavyTokenSource = UsageSourceSummary(
            source = Source.CODEX_CLI,
            quotaKind = "local_usage_only",
            todayTotalTokens = 616_520_000L,
            todayInputTokens = 116_520_000L,
            todayCachedInputTokens = 490_000_000L,
            todayOutputTokens = 10_000_000L,
        )
        val tokenUi = deriveQuotaSourceUiModel(heavyTokenSource, referenceNow = now, zone = shanghai, today = today)
        assertEquals("617M", tokenUi.compactChipText)
        assertEquals("今日 616.52M", tokenUi.todayBadgeText)
        assertTrue(tokenUi.detailLine.orEmpty().contains("输入 116.52M"))

        val heavyCreditsSource = UsageSourceSummary(
            source = Source.WORKBUDDY,
            quotaKind = "local_usage_only",
            todayUsedCredits = 190.26,
            creditsUnit = "Credits",
        )
        val creditsUi = deriveQuotaSourceUiModel(heavyCreditsSource, referenceNow = now, zone = shanghai, today = today)
        assertEquals("190Cr", creditsUi.compactChipText)
        assertEquals("今日 190.26 Cr", creditsUi.todayBadgeText)
        assertEquals("今日已用 190.26 Credits", creditsUi.detailLine)
    }

    @Test
    fun kimiStaleWhileIdlePreservesCachedWindowShowsNeutralColdStartAndSeparatesTrueAuthExpired() {
        // 1. Stale with cached percentage windows: shows normal 64% + progress bar (never overwritten by "需授权"),
        // and expanded detail line softly indicates cached balance awaiting next session refresh.
        val kimiStaleCached = UsageSourceSummary(
            source = Source.KIMI_CODE,
            quotaKind = "rolling_windows",
            quotaState = "stale",
            window5hUsedPct = 36.0, // 64% remaining
            window5hResetAt = "2026-12-07T09:00:00Z",
            window7dUsedPct = 22.0, // 78% remaining
            window7dResetAt = "2026-12-12T00:00:00Z",
            todayTotalTokens = 180_000L,
        )
        assertTrue(isActiveQuotaSource(kimiStaleCached))
        val cachedUi = deriveQuotaSourceUiModel(kimiStaleCached, referenceNow = now, zone = shanghai, today = today)
        assertEquals(64, cachedUi.primaryRemainingPct)
        assertEquals(QuotaSeverity.NORMAL, cachedUi.severity)
        assertEquals("64%", cachedUi.compactChipText)
        assertTrue(cachedUi.showProgressBar)
        assertFalse(cachedUi.isAuthExpired)
        assertEquals("今日 180K", cachedUi.todayBadgeText)
        assertEquals("缓存余量 · 待下次会话刷新", cachedUi.detailLine)

        // 2. Stale cold-start without cached windows or today usage (including 0-token payload):
        // active in dock, neutral "待刷新" without ▲/✕ or red alert, expanded explains OAuth idle / long-lived Key.
        for (coldItem in listOf(
            UsageSourceSummary(source = Source.KIMI_CODE, quotaKind = "rolling_windows", quotaState = "stale"),
            UsageSourceSummary(
                source = Source.KIMI_CODE, quotaKind = "rolling_windows", quotaState = "stale",
                todayTotalTokens = 0L, todayInputTokens = 0L, todayCachedInputTokens = 0L, todayOutputTokens = 0L,
            ),
        )) {
            assertTrue(isActiveQuotaSource(coldItem))
            val coldUi = deriveQuotaSourceUiModel(coldItem, referenceNow = now, zone = shanghai, today = today)
            assertNull(coldUi.primaryRemainingPct)
            assertNull(coldUi.severity)
            assertFalse(coldUi.showProgressBar)
            assertFalse(coldUi.isAuthExpired)
            assertEquals("缓存", coldUi.compactChipText)
            assertEquals(QuotaStateBadge.CACHED, coldUi.stateBadge)
            assertNull(coldUi.todayBadgeText)
            assertEquals("OAuth 闲置已过期 · 下次对话或配置长效 Key 后自动刷新", coldUi.detailLine)
        }

        // 3. True HTTP 401/403 auth_expired: shows explicit "登录过期" badge and re-auth hint even when local tokens exist.
        val kimiTrue401 = UsageSourceSummary(
            source = Source.KIMI_CODE,
            quotaKind = "rolling_windows",
            quotaState = "auth_expired",
            todayTotalTokens = 420_000L,
        )
        assertTrue(isActiveQuotaSource(kimiTrue401))
        val authUi = deriveQuotaSourceUiModel(kimiTrue401, referenceNow = now, zone = shanghai, today = today)
        assertTrue(authUi.isAuthExpired)
        assertEquals(QuotaStateBadge.AUTH_EXPIRED, authUi.stateBadge)
        assertNull(authUi.primaryRemainingPct)
        assertFalse(authUi.showProgressBar)
        assertEquals("登录过期", authUi.compactChipText)
        assertEquals("今日 420K", authUi.todayBadgeText)
        assertEquals("配额凭证已过期 · 请重新授权或检查长效 Key", authUi.detailLine)
    }
}
