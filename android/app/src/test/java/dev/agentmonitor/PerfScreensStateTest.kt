package dev.agentmonitor

import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.snapshots.Snapshot
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class PerfScreensStateTest {
    private val base = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
    private val clock = Instant.parse("2026-12-05T11:44:00Z")
    private val zone = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 5)

    private fun time(offsetSec: Long) = clock.plusSeconds(offsetSec).toString()

    private fun sampleRun(
        id: String,
        projectId: String,
        projectName: String,
        state: WorkState = WorkState.RUNNING,
        title: String = "任务 $id",
        activity: ActivityKind? = null,
        activityDetail: String? = null,
        worktreeId: String? = null,
        parentRunId: String? = null,
        error: ToolError? = null,
    ) = base.runs.first().copy(
        runId = id,
        projectId = projectId,
        projectName = projectName,
        workState = state,
        runTitle = title,
        taskId = null,
        taskIdConfirmed = false,
        taskTitle = null,
        worktreeId = worktreeId,
        parentRunId = parentRunId,
        activity = activity,
        activityDetail = activityDetail,
        lastToolError = error,
        stateObservedAt = time(-60),
    )

    @Test
    fun compactNavStateUpdatesCleanlyAndOnlyInvalidatesObserversWhenValueChanges() {
        val state = CompactNavState()
        assertFalse(state.compact)

        var invalidations = 0
        val observer = Snapshot.registerApplyObserver { changed, _ ->
            if (changed.isNotEmpty()) invalidations++
        }
        try {
            // Updating to the same value is a no-op and writes no snapshot state.
            Snapshot.withMutableSnapshot { state.update(false) }
            assertEquals(0, invalidations)

            Snapshot.withMutableSnapshot { state.update(true) }
            assertTrue(state.compact)
            assertEquals(1, invalidations)

            Snapshot.withMutableSnapshot { state.update(true) }
            assertEquals(1, invalidations)

            Snapshot.withMutableSnapshot { state.reset() }
            assertFalse(state.compact)
            assertEquals(2, invalidations)

            Snapshot.withMutableSnapshot { state.reset() }
            assertEquals(2, invalidations)
        } finally {
            observer.dispose()
        }
    }

    @Test
    fun overviewProjectionKeepsUnchangedRunsAndProjectsStructurallyEqual() {
        val r1 = sampleRun("r1", "p-a", "Alpha", WorkState.RUNNING, title = "Alpha 主任务", activity = ActivityKind.EDITING, activityDetail = "MainActivity.kt")
        val r2 = sampleRun("r2", "p-a", "Alpha", WorkState.COMPLETED, title = "Alpha 已完成", worktreeId = "wt-alpha")
        val r3 = sampleRun("r3", "p-b", "Beta", WorkState.RUNNING, title = "Beta 运行中")
        val projects = listOf(
            MonitorProject("p-a", emptyList(), listOf(SessionGroup("s-a", listOf("r1", "r2"))), "Alpha"),
            MonitorProject("p-b", emptyList(), listOf(SessionGroup("s-b", listOf("r3"))), "Beta"),
        )

        fun projectWith(runs: List<MonitorRun>, dataAsOf: String): List<OverviewProjectUiSection> {
            val map = runs.associateBy { it.runId }
            val titles = SnapshotTitles(runs, projects)
            val tree = buildProjectTree(projects, map, emptySet(), titles = titles)
            val sections = groupProjectTreeSections(tree)
            return projectOverviewSections(
                sections = sections,
                pendingByRunId = emptyMap(),
                dataAsOf = dataAsOf,
                childCounts = emptyMap(),
                titles = titles,
                highlights = emptyMap(),
                today = today,
                zoneId = zone,
            )
        }

        val before = projectWith(listOf(r1, r2, r3), dataAsOf = time(0))
        val updatedR1 = r1.copy(activity = ActivityKind.EXECUTING, activityDetail = "gradlew testDebugUnitTest")
        val after = projectWith(listOf(updatedR1, r2, r3), dataAsOf = time(5))

        assertEquals(2, before.size)
        assertEquals(2, after.size)

        // Unrelated project Beta remains structurally identical so OverviewProjectCard skips recomposition.
        assertEquals(before[1], after[1])

        // Within Alpha, r1 updates while sibling r2 keeps an identical OverviewRunUiModel.
        val beforeAlphaRuns = before[0].rows.filterIsInstance<OverviewProjectUiRow.RunCard>().map { it.model }
        val afterAlphaRuns = after[0].rows.filterIsInstance<OverviewProjectUiRow.RunCard>().map { it.model }
        assertNotEquals(beforeAlphaRuns[0], afterAlphaRuns[0])
        assertEquals("执行中 · gradlew testDebugUnitTest", afterAlphaRuns[0].activityLine)
        assertEquals(beforeAlphaRuns[1], afterAlphaRuns[1])
        assertEquals("wt-alpha", afterAlphaRuns[1].worktreeAlias)
    }

    @Test
    fun overviewRunUiModelMatchesWaitFailureDisambiguationAndChildCountRules() {
        val parent = sampleRun("run-parent", "p-1", "AgentMonitor", WorkState.APPROVAL_REQUESTED, title = "重复标题")
        val sibling = sampleRun("run-sibling", "p-1", "AgentMonitor", WorkState.FAILED, title = "重复标题",
            error = ToolError("e1", time(-10), parent.turnId, ToolErrorCode.TIMEOUT))
        val child = sampleRun("run-child", "p-1", "AgentMonitor", WorkState.RUNNING, title = "独立子任务", parentRunId = "run-parent")
        val standaloneParent = sampleRun("run-solo", "p-1", "AgentMonitor", WorkState.RUNNING, title = "唯一父任务")
        val runs = listOf(parent, sibling, child, standaloneParent)
        val projects = listOf(
            MonitorProject("p-1", emptyList(), listOf(SessionGroup("s1", runs.map { it.runId })), "AgentMonitor"),
        )
        val titles = SnapshotTitles(runs, projects)
        val pendingApproval = PendingItem(
            projectId = "p-1", runId = parent.runId, sessionId = parent.sessionId,
            turnId = parent.turnId, requestId = "req-1", workState = WorkState.APPROVAL_REQUESTED,
            waitingSince = time(-45),
        )
        // A failed run with a stale pending entry must still display observed time rather than wait time.
        val stalePendingForFailed = pendingApproval.copy(runId = sibling.runId, requestId = "req-2")

        val approvalModel = buildOverviewRunUiModel(
            row = ProjectTreeRow.RunItem(parent, isLastChild = false, ancestorGuides = emptyList()),
            pending = pendingApproval,
            dataAsOf = time(0),
            childCount = 1,
            titles = titles,
            highlight = null,
            today = today,
            zoneId = zone,
        )
        assertTrue(approvalModel.isWaitingLabel)
        assertEquals("已等 45 秒", approvalModel.observedLabel)
        assertEquals("#parent", approvalModel.disambiguation)
        assertNull(approvalModel.failureReason)

        val failedModel = buildOverviewRunUiModel(
            row = ProjectTreeRow.RunItem(sibling, isLastChild = true, ancestorGuides = emptyList()),
            pending = stalePendingForFailed,
            dataAsOf = time(0),
            childCount = 0,
            titles = titles,
            highlight = null,
            today = today,
            zoneId = zone,
        )
        assertFalse(failedModel.isWaitingLabel)
        assertEquals("19:43", failedModel.observedLabel)
        assertEquals("超时", failedModel.failureReason)

        val soloModel = buildOverviewRunUiModel(
            row = ProjectTreeRow.RunItem(standaloneParent, isLastChild = true, ancestorGuides = emptyList()),
            pending = null,
            dataAsOf = time(0),
            childCount = 2,
            titles = titles,
            highlight = null,
            today = today,
            zoneId = zone,
        )
        assertEquals(2, soloModel.childCount)
        assertNull(soloModel.worktreeAlias)
        assertNull(soloModel.disambiguation)
    }

    @Test
    fun stableLogKeyTrackerPreservesIdsAcrossPrependsDuplicatesAnd120CapEviction() {
        val tracker = StableLogKeyTracker()

        val initial = tracker.update(listOf(
            "2026-12-05 19:41:00 CST  重连 #1",
            "2026-12-05 19:40:00 CST  进程启动 PID 1",
        ))
        assertEquals(2, initial.size)
        assertEquals(2, initial.map { it.id }.toSet().size)

        // Same content passed as a new list instance returns the cached keyed entries unchanged.
        val unchanged = tracker.update(listOf(
            "2026-12-05 19:41:00 CST  重连 #1",
            "2026-12-05 19:40:00 CST  进程启动 PID 1",
        ))
        assertSame(initial, unchanged)

        // Prepending one entry keeps existing IDs and parsed DiagnosticLogItem instances intact.
        val afterOne = tracker.update(listOf(
            "2026-12-05 19:42:00 CST  中继已连接",
            "2026-12-05 19:41:00 CST  重连 #1",
            "2026-12-05 19:40:00 CST  进程启动 PID 1",
        ))
        assertEquals(initial[0].id, afterOne[1].id)
        assertSame(initial[0].item, afterOne[1].item)
        assertEquals(initial[1].id, afterOne[2].id)
        assertSame(initial[1].item, afterOne[2].item)
        assertTrue(afterOne[0].id > initial.maxOf { it.id })

        // Prepending duplicate text preserves every existing entry's ID without collision.
        val dupSeed = tracker.update(listOf("2026-12-05 19:43:00 CST  重连 #2", "2026-12-05 19:43:00 CST  重连 #2", "2026-12-05 19:40:00 CST  进程启动 PID 1"))
        val dupPrepended = tracker.update(listOf(
            "2026-12-05 19:43:00 CST  重连 #2",
            "2026-12-05 19:43:00 CST  重连 #2",
            "2026-12-05 19:43:00 CST  重连 #2",
            "2026-12-05 19:40:00 CST  进程启动 PID 1",
        ))
        assertEquals(4, dupPrepended.map { it.id }.toSet().size)
        assertEquals(dupSeed.map { it.id }, dupPrepended.drop(1).map { it.id })

        // 120-entry cap sliding window: prepending 1 line and dropping the oldest keeps all 119 retained IDs stable.
        val window120 = (120 downTo 1).map { i -> "2026-12-05 19:44:00 CST  事件 #$i" }
        val keyed120 = tracker.update(window120)
        val shifted120 = listOf("2026-12-05 19:45:00 CST  事件 #121") + window120.take(119)
        val keyedShifted = tracker.update(shifted120)
        assertEquals(120, keyedShifted.size)
        assertEquals(120, keyedShifted.map { it.id }.toSet().size)
        assertEquals(keyed120.take(119).map { it.id }, keyedShifted.drop(1).map { it.id })

        // Clearing then inserting assigns fresh non-colliding IDs.
        val oldMaxId = keyedShifted.maxOf { it.id }
        assertTrue(tracker.update(emptyList()).isEmpty())
        val afterClear = tracker.update(listOf("2026-12-05 19:46:00 CST  进程启动 PID 2"))
        assertEquals(1, afterClear.size)
        assertTrue(afterClear.single().id > oldMaxId)
    }

    @Test
    fun shellNavigationHelpersPreserveDetailStackAndTabSlideDirection() {
        val stack = visitDetail(visitDetail(emptyList(), DetailVisit("a", "req-a")), DetailVisit("b"))
        val expanded = toggleDetailTech(stack)
        assertTrue(expanded.last().techExpanded)
        assertFalse(expanded.first().techExpanded)
        assertEquals(listOf(DetailVisit("a", "req-a")), visitDetail(expanded, DetailVisit("a")))
        assertEquals(1, primaryTabSlideDirection(0, 2, rtl = false))
        assertEquals(-1, primaryTabSlideDirection(0, 2, rtl = true))
    }

    @Test
    fun overviewCollapsedProjectToggleTracksActiveScenarioState() {
        assertEquals(setOf("p-1"), toggleCollapsedProject(emptySet(), "p-1"))
        assertEquals(emptySet<String>(), toggleCollapsedProject(setOf("p-1"), "p-1"))

        // Simulate rememberSaveable(sampleScenario) allocating a fresh MutableState per scenario slot.
        val liveSlot = mutableStateOf(emptySet<String>())
        val sampleSlot = mutableStateOf(emptySet<String>())
        val resumedLiveSlot = mutableStateOf(emptySet<String>())

        fun toggleFor(state: androidx.compose.runtime.MutableState<Set<String>>): (String) -> Unit = { id ->
            state.value = toggleCollapsedProject(state.value, id)
        }

        val toggleLive = toggleFor(liveSlot)
        toggleLive("p-live")
        assertEquals(setOf("p-live"), liveSlot.value)

        val toggleSample = toggleFor(sampleSlot)
        toggleSample("p-sample")
        assertEquals(setOf("p-sample"), sampleSlot.value)
        assertEquals(setOf("p-live"), liveSlot.value)

        val toggleResumedLive = toggleFor(resumedLiveSlot)
        toggleResumedLive("p-live-2")
        assertEquals(setOf("p-live-2"), resumedLiveSlot.value)
        toggleResumedLive("p-live-2")
        assertTrue(resumedLiveSlot.value.isEmpty())
    }
}
