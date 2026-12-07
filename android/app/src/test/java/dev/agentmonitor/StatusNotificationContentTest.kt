package dev.agentmonitor

import java.text.Normalizer
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class StatusNotificationContentTest {
    private val mixed = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
    private val end = Instant.parse("2026-12-05T00:00:00Z")
    private fun card(snapshot: MonitorSnapshot?, transport: TransportState = TransportState.CONNECTED) =
        buildStatusNotificationContent(snapshot, transport, zone = ZoneId.of("UTC"), today = LocalDate.of(2026, 12, 5))

    @Test
    fun dataAndHeartbeatMergeOnlyWithinTheSameLocalMinute() {
        val sameMinute = mixed.copy(dataAsOf = end.toString(), macLastSeenAt = end.plusSeconds(59).toString())
        val cases = listOf(
            sameMinute to "00:00 同步",
            sameMinute.copy(macLastSeenAt = end.plusSeconds(60).toString()) to "数据 00:00 · 心跳 00:01",
            sameMinute.copy(macLastSeenAt = end.minusSeconds(1).toString()) to "数据 00:00 · 心跳 12-04 23:59",
            sameMinute.copy(dataAsOf = null) to "数据 — · 心跳 00:00",
            sameMinute.copy(macLastSeenAt = "invalid") to "数据 00:00 · 心跳 —",
            sameMinute.copy(dataAsOf = null, macLastSeenAt = null) to "数据 — · 心跳 —",
            sameMinute.copy(dataAsOf = "2025-04-01T00:00:01Z", macLastSeenAt = "2026-04-01T00:00:01Z") to
                "数据 04-01 00:00 · 心跳 04-01 00:00",
        )
        for ((snapshot, times) in cases) {
            assertEquals("电脑在线 · $times", card(snapshot).subText)
            assertEquals(times, card(snapshot, TransportState.DISCONNECTED).subText)
            assertEquals(times, card(snapshot.copy(linkHealth = LinkHealth.COLLECTOR_STALE)).subText)
        }
    }

    @Test
    fun toneReflectsHighestPriorityOnlineAndMutesWhenOffline() {
        assertEquals(StatusNotificationTone.MUTED, statusNotificationTone(null, TransportState.UNSYNCED))
        assertEquals(StatusNotificationTone.MUTED, statusNotificationTone(mixed, TransportState.DISCONNECTED))
        assertEquals(StatusNotificationTone.MUTED, statusNotificationTone(mixed.copy(linkHealth = LinkHealth.COLLECTOR_STALE), TransportState.CONNECTED))
        assertEquals(StatusNotificationTone.ATTENTION, statusNotificationTone(mixed, TransportState.CONNECTED))
        val failedOnly = mixed.copy(pendingItems = emptyList(), summary = mixed.summary.copy(pendingAttentionCount = 0))
        assertEquals(StatusNotificationTone.FAILED, statusNotificationTone(failedOnly, TransportState.CONNECTED))
        val runningOnly = failedOnly.copy(
            runs = failedOnly.runs.filter { it.workState == WorkState.RUNNING },
            summary = MonitorSummary(0, 1, 0, 0, 1),
        )
        assertEquals(StatusNotificationTone.RUNNING, statusNotificationTone(runningOnly, TransportState.CONNECTED))
        val idle = runningOnly.copy(runs = emptyList(), summary = MonitorSummary(0, 0, 0, 2, 0))
        assertEquals(StatusNotificationTone.IDLE, statusNotificationTone(idle, TransportState.CONNECTED))
        val unknown = idle.copy(summary = MonitorSummary(0, 0, 0, 0, 1))
        assertEquals(StatusNotificationTone.MUTED, statusNotificationTone(unknown, TransportState.CONNECTED))
    }

    @Test
    fun focusChoosesOldestApprovalPromotesSecondInstanceAndSubtractsBoth() {
        val approval = mixed.pendingItems.single { it.workState == WorkState.APPROVAL_REQUESTED }
        val older = approval.copy(runId = "older", waitingSince = end.minusSeconds(240).toString())
        val newer = approval.copy(waitingSince = end.minusSeconds(5).toString())
        val reply = mixed.pendingItems.single { it.workState == WorkState.AWAITING_REPLY }
            .copy(waitingSince = end.minusSeconds(481).toString())
        val content = card(mixed.copy(
            dataAsOf = end.toString(),
            pendingItems = listOf(newer, reply, older, older),
            summary = mixed.summary.copy(pendingAttentionCount = 4),
        ))
        assertEquals("4 项待处理 · 1 项失败", content.title)
        assertEquals(StatusNotificationTone.ATTENTION, content.tone)
        assertEquals("▲ 待审批（等 4 分）· older", content.focusLine.text)
        assertEquals(2..4, content.focusLine.boldRange)
        assertEquals(0..0, content.focusLine.symbolRange)
        assertEquals("▲ 待审批（等 5 秒）· 核验首页主结论与暗色对比度 · Agent Monitor", content.secondaryLine?.text)
        assertEquals("其余：待答复 1 · 待办 1 · 失败 1 · 运行 1 · 最近结束 ${mixed.summary.recentEndedCount}", content.otherWork)
    }

    @Test
    fun anotherRequestOnTheFocusedRunStillCountsAsRemainingWork() {
        val approval = mixed.pendingItems.single { it.workState == WorkState.APPROVAL_REQUESTED }
        val content = card(mixed.copy(
            dataAsOf = end.toString(),
            pendingItems = listOf(approval.copy(waitingSince = end.minusSeconds(120).toString()), approval.copy(requestId = "second")),
        ))
        assertEquals("▲ 待审批（等 2 分）· 核验首页主结论与暗色对比度 · Agent Monitor", content.focusLine.text)
        assertEquals("✕ 失败 · 核验发布前回归测试基线 #check · 发布前巡检", content.secondaryLine?.text)
        assertEquals("其余：待审批 1 · 运行 1 · 最近结束 ${mixed.summary.recentEndedCount}", content.otherWork)
    }

    @Test
    fun focusAndCriticalAlertsDistinguishSameNamedInstancesBeforeOpeningThem() {
        val bundle = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING))
        val check = mixed.runs.single { it.runId == "run-ops-check" }
        val turn = mixed.runs.single { it.runId == "run-ops-turn" }
        val data = mixed.copy(runs = listOf(check, turn), pendingItems = emptyList(),
            summary = MonitorSummary(0, 0, 1, 0, 2))
        assertEquals("✕ 失败 · 核验发布前回归测试基线 #check · 发布前巡检", card(data).focusLine.text)
        val event = bundle.timeline.single { it.event.eventType == EventType.RUN_FAILED }.event
        val payload = event.payload as RunPayload
        for ((member, tag) in listOf(check to "#check", turn to "#turn")) {
            val alert = event.copy(eventId = "event-${member.runId}", isReplay = false,
                payload = payload.copy(runId = member.runId, sessionId = member.sessionId, turnId = member.turnId))
            assertEquals("实例 $tag · 核验发布前回归测试基线 · ${DisplayMapper.time(alert.observedAt)}",
                criticalAlertText(alert, data))
        }
    }

    @Test
    fun longActiveTitlesWithTheSameEighteenCodePointsReserveTheEntireSuffix() {
        val prefix = "🧪".repeat(18)
        val first = mixed.runs.first().copy(runId = "run-check", runTitle = prefix + "甲", workState = WorkState.RUNNING, projectName = null)
        val second = first.copy(runId = "run-other", runTitle = prefix + "乙")
        val noProjectNames = mixed.projects.map { it.copy(projectName = null) }
        val data = mixed.copy(runs = listOf(first, second), projects = noProjectNames,
            summary = MonitorSummary(0, 2, 0, 0, 2), pendingItems = emptyList())
        assertTrue(disambiguateRuns(data.runs, data.projects).isEmpty())
        for ((newest, older) in listOf(first to second, second to first)) {
            val runs = listOf(newest.copy(stateObservedAt = end.plusSeconds(1).toString()), older.copy(stateObservedAt = end.toString()))
            val line = card(data.copy(runs = runs)).focusLine
            val expected = "🧪".repeat(10) + "… #" + newest.runId.substringAfter('-')
            assertEquals("● 运行中 · $expected", line.text)
            assertEquals(2..4, line.boldRange)
            assertEquals(18, expected.codePointCount(0, expected.length))
        }
        val inactive = data.copy(runs = listOf(first, second.copy(workState = WorkState.COMPLETED)))
        assertEquals("● 运行中 · $prefix…", card(inactive).focusLine.text)
    }

    @Test
    fun generatedFocusSuffixCannotImpersonateAnotherNativeTitle() {
        val ids = listOf("run-12", "run-34", "run-56", "run-78")
        val noProjectNames = mixed.projects.map { it.copy(projectName = null) }
        val cases = listOf(
            listOf("发布验收", "发布验收", "发布验收 #12"),
            listOf("Café 验收", "Café 验收", "Cafe\u0301 验收 #12", "Café 验收 [#12]"),
        )
        for (titles in cases) {
            val runs = ids.zip(titles).map { (id, title) ->
                mixed.runs.first().copy(runId = id, runTitle = title, workState = WorkState.RUNNING, projectName = null)
            }
            val data = mixed.copy(projects = noProjectNames, pendingItems = emptyList(),
                summary = MonitorSummary(0, runs.size, 0, 0, runs.size))
            val lines = runs.map { focused ->
                val timed = runs.map { run ->
                    run.copy(stateObservedAt = (if (run == focused) end.plusSeconds(1) else end).toString())
                }
                Normalizer.normalize(card(data.copy(runs = timed)).focusLine.text, Normalizer.Form.NFC)
            }
            assertEquals("● 运行中 · ${titles.first()} [#12]", lines[0])
            assertEquals("● 运行中 · ${titles.first()} #34", lines[1])
            assertEquals("● 运行中 · ${titles.first()} #12", lines[2])
            assertEquals(runs.size, lines.toSet().size)
        }
    }

    @Test
    fun legacyUntitledSnapshotKeepsItsOriginalFocusLineOnPrefixCollision() {
        val prefix = "legacy-session-id-"
        val noProjectNames = mixed.projects.map { it.copy(projectName = null) }
        val run = mixed.runs.first().copy(runId = prefix + "1", runTitle = null, taskTitle = null,
            projectName = null, workState = WorkState.RUNNING)
        val data = mixed.copy(projects = noProjectNames, runs = listOf(run, run.copy(runId = prefix + "2")),
            pendingItems = emptyList(), summary = MonitorSummary(0, 2, 0, 0, 2))
        assertEquals("● 运行中 · $prefix…", card(data).focusLine.text)
    }

    @Test
    fun failureAndRunningFocusMostRecentlyObservedFirstAndPromoteSecondLine() {
        val failure = mixed.runs.single { it.workState == WorkState.FAILED }
        val running = mixed.runs.single { it.workState == WorkState.RUNNING }
        val olderFailure = failure.copy(runId = "older", runTitle = null, stateObservedAt = end.minusSeconds(60).toString())
        val newestFailure = failure.copy(stateObservedAt = end.toString())
        val snapshot = mixed.copy(pendingItems = emptyList(), summary = MonitorSummary(0, 0, 0, 0, 3),
            runs = listOf(running, olderFailure, newestFailure))
        val content = card(snapshot)
        assertEquals("2 项失败", content.title)
        assertEquals(StatusNotificationTone.FAILED, content.tone)
        assertEquals("✕ 失败 · ${newestFailure.runTitle} · 发布前巡检", content.focusLine.text)
        assertEquals("✕ 失败 · older · 发布前巡检", content.secondaryLine?.text)
        assertEquals("其余：运行 1", content.otherWork)
    }

    @Test
    fun aliasesAreValidatedBeforeTruncationAndOnlyTheStateWordIsBold() {
        val noProjectNames = mixed.projects.map { it.copy(projectName = null) }
        for ((id, alias) in listOf("x".repeat(18) to "x".repeat(18), "x".repeat(60) to "x".repeat(18) + "…",
            "invalid\nname" to "已隐藏")) {
            val snapshot = mixed.copy(projects = noProjectNames, pendingItems = emptyList(),
                summary = MonitorSummary(0, 1, 0, 0, 1),
                runs = listOf(mixed.runs.first().copy(runId = id, runTitle = null, taskTitle = null,
                    projectName = null, workState = WorkState.RUNNING)))
            val online = card(snapshot)
            assertEquals("● 运行中 · $alias", online.focusLine.text)
            assertEquals(2..4, online.focusLine.boldRange)
            assertNull(online.secondaryLine)
            val offline = card(snapshot, TransportState.DISCONNECTED)
            assertEquals("○ 上次运行中 · $alias", offline.focusLine.text)
            assertEquals(2..6, offline.focusLine.boldRange)
            assertEquals("恢复连接后将自动同步最新状态", offline.secondaryLine?.text)
        }
    }

    @Test
    fun missingDetailsRemainExplicitAndUnclassifiedPendingIsNeverGuessed() {
        val empty = MonitorSummary(0, 0, 0, 0, 0)
        val cases = listOf(
            Triple(empty.copy(pendingAttentionCount = 1), "1 项待处理", "待办 1"),
            Triple(empty.copy(runningCount = 1), "1 项运行中", "运行 1"),
            Triple(empty.copy(failedCount = 1), "1 项失败", "失败 1"),
            Triple(empty.copy(totalRuns = 1), "状态未确认", null),
        )
        for ((summary, title, remaining) in cases) {
            val content = card(mixed.copy(runs = emptyList(), pendingItems = emptyList(), summary = summary))
            assertEquals(title, content.title)
            assertEquals(StatusLine("实例明细暂缺"), content.focusLine)
            assertNull(content.secondaryLine)
            assertEquals(remaining, content.otherWork)
        }
    }

    @Test
    fun endedHistoryStaysOutOfTheFocusAndNoSnapshotUsesTheLinkHeading() {
        val completed = mixed.runs.single { it.workState == WorkState.COMPLETED }
        val snapshot = mixed.copy(pendingItems = emptyList(), runs = listOf(completed),
            summary = MonitorSummary(0, 0, 0, 1, 1))
        val idle = card(snapshot)
        assertEquals("当前空闲", idle.title)
        assertEquals(StatusNotificationTone.IDLE, idle.tone)
        assertEquals("✓ 无阻塞项 · 最近 24h 已结束 1 项", idle.focusLine.text)
        assertNull(idle.otherWork)
        val bareIdle = card(snapshot.copy(summary = MonitorSummary(0, 0, 0, 0, 1)))
        assertEquals("✓ 当前无运行中任务", bareIdle.focusLine.text)
        assertEquals("等待监控快照", card(null).title)
        assertEquals("中继已断开", card(null, TransportState.DISCONNECTED).title)
    }

    @Test
    fun unknownRunsAndMissingDetailsMatchTheWidgetInEveryChipMode() {
        val missing = mixed.copy(summary = MonitorSummary(0, 0, 0, 0, 1), pendingItems = emptyList(), runs = emptyList())
        val unknown = missing.copy(runs = listOf(mixed.runs.first().copy(workState = WorkState.UNKNOWN)))
        for (snapshot in listOf(missing, unknown)) {
            val expectedLine = if (snapshot.runs.isEmpty()) "实例明细暂缺" else "状态未确认"
            assertEquals(StatusLine(expectedLine), card(snapshot).focusLine)
            assertEquals("状态未确认", resolveWidgetBadge(snapshot, LinkHealth.ONLINE).label)
            for (mode in LiveUpdateTextMode.entries) {
                assertEquals(listOf("未确认"), buildLiveUpdateChips(snapshot, TransportState.CONNECTED, mode))
                assertEquals(listOf("失联"), buildLiveUpdateChips(snapshot, TransportState.DISCONNECTED, mode))
                val running = snapshot.copy(summary = snapshot.summary.copy(runningCount = 1))
                assertEquals(listOf("运行 1"), buildLiveUpdateChips(running, TransportState.CONNECTED, mode))
            }
        }
    }

    @Test
    fun idleDetailConfirmsIdleOnlyWhenAllRunsArePresent() {
        val idle = mixed.runs.first().copy(workState = WorkState.IDLE)
        val cases = listOf(
            2 to Triple("状态未确认", "未确认", "状态未确认"),
            1 to Triple("当前空闲", "空闲", "全部空闲"),
        )
        for ((totalRuns, expected) in cases) {
            val (title, chip, widgetLabel) = expected
            val snapshot = mixed.copy(summary = MonitorSummary(0, 0, 0, 0, totalRuns),
                pendingItems = emptyList(), runs = listOf(idle), linkHealth = LinkHealth.ONLINE)
            assertEquals(title, card(snapshot).title)
            for (mode in LiveUpdateTextMode.entries) {
                assertEquals(listOf(chip), buildLiveUpdateChips(snapshot, TransportState.CONNECTED, mode))
            }
            assertEquals(widgetLabel, resolveWidgetBadge(snapshot, LinkHealth.ONLINE).label)
        }
    }

    @Test
    fun approvalDetailsWithZeroSummaryAgreeAcrossPromotionChipsNotificationAndWidget() {
        val approval = mixed.pendingItems.single { it.workState == WorkState.APPROVAL_REQUESTED }
        val run = mixed.runs.single { it.runId == approval.runId }
        val unknown = mixed.runs.first().copy(workState = WorkState.UNKNOWN)
        val invalid = approval.copy(workState = WorkState.RUNNING)
        val transport = TransportState.CONNECTED
        for (runs in listOf(listOf(run), listOf(unknown, run))) {
            for (items in listOf(listOf(approval), listOf(invalid, approval, approval))) {
                val snapshot = mixed.copy(summary = MonitorSummary(0, 0, 0, 0, runs.size),
                    runs = runs, pendingItems = items, dataAsOf = null)
                assertTrue(shouldPromoteLiveUpdate(LiveUpdateTrigger.ATTENTION_ONLY, snapshot))
                for (mode in LiveUpdateTextMode.entries) {
                    assertEquals(listOf("待批 1"), buildLiveUpdateChips(snapshot, transport, mode))
                }
                val content = card(snapshot, transport)
                assertEquals("1 项待处理", content.title)
                assertEquals("▲ 待审批 · ${run.runTitle} · Agent Monitor", content.focusLine.text)
                assertNull(content.secondaryLine)
                assertNull(content.otherWork)
                assertEquals(WidgetBadge("待处理 1", R.color.attention, MonitorRoute.Attention),
                    resolveWidgetBadge(snapshot, LinkHealth.ONLINE))
            }
        }
    }

    @Test
    fun unknownDoesNotHidePendingRunningOrFailedDetailsWhenSummaryIsZero() {
        val unknown = mixed.runs.first().copy(workState = WorkState.UNKNOWN)
        val empty = MonitorSummary(0, 0, 0, 0, 2)
        for ((state, label) in listOf(WorkState.APPROVAL_REQUESTED to "待批", WorkState.AWAITING_REPLY to "待答",
            WorkState.FAILED to "失败", WorkState.RUNNING to "运行")) {
            val example = mixed.runs.first { it.workState == state }
            val items = mixed.pendingItems.filter { it.runId == example.runId }
            val snapshot = mixed.copy(summary = empty, pendingItems = items,
                runs = listOf(unknown.copy(runId = "unknown"), example))
            for (mode in LiveUpdateTextMode.entries) {
                assertEquals(listOf("$label 1"), buildLiveUpdateChips(snapshot, TransportState.CONNECTED, mode))
            }
            assertTrue(requireNotNull(example.runTitle) in card(snapshot).focusLine.text)
        }
    }

    @Test
    fun focusUsesCountChipWhenRunningOrFailedDetailConflictsWithTheSummary() {
        val running = mixed.runs.single { it.workState == WorkState.RUNNING }
        val failed = mixed.runs.single { it.workState == WorkState.FAILED }
        val approval = mixed.pendingItems.single { it.workState == WorkState.APPROVAL_REQUESTED }
        val awaitingApproval = mixed.runs.single { it.runId == approval.runId }
        val failureCases = listOf(
            mixed.copy(summary = MonitorSummary(0, 1, 0, 0, 2), pendingItems = emptyList(),
                runs = listOf(running, failed)),
            mixed.copy(summary = MonitorSummary(0, 0, 1, 0, 2), pendingItems = emptyList(),
                runs = listOf(failed, running)),
        )
        for (snapshot in failureCases) {
            assertEquals(listOf("失败 1", "运行 1"),
                buildLiveUpdateChips(snapshot, TransportState.CONNECTED, LiveUpdateTextMode.ROTATE_SUMMARY))
            for (mode in listOf(LiveUpdateTextMode.TOP_PRIORITY_COUNT, LiveUpdateTextMode.FOCUS_LABEL)) {
                assertEquals(listOf("失败 1"), buildLiveUpdateChips(snapshot, TransportState.CONNECTED, mode))
            }
            val content = card(snapshot)
            assertEquals("1 项失败", content.title)
            assertEquals("✕ 失败 · ${failed.runTitle} · 发布前巡检", content.focusLine.text)
            assertEquals("● 运行中 · ${running.runTitle} · Agent Monitor", content.secondaryLine?.text)
            assertNull(content.otherWork)
            assertEquals(WidgetBadge("失败 1", R.color.failed, MonitorRoute.Attention),
                resolveWidgetBadge(snapshot, LinkHealth.ONLINE))
        }
        for (extra in listOf(running, failed)) {
            val snapshot = mixed.copy(summary = MonitorSummary(1, 0, 0, 0, 2), pendingItems = listOf(approval),
                runs = listOf(awaitingApproval, extra))
            assertEquals(listOf("待批 1"), buildLiveUpdateChips(snapshot, TransportState.CONNECTED, LiveUpdateTextMode.FOCUS_LABEL))
        }
    }

    @Test
    fun summaryOnlyHigherPriorityDoesNotFocusLowerPriorityRun() {
        val running = mixed.runs.single { it.workState == WorkState.RUNNING }
        val failed = mixed.runs.single { it.workState == WorkState.FAILED }
        val summaryFailed = mixed.copy(summary = MonitorSummary(0, 0, 1, 0, 1), pendingItems = emptyList(),
            runs = listOf(running))
        val failedCard = card(summaryFailed)
        assertEquals("1 项失败", failedCard.title)
        assertEquals(StatusLine("实例明细暂缺"), failedCard.focusLine)
        assertNull(failedCard.secondaryLine)
        assertEquals("失败 1 · 运行 1", failedCard.otherWork)
        assertEquals("失败 1", buildLiveUpdateChips(summaryFailed, TransportState.CONNECTED, LiveUpdateTextMode.TOP_PRIORITY_COUNT).single())

        val summaryPending = mixed.copy(summary = MonitorSummary(1, 0, 0, 0, 1), pendingItems = emptyList(),
            runs = listOf(failed))
        val pendingCard = card(summaryPending)
        assertEquals("1 项待处理 · 1 项失败", pendingCard.title)
        assertEquals(StatusLine("实例明细暂缺"), pendingCard.focusLine)
        assertNull(pendingCard.secondaryLine)
        assertEquals("待办 1 · 失败 1", pendingCard.otherWork)
        assertEquals("待办 1", buildLiveUpdateChips(summaryPending, TransportState.CONNECTED, LiveUpdateTextMode.TOP_PRIORITY_COUNT).single())
    }

    @Test
    fun unpairedWaitingRunIsUnconfirmedBeforeDeclaringIdle() {
        for (state in listOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY)) {
            val waiting = mixed.runs.first().copy(workState = state)
            val snapshot = mixed.copy(summary = MonitorSummary(0, 0, 0, 0, 1), pendingItems = emptyList(),
                runs = listOf(waiting), linkHealth = LinkHealth.ONLINE)
            val content = card(snapshot)
            assertEquals("状态未确认", content.title)
            assertEquals(StatusLine("状态未确认"), content.focusLine)
            for (mode in LiveUpdateTextMode.entries) {
                assertEquals(listOf("未确认"), buildLiveUpdateChips(snapshot, TransportState.CONNECTED, mode))
            }
            assertEquals("状态未确认", resolveWidgetBadge(snapshot, LinkHealth.ONLINE).label)
        }
    }

    @Test
    fun superIslandEliminatesWrapOrphansRawHashesAndEndedNoiseWhileSurfacingParallelWork() {
        val baseRun = mixed.runs.first()
        val failedRuns = listOf(
            baseRun.copy(
                runId = "run-diag-carbon", source = Source.ANTIGRAVITY, projectId = "proj-agent-monitor",
                projectName = "AgentMonitor", runTitle = "diag-jank-carbon", workState = WorkState.FAILED,
                stateObservedAt = end.minusSeconds(60).toString(),
                lastToolError = ToolError("err-1", end.minusSeconds(90).toString(), baseRun.turnId, ToolErrorCode.OTHER),
            ),
            baseRun.copy(
                runId = "run-monitor-a39fcc", source = Source.ANTIGRAVITY, projectId = "proj-agent-monitor",
                projectName = "AgentMonitor", runTitle = "monitor", workState = WorkState.FAILED,
                stateObservedAt = end.minusSeconds(120).toString(), lastToolError = null,
                failureReason = FailureReason.RATE_LIMITED,
            ),
            baseRun.copy(
                runId = "run-monitor-b12345", source = Source.ANTIGRAVITY, projectId = "proj-agent-monitor",
                projectName = "AgentMonitor", runTitle = "monitor", workState = WorkState.FAILED,
                stateObservedAt = end.minusSeconds(180).toString(), lastToolError = null,
            ),
        )
        val runningRuns = listOf(
            baseRun.copy(
                runId = "run-impl-android", source = Source.ANTIGRAVITY, projectId = "proj-agent-monitor",
                projectName = "AgentMonitor", runTitle = "impl-v14-android", workState = WorkState.RUNNING,
                stateObservedAt = end.minusSeconds(30).toString(), activity = ActivityKind.EDITING,
            ),
            baseRun.copy(
                runId = "run-probe-builder", source = Source.ANTIGRAVITY, projectId = "proj-agent-monitor",
                projectName = "AgentMonitor", runTitle = "probe-builder", workState = WorkState.RUNNING,
                stateObservedAt = end.minusSeconds(40).toString(), activity = ActivityKind.TESTING,
            ),
        )
        val snapshot = mixed.copy(
            dataAsOf = end.toString(), macLastSeenAt = end.toString(),
            pendingItems = emptyList(),
            projects = listOf(MonitorProject("proj-agent-monitor", emptyList(), emptyList(), "AgentMonitor")),
            runs = failedRuns + runningRuns,
            summary = MonitorSummary(0, 2, 5, 62, 5),
        )
        val island = buildSuperIslandContent(snapshot, TransportState.CONNECTED, zone = ZoneId.of("UTC"), today = LocalDate.of(2026, 12, 5))
        assertEquals("5 项失败 · 2 项运行中", island.title)
        assertEquals("AgentMonitor · 00:00 同步", island.subText)
        assertEquals(Source.ANTIGRAVITY, island.brandSource)
        assertEquals("失败 · diag-jank-c… · 工具错误", island.lines[0])
        assertEquals("运行 · impl-v14-andr… · 编辑中", island.lines[1])
        assertEquals("其余 失败 4 · 运行 1", island.lines[2])
        assertTrue(island.lines.all { islandDisplayWidth(it) <= ISLAND_LINE_MAX_UNITS })
        assertTrue(island.lines.none { "最近结束" in it || "#" in it || it.endsWith("·") })
        assertEquals(IslandMetricSpec("失败", 5, "项", "并行运行", secondaryStaticText = "2 项"), island.metric)
    }

    @Test
    fun superIslandSingleStateOmitsRedundantRowPrefixAndEnforcesThirtyUnitCeiling() {
        val baseRun = mixed.runs.first()
        val runningOnly = mixed.copy(
            dataAsOf = end.toString(), macLastSeenAt = end.toString(),
            pendingItems = emptyList(),
            projects = listOf(MonitorProject("proj-agent-monitor", emptyList(), emptyList(), "AgentMonitor")),
            runs = listOf(
                baseRun.copy(runId = "r1", source = Source.ANTIGRAVITY, projectId = "proj-agent-monitor",
                    projectName = "AgentMonitor", runTitle = "probe-builder", workState = WorkState.RUNNING,
                    stateObservedAt = end.toString(), activity = ActivityKind.TESTING),
                baseRun.copy(runId = "r2", source = Source.CLAUDE_CODE, projectId = "proj-agent-monitor",
                    projectName = "AgentMonitor", runTitle = "超长分支名验证零折行预算与Emoji🧪Cafe\u0301保护",
                    workState = WorkState.RUNNING, stateObservedAt = end.minusSeconds(10).toString(), activity = ActivityKind.EXECUTING),
            ),
            summary = MonitorSummary(0, 3, 0, 53, 3),
        )
        val island = buildSuperIslandContent(runningOnly, TransportState.CONNECTED, zone = ZoneId.of("UTC"), today = LocalDate.of(2026, 12, 5))
        assertEquals("3 项运行中", island.title)
        assertEquals("测试中 · probe-builder", island.metricTitle)
        assertEquals("AgentMonitor · 00:00 同步", island.subText)
        assertNull(island.brandSource) // Mixed ANTIGRAVITY + CLAUDE_CODE -> neutral AgentMonitor badge
        assertEquals("probe-builder · 测试中", island.lines[0])
        assertTrue(island.lines.all { islandDisplayWidth(it) <= ISLAND_LINE_MAX_UNITS && !it.startsWith("●") && !it.startsWith("运行") })
        assertEquals("其余 运行 1", island.lines[2])
        assertEquals(end, island.metric?.stopwatchSince)
    }
}
