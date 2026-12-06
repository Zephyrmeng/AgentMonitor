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

class OverviewV3Test {
    private val base = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
    private val clock = Instant.parse("2026-12-05T11:44:00Z")
    private val local = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 5)

    private fun time(offsetSec: Long) = clock.plusSeconds(offsetSec).toString()

    private fun run(
        id: String,
        state: WorkState = WorkState.RUNNING,
        projectId: String = "p",
        projectName: String? = "AgentMonitor",
        parent: String? = null,
    ) = base.runs.first().copy(
        runId = id,
        projectId = projectId,
        projectName = projectName,
        parentRunId = parent,
        workState = state,
        stateObservedAt = time(0),
    )

    private fun pending(run: MonitorRun, state: WorkState, offsetSec: Long = -42) = PendingItem(
        projectId = run.projectId,
        runId = run.runId,
        sessionId = run.sessionId,
        turnId = run.turnId,
        requestId = "req-${run.runId}",
        workState = state,
        waitingSince = time(offsetSec),
    )

    private fun contrastRatio(foreground: Color, background: Color): Float {
        val fg = foreground.compositeOver(background).luminance()
        val bg = background.luminance()
        return (maxOf(fg, bg) + 0.05f) / (minOf(fg, bg) + 0.05f)
    }

    @Test
    fun deckKpiCellsReflectReconciledCountsAndToggleCleanly() {
        val running = run("r1", WorkState.RUNNING)
        val approval = run("r2", WorkState.APPROVAL_REQUESTED)
        val failed = run("r3", WorkState.FAILED)
        val ended = run("r4", WorkState.COMPLETED)
        val snapshot = base.copy(
            summary = MonitorSummary(pendingAttentionCount = 2, runningCount = 1, failedCount = 1, recentEndedCount = 1, totalRuns = 5),
            runs = listOf(running, approval, failed, ended),
            pendingItems = listOf(pending(approval, WorkState.APPROVAL_REQUESTED)),
        )
        val cells = buildDeckKpiCells(overviewCounts(snapshot))
        assertEquals(
            listOf(
                DeckKpiCell(RunFilter.ALL, "全部", 5, KpiCellTone.NEUTRAL),
                DeckKpiCell(RunFilter.PENDING, "▲ 待处理", 2, KpiCellTone.WARN),
                DeckKpiCell(RunFilter.RUNNING, "● 运行", 1, KpiCellTone.RUN),
                DeckKpiCell(RunFilter.FAILED, "✕ 失败", 1, KpiCellTone.FAIL),
            ),
            cells,
        )
        assertEquals(RunFilter.PENDING, activeDeckFilter(RunFilter.PENDING))
        assertEquals(RunFilter.ALL, activeDeckFilter(RunFilter.ENDED))
        assertEquals(RunFilter.RUNNING, RunFilter.ALL.toggle(RunFilter.RUNNING))
        assertEquals(RunFilter.ALL, RunFilter.RUNNING.toggle(RunFilter.RUNNING))
        assertEquals(RunFilter.ALL, RunFilter.FAILED.toggle(RunFilter.ALL))
    }

    @Test
    fun syncTimeAndOfflineBannerPreserveLastKnownSnapshotTimestamp() {
        val withDataAsOf = base.copy(generatedAt = time(0), dataAsOf = time(-180))
        assertEquals("19:41", commandDeckSyncTime(withDataAsOf, today, local))
        assertEquals("19:44", commandDeckSyncTime(withDataAsOf.copy(dataAsOf = null), today, local))
        assertEquals("—", commandDeckSyncTime(null, today, local))

        assertEquals(
            "○ 中继已断开 · 显示上次快照（截至 19:41）",
            offlineBannerLabel(LinkHealth.RELAY_DISCONNECTED, withDataAsOf, today, local),
        )
        assertEquals(
            "○ 电脑心跳已过期 · 显示上次快照（截至 19:41）",
            offlineBannerLabel(LinkHealth.COLLECTOR_STALE, withDataAsOf, today, local),
        )
        assertEquals(
            "○ 中继已断开 · 显示上次快照（快照 19:44）",
            offlineBannerLabel(LinkHealth.RELAY_DISCONNECTED, withDataAsOf.copy(dataAsOf = null), today, local),
        )
    }

    @Test
    fun attentionStripIsZeroFreeAcrossAllQueueCombinations() {
        val r1 = run("r1", WorkState.APPROVAL_REQUESTED)
        val r2 = run("r2", WorkState.AWAITING_REPLY)
        val r3 = run("r3", WorkState.FAILED)

        val empty = buildAttentionQueue(base.copy(
            summary = MonitorSummary(0, 1, 0, 0, 1),
            runs = listOf(run("ok", WorkState.RUNNING)),
            pendingItems = emptyList(),
        ))
        assertNull(attentionStripText(empty))

        val pendingOnly = buildAttentionQueue(base.copy(
            summary = MonitorSummary(2, 0, 0, 0, 2),
            runs = listOf(r1, r2),
            pendingItems = listOf(pending(r1, WorkState.APPROVAL_REQUESTED), pending(r2, WorkState.AWAITING_REPLY)),
        ))
        assertEquals("▲ 2 项待处理", attentionStripText(pendingOnly))
        assertFalse(attentionStripText(pendingOnly)!!.contains("失败"))

        val failedOnly = buildAttentionQueue(base.copy(
            summary = MonitorSummary(0, 0, 1, 0, 1),
            runs = listOf(r3),
            pendingItems = emptyList(),
        ))
        assertEquals("✕ 1 项失败", attentionStripText(failedOnly))
        assertFalse(attentionStripText(failedOnly)!!.contains("待处理"))

        val both = buildAttentionQueue(base.copy(
            summary = MonitorSummary(2, 0, 1, 0, 3),
            runs = listOf(r1, r2, r3),
            pendingItems = listOf(pending(r1, WorkState.APPROVAL_REQUESTED), pending(r2, WorkState.AWAITING_REPLY)),
        ))
        assertEquals("▲ 2 项待处理 · ✕ 1 项失败", attentionStripText(both))
    }

    @Test
    fun projectMonogramHandlesAsciiShortCjkWhitespaceAndSurrogatePairs() {
        assertEquals("AG", projectMonogram("AgentMonitor"))
        assertEquals("DE", projectMonogram("demo_web"))
        assertEquals("A", projectMonogram("a"))
        assertEquals("AB", projectMonogram("  a b "))
        assertEquals("#", projectMonogram("   "))
        assertEquals("未映", projectMonogram("未映射项目"))
        assertEquals("单", projectMonogram("单"))
        val emojiTitle = "\uD83D\uDE80agent"
        val emojiMonogram = projectMonogram(emojiTitle)
        assertEquals("\uD83D\uDE80A", emojiMonogram)
        assertEquals(2, emojiMonogram.codePointCount(0, emojiMonogram.length))
    }

    @Test
    fun projectSummaryBadgeFollowsFailThenWarnThenRunThenTotalPriority() {
        fun header(total: Int, running: Int, attention: Int, failed: Int) =
            ProjectTreeRow.ProjectHeader("p", total, running, attention, failed, collapsed = false, title = "demo_web")

        assertEquals(ProjectSummaryBadge("✕ 1 失败", SummaryBadgeTone.FAIL), projectSummaryBadge(header(5, 2, 2, 1)))
        assertEquals(ProjectSummaryBadge("▲ 2 待处理", SummaryBadgeTone.WARN), projectSummaryBadge(header(4, 2, 2, 0)))
        assertEquals(ProjectSummaryBadge("● 2 运行", SummaryBadgeTone.RUN), projectSummaryBadge(header(3, 2, 0, 0)))
        assertEquals(ProjectSummaryBadge("3 项", SummaryBadgeTone.NEUTRAL), projectSummaryBadge(header(3, 0, 0, 0)))
    }

    @Test
    fun groupProjectTreeSectionsPreservesUnifiedProjectsAndCollapsedHeaders() {
        val agMain = run("ag-1", WorkState.RUNNING, projectId = "proj-ag", projectName = "AgentMonitor")
        val agChild = run("ag-2", WorkState.COMPLETED, projectId = "proj-ag", projectName = "AgentMonitor", parent = "ag-1")
        val demoWt = run("demo-1", WorkState.RUNNING, projectId = UNMAPPED_PROJECT, projectName = "demo_web")
        val demoMain = run("demo-2", WorkState.FAILED, projectId = UNMAPPED_PROJECT, projectName = "demo_web")
        val projects = listOf(
            MonitorProject("proj-ag", emptyList(), listOf(SessionGroup("s1", listOf("ag-1", "ag-2"))), "AgentMonitor"),
            MonitorProject(UNMAPPED_PROJECT, emptyList(), listOf(SessionGroup("s2", listOf("demo-1", "demo-2"))), null),
        )
        val runsMap = listOf(agMain, agChild, demoWt, demoMain).associateBy { it.runId }
        val expandedRows = buildProjectTree(projects, runsMap, emptySet())
        val sections = groupProjectTreeSections(expandedRows)

        assertEquals(listOf("AgentMonitor", "demo_web"), sections.map { it.header.title })
        assertEquals(listOf("ag-1", "ag-2"), sections[0].rows.filterIsInstance<ProjectTreeRow.RunItem>().map { it.run.runId })
        assertEquals(listOf(0, 1), sections[0].rows.filterIsInstance<ProjectTreeRow.RunItem>().map { it.depth })
        assertEquals(listOf("demo-1", "demo-2"), sections[1].rows.filterIsInstance<ProjectTreeRow.RunItem>().map { it.run.runId })

        val collapsedId = sections[1].header.projectId
        val collapsedSections = groupProjectTreeSections(buildProjectTree(projects, runsMap, setOf(collapsedId)))
        assertEquals(2, collapsedSections.size)
        assertTrue(collapsedSections[1].header.collapsed)
        assertTrue(collapsedSections[1].rows.isEmpty())
        assertEquals(2, collapsedSections[1].header.totalCount)
    }

    @Test
    fun scrollCompactDirectionHandlesThresholdHysteresisIndexCrossAndTopReset() {
        var state = ScrollCompactTracker()

        // Scrolling slightly within top threshold keeps expanded.
        state = updateScrollCompact(state, firstVisibleItemIndex = 0, firstVisibleItemScrollOffset = 20)
        assertFalse(state.compact)

        // Small jitters below hysteresis accumulate without losing baseline.
        state = updateScrollCompact(state, firstVisibleItemIndex = 0, firstVisibleItemScrollOffset = 24)
        assertFalse(state.compact)
        assertEquals(20, state.lastOffset)

        // Crossing compact threshold downward turns compact on.
        state = updateScrollCompact(state, firstVisibleItemIndex = 0, firstVisibleItemScrollOffset = 44)
        assertTrue(state.compact)

        // Small upward jitter (< hysteresis) does not flicker.
        state = updateScrollCompact(state, firstVisibleItemIndex = 0, firstVisibleItemScrollOffset = 40)
        assertTrue(state.compact)

        // Clear upward scroll expands again.
        state = updateScrollCompact(state, firstVisibleItemIndex = 0, firstVisibleItemScrollOffset = 32)
        assertFalse(state.compact)

        // Crossing into item 1 compacts immediately.
        state = updateScrollCompact(state, firstVisibleItemIndex = 1, firstVisibleItemScrollOffset = 0)
        assertTrue(state.compact)

        // Scrolling up across item boundary expands immediately.
        state = updateScrollCompact(state, firstVisibleItemIndex = 0, firstVisibleItemScrollOffset = 120)
        assertFalse(state.compact)

        // Re-compacting inside item 0, then returning near top resets to expanded.
        state = updateScrollCompact(state, firstVisibleItemIndex = 0, firstVisibleItemScrollOffset = 180)
        assertTrue(state.compact)
        state = updateScrollCompact(state, firstVisibleItemIndex = 0, firstVisibleItemScrollOffset = 12)
        assertFalse(state.compact)
    }

    @Test
    fun v3DeckAndSemanticPillsMeetWcagContrastInLightAndDarkModes() {
        for (dark in listOf(false, true)) {
            val colors = if (dark) darkColors else lightColors
            val cardSurface = colors.cardElevatedFill.compositeOver(colors.canvasBase)

            // KPI sliding pill contrast for every semantic tone (tinted & lowFx).
            for (tinted in listOf(false, true)) {
                val sliderBg = kpiSliderFill(dark, tinted).compositeOver(cardSurface)
                for (ink in listOf(colors.textPrimary, colors.textSecondary, colors.attention, colors.running, colors.failed)) {
                    assertTrue(
                        "KPI slider contrast failed (dark=$dark, tinted=$tinted)",
                        contrastRatio(ink, sliderBg) >= 4.5f,
                    )
                }
            }

            // Attention strip, offline banner & project summary pills contrast.
            assertTrue(contrastRatio(colors.attention, colors.attentionSoft.compositeOver(cardSurface)) >= 4.5f)
            assertTrue(contrastRatio(colors.failed, colors.failedSoft.compositeOver(cardSurface)) >= 4.5f)
            assertTrue(contrastRatio(colors.running, colors.runningSoft.compositeOver(cardSurface)) >= 4.5f)
            assertTrue(contrastRatio(colors.ended, colors.endedSoft.compositeOver(cardSurface)) >= 4.5f)
            assertTrue(contrastRatio(colors.textPrimary, colors.staleSoft.compositeOver(cardSurface)) >= 4.5f)
            assertTrue(contrastRatio(colors.accentPrimary, colors.staleSoft.compositeOver(cardSurface)) >= 4.5f)
            assertTrue(contrastRatio(colors.accentPrimary, colors.attentionSoft.compositeOver(cardSurface)) >= 4.5f)
        }
    }

    @Test
    fun overviewActiveComputerChipAndLiveUpdateNoticeStripFollowStrictConditions() {
        val lanProfile = ConnectionProfile("lan-1", ConnectionMode.LAN, "Workstation-Win", "https://192.168.1.20:8765/")
        val remoteProfile = ConnectionProfile("rem-1", ConnectionMode.REMOTE, "relay.example.com", "https://relay.example.com/")
        assertNull(activeComputerChipLabel(null))
        assertEquals("Workstation-Win · 局域网", activeComputerChipLabel(lanProfile))
        assertEquals("relay.example.com · 远程中继", activeComputerChipLabel(remoteProfile))

        val unpromoted = LiveUpdateDiagnostics(apiSupported = true, canPostPromoted = false)
        val promoted = LiveUpdateDiagnostics(apiSupported = true, canPostPromoted = true)
        val unsupported = LiveUpdateDiagnostics(apiSupported = false, canPostPromoted = false)
        val normalSession = LiveUpdateSessionState(LiveUpdateConfig(trigger = LiveUpdateTrigger.ALWAYS), dismissGeneration = 0L)
        val dismissedSession = LiveUpdateSessionState(LiveUpdateConfig(trigger = LiveUpdateTrigger.OFF), dismissGeneration = 1L)

        // Inactive, sample mode, or trigger OFF must never show the strip.
        assertNull(resolveOverviewLiveUpdateNotice(false, SampleScenario.NONE, LiveUpdateTrigger.ALWAYS, unpromoted, dismissedSession))
        assertNull(resolveOverviewLiveUpdateNotice(true, SampleScenario.RUNNING_ONLY, LiveUpdateTrigger.ALWAYS, unpromoted, dismissedSession))
        assertNull(resolveOverviewLiveUpdateNotice(true, SampleScenario.NONE, LiveUpdateTrigger.OFF, unpromoted, dismissedSession))

        // Permission required takes priority when API is supported and promotion is not yet granted.
        assertEquals(
            LiveUpdateNoticeKind.PERMISSION_REQUIRED,
            resolveOverviewLiveUpdateNotice(true, SampleScenario.NONE, LiveUpdateTrigger.ACTIVE_OR_ATTENTION, unpromoted, normalSession),
        )
        // Once promoted permission is granted, normal session shows no strip, while dismissed session offers recovery.
        assertNull(
            resolveOverviewLiveUpdateNotice(true, SampleScenario.NONE, LiveUpdateTrigger.ACTIVE_OR_ATTENTION, promoted, normalSession),
        )
        assertEquals(
            LiveUpdateNoticeKind.DISMISSED_SESSION,
            resolveOverviewLiveUpdateNotice(true, SampleScenario.NONE, LiveUpdateTrigger.ACTIVE_OR_ATTENTION, promoted, dismissedSession),
        )
        // On older Android where promotion API is unsupported, dismissal recovery still works without false permission prompts.
        assertNull(
            resolveOverviewLiveUpdateNotice(true, SampleScenario.NONE, LiveUpdateTrigger.ALWAYS, unsupported, normalSession),
        )
        assertEquals(
            LiveUpdateNoticeKind.DISMISSED_SESSION,
            resolveOverviewLiveUpdateNotice(true, SampleScenario.NONE, LiveUpdateTrigger.ALWAYS, unsupported, dismissedSession),
        )
    }
}
