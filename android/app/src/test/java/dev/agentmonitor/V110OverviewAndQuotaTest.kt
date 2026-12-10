package dev.agentmonitor

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class V110OverviewAndQuotaTest {
    private val base = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
    private val zone = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 8)
    private val now = Instant.parse("2026-12-07T19:00:00Z") // 2026-12-08 03:00 CST

    private fun time(offsetSec: Long): String = now.plusSeconds(offsetSec).toString()

    private fun testRun(
        id: String,
        projectId: String,
        projectName: String,
        state: WorkState,
        atSec: Long = 0L,
        acked: Boolean = false,
        worktreeId: String? = null,
    ): MonitorRun = base.runs.first().copy(
        runId = id,
        projectId = projectId,
        projectName = projectName,
        parentRunId = null,
        workState = state,
        stateObservedAt = time(atSec),
        failureAcknowledged = acked,
        worktreeId = worktreeId,
    )

    private class InMemoryStringStorage : StringStorage {
        private val map = mutableMapOf<String, String>()
        override fun read(key: String): String? = map[key]
        override fun write(changes: Map<String, String?>, durable: Boolean): Boolean {
            for ((k, v) in changes) {
                if (v == null) map.remove(k) else map[k] = v
            }
            return true
        }
    }

    private class InMemoryAppearanceStore : AppearanceKeyValueStore {
        private val map = mutableMapOf<String, String>()
        override fun read(key: String): String? = map[key]
        override fun write(key: String, value: String) {
            map[key] = value
        }
    }

    @Test
    fun projectTreeSortsByUrgencyThenRecencyThenNameAndHonorsReadingAnchorStability() {
        val archiveNew = testRun("r-arch", "p-arch", "Alpha-Archive", WorkState.COMPLETED, atSec = 100)
        val ackedFail = testRun("r-ack", "p-ack", "Beta-Acked", WorkState.FAILED, atSec = 120, acked = true)
        val runOld = testRun("r-old", "p-rold", "Core-Old", WorkState.RUNNING, atSec = 10)
        val runNew = testRun("r-new", "p-rnew", "Zeta-New", WorkState.RUNNING, atSec = 60)
        val urgentApproval = testRun("r-urg", "p-urg", "Omega-Urgent", WorkState.APPROVAL_REQUESTED, atSec = -30)

        val projects = listOf(
            MonitorProject("p-arch", emptyList(), listOf(SessionGroup("s1", listOf("r-arch"))), "Alpha-Archive"),
            MonitorProject("p-ack", emptyList(), listOf(SessionGroup("s2", listOf("r-ack"))), "Beta-Acked"),
            MonitorProject("p-rold", emptyList(), listOf(SessionGroup("s3", listOf("r-old"))), "Core-Old"),
            MonitorProject("p-rnew", emptyList(), listOf(SessionGroup("s4", listOf("r-new"))), "Zeta-New"),
            MonitorProject("p-urg", emptyList(), listOf(SessionGroup("s5", listOf("r-urg"))), "Omega-Urgent"),
        )
        val runsMap = listOf(archiveNew, ackedFail, runOld, runNew, urgentApproval).associateBy { it.runId }

        val defaultHeaders = buildProjectTree(projects, runsMap, emptySet())
            .filterIsInstance<ProjectTreeRow.ProjectHeader>()
            .map { it.title }
        assertEquals(
            listOf("Omega-Urgent", "Zeta-New", "Core-Old", "Beta-Acked", "Alpha-Archive"),
            defaultHeaders,
        )

        // When scrolled and anchored via ReadingAnchorList, readingOrder retains existing on-screen slot stability.
        val anchoredOrder = listOf(
            "project/p-arch", "run/r-arch",
            "project/p-rold", "run/r-old",
            "project/p-urg", "run/r-urg",
        ).withIndex().associate { it.value to it.index }
        val anchoredHeaders = buildProjectTree(projects, runsMap, emptySet(), readingOrder = anchoredOrder)
            .filterIsInstance<ProjectTreeRow.ProjectHeader>()
            .map { it.projectId }
        assertEquals(listOf("p-arch", "p-rold", "p-urg"), anchoredHeaders)
    }

    @Test
    fun hyphenatedProjectTitlesInsertSoftBreakPointsWithoutPollutingVisualTitleKey() {
        val formatted = formatBreakableProjectTitle("Payment-Core-Rust-Microservices")
        assertEquals("Payment-\u200BCore-\u200BRust-\u200BMicroservices", formatted)
        assertEquals("Payment-Core-Rust-Microservices", visualTitleKey(formatted))

        val pathFormatted = formatBreakableProjectTitle("/Users/dev/worktrees/AgentMonitor-Release_v1")
        assertTrue(pathFormatted.contains("AgentMonitor-\u200BRelease_\u200Bv1"))
        assertEquals("/Users/dev/worktrees/AgentMonitor-Release_v1", visualTitleKey(pathFormatted))
    }

    @Test
    fun deckKpiRailIncludesRecentEndedAndAdaptsAcrossStandardAndLargeFontScales() {
        assertEquals(
            listOf(RunFilter.ALL, RunFilter.PENDING, RunFilter.RUNNING, RunFilter.FAILED, RunFilter.ENDED),
            DECK_KPI_FILTERS,
        )
        val endedRun = testRun("r-end", "p1", "AgentMonitor", WorkState.TURN_ENDED, atSec = -30)
        val cancelledRun = testRun("r-cancel", "p1", "AgentMonitor", WorkState.CANCELLED, atSec = -60)
        val ackedFailedRun = testRun("r-acked", "p1", "AgentMonitor", WorkState.FAILED, atSec = -90, acked = true)
        val runningRun = testRun("r-run", "p1", "AgentMonitor", WorkState.RUNNING, atSec = -10)
        val snap = base.copy(
            generatedAt = time(0),
            summary = MonitorSummary(0, 1, 0, 3, 4),
            runs = listOf(endedRun, cancelledRun, ackedFailedRun, runningRun),
            pendingItems = emptyList(),
        )

        val endedVisible = RunFilter.ENDED.visibleRuns(snap)
        assertEquals(setOf("r-end", "r-cancel", "r-acked"), endedVisible.keys)
        val cells = buildDeckKpiCells(overviewCounts(snap))
        assertEquals(5, cells.size)
        assertEquals(DeckKpiCell(RunFilter.ENDED, "最近结束", 3, KpiCellTone.NEUTRAL), cells.last())
        assertEquals(RunFilter.ENDED, activeDeckFilter(RunFilter.ENDED))

        // Standard font scale (1.0f) on 356dp rail fits all 5 items in 1 row with natural-proportional allocation.
        val naturalPx = intArrayOf(44, 66, 52, 52, 66) // total 280px + 4*2px = 288px <= 350px
        assertFalse(shouldUseMultiRowKpiRail(356f, 1.0f, naturalPx, gapPx = 2, innerMaxWidthPx = 350))
        assertEquals(1, capsuleRows(DECK_KPI_FILTERS, twoColumns = false).size)
        val allocated = allocateKpiRowSlotWidths(naturalPx, slotSpacePx = 342)
        assertEquals(342, allocated.sum())
        for (i in naturalPx.indices) {
            assertTrue("Slot $i allocated=${allocated[i]} < natural=${naturalPx[i]}", allocated[i] >= naturalPx[i])
        }

        // Large font scale (1.25f) or narrow width automatically switches to 3 + 2 two-row grid without truncation.
        assertTrue(shouldUseMultiRowKpiRail(356f, 1.25f, naturalPx, gapPx = 2, innerMaxWidthPx = 350))
        assertTrue(shouldUseMultiRowKpiRail(296f, 1.0f, naturalPx, gapPx = 2, innerMaxWidthPx = 290))
        val multiRows = capsuleRows(DECK_KPI_FILTERS, twoColumns = true)
        assertEquals(listOf(3, 2), multiRows.map { it.size })
    }

    @Test
    fun hostQuickSwitcherAndWidgetCompactHostNameBustRenderFingerprintOnSwitch() {
        val mac1 = ConnectionProfile("p-lan", ConnectionMode.LAN, "MacBook.local", "https://192.168.1.10:8765/")
        val mac2 = ConnectionProfile("p-rem", ConnectionMode.REMOTE, "Studio-Office (M3)", "https://relay.example.com/")
        val profiles = ConnectionProfiles(profiles = listOf(mac2, mac1), activeProfileId = "p-lan")

        val switcherItems = buildHostQuickSwitcherItems(profiles, ConnectionPhase.CONNECTED, LinkHealth.ONLINE)
        assertEquals(listOf("p-lan", "p-rem"), switcherItems.map { it.profileId })
        assertTrue(switcherItems[0].isActive)
        assertEquals("局域网", switcherItems[0].modeLabel)
        assertEquals("在线", switcherItems[0].statusText)
        assertFalse(switcherItems[1].isActive)
        assertEquals("远程中继", switcherItems[1].modeLabel)
        assertEquals("点击切换", switcherItems[1].statusText)

        // Widget compact host name rules: strips .local & parentheticals, falls back to "电脑在线" on single generic/endpoint name.
        val host1 = resolveWidgetHostShortName(mac1.displayName, mac1.endpoint, profileCount = 2)
        val host2 = resolveWidgetHostShortName(mac2.displayName, mac2.endpoint, profileCount = 2)
        assertEquals("MacBook", host1)
        assertEquals("Studio-Of…", host2)
        assertEquals("MacBook · 在线", widgetHealth(LinkHealth.ONLINE, sample = false, hostShortName = host1))
        assertEquals("○ MacBook · 过期", widgetHealth(LinkHealth.COLLECTOR_STALE, sample = false, hostShortName = host1))

        assertNull(resolveWidgetHostShortName(null, null, profileCount = 1))
        assertNull(resolveWidgetHostShortName("我的电脑", "https://192.168.1.10:8765/", profileCount = 1))
        assertNull(resolveWidgetHostShortName("relay.example.com", "https://relay.example.com/", profileCount = 1))
        assertEquals("电脑在线", widgetHealth(LinkHealth.ONLINE, sample = false, hostShortName = null))

        // Render fingerprint & immediate widget flush MUST detect host change even if snapshot payload is identical.
        val cache = WidgetRenderFingerprintStore()
        val env = WidgetEnvironmentStamp(nightModeBits = 0x10, fontScaleBits = 1f.toRawBits(), densityBits = 3f.toRawBits())
        val fpHost1 = StampedWidgetFingerprint(state = "same-board-state", env = env, hostShortName = host1)
        val fpHost2 = StampedWidgetFingerprint(state = "same-board-state", env = env, hostShortName = host2)
        cache.record(appWidgetId = 7, format = WidgetFormat.COMPACT, fingerprint = fpHost1)
        assertTrue(cache.shouldSkip(7, WidgetFormat.COMPACT, fpHost1, force = false))
        assertFalse("Switching computer must bust widget render cache", cache.shouldSkip(7, WidgetFormat.COMPACT, fpHost2, force = false))

        val proj1 = buildWidgetProjection(base, TransportState.CONNECTED, zone, today, hostShortName = host1)
        val proj2 = buildWidgetProjection(base, TransportState.CONNECTED, zone, today, hostShortName = host2)
        assertTrue(shouldFlushWidgetImmediately(proj1, proj2))
    }

    @Test
    fun allSubPoolLowestRemainingSurfacesAntigravityClaudePoolAndRendersClearStateBadges() {
        // Antigravity has Gemini 100% remaining (0% used) and Claude/GPT 22% remaining (78% used) amidst 5 other healthy agents.
        // Antigravity MUST bubble to index 0 with "▲剩22%" instead of being buried in +N behind 100% Gemini!
        val usage = UsageSummary(
            capturedAt = time(0),
            sources = listOf(
                UsageSourceSummary(source = Source.CODEX_CLI, window5hUsedPct = 20.0, window7dUsedPct = 30.0), // 70% rem
                UsageSourceSummary(source = Source.CLAUDE_CODE, window5hUsedPct = 35.0), // 65% rem
                UsageSourceSummary(source = Source.QODER, quotaKind = "credits_pool", creditsRemaining = 1600.0, creditsTotal = 2000.0), // 80%
                UsageSourceSummary(source = Source.KIMI_CODE, quotaState = "stale", window5hUsedPct = 10.0), // 90% cached
                UsageSourceSummary(source = Source.ZCODE, quotaState = "probe_error"),
                UsageSourceSummary(
                    source = Source.ANTIGRAVITY,
                    quotaKind = "multi_bucket",
                    quotaState = "fresh",
                    buckets = listOf(
                        UsageBucket("gemini", "Gemini", "5h", isPrimaryBucket = true, usedPct = 0.0), // 100% rem
                        UsageBucket("claude_gpt", "Claude/GPT", "5h", isPrimaryBucket = false, usedPct = 78.0), // 22% rem
                    ),
                ),
            ),
        )
        val dock = buildOverviewQuotaDockUiModel(usage, referenceNow = now, zone = zone, today = today)
        assertEquals("Antigravity", dock.items.first().displayName)
        assertEquals(22, dock.items.first().primaryRemainingPct)
        assertEquals("▲剩22%", dock.items.first().compactChipText)

        val kimiItem = dock.items.first { it.source == Source.KIMI_CODE }
        assertEquals(QuotaStateBadge.CACHED, kimiItem.stateBadge)
        assertEquals("缓存", kimiItem.stateBadge?.label)

        val zcodeItem = dock.items.first { it.source == Source.ZCODE }
        assertEquals(QuotaStateBadge.PROBE_ERROR, zcodeItem.stateBadge)
        assertEquals("查询失败", zcodeItem.compactChipText)

        val critical9 = deriveQuotaSourceUiModel(
            UsageSourceSummary(source = Source.CLAUDE_CODE, window5hUsedPct = 91.0),
            referenceNow = now, zone = zone, today = today,
        )
        assertEquals("!剩9%", critical9.compactChipText)
        assertFalse(critical9.compactChipText.contains("✕"))
        assertEquals("! 剩 9%", critical9.windows.single().metaText)
    }

    @Test
    fun optInQuotaLowAlertDefaultsOffDeduplicatesPerResetWindowAndResetsOnRecoveryOrNewCycle() {
        val prefStore = AppearancePreferences(InMemoryAppearanceStore())
        assertFalse("Quota low alert must be opt-in (default false)", prefStore.quotaLowAlertEnabled)
        assertEquals(QuotaLowAlertThreshold.PCT_20, prefStore.quotaLowAlertThreshold)

        val storage = InMemoryStringStorage()
        val store = QuotaLowAlertStore(storage)
        val resetT1 = time(3600)
        val resetT2 = time(18_000)

        fun usageWithAg(claudeUsedPct: Double, resetAt: String? = resetT1, state: String = "fresh") = UsageSummary(
            capturedAt = time(0),
            sources = listOf(
                UsageSourceSummary(
                    source = Source.ANTIGRAVITY,
                    quotaKind = "multi_bucket",
                    quotaState = state,
                    buckets = listOf(
                        UsageBucket("gemini", "Gemini", "5h", isPrimaryBucket = true, usedPct = 5.0, resetAt = resetAt),
                        UsageBucket("claude_gpt", "Claude/GPT", "5h", isPrimaryBucket = false, usedPct = claudeUsedPct, resetAt = resetAt),
                    ),
                ),
                UsageSourceSummary(source = Source.WORKBUDDY, quotaKind = "local_usage_only", todayUsedCredits = 5.0),
            ),
        )

        // 1. Disabled -> never alerts even at 12% remaining.
        assertTrue(store.publishPending("auth:mac1", usageWithAg(88.0), enabled = false, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }.isEmpty())

        // 2. Stale / probe_error / auth_expired -> never triggers false low-quota notifications.
        for (badState in listOf("stale", "auth_expired", "probe_error")) {
            assertTrue(store.publishPending("auth:mac1", usageWithAg(88.0, state = badState), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }.isEmpty())
        }

        // 3. Enabled at 20% threshold, Claude/GPT drops to 18% remaining (82% used) -> alerts once.
        val first = store.publishPending("auth:mac1", usageWithAg(82.0), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }
        assertEquals(1, first.size)
        assertEquals("claude_gpt", first.single().poolKey)
        assertEquals(18, first.single().remainingPct)

        // 4. Same reset window T1 at 18% and 12% -> deduplicated (0 alerts), survives store reload from persistence.
        assertTrue(store.publishPending("auth:mac1", usageWithAg(88.0), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }.isEmpty())
        val reloadedStore = QuotaLowAlertStore(storage)
        assertTrue(reloadedStore.publishPending("auth:mac1", usageWithAg(88.0), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }.isEmpty())

        // 5. Different computer profileScope ("auth:mac2") is isolated and alerts independently.
        assertEquals(1, reloadedStore.publishPending("auth:mac2", usageWithAg(82.0), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }.size)

        // 6. Small bounce to 23% (< 20% + 5% = 25% hysteresis) then back to 19% in same window T1 -> still suppressed.
        assertTrue(reloadedStore.publishPending("auth:mac1", usageWithAg(77.0), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }.isEmpty())
        assertTrue(reloadedStore.publishPending("auth:mac1", usageWithAg(81.0), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }.isEmpty())

        // 7. Recovery >= 25% (threshold + 5%) resets lock -> subsequent drop to 19% alerts again.
        assertTrue(reloadedStore.publishPending("auth:mac1", usageWithAg(75.0), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }.isEmpty())
        assertEquals(1, reloadedStore.publishPending("auth:mac1", usageWithAg(81.0), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }.size)

        // 8. Window rotates to T2 while still at 17% remaining -> new reset window alerts once.
        val newWindowAlert = reloadedStore.publishPending("auth:mac1", usageWithAg(83.0, resetAt = resetT2), enabled = true, QuotaLowAlertThreshold.PCT_20, now, zone, today) { true }
        assertEquals(1, newWindowAlert.size)
        assertEquals(resetT2, newWindowAlert.single().resetAtKey)
    }

    @Test
    fun failedQuotaPostsRemainRetryableAcrossRestartsAndOnlySuccessLocksTheWindow() {
        val storage = InMemoryStringStorage()
        val source = UsageSourceSummary(source = Source.CODEX_CLI, window5hUsedPct = 90.0,
            window5hResetAt = time(3600), window7dUsedPct = 82.0, window7dResetAt = time(7200))
        fun post(item: UsageSourceSummary, send: (QuotaLowAlertCandidate) -> Boolean) =
            QuotaLowAlertStore(storage).publishPending("profile-A", UsageSummary(time(0), listOf(item)), true,
                QuotaLowAlertThreshold.PCT_20, now, zone, today, send)

        val attempts = mutableListOf<String>()
        val first = post(source) { attempts += it.poolKey; it.poolKey == "7d" }
        assertEquals(listOf("5h", "7d"), attempts)
        assertEquals(listOf("7d"), first.map { it.poolKey })
        assertEquals(setOf("profile-A|${Source.CODEX_CLI.wireName}|7d"), QuotaLowAlertStore(storage).snapshotRecords().keys)
        assertTrue(post(source) { throw SecurityException("permission revoked") }.isEmpty())
        val retried = post(source) { true }
        assertEquals(listOf("5h"), retried.map { it.poolKey })
        assertEquals(2, QuotaLowAlertStore(storage).snapshotRecords().size)
        assertTrue(post(source) { throw AssertionError("duplicate post") }.isEmpty())

        val low = source.copy(window7dUsedPct = null, window7dResetAt = null)
        for (expired in listOf(low.copy(window5hResetAt = time(0)),
            low.copy(window5hResetAt = time(-1), quotaState = "window_reset"),
            low.copy(window5hResetAt = null, window5hUsedPct = 0.0, quotaState = "window_reset"))) {
            assertTrue(post(expired) { throw AssertionError("expired quota was offered for sending") }.isEmpty())
        }
    }

    @Test
    fun remotePairingHidesLanSelectionStepAndDetailPreservesFullWorktreePath() {
        val remoteParsed = PairingUriParser.parse("agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=tok_abc123456789&label=Studio")
        val remoteDraft = (remoteParsed as PairingParseResult.Success).draft
        assertTrue(remoteDraft is PairingDraft.Remote)

        assertFalse(shouldShowLanSelectionStep(needsSystemSelection = true, draft = remoteDraft))
        assertFalse(shouldShowLegacyLanDisclosure(needsSystemSelection = false, draft = remoteDraft))
        assertTrue(shouldShowLanSelectionStep(needsSystemSelection = true, draft = null))
        assertTrue(shouldShowLegacyLanDisclosure(needsSystemSelection = false, draft = null))

        val longPath = "/Users/zephyr/Documents/Dev/worktrees/Payment-Core-Rust-Microservices-wt2"
        val runWithWt = testRun("r-wt", "p1", "Payment-Core", WorkState.RUNNING, worktreeId = longPath)
        assertEquals(longPath, detailFullWorktreeDisplay(runWithWt))
        assertEquals("主仓库根目录", detailFullWorktreeDisplay(runWithWt.copy(worktreeId = null)))
    }

    @Test
    fun manualRetrySignalNeverPoisonsColdServiceStartDrainsStaleUnitsAndResetsBackoff() {
        val channel = kotlinx.coroutines.channels.Channel<Unit>(kotlinx.coroutines.channels.Channel.CONFLATED)

        // When service is stopped (active = false, e.g. STOPPED_TIMEOUT), manual retry must NOT enqueue a residual Unit
        // that would cancel the upcoming fresh RelayStreamClient's first connectOnce().
        assertFalse(tryEnqueueManualRetrySignal(monitoringActive = false, signal = channel))
        assertTrue(channel.tryReceive().isFailure)

        // When service is active (active = true), manual retry enqueues a conflated wakeup signal.
        assertTrue(tryEnqueueManualRetrySignal(monitoringActive = true, signal = channel))
        assertTrue(channel.tryReceive().isSuccess)
        assertTrue(channel.tryReceive().isFailure)

        // Startup drain clears any pre-existing signal before the connection loop begins.
        assertTrue(tryEnqueueManualRetrySignal(monitoringActive = true, signal = channel))
        drainManualRetryChannel(channel)
        assertTrue(channel.tryReceive().isFailure)

        // Backoff doubles up to 30s on timeout, and resets immediately to 1s when woken early by manual retry / network change.
        assertEquals(2_000L, nextReconnectWaitMillis(1_000L, interruptedEarly = false))
        assertEquals(16_000L, nextReconnectWaitMillis(8_000L, interruptedEarly = false))
        assertEquals(30_000L, nextReconnectWaitMillis(16_000L, interruptedEarly = false))
        assertEquals(1_000L, nextReconnectWaitMillis(16_000L, interruptedEarly = true))
        assertEquals(1_000L, nextReconnectWaitMillis(30_000L, interruptedEarly = true))
        assertEquals("1.3.3", BuildConfig.VERSION_NAME)
        assertEquals(29, BuildConfig.VERSION_CODE)
    }
}
