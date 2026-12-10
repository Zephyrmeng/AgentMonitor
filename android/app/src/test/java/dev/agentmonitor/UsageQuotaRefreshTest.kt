package dev.agentmonitor

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UsageQuotaRefreshTest {
    private val now = Instant.parse("2026-12-07T06:00:00Z")

    @Test
    fun resetWindowKeepsItsRowAndOnlySampledSiblingsContributeToTheChip() {
        val future = now.plusSeconds(3600).toString()
        val observed = UsageSourceSummary(source = Source.CODEX_CLI, quotaState = "window_reset",
            window5hUsedPct = 95.0, window5hResetAt = now.toString(), todayTotalTokens = 4200)
        val legacy = observed.copy(window5hUsedPct = 0.0, window5hResetAt = null)
        for (source in listOf(observed, legacy)) {
            val expired = deriveQuotaSourceUiModel(source, now)
            assertNull(expired.windows.single().remainingPct)
            assertEquals("待刷新", expired.windows.single().metaText)
            assertNull(expired.primaryRemainingPct)
            assertFalse(expired.showProgressBar)
            assertEquals("待刷新", expired.compactChipText)

            val mixed = deriveQuotaSourceUiModel(source.copy(window7dUsedPct = 40.0, window7dResetAt = future), now)
            assertEquals(listOf(null, 60), mixed.windows.map { it.remainingPct })
            assertEquals("待刷新", mixed.windows.first().metaText)
            assertTrue(mixed.windows.last().metaText.startsWith("剩 60%"))
            assertEquals("60%", mixed.compactChipText)
        }
        val restored = deriveQuotaSourceUiModel(legacy.copy(quotaState = "stale"), now)
        assertNull(restored.primaryRemainingPct)
        assertEquals("缓存·待刷新", restored.compactChipText)
        val sampled = deriveQuotaSourceUiModel(legacy.copy(quotaState = "fresh"), now)
        assertEquals("100%", sampled.compactChipText)
    }

    @Test
    fun creditsResetAndCompactSourceWarningsSurviveCachedValues() {
        val credits = UsageSourceSummary(source = Source.QODER, quotaKind = "credits_pool",
            creditsRemaining = 5.0, creditsTotal = 100.0)
        for (source in listOf(
            credits.copy(cycleResetAt = now.toString()),
            credits.copy(quotaState = "window_reset", cycleUsedPct = 0.0, creditsRemaining = 100.0),
            credits.copy(quotaState = "window_reset", creditsRemaining = 100.0),
            credits.copy(quotaState = "window_reset", cycleResetAt = now.plusSeconds(3600).toString()),
        )) {
            val ui = deriveQuotaSourceUiModel(source, now)
            assertNull(ui.primaryRemainingPct)
            assertNull(ui.windows.single().remainingPct)
            assertEquals("待刷新", ui.windows.single().metaText)
            assertEquals("待刷新", ui.compactChipText)
        }
        val partial = credits.copy(creditsTotal = null, cycleResetAt = now.toString())
        val usage = UsageSummary(now.minusSeconds(1).toString(), listOf(partial))
        assertEquals(now, usage.nextQuotaResetAfter(now.minusSeconds(1)))
        assertEquals("5Cr", deriveQuotaSourceUiModel(partial, now.minusSeconds(1)).compactChipText)
        assertNull(usage.nextQuotaResetAfter(now))
        for (item in listOf(partial, partial.copy(cycleResetAt = null, quotaState = "window_reset"))) {
            val ui = deriveQuotaSourceUiModel(item, now)
            assertEquals("待刷新", ui.compactChipText)
            assertEquals("待刷新", ui.windows.single().metaText)
            assertFalse(ui.detailLine.orEmpty().contains("5"))
        }
        val rolling = UsageSourceSummary(source = Source.KIMI_CODE, window5hUsedPct = 28.0)
        for ((state, label) in mapOf("stale" to "旧 72%", "probe_error" to "查询失败", "auth_expired" to "登录过期")) {
            assertEquals(label, deriveQuotaSourceUiModel(rolling.copy(quotaState = state), now).compactChipText)
        }
    }

    @Test
    fun legacyFreshAntigravityDeadlineLessZeroIsPendingAlongsideValidZeroAndNonzeroBuckets() {
        val missing = UsageBucket("old", "Old", "5h", usedPct = 0.0, resetAt = null)
        val fresh = UsageSourceSummary(source = Source.ANTIGRAVITY, quotaKind = "multi_bucket",
            quotaState = "fresh", buckets = listOf(missing))
        val ui = deriveQuotaSourceUiModel(fresh, now)
        assertEquals("待刷新", ui.compactChipText)
        assertFalse(ui.showProgressBar)
        val pending = ui.windows.single()
        assertEquals("待刷新", pending.metaText)
        assertNull(pending.remainingPct)
        assertNull(pending.severity)
        assertEquals(0f, pending.progressFraction)
        val siblings = listOf(missing, missing.copy(bucketId = "sampled", usedPct = 35.0),
            missing.copy(bucketId = "timed", resetAt = now.plusSeconds(60).toString()))
        val mixed = deriveQuotaSourceUiModel(fresh.copy(buckets = siblings), now)
        assertEquals("65%", mixed.compactChipText)
        assertEquals(mapOf("old" to null, "sampled" to 65, "timed" to 100), mixed.windows.associate { it.id to it.remainingPct })
    }

    @Test
    fun probeFailureSuppressesLegacyFullCreditsAndObservedRollingBarsInBothViews() {
        val full = UsageSourceSummary(source = Source.QODER, quotaKind = "credits_pool",
            quotaState = "probe_error", creditsRemaining = 100.0, creditsTotal = 100.0)
        val rolling = UsageSourceSummary(source = Source.KIMI_CODE, quotaState = "probe_error",
            window5hUsedPct = 28.0, window5hResetAt = now.plusSeconds(100).toString())
        val withBuckets = full.copy(source = Source.ANTIGRAVITY, quotaKind = "multi_bucket",
            buckets = listOf(UsageBucket("old", "Old", "5h", usedPct = 0.0)))
        for (source in listOf(full, full.copy(cycleUsedPct = 0.0), rolling, withBuckets)) {
            val ui = deriveQuotaSourceUiModel(source, now)
            assertEquals("查询失败", ui.compactChipText)
            assertEquals(QuotaStateBadge.PROBE_ERROR, ui.stateBadge)
            assertNull(ui.primaryRemainingPct)
            assertFalse(ui.showProgressBar)
            val row = ui.windows.single()
            assertEquals("查询失败", row.metaText)
            assertNull(row.remainingPct)
            assertNull(row.severity)
            assertEquals(0f, row.progressFraction)
            assertFalse(ui.detailLine.orEmpty().contains("100"))
        }
    }

    @Test
    fun expiredBucketDoesNotHideTheRemainingSibling() {
        val fresh = UsageBucket("active", "Active", "7d", usedPct = 40.0, resetAt = now.plusSeconds(60).toString())
        val old = UsageBucket("old", "Old", "5h", usedPct = 97.0, resetAt = now.toString())
        for (expired in listOf(old, old.copy(usedPct = 0.0, resetAt = null))) {
            val item = UsageSourceSummary(source = Source.ANTIGRAVITY, quotaKind = "multi_bucket",
                quotaState = "window_reset", buckets = listOf(expired, fresh))
            val ui = deriveQuotaSourceUiModel(item, now)
            assertEquals("待刷新", ui.windows.single { it.id == "old" }.metaText)
            assertEquals(60, ui.windows.single { it.id == "active" }.remainingPct)
            assertEquals("60%", ui.compactChipText)
        }
    }
}
