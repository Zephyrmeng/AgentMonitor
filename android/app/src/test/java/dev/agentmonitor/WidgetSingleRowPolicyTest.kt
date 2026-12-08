package dev.agentmonitor

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WidgetSingleRowPolicyTest {
    private val zone = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 5)
    private val std2x1 = SingleRowMetrics(widthDp = 170f, heightDp = 68f, fontScale = 1f)
    private val narrow2x1 = SingleRowMetrics(widthDp = 142f, heightDp = 58f, fontScale = 1f)
    private val std4x1 = SingleRowMetrics(widthDp = 352f, heightDp = 68f, fontScale = 1f)
    private val large4x1 = SingleRowMetrics(widthDp = 296f, heightDp = 58f, fontScale = 1.3f)
    private val large2x1 = SingleRowMetrics(widthDp = 142f, heightDp = 58f, fontScale = 1.3f)

    private fun run(
        id: String,
        source: Source,
        state: WorkState,
        projectId: String = "proj-am",
        projectName: String? = "AgentMonitor",
        title: String? = "任务-$id",
        parentRunId: String? = null,
        observedAt: String = "2026-12-05T13:17:00Z",
    ) = MonitorRun(
        source = source,
        projectId = projectId,
        worktreeId = null,
        taskId = if (parentRunId != null) "task-parent" else null,
        taskIdConfirmed = parentRunId != null,
        runId = id,
        parentRunId = parentRunId,
        sessionId = "sess-$id",
        turnId = "turn-$id",
        workState = state,
        capabilities = Capabilities(Coverage.UNKNOWN, Coverage.UNKNOWN),
        lastToolError = null,
        stateObservedAt = observedAt,
        projectName = projectName,
        taskTitle = null,
        runTitle = title,
    )

    private fun snapshot(
        runs: List<MonitorRun>,
        pending: List<PendingItem> = emptyList(),
        projects: List<MonitorProject> = emptyList(),
        link: LinkHealth = LinkHealth.ONLINE,
        asOf: String = "2026-12-05T13:17:00Z",
        totalRuns: Int = runs.size,
        summaryOverride: MonitorSummary? = null,
    ): MonitorSnapshot {
        val summary = summaryOverride ?: MonitorSummary(
            pendingAttentionCount = pending.size,
            runningCount = runs.count { it.workState == WorkState.RUNNING },
            failedCount = runs.count { it.workState == WorkState.FAILED },
            recentEndedCount = runs.count { it.workState in setOf(WorkState.TURN_ENDED, WorkState.COMPLETED, WorkState.FAILED, WorkState.CANCELLED) },
            totalRuns = totalRuns,
        )
        return MonitorSnapshot(
            protocolVersion = 1, readOnly = true, snapshotVersion = 1, authorityId = "auth-1",
            generatedAt = asOf, macLastSeenAt = asOf, dataAsOf = asOf, cursorSeq = 1, linkHealth = link,
            summary = summary, pendingItems = pending, projects = projects, runs = runs,
            capabilitiesSummary = CapabilitiesSummary(CoverageCounts(0, 0, 0), CoverageCounts(0, 0, 0)),
        )
    }

    private fun pendingFor(run: MonitorRun, since: String = run.stateObservedAt) = PendingItem(
        run.projectId, run.runId, run.sessionId, run.turnId, "req-${run.runId}", run.workState, since,
    )

    private fun status(
        snapshot: MonitorSnapshot?,
        link: LinkHealth = LinkHealth.ONLINE,
        isSample: Boolean = false,
        connection: ConnectionStatus? = null,
        surface: WidgetSurfaceStyle = WidgetSurfaceStyle.SOFT_GLASS_STATIC,
        backdrop: WidgetBackdropStyle = WidgetBackdropStyle.PURE_WHITE,
    ) = WidgetStatus(
        snapshot = snapshot, link = link, isSample = isSample,
        backgroundRes = resolveWidgetBackdropRes(backdrop, surface),
        showCounts = true, fontScale = 1f, connection = connection,
        surfaceStyle = surface, backdropStyle = backdrop,
    )

    @Test
    fun groupsMergeCodexSubAgentsAndIsolateUnmappedSameNameProjects() {
        val codexMain = run("run-cx-1", Source.CODEX_CLI, WorkState.RUNNING, "proj-am", "AgentMonitor", "构建验证", observedAt = "2026-12-05T13:16:00Z")
        val codexChild = run("run-cx-2", Source.CODEX_DESKTOP, WorkState.APPROVAL_REQUESTED, "proj-am", "AgentMonitor", "修复 release 签名配置", parentRunId = "run-cx-1", observedAt = "2026-12-05T13:17:00Z")
        val agMain = run("run-ag-1", Source.ANTIGRAVITY, WorkState.RUNNING, "proj-am", "AgentMonitor", "核对单行布局", observedAt = "2026-12-05T13:16:30Z")
        val unmappedSameName = run("run-un-1", Source.CODEX_CLI, WorkState.RUNNING, UNMAPPED_PROJECT, "AgentMonitor", "未映射同名目录", observedAt = "2026-12-05T13:15:00Z")
        val unmappedOther = run("run-un-2", Source.CODEX_CLI, WorkState.RUNNING, UNMAPPED_PROJECT, "OtherDir", "另一个未映射目录", observedAt = "2026-12-05T13:14:00Z")
        val snap = snapshot(
            runs = listOf(codexMain, codexChild, agMain, unmappedSameName, unmappedOther),
            pending = listOf(pendingFor(codexChild)),
        )

        val groups = buildWidgetProjectGroups(snap)
        assertEquals(4, groups.size)
        val mergedCodex = groups[0]
        assertEquals(WidgetAgentBrand.CODEX, mergedCodex.brand)
        assertEquals("proj-am", mergedCodex.projectKey)
        assertEquals(2, mergedCodex.totalCount)
        assertEquals(1, mergedCodex.approvalCount)
        assertEquals(1, mergedCodex.runningCount)
        assertEquals("run-cx-2", mergedCodex.focusRun.runId)

        val isolatedKeys = groups.map { it.projectKey to it.brand }
        assertEquals(4, isolatedKeys.distinct().size)
        assertTrue(groups.any { it.projectKey.startsWith("$UNMAPPED_PROJECT/name/") && it.projectName == "AgentMonitor" && it.totalCount == 1 })
        assertTrue(groups.any { it.projectKey.startsWith("$UNMAPPED_PROJECT/name/") && it.projectName == "OtherDir" && it.totalCount == 1 })
    }

    @Test
    fun activeAttentionConcurrentScenarioPlansMiniAndStripWithUnambiguousCopy() {
        val cxApprove = run("run-cx-sign", Source.CODEX_CLI, WorkState.APPROVAL_REQUESTED, "proj-am", "AgentMonitor", "修复 release 签名配置", observedAt = "2026-12-05T13:16:00Z")
        val cxRun = run("run-cx-run", Source.CODEX_DESKTOP, WorkState.RUNNING, "proj-am", "AgentMonitor", "执行单测", parentRunId = "run-cx-sign", observedAt = "2026-12-05T13:16:30Z")
        val agReply = run("run-ag-reply", Source.ANTIGRAVITY, WorkState.AWAITING_REPLY, "proj-am", "AgentMonitor", "确认 2×1 交互方案", observedAt = "2026-12-05T13:16:40Z")
        val agRun = run("run-ag-run", Source.ANTIGRAVITY, WorkState.RUNNING, "proj-am", "AgentMonitor", "检查资源", observedAt = "2026-12-05T13:16:50Z")
        val clFail = run("run-cl-tls", Source.CLAUDE_CODE, WorkState.FAILED, "proj-gw", "infra-gateway", "核验中继 TLS 脚本", observedAt = "2026-12-05T13:15:00Z")
        val snap = snapshot(
            runs = listOf(cxApprove, cxRun, agReply, agRun, clFail),
            pending = listOf(pendingFor(cxApprove, "2026-12-05T13:16:00Z"), pendingFor(agReply, "2026-12-05T13:16:40Z")),
        )
        val st = status(snap)

        val miniWide = planMini2x1(st, std2x1, zone, today)
        assertEquals(3, miniWide.slides.size)
        assertTrue(miniWide.shouldAutoFlip)
        assertEquals(MonitorRoute.StatusSmart, miniWide.cardRoute)
        assertEquals(SingleRowAlertPin("▲2", R.color.attention, R.drawable.widget_alert_pin_attention_bg), miniWide.alertPin)
        assertTrue(miniWide.slides.all { it.pageLabel == null })
        assertEquals("▲ 1 待批 · 1 运行", miniWide.slides[0].subtitle)
        assertEquals("▲ 1 待答 · 1 运行", miniWide.slides[1].subtitle)
        assertEquals("✕ 1 失败", miniWide.slides[2].subtitle)
        assertEquals(R.color.attention, miniWide.slides[0].subtitleColorRes)
        assertEquals(R.color.failed, miniWide.slides[2].subtitleColorRes)

        val miniNarrow = planMini2x1(st, narrow2x1, zone, today)
        assertEquals("▲1待批·1运行", miniNarrow.slides[0].subtitle)
        assertEquals("▲1待答·1运行", miniNarrow.slides[1].subtitle)
        assertEquals("✕ 1 失败", miniNarrow.slides[2].subtitle)
        assertFalse(miniNarrow.slides[0].subtitle.contains("对话"))

        val strip = planStrip4x1(st, std4x1, zone, today)
        assertEquals(3, strip.slides.size)
        assertTrue(strip.shouldAutoFlip)
        assertEquals("· 2 对话", strip.slides[0].countLabel)
        assertEquals("1/3", strip.slides[0].pageLabel)
        assertEquals("▲ 待审批", strip.slides[0].focusState)
        assertEquals("修复 release 签名配置", strip.slides[0].focusTitle)
        assertEquals(MonitorRoute.RunDetail("run-cx-sign"), strip.slides[0].route)
        assertEquals("▲ 待答复", strip.slides[1].focusState)
        assertEquals(MonitorRoute.RunDetail("run-ag-reply"), strip.slides[1].route)
        assertEquals("✕ 失败", strip.slides[2].focusState)
        assertEquals(MonitorRoute.RunDetail("run-cl-tls"), strip.slides[2].route)
        assertEquals("▲ 待处理 2", strip.rightZone.pillLabel)
        assertEquals("21:17", strip.rightZone.timeLabel)
        assertTrue(strip.rightZone.isOnlineTimeDot)
        assertEquals(MonitorRoute.Attention, strip.rightZone.route)
    }

    @Test
    fun pureRunningAndFailedOnlyScenariosShowPageNumberOrFailedPin() {
        val runs = listOf(
            run("r1", Source.ANTIGRAVITY, WorkState.RUNNING, "p1", "AgentMonitor", "梳理像素预算"),
            run("r2", Source.ANTIGRAVITY, WorkState.RUNNING, "p1", "AgentMonitor", "补齐单测"),
            run("r3", Source.CODEX_CLI, WorkState.RUNNING, "p2", "smart-home", "重构 BLE 状态机"),
            run("r4", Source.CLAUDE_CODE, WorkState.RUNNING, "p3", "docs-site", "校对文档"),
        )
        val runningStatus = status(snapshot(runs = runs, asOf = "2026-12-05T13:19:00Z"))
        val mini = planMini2x1(runningStatus, std2x1, zone, today)
        assertNull(mini.alertPin)
        assertEquals(listOf("1/3", "2/3", "3/3"), mini.slides.map { it.pageLabel })
        assertEquals("● 2 个对话运行", mini.slides[0].subtitle)
        assertEquals(R.color.text_secondary, mini.slides[0].subtitleColorRes)
        assertEquals("● 2 对话运行", planMini2x1(runningStatus, narrow2x1, zone, today).slides[0].subtitle)

        val strip = planStrip4x1(runningStatus, std4x1, zone, today)
        assertEquals("● 共 4 运行", strip.rightZone.pillLabel)
        assertEquals(R.drawable.widget_pill_running_bg, strip.rightZone.pillBgRes)
        assertEquals("21:19", strip.rightZone.timeLabel)
        assertEquals(MonitorRoute.Overview, strip.rightZone.route)

        val failedOnly = status(snapshot(runs = listOf(
            run("f1", Source.CLAUDE_CODE, WorkState.FAILED, "p1", "gateway", "证书失败"),
            run("f2", Source.CLAUDE_CODE, WorkState.RUNNING, "p1", "gateway", "回滚检查"),
            run("f3", Source.CODEX_CLI, WorkState.RUNNING, "p2", "worker", "日志同步"),
        )))
        val miniFailed = planMini2x1(failedOnly, std2x1, zone, today)
        assertEquals(SingleRowAlertPin("✕1", R.color.failed, R.drawable.widget_alert_pin_failed_bg), miniFailed.alertPin)
        assertEquals(MonitorRoute.RunDetail("f1"), miniFailed.cardRoute)
        assertEquals("✕ 1 失败 · 1 运行", miniFailed.slides[0].subtitle)
        assertEquals("✕1失败·1运行", planMini2x1(failedOnly, narrow2x1, zone, today).slides[0].subtitle)
        val stripFailed = planStrip4x1(failedOnly, std4x1, zone, today)
        assertEquals("✕ 失败 1", stripFailed.rightZone.pillLabel)
        assertEquals(MonitorRoute.Attention, stripFailed.rightZone.route)

        val twoFailures = status(snapshot(runs = listOf(
            run("f1", Source.CLAUDE_CODE, WorkState.FAILED, "p1", "gateway", "证书失败"),
            run("f2", Source.CODEX_CLI, WorkState.FAILED, "p2", "worker", "日志失败"),
        )))
        assertEquals(MonitorRoute.StatusSmart, planMini2x1(twoFailures, std2x1, zone, today).cardRoute)
    }

    @Test
    fun idleAndUnconfirmedEmptyStatesStayHonestAndDeduplicated() {
        val idleSnap = snapshot(runs = emptyList(), asOf = "2026-12-05T13:20:00Z")
        val miniIdle = planMini2x1(status(idleSnap), std2x1, zone, today)
        assertFalse(miniIdle.shouldAutoFlip)
        assertEquals(1, miniIdle.slides.size)
        assertEquals(R.drawable.ic_halo_agent_system_idle, miniIdle.slides[0].badgeIconRes)
        assertEquals("无活跃对话", miniIdle.slides[0].title)
        assertEquals("✓ 在线 · 21:20", miniIdle.slides[0].subtitle)
        assertEquals("✓ 在线 · 21:20", planMini2x1(status(idleSnap), narrow2x1, zone, today).slides[0].subtitle)
        val xiaomi17Pro2x1 = SingleRowMetrics(widthDp = 158.6f, heightDp = 63f, fontScale = 1f)
        assertTrue(xiaomi17Pro2x1.isNarrow2x1)
        assertEquals("✓ 在线 · 21:20", planMini2x1(status(idleSnap), xiaomi17Pro2x1, zone, today).slides[0].subtitle)

        val stripIdle = planStrip4x1(status(idleSnap), std4x1, zone, today)
        assertFalse(stripIdle.shouldAutoFlip)
        assertEquals(R.drawable.ic_halo_agent_system_idle, stripIdle.slides[0].badgeIconRes)
        assertEquals("无活跃对话", stripIdle.slides[0].projectName)
        assertEquals("电脑在线", stripIdle.slides[0].focusState)
        assertEquals("等待新任务", stripIdle.slides[0].focusTitle)
        assertTrue("Idle 4x1 must show unified online dot", stripIdle.slides[0].showOnlineDot)
        assertEquals("✓ 空闲", stripIdle.rightZone.pillLabel)
        assertEquals("21:20", stripIdle.rightZone.timeLabel)
        assertTrue(stripIdle.rightZone.isOnlineTimeDot)

        val missingRuns = idleSnap.copy(summary = idleSnap.summary.copy(totalRuns = 2))
        val unknownRun = snapshot(runs = listOf(run("u1", Source.UNKNOWN, WorkState.UNKNOWN)), asOf = "2026-12-05T13:20:00Z")
        for (unconfirmedSnap in listOf(missingRuns, unknownRun)) {
            val miniUnconfirmed = planMini2x1(status(unconfirmedSnap), std2x1, zone, today)
            assertEquals("状态未确认", miniUnconfirmed.slides[0].title)
            assertEquals(R.drawable.ic_halo_agent_system_muted, miniUnconfirmed.slides[0].badgeIconRes)
            assertEquals(MonitorRoute.Overview, miniUnconfirmed.cardRoute)
            val stripUnconfirmed = planStrip4x1(status(unconfirmedSnap), std4x1, zone, today)
            assertEquals("状态未确认", stripUnconfirmed.slides[0].projectName)
            assertEquals("状态未确认", stripUnconfirmed.rightZone.pillLabel)
            assertEquals(R.drawable.ic_halo_agent_system_muted, stripUnconfirmed.slides[0].badgeIconRes)
        }
    }

    @Test
    fun timeoutUnpairedAndOfflineStatesRespectTimeAndRoutes() {
        val verifiedAt = Instant.parse("2026-12-05T12:42:00Z")
        val timeoutStatus = status(
            snapshot = null,
            link = LinkHealth.RELAY_DISCONNECTED,
            connection = ConnectionStatus(ConnectionPhase.STOPPED_TIMEOUT, verifiedAt),
        )
        val miniTimeout = planMini2x1(timeoutStatus, std2x1, zone, today)
        assertFalse(miniTimeout.shouldAutoFlip)
        assertEquals(R.drawable.ic_halo_agent_system_muted, miniTimeout.slides[0].badgeIconRes)
        assertEquals("监控已暂停", miniTimeout.slides[0].title)
        assertEquals("○ 20:42 · 打开恢复", miniTimeout.slides[0].subtitle)
        assertEquals("○ 20:42 · 恢复", planMini2x1(timeoutStatus, narrow2x1, zone, today).slides[0].subtitle)
        assertEquals(MonitorRoute.ResumeMonitoring, miniTimeout.cardRoute)

        val stripTimeout = planStrip4x1(timeoutStatus, std4x1, zone, today)
        assertFalse(stripTimeout.shouldAutoFlip)
        assertEquals("监控已暂停", stripTimeout.slides[0].projectName)
        assertEquals("○ 同步超时", stripTimeout.slides[0].focusState)
        assertEquals("打开恢复", stripTimeout.rightZone.pillLabel)
        assertEquals("止 20:42", stripTimeout.rightZone.timeLabel)
        assertFalse(stripTimeout.rightZone.isOnlineTimeDot)
        assertEquals(MonitorRoute.ResumeMonitoring, stripTimeout.slides[0].route)
        assertEquals(MonitorRoute.ResumeMonitoring, stripTimeout.rightZone.route)

        val unpairedStatus = status(
            snapshot = null,
            link = LinkHealth.UNSYNCED,
            connection = ConnectionStatus(ConnectionPhase.UNCONFIGURED, null),
        )
        val miniUnpaired = planMini2x1(unpairedStatus, std2x1, zone, today)
        assertEquals("尚未连接电脑", miniUnpaired.slides[0].title)
        assertEquals("○ 点此扫码配对", miniUnpaired.slides[0].subtitle)
        assertEquals("○ 扫码配对", planMini2x1(unpairedStatus, narrow2x1, zone, today).slides[0].subtitle)
        assertEquals(MonitorRoute.Overview, miniUnpaired.cardRoute)

        val stripUnpaired = planStrip4x1(unpairedStatus, std4x1, zone, today)
        assertEquals("打开应用", stripUnpaired.rightZone.pillLabel)
        assertNull("Unpaired 4x1 must hide time row instead of showing orphan dash", stripUnpaired.rightZone.timeLabel)
        assertEquals(MonitorRoute.Overview, stripUnpaired.slides[0].route)
        assertEquals(MonitorRoute.Overview, stripUnpaired.rightZone.route)

        val staleLinkStatus = status(snapshot(runs = emptyList(), link = LinkHealth.COLLECTOR_STALE), link = LinkHealth.COLLECTOR_STALE)
        val stripStale = planStrip4x1(staleLinkStatus, std4x1, zone, today)
        assertEquals("电脑心跳过期", stripStale.slides[0].projectName)
        assertEquals("21:17", stripStale.rightZone.timeLabel)
        assertFalse(stripStale.rightZone.isOnlineTimeDot)
        assertEquals(MonitorRoute.Overview, stripStale.rightZone.route)
    }

    @Test
    fun largeFontDegradationPreservesPrimaryCopyAlertPinAndSyncTime() {
        val r1 = run("r1", Source.CODEX_CLI, WorkState.APPROVAL_REQUESTED, "p1", "AgentMonitor", "确认发布签名")
        val r2 = run("r2", Source.ANTIGRAVITY, WorkState.RUNNING, "p2", "infra-gateway", "检查路由")
        val snap = snapshot(runs = listOf(r1, r2), pending = listOf(pendingFor(r1)))
        val st = status(snap)

        val mini = planMini2x1(st, large2x1, zone, today)
        assertTrue(mini.slides.all { !it.showSubtitle && it.pageLabel == null })
        assertEquals("AgentMonitor", mini.slides[0].title)
        assertEquals("▲1", mini.alertPin?.label)

        val strip = planStrip4x1(st, large4x1, zone, today)
        assertTrue(strip.slides.all { it.countLabel == null && it.pageLabel == null })
        assertEquals("AgentMonitor", strip.slides[0].projectName)
        assertEquals("▲ 待审批", strip.slides[0].focusState)
        assertEquals("确认发布签名", strip.slides[0].focusTitle)
        assertEquals("▲1", strip.rightZone.pillLabel)
        assertEquals("21:17", strip.rightZone.timeLabel)

        val runningOnly = status(snapshot(runs = listOf(r2)))
        assertEquals("●1", planStrip4x1(runningOnly, large4x1, zone, today).rightZone.pillLabel)

        val unpaired = status(null, LinkHealth.UNSYNCED, connection = ConnectionStatus(ConnectionPhase.UNCONFIGURED, null))
        assertEquals("连接", planStrip4x1(unpaired, large4x1, zone, today).rightZone.pillLabel)
        assertNull(planStrip4x1(unpaired, large4x1, zone, today).rightZone.timeLabel)
    }

    @Test
    fun capsAtEightSlidesStopsFlipOnPowerSaveOrReduceMotionAndGuardsSampleRoutes() {
        val runs = (1..10).map { i ->
            run("run-$i", Source.ANTIGRAVITY, WorkState.RUNNING, "proj-$i", "Project-$i", "任务 $i")
        }
        val st = status(snapshot(runs = runs), isSample = true)

        val mini = planMini2x1(st, std2x1, zone, today, displayIndexOffset = 10)
        assertEquals(SINGLE_ROW_MAX_SLIDES, mini.slides.size)
        assertEquals("1/8", mini.slides.first().pageLabel)
        assertEquals("8/8", mini.slides.last().pageLabel)
        assertEquals(2, mini.displayIndexOffset)
        assertTrue(mini.shouldAutoFlip)
        assertEquals(MonitorRoute.Overview, mini.cardRoute)

        val stripSample = planStrip4x1(st, std4x1, zone, today)
        assertEquals(SINGLE_ROW_MAX_SLIDES, stripSample.slides.size)
        assertEquals("● 共 10 运行", stripSample.rightZone.pillLabel)
        assertTrue(stripSample.slides.all { it.route == MonitorRoute.Overview })

        assertFalse(planMini2x1(st, std2x1.copy(powerSave = true), zone, today).shouldAutoFlip)
        assertFalse(planMini2x1(st, std2x1.copy(reduceMotion = true), zone, today).shouldAutoFlip)
        assertFalse(planStrip4x1(st, std4x1.copy(powerSave = true), zone, today).shouldAutoFlip)
        assertFalse(planStrip4x1(st, std4x1.copy(reduceMotion = true), zone, today).shouldAutoFlip)

        val singleSlide = status(snapshot(runs = listOf(runs.first())))
        assertFalse(planMini2x1(singleSlide, std2x1, zone, today, displayIndexOffset = 3).shouldAutoFlip)
        assertEquals(0, planMini2x1(singleSlide, std2x1, zone, today, displayIndexOffset = 3).displayIndexOffset)
        assertNull(planMini2x1(singleSlide, std2x1, zone, today).alertPin)

        val codes = buildSet {
            for (widgetId in listOf(1, 2, 17, 100)) {
                for (salt in listOf(1, 2)) {
                    for (slot in 0..8) {
                        val code = singleRowRequestCode(widgetId, slot, salt)
                        assertTrue(code >= 0)
                        add(code)
                    }
                }
            }
        }
        assertEquals(4 * 2 * 9, codes.size)
        assertNotEquals(
            resolveSingleRowBackdropRes(WidgetBackdropStyle.PURE_WHITE, WidgetSurfaceStyle.SOFT_GLASS_STATIC),
            resolveSingleRowBackdropRes(WidgetBackdropStyle.PURE_WHITE, WidgetSurfaceStyle.LOW_EFFECT),
        )
    }

    @Test
    fun sampleUrgentRoutesFallbackToAttentionAndMixedGroupCopyStaysUnambiguous() {
        val sampleApprove = run("s1", Source.CODEX_CLI, WorkState.APPROVAL_REQUESTED, "p1", "AgentMonitor", "待批操作")
        val sampleReply = run("s2", Source.CODEX_DESKTOP, WorkState.AWAITING_REPLY, "p1", "AgentMonitor", "待答问题")
        val sampleFail = run("s3", Source.CLAUDE_CODE, WorkState.FAILED, "p2", "gateway", "部署失败")
        val snap = snapshot(
            runs = listOf(sampleApprove, sampleReply, sampleFail),
            pending = listOf(pendingFor(sampleApprove), pendingFor(sampleReply)),
        )

        val stripSample = planStrip4x1(status(snap, isSample = true), std4x1, zone, today)
        assertEquals(listOf(MonitorRoute.Attention, MonitorRoute.Attention), stripSample.slides.map { it.route })

        val miniBoundaryNarrow = planMini2x1(status(snap), std2x1.copy(widthDp = 168f), zone, today)
        val miniBoundaryWide = planMini2x1(status(snap), std2x1.copy(widthDp = 169f), zone, today)
        assertEquals("▲1待批·1待答", miniBoundaryNarrow.slides[0].subtitle)
        assertEquals("▲ 1 待批 · 1 待答", miniBoundaryWide.slides[0].subtitle)

        val withRun = snapshot(
            runs = listOf(sampleApprove, sampleReply, run("s4", Source.CODEX_CLI, WorkState.RUNNING, "p1", "AgentMonitor", "构建中")),
            pending = listOf(pendingFor(sampleApprove), pendingFor(sampleReply)),
        )
        assertEquals("▲ 2 待处理 · 1 运行", planMini2x1(status(withRun), std2x1, zone, today).slides[0].subtitle)
        assertEquals("▲2待处理·1运行", planMini2x1(status(withRun), narrow2x1, zone, today).slides[0].subtitle)

        val unpairedWaiting = snapshot(
            runs = listOf(
                run("w1", Source.CODEX_CLI, WorkState.APPROVAL_REQUESTED, "p1", "AgentMonitor", "未配对等待"),
                run("w2", Source.ANTIGRAVITY, WorkState.RUNNING, "p2", "gateway", "常规运行"),
            ),
            pending = emptyList(),
        )
        assertEquals("状态未确认", planStrip4x1(status(unpairedWaiting), std4x1, zone, today).rightZone.pillLabel)
        val miniUnpairedWait = planMini2x1(status(unpairedWaiting), std2x1, zone, today)
        assertEquals(
            SingleRowAlertPin("▲1", R.color.attention, R.drawable.widget_alert_pin_attention_bg),
            miniUnpairedWait.alertPin,
        )

        assertEquals(MonitorRoute.Attention, planMini2x1(status(snap, isSample = true), std2x1, zone, today).cardRoute)
        assertEquals(MonitorRoute.Overview, planMini2x1(status(snapshot(runs = emptyList()), isSample = true), std2x1, zone, today).cardRoute)
        assertEquals(MonitorRoute.StatusSmart, planMini2x1(status(snap, isSample = false), std2x1, zone, today).cardRoute)

        assertEquals(R.layout.widget_mini_2x1, mini2x1RootLayoutRes(true))
        assertEquals(R.layout.widget_mini_2x1_static, mini2x1RootLayoutRes(false))
        assertEquals(R.layout.widget_strip_4x1, strip4x1RootLayoutRes(true))
        assertEquals(R.layout.widget_strip_4x1_static, strip4x1RootLayoutRes(false))
        assertEquals(listOf(0 to "a", 1 to "b", 2 to "c"), selectSlidesForRender(listOf("a", "b", "c"), true, 1))
        assertEquals(listOf(1 to "b"), selectSlidesForRender(listOf("a", "b", "c"), false, 1))
        val pin3 = SingleRowAlertPin("▲12", R.color.attention, R.drawable.widget_alert_pin_attention_bg)
        assertEquals(0, alertPinReserveEndDp(null, 1.3f))
        assertTrue(alertPinReserveEndDp(pin3, 1.3f) > alertPinReserveEndDp(pin3, 1.0f))
    }

    @Test
    fun pureWhiteHaloIconsAndLegacyRetirementGuardsWorkCleanly() {
        val runs = listOf(
            run("wb-1", Source.WORKBUDDY, WorkState.RUNNING, "p1", "WorkApp", "生成周报", observedAt = "2026-12-05T13:17:04Z"),
            run("km-1", Source.KIMI_CODE, WorkState.RUNNING, "p2", "KimiRepo", "审查 PR", observedAt = "2026-12-05T13:17:03Z"),
            run("zc-1", Source.ZCODE, WorkState.RUNNING, "p3", "ZCodeApp", "跑通构建", observedAt = "2026-12-05T13:17:02Z"),
            run("qw-1", Source.QWEN_CODE, WorkState.RUNNING, "p4", "QwenRepo", "补齐单测", observedAt = "2026-12-05T13:17:01Z"),
        )
        val snap = snapshot(runs = runs)
        val pureWhiteStatus = status(snap, backdrop = WidgetBackdropStyle.PURE_WHITE)
        val lowFxStatus = status(snap, surface = WidgetSurfaceStyle.LOW_EFFECT, backdrop = WidgetBackdropStyle.PURE_WHITE)

        assertEquals(R.drawable.widget_pure_white_bg, pureWhiteStatus.backgroundRes)
        assertEquals(R.drawable.widget_single_pure_white_bg, pureWhiteStatus.singleRowBackgroundRes)
        assertEquals(R.color.widget_pure_white_metric_bg, pureWhiteStatus.metricBgColorRes)
        assertEquals(R.drawable.widget_single_right_zone_pure_white_bg, pureWhiteStatus.singleRowRightZoneBgRes)
        assertEquals(R.drawable.widget_low_fx_bg, lowFxStatus.backgroundRes)
        assertEquals(R.drawable.widget_single_low_fx_bg, lowFxStatus.singleRowBackgroundRes)
        assertEquals(R.color.widget_metric_bg, lowFxStatus.metricBgColorRes)

        val miniWhite = planMini2x1(pureWhiteStatus, std2x1, zone, today)
        assertEquals(R.drawable.widget_single_pure_white_bg, miniWhite.backgroundRes)
        assertEquals(
            listOf(
                R.drawable.ic_halo_agent_workbuddy, R.drawable.ic_halo_agent_kimi,
                R.drawable.ic_halo_agent_zcode, R.drawable.ic_halo_agent_qwen,
            ),
            miniWhite.slides.map { it.badgeIconRes },
        )

        val stripWhite = planStrip4x1(pureWhiteStatus, std4x1, zone, today)
        assertEquals(R.drawable.widget_single_pure_white_bg, stripWhite.backgroundRes)
        assertEquals(R.drawable.widget_single_right_zone_pure_white_bg, stripWhite.rightZone.bgRes)
        assertFalse(stripWhite.slides[0].showOnlineDot)

        val dsStatus = status(snapshot(runs = listOf(run("ds-1", Source.DEEPSEEK_HARNESS, WorkState.RUNNING, "p5", "DeepSeekRepo", "重构流水线"))))
        assertEquals(R.drawable.ic_halo_agent_deepseek, planMini2x1(dsStatus, std2x1, zone, today).slides.single().badgeIconRes)
        assertEquals(R.drawable.ic_halo_agent_deepseek, planStrip4x1(dsStatus, std4x1, zone, today).slides.single().badgeIconRes)

        val cbStatus = status(snapshot(runs = listOf(run("cb-1", Source.CODEBUDDY, WorkState.RUNNING, "p6", "CodeBuddyRepo", "运行桌面单测"))))
        assertEquals(R.drawable.ic_halo_agent_codebuddy, planMini2x1(cbStatus, std2x1, zone, today).slides.single().badgeIconRes)
        assertEquals(R.drawable.ic_halo_agent_codebuddy, planStrip4x1(cbStatus, std4x1, zone, today).slides.single().badgeIconRes)

        // Legacy *WhiteWidget* retirement must preserve active instances and only disable unused providers.
        assertFalse(shouldDisableLegacyWidgetProvider(intArrayOf(42), android.content.pm.PackageManager.COMPONENT_ENABLED_STATE_DEFAULT))
        assertTrue(shouldDisableLegacyWidgetProvider(intArrayOf(), android.content.pm.PackageManager.COMPONENT_ENABLED_STATE_DEFAULT))
        assertTrue(shouldDisableLegacyWidgetProvider(intArrayOf(), android.content.pm.PackageManager.COMPONENT_ENABLED_STATE_ENABLED))
        assertFalse(shouldDisableLegacyWidgetProvider(intArrayOf(), android.content.pm.PackageManager.COMPONENT_ENABLED_STATE_DISABLED))
    }
}
