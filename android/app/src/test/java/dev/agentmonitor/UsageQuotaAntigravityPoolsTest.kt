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

class UsageQuotaAntigravityPoolsTest {
    private val shanghai = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 13)
    private val now = Instant.parse("2026-12-13T03:23:00Z") // 11:23 CST

    private fun contrastRatio(foreground: Color, background: Color): Float {
        val fg = foreground.compositeOver(background).luminance()
        val bg = background.luminance()
        return (maxOf(fg, bg) + 0.05f) / (minOf(fg, bg) + 0.05f)
    }

    @Test
    fun newSplitFourBucketAntigravityGroupsIntoGeminiAndClaudeMatrixRowsAndTakesShortestBottleneck() {
        // Even if Claude buckets arrive first and 5h precedes 7d, Gemini pool leads and each row sorts 7天 -> 5小时.
        val source = UsageSourceSummary(
            source = Source.ANTIGRAVITY,
            quotaKind = "multi_bucket",
            quotaState = "fresh",
            planLabel = "Pro",
            todayTotalTokens = 420_000L,
            buckets = listOf(
                UsageBucket("claude_5h", "Claude & GPT · 5h", "5h", isPrimaryBucket = false, usedPct = 82.0, resetAt = "2026-12-13T06:05:00Z"),
                UsageBucket("claude_7d", "Claude & GPT · 7d", "7d", isPrimaryBucket = false, usedPct = 15.0, resetAt = "2026-12-18T06:00:00Z"),
                UsageBucket("gemini_5h", "Gemini Models · 5h", "5h", isPrimaryBucket = true, usedPct = 7.0, resetAt = "2026-12-13T07:30:00Z"),
                UsageBucket("gemini_7d", "Gemini Models · 7d", "7d", isPrimaryBucket = true, usedPct = 3.0, resetAt = "2026-12-18T06:00:00Z"),
            ),
        )

        val ui = deriveQuotaSourceUiModel(source, referenceNow = now, zone = shanghai, today = today)
        assertEquals(18, ui.primaryRemainingPct)
        assertEquals(QuotaSeverity.WARN, ui.severity)
        assertEquals("▲剩18%", ui.compactChipText)
        assertEquals("Pro · 今日 420K", ui.todayBadgeText)

        assertEquals(2, ui.poolGroups.size)
        val geminiRow = ui.poolGroups[0]
        assertEquals("gemini", geminiRow.poolKey)
        assertEquals("Gemini", geminiRow.poolLabel)
        assertTrue(geminiRow.isPrimaryPool)
        assertEquals(listOf("7天", "5小时"), geminiRow.windows.map { it.shortLabel })
        assertEquals(listOf(97, 93), geminiRow.windows.map { it.remainingPct })
        assertEquals(listOf(QuotaColorTier.ABUNDANT, QuotaColorTier.ABUNDANT), geminiRow.windows.map { it.colorTier })
        assertEquals("12-18 14:00", geminiRow.windows[0].compactResetText)
        assertEquals("15:30", geminiRow.windows[1].compactResetText)

        val claudeRow = ui.poolGroups[1]
        assertEquals("claude_gpt", claudeRow.poolKey)
        assertEquals("Claude/GPT", claudeRow.poolLabel)
        assertFalse(claudeRow.isPrimaryPool)
        assertEquals(listOf("7天", "5小时"), claudeRow.windows.map { it.shortLabel })
        assertEquals(listOf(85, 18), claudeRow.windows.map { it.remainingPct })
        assertEquals(listOf(QuotaColorTier.ABUNDANT, QuotaColorTier.LOW), claudeRow.windows.map { it.colorTier })
        assertEquals("▲18%", formatQuotaRingValueText(claudeRow.windows[1].remainingPct, claudeRow.windows[1].severity, claudeRow.windows[1].metaText))

        // Low-quota alert store consumes flat windows with unique IDs and localized pool+window notification labels.
        val store = QuotaLowAlertStore(object : StringStorage {
            private val m = mutableMapOf<String, String>()
            override fun read(key: String): String? = m[key]
            override fun write(changes: Map<String, String?>, durable: Boolean): Boolean {
                changes.forEach { (k, v) -> if (v == null) m.remove(k) else m[k] = v }
                return true
            }
        })
        val alerts = store.publishPending(
            profileScope = "lan-mac",
            usage = UsageSummary(now.toString(), listOf(source)),
            enabled = true,
            threshold = QuotaLowAlertThreshold.PCT_20,
            referenceNow = now,
            zone = shanghai,
            today = today,
        ) { true }
        assertEquals(1, alerts.size)
        assertEquals("claude_5h", alerts.single().poolKey)
        assertEquals("Claude/GPT 池 · 5小时限额", alerts.single().poolLabel)
    }

    @Test
    fun legacyUnprefixedDuplicateEnglishWindowsDisambiguateIntoPoolAAndPoolBWithoutIdCollision() {
        // Simulates pre-v1.3.6 collector TSV bug where group names were stripped, leaving duplicate English labels.
        val legacyFour = UsageSourceSummary(
            source = Source.ANTIGRAVITY,
            quotaKind = "multi_bucket",
            quotaState = "fresh",
            buckets = listOf(
                UsageBucket("weekly_limit_remaining", "Weekly Limit Remaining", "7d", usedPct = 3.0, resetAt = null),
                UsageBucket("five_hour_limit_remaining", "Five Hour Limit Remaining", "rolling", usedPct = 7.0, resetAt = null),
                UsageBucket("weekly_limit_remaining", "Weekly Limit Remaining", "7d", usedPct = 15.0, resetAt = null),
                UsageBucket("five_hour_limit_remaining", "Five Hour Limit Remaining", "rolling", usedPct = 0.0, resetAt = null),
            ),
        )

        val ui = deriveQuotaSourceUiModel(legacyFour, referenceNow = now, zone = shanghai, today = today)
        assertEquals(85, ui.primaryRemainingPct)
        assertEquals("85%", ui.compactChipText)
        // Redundant bottom "窗口待刷新" must NOT be emitted when a window cell already renders pending state.
        assertNull(ui.detailLine)

        assertEquals(2, ui.poolGroups.size)
        assertEquals("配额池 A", ui.poolGroups[0].poolLabel)
        assertTrue(ui.poolGroups[0].isPrimaryPool)
        assertEquals(listOf("7天", "5小时"), ui.poolGroups[0].windows.map { it.shortLabel })
        assertEquals(listOf(97, 93), ui.poolGroups[0].windows.map { it.remainingPct })

        assertEquals("配额池 B", ui.poolGroups[1].poolLabel)
        assertFalse(ui.poolGroups[1].isPrimaryPool)
        assertEquals(listOf("7天", "5小时"), ui.poolGroups[1].windows.map { it.shortLabel })
        assertEquals(listOf(85, null), ui.poolGroups[1].windows.map { it.remainingPct })
        assertEquals(QuotaColorTier.PENDING, ui.poolGroups[1].windows[1].colorTier)
        assertEquals("待刷新", formatQuotaRingValueText(null, null, ui.poolGroups[1].windows[1].metaText))

        // Disambiguated flat window IDs must all be distinct so low-quota dedup keys never collide across pools.
        assertEquals(listOf("pool_a_7d", "pool_a_5h", "pool_b_7d", "pool_b_5h"), ui.windows.map { it.id })
        assertEquals(
            listOf("配额池 A · 7天限额", "配额池 A · 5小时限额", "配额池 B · 7天限额", "配额池 B · 5小时限额"),
            ui.windows.map { it.label },
        )
    }

    @Test
    fun legacyThreeBucketAsymmetricSequenceMatchesDesktopPoolAdvancementAndStableIds() {
        // V136-R1-08: When Pool A's 5h bucket was temporarily unavailable in a pre-v1.3.6 collector ([Weekly, Weekly, Five Hour]),
        // Pool B must own [7天, 5小时] (matching desktop _status_board_quota.py) and use stable pool_b_5h notification key.
        val asymmetricThree = UsageSourceSummary(
            source = Source.ANTIGRAVITY,
            quotaKind = "multi_bucket",
            quotaState = "fresh",
            buckets = listOf(
                UsageBucket("weekly_limit_remaining", "Weekly Limit Remaining", "7d", usedPct = 3.0, resetAt = "2026-12-18T06:00:00Z"),
                UsageBucket("weekly_limit_remaining_2", "Weekly Limit Remaining", "7d", usedPct = 15.0, resetAt = "2026-12-18T06:00:00Z"),
                UsageBucket("five_hour_limit_remaining", "Five Hour Limit Remaining", "rolling", usedPct = 82.0, resetAt = "2026-12-13T06:05:00Z"),
            ),
        )

        val ui = deriveQuotaSourceUiModel(asymmetricThree, referenceNow = now, zone = shanghai, today = today)
        assertEquals(2, ui.poolGroups.size)
        assertEquals("配额池 A", ui.poolGroups[0].poolLabel)
        assertTrue(ui.poolGroups[0].isPrimaryPool)
        assertEquals(listOf("7天"), ui.poolGroups[0].windows.map { it.shortLabel })
        assertEquals(listOf(97), ui.poolGroups[0].windows.map { it.remainingPct })

        assertEquals("配额池 B", ui.poolGroups[1].poolLabel)
        assertFalse(ui.poolGroups[1].isPrimaryPool)
        assertEquals(listOf("7天", "5小时"), ui.poolGroups[1].windows.map { it.shortLabel })
        assertEquals(listOf(85, 18), ui.poolGroups[1].windows.map { it.remainingPct })
        assertEquals(listOf("pool_a_7d", "pool_b_7d", "pool_b_5h"), ui.windows.map { it.id })
        assertEquals(
            listOf("配额池 A · 7天限额", "配额池 B · 7天限额", "配额池 B · 5小时限额"),
            ui.windows.map { it.label },
        )

        val store = QuotaLowAlertStore(object : StringStorage {
            private val m = mutableMapOf<String, String>()
            override fun read(key: String): String? = m[key]
            override fun write(changes: Map<String, String?>, durable: Boolean): Boolean {
                changes.forEach { (k, v) -> if (v == null) m.remove(k) else m[k] = v }
                return true
            }
        })
        val firstAlerts = store.publishPending(
            profileScope = "lan-mac", usage = UsageSummary(now.toString(), listOf(asymmetricThree)),
            enabled = true, threshold = QuotaLowAlertThreshold.PCT_20, referenceNow = now, zone = shanghai, today = today,
        ) { true }
        assertEquals(listOf("pool_b_5h"), firstAlerts.map { it.poolKey })

        // Once Pool A's 5h recovers to 4 buckets, Pool B's 5h keeps identical "pool_b_5h" ID so no duplicate alert fires.
        val recoveredFour = asymmetricThree.copy(
            buckets = listOf(
                UsageBucket("weekly_limit_remaining", "Weekly Limit Remaining", "7d", usedPct = 3.0, resetAt = "2026-12-18T06:00:00Z"),
                UsageBucket("five_hour_limit_remaining", "Five Hour Limit Remaining", "rolling", usedPct = 7.0, resetAt = "2026-12-13T07:30:00Z"),
                UsageBucket("weekly_limit_remaining_2", "Weekly Limit Remaining", "7d", usedPct = 15.0, resetAt = "2026-12-18T06:00:00Z"),
                UsageBucket("five_hour_limit_remaining_2", "Five Hour Limit Remaining", "rolling", usedPct = 82.0, resetAt = "2026-12-13T06:05:00Z"),
            ),
        )
        val recoveryAlerts = store.publishPending(
            profileScope = "lan-mac", usage = UsageSummary(now.plusSeconds(30).toString(), listOf(recoveredFour)),
            enabled = true, threshold = QuotaLowAlertThreshold.PCT_20, referenceNow = now.plusSeconds(30), zone = shanghai, today = today,
        ) { true }
        assertTrue(recoveryAlerts.isEmpty())
    }

    @Test
    fun idleFullExplicitSplitBucketShows100PercentWhenFreshWhileLegacyAndResetZeroStayGuarded() {
        val idleFullClaude5h = UsageBucket("claude_5h", "Claude · 5h", "5h", isPrimaryBucket = false, usedPct = 0.0, resetAt = null)
        val freshSource = UsageSourceSummary(
            source = Source.ANTIGRAVITY,
            quotaKind = "multi_bucket",
            quotaState = "fresh",
            buckets = listOf(
                UsageBucket("gemini_7d", "Gemini · 7d", "7d", isPrimaryBucket = true, usedPct = 3.0, resetAt = "2026-12-18T06:00:00Z"),
                UsageBucket("gemini_5h", "Gemini · 5h", "5h", isPrimaryBucket = true, usedPct = 7.0, resetAt = "2026-12-13T07:30:00Z"),
                UsageBucket("claude_7d", "Claude · 7d", "7d", isPrimaryBucket = false, usedPct = 15.0, resetAt = "2026-12-18T06:00:00Z"),
                idleFullClaude5h,
            ),
        )
        val freshUi = deriveQuotaSourceUiModel(freshSource, referenceNow = now, zone = shanghai, today = today)
        val claudeGroup = freshUi.poolGroups.single { it.poolKey == "claude" }
        assertEquals("Claude", claudeGroup.poolLabel)
        assertEquals(listOf(85, 100), claudeGroup.windows.map { it.remainingPct })
        assertEquals(QuotaColorTier.ABUNDANT, claudeGroup.windows[1].colorTier)
        assertNull(freshUi.detailLine)

        // When quota_state is window_reset or stale, a deadline-less 0.0 bucket is still guarded as pending refresh.
        for (nonFresh in listOf("window_reset", "stale")) {
            val guarded = deriveQuotaSourceUiModel(freshSource.copy(quotaState = nonFresh), referenceNow = now, zone = shanghai, today = today)
            val guardedClaude5h = guarded.poolGroups.single { it.poolKey == "claude" }.windows[1]
            assertNull("Expected pending for state=$nonFresh", guardedClaude5h.remainingPct)
            assertEquals(QuotaColorTier.PENDING, guardedClaude5h.colorTier)
        }

        // Legacy un-suffixed zeroed bucket without deadline remains guarded as pending even under fresh state.
        val legacyZero = UsageSourceSummary(
            source = Source.ANTIGRAVITY,
            quotaKind = "multi_bucket",
            quotaState = "fresh",
            buckets = listOf(UsageBucket("old", "Old", "5h", usedPct = 0.0, resetAt = null)),
        )
        val legacyUi = deriveQuotaSourceUiModel(legacyZero, referenceNow = now, zone = shanghai, today = today)
        assertNull(legacyUi.windows.single().remainingPct)
        assertNull(legacyUi.detailLine)

        // Fallback detailLine "窗口待刷新" is retained ONLY when windows list is empty and quotaState == window_reset.
        val emptyReset = UsageSourceSummary(source = Source.KIMI_CODE, quotaKind = "rolling_windows", quotaState = "window_reset")
        val emptyResetUi = deriveQuotaSourceUiModel(emptyReset, referenceNow = now, zone = shanghai, today = today)
        assertTrue(emptyResetUi.windows.isEmpty())
        assertEquals("窗口待刷新", emptyResetUi.detailLine)
        assertTrue(shouldRenderQuotaDetailLine(emptyResetUi))
    }

    @Test
    fun fiveQuotaColorTiersMatchBoundariesAndMeetSoftGlassLightDarkContrastStandards() {
        assertEquals(QuotaColorTier.ABUNDANT, QuotaColorTier.fromRemainingPct(100))
        assertEquals(QuotaColorTier.ABUNDANT, QuotaColorTier.fromRemainingPct(60))
        assertEquals(QuotaColorTier.MODERATE, QuotaColorTier.fromRemainingPct(59))
        assertEquals(QuotaColorTier.MODERATE, QuotaColorTier.fromRemainingPct(26))
        assertEquals(QuotaColorTier.LOW, QuotaColorTier.fromRemainingPct(25))
        assertEquals(QuotaColorTier.LOW, QuotaColorTier.fromRemainingPct(11))
        assertEquals(QuotaColorTier.CRITICAL, QuotaColorTier.fromRemainingPct(10))
        assertEquals(QuotaColorTier.CRITICAL, QuotaColorTier.fromRemainingPct(0))
        assertEquals(QuotaColorTier.PENDING, QuotaColorTier.fromRemainingPct(null))

        for (dark in listOf(false, true)) {
            val colors = if (dark) darkColors else lightColors
            val baseSurface = colors.cardFill.compositeOver(colors.canvasBase)
            val rowSurface = colors.textPrimary.copy(alpha = 0.036f).compositeOver(baseSurface)
            val podSurface = (if (dark) Color.White.copy(alpha = 0.038f) else Color.White.copy(alpha = 0.64f))
                .compositeOver(rowSurface)

            for (tier in QuotaColorTier.entries) {
                val pal = quotaTierPalette(tier, colors, dark)
                val effectiveBg = if (pal.cellSoftBg != Color.Transparent) pal.cellSoftBg.compositeOver(podSurface) else podSurface
                val textRatio = contrastRatio(pal.textColor, effectiveBg)
                assertTrue("Text contrast too low for tier=$tier dark=$dark: $textRatio", textRatio >= 4.5f)
                if (tier != QuotaColorTier.PENDING) {
                    val ringRatio = contrastRatio(pal.ringColor, effectiveBg)
                    assertTrue("Ring contrast too low for tier=$tier dark=$dark: $ringRatio", ringRatio >= 3.0f)
                }
            }
        }
    }

    @Test
    fun pureLocalCreditsSuppressDuplicateExpandedDetailLineWhilePreservingTokensBalancesAndNotices() {
        val wb = deriveQuotaSourceUiModel(
            UsageSourceSummary(source = Source.WORKBUDDY, quotaKind = "local_usage_only", quotaState = "fresh", todayUsedCredits = 153.92, creditsUnit = "Credits"),
            referenceNow = now, zone = shanghai, today = today,
        )
        assertEquals("今日 153.92 Cr", wb.todayBadgeText)
        assertEquals("今日已用 153.92 Credits", wb.detailLine)
        assertFalse("Pure local credits row must suppress duplicate second line in UI", shouldRenderQuotaDetailLine(wb))

        // Token breakdown, currency balances, and auth/stale notices must still render detailLine.
        val tokenLocal = deriveQuotaSourceUiModel(
            UsageSourceSummary(source = Source.KIMI_CODE, quotaKind = "local_usage_only", todayTotalTokens = 420_000L, todayInputTokens = 300_000L, todayOutputTokens = 120_000L),
            referenceNow = now, zone = shanghai, today = today,
        )
        assertTrue(shouldRenderQuotaDetailLine(tokenLocal))

        val cnyBal = deriveQuotaSourceUiModel(
            UsageSourceSummary(source = Source.DEEPSEEK_HARNESS, quotaKind = "balance_only", creditsRemaining = 88.0, creditsUnit = "¥"),
            referenceNow = now, zone = shanghai, today = today,
        )
        assertTrue(shouldRenderQuotaDetailLine(cnyBal))

        val wbProbeErr = deriveQuotaSourceUiModel(
            UsageSourceSummary(source = Source.WORKBUDDY, quotaKind = "local_usage_only", quotaState = "probe_error", todayUsedCredits = 12.0),
            referenceNow = now, zone = shanghai, today = today,
        )
        assertTrue(shouldRenderQuotaDetailLine(wbProbeErr))

        // Codex single-pool rolling windows align matrix columns as 7天 -> 5小时 while flat windows keep [5h, 7d].
        val codex = deriveQuotaSourceUiModel(
            UsageSourceSummary(
                source = Source.CODEX_CLI, quotaKind = "rolling_windows",
                window5hUsedPct = 42.0, window5hResetAt = "2026-12-13T07:00:00Z",
                window7dUsedPct = 9.0, window7dResetAt = "2026-12-19T06:54:00Z",
            ),
            referenceNow = now, zone = shanghai, today = today,
        )
        assertEquals(listOf("5h", "7d"), codex.windows.map { it.id })
        assertEquals(1, codex.poolGroups.size)
        assertNull(codex.poolGroups.single().poolLabel)
        assertEquals(listOf("7天", "5小时"), codex.poolGroups.single().windows.map { it.shortLabel })
        assertEquals(listOf(91, 58), codex.poolGroups.single().windows.map { it.remainingPct })

        // SampleScenarios preview upgrades Antigravity to 2 pools x 2 windows (4 buckets).
        val sampleSnap = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
        val sampleAg = requireNotNull(sampleSnap.usageSummary).sources.first { it.source == Source.ANTIGRAVITY }
        val sampleAgUi = deriveQuotaSourceUiModel(sampleAg, referenceNow = DisplayMapper.instant(sampleSnap.generatedAt), zone = shanghai, today = today)
        assertEquals(2, sampleAgUi.poolGroups.size)
        assertEquals(listOf("Gemini", "Claude/GPT"), sampleAgUi.poolGroups.map { it.poolLabel })
        assertEquals(listOf(2, 2), sampleAgUi.poolGroups.map { it.windows.size })
    }

    @Test
    fun siblingExpiredWindowResetPreservesFullExplicitSplitBucketWithoutResetAt() {
        val summary = UsageSourceSummary(
            source = Source.ANTIGRAVITY,
            quotaKind = "multi_bucket",
            quotaState = "window_reset",
            sourceUpdatedAt = "2026-12-13T03:00:00Z",
            buckets = listOf(
                UsageBucket(bucketId = "gemini_7d", bucketLabel = "Gemini · 7d", windowKind = "7d", isPrimaryBucket = true, usedPct = 0.0, resetAt = null),
                UsageBucket(bucketId = "claude_5h", bucketLabel = "Claude · 5h", windowKind = "5h", usedPct = 60.0, resetAt = "2026-12-13T02:00:00Z"),
            ),
        )
        val ui = deriveQuotaSourceUiModel(summary, referenceNow = now, zone = shanghai, today = today)
        val byId = ui.windows.associateBy { it.id }
        assertEquals(100, byId.getValue("gemini_7d").remainingPct)
        assertNull(byId.getValue("claude_5h").remainingPct)
    }
}
