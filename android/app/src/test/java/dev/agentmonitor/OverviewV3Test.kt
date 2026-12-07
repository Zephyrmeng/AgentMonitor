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
        source: Source = Source.ANTIGRAVITY,
        atSec: Long = 0,
    ) = base.runs.first().copy(
        runId = id,
        source = source,
        projectId = projectId,
        projectName = projectName,
        parentRunId = parent,
        workState = state,
        stateObservedAt = time(atSec),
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
                DeckKpiCell(RunFilter.ENDED, "最近结束", 1, KpiCellTone.NEUTRAL),
            ),
            cells,
        )
        assertEquals(RunFilter.PENDING, activeDeckFilter(RunFilter.PENDING))
        assertEquals(RunFilter.ENDED, activeDeckFilter(RunFilter.ENDED))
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

        // Urgent project with unread failure ("demo_web") automatically ranks ahead of running-only project ("AgentMonitor").
        assertEquals(listOf("demo_web", "AgentMonitor"), sections.map { it.header.title })
        assertEquals(listOf("demo-1", "demo-2"), sections[0].rows.filterIsInstance<ProjectTreeRow.RunItem>().map { it.run.runId })
        assertEquals(listOf("ag-1", "ag-2"), sections[1].rows.filterIsInstance<ProjectTreeRow.RunItem>().map { it.run.runId })
        assertEquals(listOf(0, 1), sections[1].rows.filterIsInstance<ProjectTreeRow.RunItem>().map { it.depth })

        val collapsedId = sections[0].header.projectId
        val collapsedSections = groupProjectTreeSections(buildProjectTree(projects, runsMap, setOf(collapsedId)))
        assertEquals(2, collapsedSections.size)
        assertTrue(collapsedSections[0].header.collapsed)
        assertTrue(collapsedSections[0].rows.isEmpty())
        assertEquals(2, collapsedSections[0].header.totalCount)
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

    @Test
    fun resolveProjectBrandsDeduplicatesCodexVariantsAndHandlesEmptyInput() {
        assertEquals(emptyList<WidgetAgentBrand>(), resolveProjectBrands(emptyList()))
        val members = listOf(
            run("c1", WorkState.RUNNING, source = Source.CODEX_CLI, atSec = -20),
            run("c2", WorkState.RUNNING, source = Source.CODEX_DESKTOP, atSec = -5),
        )
        assertEquals(listOf(WidgetAgentBrand.CODEX), resolveProjectBrands(members))
    }

    @Test
    fun resolveProjectBrandsPrefersActiveRunsOverEndedHistory() {
        val members = listOf(
            run("codex-old", WorkState.COMPLETED, source = Source.CODEX_CLI, atSec = -2),
            run("claude-old", WorkState.TURN_ENDED, source = Source.CLAUDE_CODE, atSec = -1),
            run("ag-live", WorkState.RUNNING, source = Source.ANTIGRAVITY, atSec = -60),
        )
        assertEquals(listOf(WidgetAgentBrand.ANTIGRAVITY), resolveProjectBrands(members))
    }

    @Test
    fun resolveProjectBrandsOrdersActiveBrandsByUrgencyThenObservedTimeWithKnownFirst() {
        val urgent = listOf(
            run("ag-run", WorkState.RUNNING, source = Source.ANTIGRAVITY, atSec = -1),
            run("codex-wait", WorkState.APPROVAL_REQUESTED, source = Source.CODEX_CLI, atSec = -50),
        )
        assertEquals(listOf(WidgetAgentBrand.CODEX, WidgetAgentBrand.ANTIGRAVITY), resolveProjectBrands(urgent))

        val fullPriority = listOf(
            run("ag-run", WorkState.RUNNING, source = Source.ANTIGRAVITY, atSec = -1),
            run("claude-fail", WorkState.FAILED, source = Source.CLAUDE_CODE, atSec = -10),
            run("codex-reply", WorkState.AWAITING_REPLY, source = Source.CODEX_DESKTOP, atSec = -20),
            run("unknown-approve", WorkState.APPROVAL_REQUESTED, source = Source.UNKNOWN, atSec = -30),
        )
        assertEquals(
            listOf(WidgetAgentBrand.CODEX, WidgetAgentBrand.CLAUDE, WidgetAgentBrand.ANTIGRAVITY, WidgetAgentBrand.UNKNOWN),
            resolveProjectBrands(fullPriority),
        )

        val sameTierByRecency = listOf(
            run("ag-earlier", WorkState.RUNNING, source = Source.ANTIGRAVITY, atSec = -40),
            run("claude-latest", WorkState.RUNNING, source = Source.CLAUDE_CODE, atSec = -5),
            run("codex-mid", WorkState.RUNNING, source = Source.CODEX_CLI, atSec = -15),
        )
        assertEquals(
            listOf(WidgetAgentBrand.CLAUDE, WidgetAgentBrand.CODEX, WidgetAgentBrand.ANTIGRAVITY),
            resolveProjectBrands(sameTierByRecency),
        )
        assertEquals(
            listOf(WidgetAgentBrand.UNKNOWN),
            resolveProjectBrands(listOf(run("u1", WorkState.RUNNING, source = Source.UNKNOWN, atSec = -10))),
        )
    }

    @Test
    fun resolveProjectBrandsFallsBackToMostRecentEndedAndPopulatesTreeAndRunCardBrand() {
        val endedMembers = listOf(
            run("ag-oldest", WorkState.COMPLETED, source = Source.ANTIGRAVITY, atSec = -120),
            run("codex-mid", WorkState.TURN_ENDED, source = Source.CODEX_CLI, atSec = -40),
            run("codex-dup", WorkState.CANCELLED, source = Source.CODEX_DESKTOP, atSec = -10),
            run("claude-mid", WorkState.COMPLETED, source = Source.CLAUDE_CODE, atSec = -25),
            run("unknown-newest", WorkState.COMPLETED, source = Source.UNKNOWN, atSec = -1),
        )
        assertEquals(
            listOf(WidgetAgentBrand.CODEX, WidgetAgentBrand.CLAUDE, WidgetAgentBrand.ANTIGRAVITY, WidgetAgentBrand.UNKNOWN),
            resolveProjectBrands(endedMembers),
        )

        val project = MonitorProject("p", emptyList(), listOf(SessionGroup("s", endedMembers.map { it.runId })), "AgentMonitor")
        val runsMap = endedMembers.associateBy { it.runId }
        val tree = buildProjectTree(listOf(project), runsMap, emptySet())
        val header = tree.first() as ProjectTreeRow.ProjectHeader
        assertEquals(
            listOf(WidgetAgentBrand.CODEX, WidgetAgentBrand.CLAUDE, WidgetAgentBrand.ANTIGRAVITY, WidgetAgentBrand.UNKNOWN),
            header.brands,
        )

        val runRow = tree.filterIsInstance<ProjectTreeRow.RunItem>().first { it.run.runId == "codex-mid" }
        val uiModel = buildOverviewRunUiModel(
            row = runRow,
            pending = null,
            dataAsOf = time(0),
            childCount = 0,
            titles = SnapshotTitles(endedMembers, listOf(project)),
            highlight = null,
            today = today,
            zoneId = local,
        )
        assertEquals(WidgetAgentBrand.CODEX, uiModel.brand)
    }

    @Test
    fun newFiveAgentSourcesMapToDisplayNamesProjectBrandsAndRunUiModel() {
        val newMembers = listOf(
            run("wb", WorkState.APPROVAL_REQUESTED, source = Source.WORKBUDDY, atSec = -50),
            run("km", WorkState.FAILED, source = Source.KIMI_CODE, atSec = -40),
            run("zc", WorkState.RUNNING, source = Source.ZCODE, atSec = -30),
            run("qw", WorkState.RUNNING, source = Source.QWEN_CODE, atSec = -20),
            run("qd", WorkState.RUNNING, source = Source.QODER, atSec = -10),
        )
        assertEquals("WorkBuddy", DisplayMapper.source(Source.WORKBUDDY))
        assertEquals("Kimi Code", DisplayMapper.source(Source.KIMI_CODE))
        assertEquals("ZCode", DisplayMapper.source(Source.ZCODE))
        assertEquals("Qwen Code", DisplayMapper.source(Source.QWEN_CODE))
        assertEquals("Qoder", DisplayMapper.source(Source.QODER))
        assertEquals(
            listOf(
                WidgetAgentBrand.WORKBUDDY, WidgetAgentBrand.KIMI_CODE,
                WidgetAgentBrand.QODER, WidgetAgentBrand.QWEN_CODE, WidgetAgentBrand.ZCODE,
            ),
            resolveProjectBrands(newMembers),
        )
        val project = MonitorProject("p", emptyList(), listOf(SessionGroup("s", newMembers.map { it.runId })), "AgentMonitor")
        val tree = buildProjectTree(listOf(project), newMembers.associateBy { it.runId }, emptySet())
        val qwenItem = tree.filterIsInstance<ProjectTreeRow.RunItem>().first { it.run.runId == "qw" }
        val qwenModel = buildOverviewRunUiModel(
            row = qwenItem, pending = null, dataAsOf = time(0), childCount = 0,
            titles = SnapshotTitles(newMembers, listOf(project)), highlight = null, today = today, zoneId = local,
        )
        assertEquals("Qwen Code", qwenModel.sourceLabel)
        assertEquals(WidgetAgentBrand.QWEN_CODE, qwenModel.brand)
        val qoderItem = tree.filterIsInstance<ProjectTreeRow.RunItem>().first { it.run.runId == "qd" }
        val qoderModel = buildOverviewRunUiModel(
            row = qoderItem, pending = null, dataAsOf = time(0), childCount = 0,
            titles = SnapshotTitles(newMembers, listOf(project)), highlight = null, today = today, zoneId = local,
        )
        assertEquals("Qoder", qoderModel.sourceLabel)
        assertEquals(WidgetAgentBrand.QODER, qoderModel.brand)
        assertEquals(WidgetAgentBrand.entries.size, WidgetAgentBrand.entries.map { it.iconRes }.distinct().size)
    }

    @Test
    fun flattenOverviewProjectSegmentsCoversCollapsedEmptySingleAndExpandedPositions() {
        assertEquals(emptyList<OverviewProjectListItem>(), flattenOverviewProjectSegments(emptyList()))
        fun uiRun(id: String): OverviewProjectUiRow.RunCard {
            val row = ProjectTreeRow.RunItem(run(id), isLastChild = true, ancestorGuides = emptyList())
            return OverviewProjectUiRow.RunCard(
                buildOverviewRunUiModel(row, null, time(0), 0, SnapshotTitles(listOf(row.run), emptyList()), null, today, local),
            )
        }
        val emptyHeader = ProjectTreeRow.ProjectHeader("p-empty", 0, 0, 0, 0, collapsed = false, title = "Empty")
        val collapsedHeader = ProjectTreeRow.ProjectHeader("p-col", 2, 1, 0, 0, collapsed = true, title = "Collapsed")
        val singleHeader = ProjectTreeRow.ProjectHeader("p-one", 1, 1, 0, 0, collapsed = false, title = "Single")
        val multiHeader = ProjectTreeRow.ProjectHeader("p-multi", 2, 2, 0, 0, collapsed = false, title = "Multi")
        val groupRow = OverviewProjectUiRow.GroupHeading(ProjectTreeRow.GroupHeader("group/p-multi/t1", "任务组"))
        val segments = flattenOverviewProjectSegments(
            listOf(
                OverviewProjectUiSection(emptyHeader, emptyList()),
                OverviewProjectUiSection(collapsedHeader, listOf(uiRun("hidden-1"), uiRun("hidden-2"))),
                OverviewProjectUiSection(singleHeader, listOf(uiRun("solo-1"))),
                OverviewProjectUiSection(multiHeader, listOf(groupRow, uiRun("m-1"), uiRun("m-2"))),
            ),
        )
        assertEquals(
            listOf(
                "project/p-empty" to (CardSegmentPosition.SINGLE to true),
                "project/p-col" to (CardSegmentPosition.SINGLE to true),
                "project/p-one" to (CardSegmentPosition.TOP to false),
                "run/solo-1" to (CardSegmentPosition.BOTTOM to true),
                "project/p-multi" to (CardSegmentPosition.TOP to false),
                "group/p-multi/t1" to (CardSegmentPosition.MIDDLE to false),
                "run/m-1" to (CardSegmentPosition.MIDDLE to false),
                "run/m-2" to (CardSegmentPosition.BOTTOM to true),
            ),
            segments.map { it.key to (it.position to it.isLastInSection) },
        )
        val solo = segments[3] as OverviewProjectListItem.Run
        assertTrue(solo.isFirstRow && solo.isLastInSection)
        assertEquals("project-run", solo.contentType)
        val group = segments[5] as OverviewProjectListItem.Group
        assertTrue(group.isFirstRow && !group.isLastInSection)
        assertEquals("project-group", group.contentType)
        val midRun = segments[6] as OverviewProjectListItem.Run
        assertFalse(midRun.isFirstRow || midRun.isLastInSection)
    }

    @Test
    fun shouldShowOverviewConnectionCardSuppressesGhostItemWhenConnected() {
        val profile = ConnectionProfile("lan-1", ConnectionMode.LAN, "MacStudio", "https://192.168.1.9:8765/")
        assertFalse(shouldShowOverviewConnectionCard(SampleScenario.NONE, profile, ConnectionPhase.CONNECTED))
        for (phase in ConnectionPhase.entries) {
            assertTrue("null profile must show card in $phase", shouldShowOverviewConnectionCard(SampleScenario.NONE, null, phase))
            assertFalse("sample mode must hide card in $phase", shouldShowOverviewConnectionCard(SampleScenario.RUNNING_ONLY, null, phase))
            assertFalse("sample mode must hide card with profile in $phase", shouldShowOverviewConnectionCard(SampleScenario.RUNNING_AND_PENDING, profile, phase))
            if (phase != ConnectionPhase.CONNECTED) {
                assertTrue("non-connected phase $phase must show card", shouldShowOverviewConnectionCard(SampleScenario.NONE, profile, phase))
            }
        }
    }
}
