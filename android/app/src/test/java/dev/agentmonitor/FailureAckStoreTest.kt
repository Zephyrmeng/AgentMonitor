package dev.agentmonitor

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.mockito.Mockito.doAnswer
import org.mockito.Mockito.mock
import org.mockito.Mockito.verify
import org.mockito.Mockito.verifyNoInteractions
import org.mockito.Mockito.verifyNoMoreInteractions
import org.mockito.Mockito.`when`

class FailureAckStoreTest {
    private val template = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
    private val clock = Instant.parse("2026-12-07T04:00:00Z")
    private val local = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 7)

    private class MemoryAckPersistence(var stored: String? = null) : FailureAckPersistence {
        override fun read(): String? = stored
        override fun write(value: String) {
            stored = value
        }
    }

    private fun time(offsetSec: Long) = clock.plusSeconds(offsetSec).toString()

    private fun run(
        id: String,
        state: WorkState = WorkState.FAILED,
        turnId: String = "turn-1",
        atSec: Long = 0,
        projectId: String = "proj-1",
        lastToolError: ToolError? = null,
        failureReason: FailureReason? = null,
    ) = template.runs.first().copy(
        runId = id,
        projectId = projectId,
        projectName = "AgentMonitor",
        taskId = null,
        taskIdConfirmed = false,
        taskTitle = null,
        sessionId = "sess-$projectId",
        turnId = turnId,
        workState = state,
        stateObservedAt = time(atSec),
        lastToolError = lastToolError,
        failureReason = failureReason,
    )

    private fun snapshotOf(
        runs: List<MonitorRun>,
        pending: List<PendingItem> = emptyList(),
        failedCountOverride: Int? = null,
        authorityId: String? = "auth-1",
    ): MonitorSnapshot {
        val projects = runs.groupBy { it.projectId }.map { (pid, members) ->
            MonitorProject(pid, emptyList(), listOf(SessionGroup("sess-$pid", members.map { it.runId })), "AgentMonitor")
        }
        return template.copy(
            authorityId = authorityId,
            generatedAt = time(60),
            dataAsOf = time(60),
            summary = MonitorSummary(
                pendingAttentionCount = pending.size,
                runningCount = runs.count { it.workState == WorkState.RUNNING },
                failedCount = failedCountOverride ?: runs.count { it.workState == WorkState.FAILED },
                recentEndedCount = runs.count { it.workState in setOf(WorkState.TURN_ENDED, WorkState.COMPLETED, WorkState.FAILED, WorkState.CANCELLED) },
                totalRuns = runs.size,
            ),
            pendingItems = pending,
            projects = projects,
            runs = runs,
        )
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun queuedAlertCancellationRetainsTheAcknowledgedAuthorityOrProfileAcrossASwitch() = runTest {
        val profileA = ConnectionProfile("A", ConnectionMode.REMOTE, "A", "https://a.example/")
        val profileB = ConnectionProfile("B", ConnectionMode.REMOTE, "B", "https://b.example/")
        val profiles = MutableStateFlow(ConnectionProfiles(listOf(profileA, profileB), profileA.profileId))
        val failure = run("run-1")
        val snapshots = SnapshotStore()
        val store = FailureAckStore()
        val runtime = mock(MonitorRuntime::class.java)
        val notices = mock(MonitorNotificationManager::class.java)
        val dispatcher = StandardTestDispatcher(testScheduler)
        `when`(runtime.profiles).thenReturn(profiles)
        `when`(runtime.store).thenReturn(snapshots)
        `when`(runtime.failureAckStore).thenReturn(store)

        val runIds = listOf(failure.runId)
        fun stubQueuedCancellation(sourceScope: String, failureOnly: Boolean) {
            doAnswer { invocation ->
                launchAcknowledgedAlertCancellation(
                    notices, invocation.getArgument(0), invocation.getArgument(2), invocation.getArgument(3), dispatcher,
                )
                null
            }.`when`(runtime).onFailuresAcknowledged(runIds, SampleScenario.NONE, sourceScope, failureOnly)
        }

        val onAuthorityA = snapshotOf(listOf(failure), authorityId = "A")
        snapshots.installValidated(onAuthorityA, clock)
        stubQueuedCancellation("auth:A", failureOnly = false)
        assertTrue(runtime.acknowledgeFailure(failure))
        verifyNoInteractions(notices)
        profiles.value = profiles.value.copy(activeProfileId = profileB.profileId)
        snapshots.replaceAuthoritySnapshot(snapshotOf(listOf(failure), authorityId = "B"), clock)
        assertEquals("auth:B", runtime.ackScopeFor(snapshots.current.value?.snapshot))
        testScheduler.runCurrent()
        verify(notices).cancelRunAlert(failure.runId, "auth:A")

        snapshots.reset()
        profiles.value = profiles.value.copy(activeProfileId = profileA.profileId)
        stubQueuedCancellation("profile:A", failureOnly = true)
        assertEquals(runIds, runtime.acknowledgeAllFailures(listOf(failure)))
        verifyNoMoreInteractions(notices)
        profiles.value = profiles.value.copy(activeProfileId = profileB.profileId)
        assertEquals("profile:B", runtime.ackScopeFor(null))
        testScheduler.runCurrent()
        verify(notices).cancelAllFailureAlerts(runIds, "profile:A")
        verifyNoMoreInteractions(notices)
    }

    @Test
    fun applyFailureAcksClearsAttentionWithoutLosingOverviewFailureTotals() {
        val f1 = run("f1", WorkState.FAILED, turnId = "t1", atSec = 10)
        val f2 = run("f2", WorkState.FAILED, turnId = "t1", atSec = 20)
        val r1 = run("r1", WorkState.RUNNING, turnId = "t1", atSec = 30)
        val raw = snapshotOf(listOf(f1, f2, r1))

        val store = FailureAckStore(MemoryAckPersistence())
        val scope = requireNotNull(failureAckScope(raw.authorityId, "prof-1"))
        assertTrue(store.acknowledge(scope, f1, nowMs = 1_000L))
        // Re-acknowledging same failure is idempotent.
        assertFalse(store.acknowledge(scope, f1, nowMs = 2_000L))
        // Non-failed runs are ignored.
        assertFalse(store.acknowledge(scope, r1, nowMs = 3_000L))

        val afterOne = applyFailureAcksToSnapshot(raw, store.acksFor(scope))
        val queueOne = buildAttentionQueue(afterOne)
        assertEquals(1, queueOne.failedCount)
        assertEquals(0L, queueOne.unresolvedCount)
        assertEquals(listOf("f2"), queueOne.failures.map { it.runId })
        assertEquals(2, overviewCounts(afterOne).failedCount)
        assertEquals(1, buildWidgetProjectGroups(afterOne).single().failedCount)
        assertEquals("f2", resolveSingleUnreadFailureRunId(afterOne))

        // Raw snapshot keeps historical failed runs visible for RunFilter.FAILED & RunDetailScreen.
        assertEquals(setOf("f1", "f2"), RunFilter.FAILED.visibleRuns(raw).keys)
        assertEquals(WorkState.FAILED, raw.runs.first { it.runId == "f1" }.workState)

        // After reading both failures the queue clears and the overview still reports both outcomes.
        assertTrue(store.acknowledge(scope, f2, nowMs = 4_000L))
        val afterAll = applyFailureAcksToSnapshot(raw, store.acksFor(scope))
        val queueAll = buildAttentionQueue(afterAll)
        assertEquals(0, queueAll.failedCount)
        assertEquals(0L, queueAll.unresolvedCount)
        assertEquals(0L, queueAll.totalBadgeCount)
        assertNull(queueAll.badgeText)
        assertEquals(2, overviewCounts(afterAll).failedCount)
        val header = buildProjectTree(afterAll.projects, afterAll.runs.associateBy { it.runId }, emptySet())
            .filterIsInstance<ProjectTreeRow.ProjectHeader>().single()
        assertEquals(0, header.failedCount)
        assertEquals(SummaryBadgeTone.RUN, projectSummaryBadge(header).tone)
        assertNull(resolveSingleUnreadFailureRunId(afterAll))
    }

    @Test
    fun shellProjectsTheSameFailureForListAndDetailAndRearmsOnANewerFailure() {
        val failure = run("detail")
        val raw = ReceivedSnapshot(snapshotOf(listOf(failure)), clock)
        val scope = requireNotNull(failureAckScope(raw.snapshot.authorityId, null))
        val store = FailureAckStore()
        store.acknowledge(scope, failure)
        fun display(live: ReceivedSnapshot) =
            requireNotNull(null.displayWithFailureAcks(live, TransportState.CONNECTED, store.state.value, null).received)
        val received = display(raw)
        val listRun = RunFilter.FAILED.visibleRuns(received.snapshot).getValue(failure.runId)
        val detailRun = received.snapshot.runs.single { it.runId == failure.runId }
        assertTrue(listRun.isAcknowledgedFailed)
        assertEquals(WorkState.FAILED, detailRun.workState)
        assertEquals(V3Tone.MUTED, detailHeroTimeLabel(detailRun, null, raw.snapshot.dataAsOf).tone)
        assertEquals(Tab.OVERVIEW, MonitorRoute.StatusSmart.destination(received.snapshot).tab)
        assertFalse(raw.snapshot.runs.single().failureAcknowledged)
        val later = raw.copy(snapshot = snapshotOf(listOf(failure.copy(stateObservedAt = time(1)))))
        val underreported = later.copy(snapshot = later.snapshot.copy(summary = later.snapshot.summary.copy(failedCount = 0)))
        assertEquals(Tab.ATTENTION, MonitorRoute.StatusSmart.destination(display(underreported).snapshot).tab)
        val unread = display(later).snapshot.runs.single()
        assertTrue(unread.isUnreadFailed)
        assertEquals(V3Tone.FAILED, detailHeroTimeLabel(unread, null, later.snapshot.dataAsOf).tone)
    }

    @Test
    fun applyFailureAcksPreservesGenuineUpstreamMissingSummaryDelta() {
        val f1 = run("f1", WorkState.FAILED, turnId = "t1", atSec = 10)
        // Upstream summary claims 2 failures but only 1 run detail is present (genuine delta = 1).
        val raw = snapshotOf(listOf(f1), failedCountOverride = 2)
        val store = FailureAckStore()
        val scope = "auth:auth-1"
        assertTrue(store.acknowledge(scope, f1, nowMs = 100L))

        val projected = applyFailureAcksToSnapshot(raw, store.acksFor(scope))
        val queue = buildAttentionQueue(projected)
        assertEquals(2, projected.summary.failedCount)
        assertEquals(1, queue.failedCount)
        assertEquals(1L, queue.unresolvedCount)
    }

    @Test
    fun reArmsOnNewTurnOrLaterFailureTimestampAndSuppressesOlderReplay() {
        val initial = run("f1", WorkState.FAILED, turnId = "turn-1", atSec = 100)
        val store = FailureAckStore()
        val scope = "auth:auth-1"
        assertTrue(store.acknowledge(scope, initial, nowMs = 1_000L))

        // Identical or older replay stays suppressed.
        assertTrue(isFailureAcknowledged(initial, store.acksFor(scope)))
        assertTrue(isFailureAcknowledged(initial.copy(stateObservedAt = time(90)), store.acksFor(scope)))

        // Newer failure timestamp in the same turn (e.g. turn.failed -> run.failed) re-arms immediately.
        val laterSameTurn = initial.copy(stateObservedAt = time(115))
        assertFalse(isFailureAcknowledged(laterSameTurn, store.acksFor(scope)))
        assertEquals(1, buildAttentionQueue(applyFailureAcksToSnapshot(snapshotOf(listOf(laterSameTurn)), store.acksFor(scope))).failedCount)

        // New turn failure re-arms immediately even if timestamp differs.
        val newTurn = initial.copy(turnId = "turn-2", stateObservedAt = time(120))
        assertFalse(isFailureAcknowledged(newTurn, store.acksFor(scope)))
        assertTrue(store.acknowledge(scope, newTurn, nowMs = 2_000L))
        assertTrue(isFailureAcknowledged(newTurn, store.acksFor(scope)))
    }

    @Test
    fun persistsAcrossRestartIsolatesScopesEnforcesLru256AndKeepsSampleInMemoryOnly() {
        val persistence = MemoryAckPersistence()
        val store1 = FailureAckStore(persistence, maxPerScope = 256)
        val auth1 = requireNotNull(failureAckScope("auth-A", "prof-1"))
        val auth2 = requireNotNull(failureAckScope("auth-B", "prof-1"))
        val profileFallback = requireNotNull(failureAckScope(null, "prof-1"))
        val sampleScope = requireNotNull(failureAckScope("auth-A", "prof-1", SampleScenario.RUNNING_AND_PENDING))
        assertEquals("auth:auth-A", auth1)
        assertEquals("profile:prof-1", profileFallback)
        assertEquals("sample:RUNNING_AND_PENDING", sampleScope)

        // Acknowledge 260 distinct runs in auth1 -> LRU keeps the newest 256.
        val batch = (1..260).map { idx -> run("run-$idx", WorkState.FAILED, turnId = "t1", atSec = idx.toLong()) }
        val ackedIds = store1.acknowledgeAll(auth1, batch, nowMs = 10_000L)
        assertEquals(260, ackedIds.size)
        assertEquals(256, store1.acksFor(auth1).size)
        assertFalse("oldest 4 must be evicted", "run-1" in store1.acksFor(auth1))
        assertFalse("oldest 4 must be evicted", "run-4" in store1.acksFor(auth1))
        assertTrue("run-5" in store1.acksFor(auth1))
        assertTrue("run-260" in store1.acksFor(auth1))

        // Sample scope stays in memory only and never leaks to persisted JSON.
        val sampleFail = run("sample-f1", WorkState.FAILED)
        assertTrue(store1.acknowledge(sampleScope, sampleFail, nowMs = 20_000L))
        assertTrue(isFailureAcknowledged(sampleFail, store1.acksFor(sampleScope)))
        assertFalse(persistence.stored.orEmpty().contains("sample:"))

        // Authority isolation: auth2 sees none of auth1's acks.
        assertTrue(store1.acksFor(auth2).isEmpty())

        // Simulated process restart restores persisted auth1 acks and drops sample acks.
        val store2 = FailureAckStore(persistence, maxPerScope = 256)
        assertEquals(256, store2.acksFor(auth1).size)
        assertTrue(isFailureAcknowledged(batch.last(), store2.acksFor(auth1)))
        assertTrue(store2.acksFor(sampleScope).isEmpty())

        // Clearing sample scopes drops only sample entries.
        store1.clearSampleScopes()
        assertTrue(store1.acksFor(sampleScope).isEmpty())
        assertEquals(256, store1.acksFor(auth1).size)
    }

    @Test
    fun resolveSingleUnreadFailureRunIdFollowsStrictDecision3AConditions() {
        val f1 = run("f1", WorkState.FAILED)
        val f2 = run("f2", WorkState.FAILED)
        val r1 = run("r1", WorkState.RUNNING)
        val waitRun = run("w1", WorkState.APPROVAL_REQUESTED)
        val pending = PendingItem("proj-1", "w1", waitRun.sessionId, waitRun.turnId, "req-1", WorkState.APPROVAL_REQUESTED, time(0))

        // Sole unread failure (with or without running runs) -> direct detail route.
        assertEquals("f1", resolveSingleUnreadFailureRunId(snapshotOf(listOf(f1))))
        assertEquals("f1", resolveSingleUnreadFailureRunId(snapshotOf(listOf(f1, r1))))

        // Multiple failures, pending present, unpaired waiting, or missing summary detail -> null (open Attention list).
        assertNull(resolveSingleUnreadFailureRunId(snapshotOf(listOf(f1, f2))))
        assertNull(resolveSingleUnreadFailureRunId(snapshotOf(listOf(f1, waitRun), pending = listOf(pending))))
        assertNull(resolveSingleUnreadFailureRunId(snapshotOf(listOf(f1, waitRun), pending = emptyList())))
        assertNull(resolveSingleUnreadFailureRunId(snapshotOf(listOf(f1), failedCountOverride = 2)))
        assertNull(resolveSingleUnreadFailureRunId(snapshotOf(listOf(r1))))
        assertNull(resolveSingleUnreadFailureRunId(null))
    }

    @Test
    fun failureReasonEnumDecodesLenientlyAndDisplaysSpecificChineseReasons() {
        val encoded = WireProtocol.encodeSnapshot(
            snapshotOf(listOf(run("f1", WorkState.FAILED, failureReason = FailureReason.MAX_TURNS))),
        )
        assertTrue(encoded.contains("\"failure_reason\":\"max_turns\""))
        val decoded = WireProtocol.snapshot(encoded, lenient = true)
        assertEquals(FailureReason.MAX_TURNS, decoded.runs.single().failureReason)

        // Unknown future enum string degrades safely to FailureReason.UNKNOWN; null stays null.
        val futureJson = encoded.replace("\"max_turns\"", "\"future_vendor_error\"")
        assertEquals(FailureReason.UNKNOWN, WireProtocol.snapshot(futureJson, lenient = true).runs.single().failureReason)
        val nullJson = encoded.replace("\"max_turns\"", "null")
        assertNull(WireProtocol.snapshot(nullJson, lenient = true).runs.single().failureReason)

        // All 8 closed-set reasons map to distinct, clear Chinese descriptions.
        val expectedLabels = mapOf(
            FailureReason.TOOL_ERROR to "工具执行失败",
            FailureReason.RATE_LIMITED to "触发接口限流",
            FailureReason.QUOTA_EXCEEDED to "超出配额预算",
            FailureReason.MAX_TURNS to "达到最大轮次上限",
            FailureReason.API_ERROR to "模型接口或执行异常",
            FailureReason.CONTEXT_OVERFLOW to "超出上下文长度限制",
            FailureReason.INTERRUPTED to "执行被外部中断",
            FailureReason.UNKNOWN to "回合异常中止",
        )
        for ((reason, label) in expectedLabels) {
            assertEquals(label, DisplayMapper.failureReason(reason))
        }

        // Without lastToolError, failureReason populates Overview, Attention, and Detail surfaces.
        val rateLimited = run("f-rate", WorkState.FAILED, atSec = 0, failureReason = FailureReason.RATE_LIMITED)
        assertEquals("触发接口限流", failureReasonLine(rateLimited, today, local))
        assertEquals("失败 · 触发接口限流 · 12:00", attentionErrorBoxText(rateLimited, today, local))
        assertEquals("触发接口限流 · 12:00", attentionFailureLine(rateLimited, today, local))
        assertEquals("失败原因 · 触发接口限流 · 12:00", detailExplanation(rateLimited, null, today = today, zoneId = local).error)

        // When lastToolError is present, tool error remains primary.
        val withToolErr = rateLimited.copy(
            lastToolError = ToolError("e1", time(5), rateLimited.turnId, ToolErrorCode.TIMEOUT),
        )
        assertEquals("超时", failureReasonLine(withToolErr, today, local))
        assertEquals("失败 · 超时 · 12:00", attentionErrorBoxText(withToolErr, today, local))
    }

    @Test
    fun liveUpdateFocusLabelIgnoresAcknowledgedFailures() {
        val ackedFail = run("f-ack", WorkState.FAILED, atSec = 0).copy(source = Source.CODEX_CLI, activity = null)
        val activeRun = run("r-run", WorkState.RUNNING, atSec = 10).copy(source = Source.CODEX_CLI, activity = ActivityKind.THINKING)
        val raw = snapshotOf(listOf(ackedFail, activeRun))
        val acks = mapOf(
            ackedFail.runId to FailureAckRecord(ackedFail.runId, ackedFail.turnId, ackedFail.stateObservedAt, 20_000L),
        )
        val projected = applyFailureAcksToSnapshot(raw, acks)

        val focusRunning = buildLiveUpdateChips(
            snapshot = projected,
            transport = TransportState.CONNECTED,
            mode = LiveUpdateTextMode.FOCUS_LABEL,
        )
        assertEquals(listOf("CX 思考"), focusRunning)

        val unreadFail = run("f-new", WorkState.FAILED, atSec = 30).copy(source = Source.CODEX_CLI, activity = null)
        val projectedFail = applyFailureAcksToSnapshot(snapshotOf(listOf(ackedFail, unreadFail)), acks)
        val focusUnreadFail = buildLiveUpdateChips(
            snapshot = projectedFail,
            transport = TransportState.CONNECTED,
            mode = LiveUpdateTextMode.FOCUS_LABEL,
        )
        assertEquals(listOf("CX 失败"), focusUnreadFail)
    }
}
