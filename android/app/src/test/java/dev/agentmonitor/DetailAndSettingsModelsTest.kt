package dev.agentmonitor

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class DetailAndSettingsModelsTest {
    private val run = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot.runs.first()
    private val zone = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 5)
    private val dataTime = Instant.parse("2026-12-05T02:00:30Z")
    private val waitStart = dataTime.minusSeconds(25).toString()

    private fun pending(state: WorkState, turnId: String = run.turnId) =
        PendingItem(run.projectId, run.runId, run.sessionId, turnId, "request-a", state, waitStart)

    @Test fun explainsUnpairedApprovalAsUnconfirmedAndUsesTheTappedRequestWhenAvailable() {
        val approval = "等待你在电脑端确认审批 · 当前协议未上报具体审批内容"
        assertEquals(DetailExplanation("快照标记为待审批，但缺少对应待办明细，当前状态尚未确认", null),
            detailExplanation(run.copy(workState = WorkState.APPROVAL_REQUESTED), null))
        assertEquals(DetailExplanation(approval, null),
            detailExplanation(run.copy(workState = WorkState.APPROVAL_REQUESTED), pending(WorkState.APPROVAL_REQUESTED)))
        assertEquals(DetailExplanation("其他回合 · $approval；当前回合等待状态尚未确认", null),
            detailExplanation(run.copy(workState = WorkState.APPROVAL_REQUESTED), pending(WorkState.APPROVAL_REQUESTED, "older")))
        val waitingRun = run.copy(workState = WorkState.APPROVAL_REQUESTED)
        val bothWaits = listOf(pending(WorkState.APPROVAL_REQUESTED), pending(WorkState.APPROVAL_REQUESTED, "older"))
        assertTrue(hasPairedCurrentWait(waitingRun, bothWaits))
        assertEquals(DetailExplanation("其他回合 · $approval", null),
            detailExplanation(waitingRun, bothWaits.last(), currentTurnPaired = hasPairedCurrentWait(waitingRun, bothWaits)))
    }

    @Test fun explainsUnpairedReplyAsUnconfirmedAndKeepsPairedReplyHonest() {
        val reply = "等待你在电脑端回复 · 当前协议未上报具体提问内容"
        assertEquals(DetailExplanation("快照标记为等待答复，但缺少对应待办明细，当前状态尚未确认", null),
            detailExplanation(run.copy(workState = WorkState.AWAITING_REPLY), null))
        assertEquals(DetailExplanation(reply, null),
            detailExplanation(run.copy(workState = WorkState.AWAITING_REPLY), pending(WorkState.AWAITING_REPLY)))
        assertEquals(DetailExplanation("$reply；当前回合等待状态尚未确认", null),
            detailExplanation(run.copy(workState = WorkState.APPROVAL_REQUESTED), pending(WorkState.AWAITING_REPLY)))
    }

    @Test fun reportsTheObservedErrorCodeAndKeepsItsTurnAttribution() {
        val error = ToolError("error-a", waitStart, run.turnId, ToolErrorCode.DENIED)
        val failed = run.copy(workState = WorkState.FAILED, lastToolError = error)
        assertEquals(DetailExplanation(null, "本回合工具报错 · 权限被拒 · 10:00"),
            detailExplanation(failed, null, today = today, zoneId = zone))
        assertEquals(DetailExplanation(null, "其他回合工具报错 · 权限被拒 · 10:00"),
            detailExplanation(failed.copy(lastToolError = error.copy(turnId = "older-turn")), null, today = today, zoneId = zone))
    }

    @Test fun showsAnUnexplainedFailureAndADistinctPendingRequestTogether() {
        val failed = run.copy(workState = WorkState.FAILED)
        val failure = "未上报具体失败原因"
        assertEquals(DetailExplanation(null, failure), detailExplanation(failed, null))
        assertEquals(DetailExplanation("其他回合 · 等待你在电脑端回复 · 当前协议未上报具体提问内容", failure),
            detailExplanation(failed, pending(WorkState.AWAITING_REPLY, "other-turn")))
    }

    @Test fun keepsRunningAndHistoricalErrorsVisibleAndQualifiesCachedRunning() {
        val running = "正在电脑端执行，等待后续观察事件"
        assertEquals(DetailExplanation(running, null), detailExplanation(run, null))
        val prior = ToolError("error-a", waitStart, "other-turn", ToolErrorCode.TIMEOUT)
        assertEquals(DetailExplanation(running, "其他回合工具报错 · 超时 · 10:00"),
            detailExplanation(run.copy(lastToolError = prior), null, today = today, zoneId = zone))
        assertEquals(DetailExplanation("快照记录为运行中，等待同步当前状态", null),
            detailExplanation(run, null, link = LinkHealth.RELAY_DISCONNECTED))
        assertEquals(DetailExplanation("同步中 · 快照记录为运行中，等待确认当前状态", null),
            detailExplanation(run, null, link = LinkHealth.UNSYNCED))
    }

    @Test fun qualifiesOfflineAndUnsyncedWaitWithTheSnapshotDataTime() {
        val approval = pending(WorkState.APPROVAL_REQUESTED)
        assertEquals(listOf("等待自 10:00", "截至 10:00 已等 25 秒（上次快照）"),
            detailWaitContext(approval, dataTime.toString(), link = LinkHealth.COLLECTOR_STALE, today, zone))
        assertEquals(listOf("等待自 10:00", "截至 10:00 已等 25 秒（同步中）"),
            detailWaitContext(approval, dataTime.toString(), link = LinkHealth.UNSYNCED, today, zone))
        assertEquals(listOf("等待自 10:00", "已等 25 秒"),
            detailWaitContext(approval, dataTime.toString(), link = LinkHealth.ONLINE, today, zone))
        assertEquals("快照记录 · 等待你在电脑端确认审批 · 当前协议未上报具体审批内容",
            detailExplanation(run, approval, link = LinkHealth.RELAY_DISCONNECTED).status)
        assertEquals("同步中 · 快照记录 · 等待你在电脑端确认审批 · 当前协议未上报具体审批内容",
            detailExplanation(run, approval, link = LinkHealth.UNSYNCED).status)
    }

    @Test fun labelsCachedAndUnsyncedDataEvenWhenThereIsNoValidElapsedWait() {
        val reply = pending(WorkState.AWAITING_REPLY)
        assertEquals(listOf("等待自 10:00", "上次快照 · 数据时间未上报"),
            detailWaitContext(reply, null, link = LinkHealth.RELAY_DISCONNECTED, today, zone))
        assertEquals(listOf("截至数据时间 10:00（上次快照）"),
            detailWaitContext(null, dataTime.toString(), link = LinkHealth.COLLECTOR_STALE, today, zone))
        assertEquals(listOf("截至数据时间 10:00（同步中）"),
            detailWaitContext(null, dataTime.toString(), link = LinkHealth.UNSYNCED, today, zone))
        val earlierData = dataTime.minusSeconds(65).toString()
        assertEquals(listOf("等待自 10:00", "截至数据时间 09:59（上次快照）"),
            detailWaitContext(reply, earlierData, link = LinkHealth.RELAY_DISCONNECTED, today, zone))
    }

    @Test fun overviewUnsyncedNeverClaimsCurrentIdleAndRecentEndedReconcilesDetails() {
        val base = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
        val firstEmpty = base.copy(linkHealth = LinkHealth.UNSYNCED, macLastSeenAt = null,
            runs = emptyList(), pendingItems = emptyList(), summary = MonitorSummary(0, 0, 0, 0, 0))
        assertEquals(OverviewConclusion("同步中", "等待首次同步确认", null),
            overviewConclusion(firstEmpty, buildAttentionQueue(firstEmpty), overviewCounts(firstEmpty),
                DisplayMapper.link(TransportState.CONNECTED, firstEmpty)))

        val retainedIdle = base.copy(linkHealth = LinkHealth.ONLINE,
            runs = listOf(run.copy(workState = WorkState.COMPLETED, stateObservedAt = base.generatedAt)),
            pendingItems = emptyList(), summary = MonitorSummary(0, 0, 0, 0, 1))
        val link = DisplayMapper.link(TransportState.UNSYNCED, retainedIdle)
        assertEquals(LinkHealth.UNSYNCED, link)
        assertEquals(OverviewConclusion("同步中", "保留上次快照，等待确认最新状态", null),
            overviewConclusion(retainedIdle, buildAttentionQueue(retainedIdle), overviewCounts(retainedIdle), link))

        val retainedRunning = base.copy(linkHealth = LinkHealth.ONLINE, runs = listOf(run),
            pendingItems = emptyList(), summary = MonitorSummary(0, 1, 0, 0, 1))
        assertEquals(OverviewConclusion("暂未发现待处理或失败", "1 项运行中 · 等待确认最新状态", null, qualification = "同步中"),
            overviewConclusion(retainedRunning, buildAttentionQueue(retainedRunning), overviewCounts(retainedRunning),
                DisplayMapper.link(TransportState.UNSYNCED, retainedRunning)))

        val counts = overviewCounts(retainedIdle)
        assertEquals("最近结束 1", RunFilter.ENDED.chipLabel(counts))
        assertEquals(1, RunFilter.ENDED.visibleRuns(retainedIdle).size)
    }

    @Test fun detailStackRetainsParentTechExpansionAcrossChildRoundTrip() {
        val opened = toggleDetailTech(visitDetail(emptyList(), DetailVisit("parent")))
        assertTrue(opened.single().techExpanded)
        val child = visitDetail(opened, DetailVisit("child"))
        assertEquals(listOf(DetailVisit("parent", techExpanded = true), DetailVisit("child", techExpanded = false)), child)
        val returned = child.dropLast(1)
        assertTrue(returned.single().techExpanded)
        val jumpedBack = visitDetail(child, DetailVisit("parent"))
        assertEquals(listOf(DetailVisit("parent", techExpanded = true)), jumpedBack)
    }

    @Test fun usesConfirmedTaskOrFallsBackToSession() {
        assertEquals("确认任务" to run.taskId, detailTaskContext(run))
        assertEquals("会话" to run.sessionId, detailTaskContext(run.copy(taskId = null, taskIdConfirmed = false)))
    }

    @Test fun statusSummaryTracksPersistedModeAndIntervalAndLabelsPresets() {
        val active = LiveUpdateTrigger.ACTIVE_OR_ATTENTION
        val rotation = LiveUpdateTextMode.ROTATE_SUMMARY
        val focus = LiveUpdateTextMode.FOCUS_LABEL
        val short = LiveUpdateRotateInterval.ONE_SECOND
        val long = LiveUpdateRotateInterval.FIVE_SECONDS
        assertEquals("当前：多态轮播 · 轮播 1 秒", statusDisplaySummary(active, rotation, short))
        assertEquals("当前：多态轮播 · 轮播 5 秒", statusDisplaySummary(active, rotation, long))
        assertEquals("当前：单任务来源 · 轮播预设 5 秒", statusDisplaySummary(active, focus, long))
        assertEquals("当前：多态轮播 · 轮播预设 1 秒", statusDisplaySummary(LiveUpdateTrigger.OFF, rotation, short))
    }

    @Test fun materialSummaryTracksTheResolvedEffectAndPreservesItsReason() {
        val signals = SystemEffectSignals(37, false, 1f, true)
        val blur = resolveEffect(EffectMode.AUTO, signals)
        val low = resolveEffect(EffectMode.AUTO, signals.copy(powerSaveMode = true))
        val static = resolveEffect(EffectMode.SOFT_GLASS, signals.copy(apiLevel = 30))
        assertEquals("柔光玻璃 · 背景柔化", resolvedEffectSummary(blur))
        assertTrue(resolvedEffectSummary(static).startsWith("静态柔光 · 半透明卡片"))
        assertEquals("低效果 · 高不透明度底色 · 系统省电模式已开启", resolvedEffectSummary(low))
        assertFalse(blur.reduceMotion)
        assertTrue(low.reduceMotion)
    }

    @Test fun scrollCompactTrackerCompactsOnDownScrollExpandsOnUpAndTopAndIgnoresJitter() {
        val tracker = V3ScrollCompactTracker(compactThresholdPx = 90, expandTopPx = 40, deltaThresholdPx = 10)
        assertFalse(tracker.update(0, 0))
        assertFalse(tracker.update(0, 60))
        assertTrue(tracker.update(0, 120))
        // Small upward jitter under deltaThresholdPx keeps compact stable.
        assertTrue(tracker.update(0, 115))
        // Deliberate upward scroll restores full chrome.
        assertFalse(tracker.update(0, 95))
        // Moving down past first item compacts; jumping back near top expands.
        assertTrue(tracker.update(1, 20))
        assertFalse(tracker.update(0, 30))
        tracker.reset()
        assertFalse(tracker.compact)
    }

    @Test fun scrollCompactTrackerAccumulatesSmallHighRefreshStepsAndStartsExpandedOnScrolledTab() {
        val tracker = V3ScrollCompactTracker(compactThresholdPx = 90, expandTopPx = 40, deltaThresholdPx = 12)
        // Switching back to an already-scrolled tab initializes anchor without locking compact.
        assertFalse(tracker.update(2, 200))
        // Slow 3px/frame downward drag accumulates until reaching deltaThresholdPx (12px).
        assertFalse(tracker.update(2, 203))
        assertFalse(tracker.update(2, 206))
        assertFalse(tracker.update(2, 209))
        assertTrue(tracker.update(2, 212))
        // Continuing down drags the anchor forward so reversal expands promptly.
        assertTrue(tracker.update(2, 215))
        assertTrue(tracker.update(2, 218))
        // Slow 3px/frame upward drag accumulates from 218 until 206 (-12px).
        assertTrue(tracker.update(2, 215))
        assertTrue(tracker.update(2, 212))
        assertTrue(tracker.update(2, 209))
        assertFalse(tracker.update(2, 206))

        // Starting from top and dragging slowly 3px/frame eventually compacts past 90px.
        tracker.reset()
        assertFalse(tracker.update(0, 0))
        var compactedAt = -1
        for (offset in 3..105 step 3) {
            if (tracker.update(0, offset)) {
                compactedAt = offset
                break
            }
        }
        assertEquals(93, compactedAt)
    }

    @Test fun attentionV3HelpersCountSectionsFormatUrgentTimeAndFilterRedundantTags() {
        val approvalRun = run.copy(runId = "run-1", workState = WorkState.APPROVAL_REQUESTED, worktreeId = "wt-a")
        val replyRun = run.copy(runId = "run-2", workState = WorkState.AWAITING_REPLY, worktreeId = "wt-b")
        val failedRun = run.copy(
            runId = "run-3",
            workState = WorkState.FAILED,
            stateObservedAt = dataTime.toString(),
            lastToolError = ToolError("err-1", waitStart, run.turnId, ToolErrorCode.NONZERO_EXIT),
        )
        val approvalEntry = AttentionListEntry(
            approvalRun,
            PendingAttention(pending(WorkState.APPROVAL_REQUESTED).copy(runId = "run-1"), approvalRun),
        )
        val replyEntry = AttentionListEntry(
            replyRun,
            PendingAttention(pending(WorkState.AWAITING_REPLY).copy(runId = "run-2"), replyRun),
        )
        val failedEntry = AttentionListEntry(failedRun)

        val rows = buildAttentionRows(listOf(approvalEntry, replyEntry, failedEntry))
        assertEquals(
            mapOf(WorkState.APPROVAL_REQUESTED to 1, WorkState.AWAITING_REPLY to 1, WorkState.FAILED to 1),
            attentionSectionCounts(rows),
        )

        // Anchored list where a reply stays inside the approval section still counts accurately by rendered section.
        val anchoredRows = listOf(
            AttentionRow.Header(WorkState.APPROVAL_REQUESTED, "待审批"),
            AttentionRow.Entry(approvalEntry),
            AttentionRow.Entry(replyEntry, renderKey = "pending/run-2/old"),
        )
        assertEquals(mapOf(WorkState.APPROVAL_REQUESTED to 2), attentionSectionCounts(anchoredRows))

        assertEquals("已等 25 秒", attentionUrgentTimeLabel(approvalEntry, dataTime.toString(), today, zone))
        assertEquals("等待自 10:00", attentionUrgentTimeLabel(approvalEntry, null, today, zone))
        assertEquals("10:00", attentionUrgentTimeLabel(failedEntry, dataTime.toString(), today, zone))

        assertEquals("失败 · 异常退出 · 10:00", attentionErrorBoxText(failedRun, today, zone))
        assertNull(attentionErrorBoxText(approvalRun, today, zone))
        val priorErrorRun = approvalRun.copy(
            lastToolError = ToolError("err-0", waitStart, "older-turn", ToolErrorCode.TIMEOUT),
        )
        assertEquals("上回合工具报错 · 超时 · 10:00", attentionErrorBoxText(priorErrorRun, today, zone))

        val duplicateTitles = SnapshotTitles(
            listOf(
                approvalRun.copy(runTitle = "Same Title", worktreeId = "wt-a"),
                approvalRun.copy(runId = "run-dup", runTitle = "Same Title", worktreeId = "wt-a"),
            ),
            emptyList(),
        )
        assertEquals("#dup", attentionDisambiguationTag(approvalRun.copy(runId = "run-dup", runTitle = "Same Title", worktreeId = "wt-a"), duplicateTitles))

        val base = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
        assertEquals("${overviewCounts(base).runningCount} 项任务运行中 · 电脑在线", attentionEmptySubtitle(base))
        assertEquals(
            "${overviewCounts(base).runningCount} 项任务运行中 · 电脑心跳已过期",
            attentionEmptySubtitle(base.copy(linkHealth = LinkHealth.COLLECTOR_STALE)),
        )
        val underReportedSummary = base.copy(summary = base.summary.copy(runningCount = 0))
        assertEquals("${overviewCounts(underReportedSummary).runningCount} 项任务运行中 · 电脑在线", attentionEmptySubtitle(underReportedSummary))
    }

    @Test fun runDetailV3HelpersBuildHeroTimeMetadataTilesBlindSpotsAndTimeline() {
        val approval = pending(WorkState.APPROVAL_REQUESTED)
        assertEquals(
            DetailHeroTime("已等 25 秒", V3Tone.ATTENTION),
            detailHeroTimeLabel(run.copy(workState = WorkState.APPROVAL_REQUESTED), approval, dataTime.toString(), today, zone),
        )
        assertEquals(
            DetailHeroTime("失败时间 10:00", V3Tone.FAILED),
            detailHeroTimeLabel(run.copy(workState = WorkState.FAILED, stateObservedAt = dataTime.toString()), null, dataTime.toString(), today, zone),
        )
        assertEquals(
            DetailHeroTime("观察时间 10:00", V3Tone.MUTED),
            detailHeroTimeLabel(run.copy(stateObservedAt = dataTime.toString()), null, dataTime.toString(), today, zone),
        )

        assertEquals("主仓库根目录", detailWorktreeDisplay(run.copy(worktreeId = null)))
        assertEquals("wt-feature", detailWorktreeDisplay(run.copy(worktreeId = "wt-feature")))

        val base = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
        val project = base.projects.firstOrNull { it.projectId == run.projectId }
        val tilesWithTask = detailOptionalContextTiles(run.copy(taskId = "task-1", taskIdConfirmed = true, taskTitle = "修复中继", turnId = "turn-7"), project)
        assertEquals(
            listOf(
                DetailMetaTile("确认任务", "修复中继", monospace = false),
                DetailMetaTile("当前回合", "turn-7", monospace = true),
            ),
            tilesWithTask,
        )
        val tilesWithoutTask = detailOptionalContextTiles(run.copy(taskId = "task-1", taskIdConfirmed = false, turnId = "turn-7"), project)
        assertEquals(listOf(DetailMetaTile("当前回合", "turn-7", monospace = true)), tilesWithoutTask)

        assertTrue(detailCapabilityBlindSpots(Capabilities(Coverage.SUPPORTED, Coverage.SUPPORTED)).isEmpty())
        assertEquals(
            listOf("审批等待不可观察", "父子关联覆盖未知"),
            detailCapabilityBlindSpots(Capabilities(Coverage.UNSUPPORTED, Coverage.UNKNOWN)),
        )

        assertEquals(V3Tone.FAILED, timelineEventTone(EventType.TOOL_FAILED))
        assertEquals(V3Tone.ATTENTION, timelineEventTone(EventType.APPROVAL_REQUESTED))
        assertEquals(V3Tone.ENDED, timelineEventTone(EventType.APPROVAL_RESOLVED))
        assertEquals(V3Tone.MUTED, timelineEventTone(EventType.RUN_IDLE))
        assertEquals(V3Tone.RUNNING, timelineEventTone(EventType.TOOL_STARTED))

        val event = MonitorEvent(
            protocolVersion = 1,
            eventId = "ev-1",
            producerId = "p",
            producerEpoch = "e",
            seq = 1L,
            observedAt = dataTime.toString(),
            eventType = EventType.TOOL_FAILED,
            isReplay = true,
            payload = RunPayload(
                source = Source.CODEX_CLI,
                projectId = run.projectId,
                worktreeId = "wt-main",
                taskId = null,
                taskIdConfirmed = false,
                runId = run.runId,
                parentRunId = null,
                sessionId = run.sessionId,
                turnId = "turn-2",
                requestId = null,
                capabilities = run.capabilities,
                errorCode = ToolErrorCode.TIMEOUT,
            ),
        )
        assertEquals(
            "错误码：超时 · Codex CLI · 工作树 wt-main · 回合 turn-2 · 历史补洞",
            timelineEventSubtitle(event, isReplay = true),
        )
    }

    @Test fun settingsAndDiagnosticsV3HelpersFormatConnectionAndLogEntries() {
        val ready = LiveUpdateDiagnostics(apiSupported = true, canPostPromoted = true)
        val denied = LiveUpdateDiagnostics(apiSupported = true, canPostPromoted = false)
        val unsupported = LiveUpdateDiagnostics(apiSupported = false, canPostPromoted = false)

        assertEquals("中继已连接 · 快照 v48 · Live Updates 已就绪", settingsConnectionSubtitle(TransportState.CONNECTED, 48L, ready))
        assertEquals("中继未连接 · Live Updates 未授权", settingsConnectionSubtitle(TransportState.DISCONNECTED, null, denied))
        assertEquals("正在同步 · 快照 v3 · Live Updates 不支持", settingsConnectionSubtitle(TransportState.UNSYNCED, 3L, unsupported))

        assertEquals("monitor.example.com", settingsRelayHostDisplay("https://monitor.example.com", null))
        assertEquals("尚未配置", settingsRelayHostDisplay("not-a-url", null))

        assertEquals("已授权" to V3Tone.ENDED, diagnosticsLiveUpdateSummary(ready))
        assertEquals("未授权" to V3Tone.ATTENTION, diagnosticsLiveUpdateSummary(denied))
        assertEquals("不支持" to V3Tone.MUTED, diagnosticsLiveUpdateSummary(unsupported))

        assertEquals(
            DiagnosticLogItem("19:44", "关键提醒 · 128 ms", V3Tone.ENDED),
            parseDiagnosticLogEntry("2026-12-05 19:44:12 CST  关键提醒 · 128 ms"),
        )
        assertEquals(
            DiagnosticLogItem("19:41", "重连 #2", V3Tone.ATTENTION),
            parseDiagnosticLogEntry("2026-12-05 19:41:00 CST  重连 #2"),
        )
        assertEquals(
            DiagnosticLogItem("19:40", "中继未连接", V3Tone.FAILED),
            parseDiagnosticLogEntry("2026-12-05 19:40:00 CST  中继未连接"),
        )
        assertEquals(
            DiagnosticLogItem(null, "进程启动 PID 1234", V3Tone.RUNNING),
            parseDiagnosticLogEntry("进程启动 PID 1234"),
        )

        val lanActive = ConnectionProfile("lan-1", ConnectionMode.LAN, "Zephyr-PC", "https://192.168.31.70:8765/")
        val remoteActive = ConnectionProfile("rem-1", ConnectionMode.REMOTE, "relay.example.com", "https://relay.example.com/")
        assertEquals(
            ActiveConnectionDiagnosticSummary("Zephyr-PC", "Zephyr-PC", "局域网", "192.168.31.70:8765"),
            formatDiagnosticsActiveProfile(lanActive, TransportState.CONNECTED),
        )
        assertEquals(
            ActiveConnectionDiagnosticSummary("relay.example.com", "relay.example.com", "远程中继", "relay.example.com"),
            formatDiagnosticsActiveProfile(remoteActive, TransportState.CONNECTED),
        )
        assertEquals(
            ActiveConnectionDiagnosticSummary("中继未连接", "尚未连接", "未配置", "—"),
            formatDiagnosticsActiveProfile(null, TransportState.DISCONNECTED),
        )
    }
}
