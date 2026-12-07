package dev.agentmonitor

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UiV2ModelTest {
    private val base = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
    private val clock = Instant.parse("2026-12-04T14:38:00Z")
    private val local = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 4)
    private fun time(offset: Long) = clock.plusSeconds(offset).toString()

    private fun run(id: String, state: WorkState = WorkState.RUNNING, parent: String? = null, at: Long = 0) =
        base.runs.first().copy(runId = id, parentRunId = parent, workState = state, stateObservedAt = time(at))

    private fun pending(run: MonitorRun, at: Long, state: WorkState, request: String = run.runId) =
        PendingItem(run.projectId, run.runId, run.sessionId, run.turnId, request, state, time(at))

    private fun queue(runs: List<MonitorRun>, vararg items: PendingItem) =
        buildAttentionQueue(base.copy(runs = runs, pendingItems = items.toList()))

    @Test fun sectionsHaveIndependentChronologicalOrderAndLinkedRunMetadata() {
        val a = run("a").copy(source = Source.CODEX_DESKTOP, worktreeId = "tree-a",
            lastToolError = ToolError("err", time(-80), "previous", ToolErrorCode.DENIED))
        val b = run("b")
        val c = run("c")
        val d = run("d")
        val older = run("old", WorkState.FAILED, at = -5)
        val newer = run("new", WorkState.FAILED, at = -1)
        val result = queue(listOf(older, newer, a, b, c, d),
            pending(c, -20, WorkState.AWAITING_REPLY), pending(b, -10, WorkState.APPROVAL_REQUESTED),
            pending(d, -90, WorkState.AWAITING_REPLY), pending(a, -60, WorkState.APPROVAL_REQUESTED))
        assertEquals(listOf(a, b), result.approvals.map { it.run })
        assertEquals(listOf(d, c), result.replies.map { it.run })
        assertEquals(listOf(newer, older), result.failures)
        assertEquals(time(-90), result.oldestWaitingSince)
        assertEquals(4, result.pendingCount)
        assertEquals(6L, result.totalCount)
        assertTrue(result.hasFailure)
    }

    @Test fun unresolvedRequestsAndFailureFromTheSameRunAllStayVisible() {
        val failed = run("same", WorkState.FAILED)
        val old = pending(failed, -90, WorkState.APPROVAL_REQUESTED).copy(turnId = "previous")
        val next = old.copy(turnId = "current", requestId = "next", waitingSince = time(-20))
        val reply = pending(failed, -10, WorkState.AWAITING_REPLY)
        val result = queue(listOf(failed), next, reply, old)
        assertEquals(listOf(old, next), result.approvals.map { it.item })
        assertEquals(reply, result.replies.single().item)
        assertEquals(listOf(failed), result.failures)
        assertTrue(result.hasFailure)
        assertEquals("4", result.badgeText)
        assertEquals(old, result.pendingByRunId.getValue(failed.runId))
        val anchors = (result.approvals + result.replies).map { it.entryKey } +
            result.failures.map { it.failureEntryKey() }
        assertEquals(result.totalCount, anchors.toSet().size.toLong())
    }

    @Test fun v1ApprovalAndFailureOnTheSameInstanceBothAppearInAttention() {
        // V1 reducer output after approval.requested("r1") followed by run.failed(null).
        val snapshot = WireProtocol.snapshot("""
            {"authority_id":"A","protocol_version":1,"read_only":true,"snapshot_version":1,"cursor_seq":2,
             "generated_at":"${time(0)}","mac_last_seen_at":null,"data_as_of":"${time(0)}","link_health":"unsynced",
             "projects":[{"project_id":"p","tasks":[],"independent_sessions":[${Raw.session}]}],
             "runs":[{${Raw.identity},"work_state":"failed","state_observed_at":"${time(0)}","last_tool_error":null}],
             "pending_items":[{"project_id":"p","run_id":"r","session_id":"s","turn_id":"t","request_id":"r1",
                               "work_state":"approval_requested","waiting_since":"${time(-60)}"}],
             "summary":{"pending_attention_count":1,"running_count":0,"failed_count":1,"recent_ended_count":1,"total_runs":1},
             "capabilities_summary":{"approval_wait":{"supported":0,"unsupported":0,"unknown":1},
                                     "parent_relation":{"supported":0,"unsupported":0,"unknown":1}}}
        """.trimIndent())
        val result = buildAttentionQueue(snapshot)
        assertEquals(1, result.approvals.size)
        assertEquals(1, result.failures.size)
        assertEquals(snapshot.summary.failedCount, result.failures.size)
        assertEquals(2L, result.totalCount)
        assertTrue(result.hasFailure)
        val approval = result.approvals.single()
        val failed = result.failures.single()
        assertEquals(failed.runId, approval.run.runId)
        assertEquals("r1", approval.item.requestId)
        assertEquals(setOf("pending/r/s/t/r1/APPROVAL_REQUESTED", "failed/r"),
            setOf(approval.entryKey, failed.failureEntryKey()))
    }

    @Test fun detailUsesTheTappedRequestAndFallsBackToOldestRemainingForThatRun() {
        val target = run("target")
        val oldest = pending(target, -90, WorkState.AWAITING_REPLY)
        val chosen = pending(target, -10, WorkState.APPROVAL_REQUESTED)
        val other = pending(run("another"), -100, WorkState.APPROVAL_REQUESTED)
        val items = listOf(other, chosen, oldest)
        assertEquals(chosen, detailPendingItem(items, target.runId, chosen.listKey()))
        assertEquals(oldest, detailPendingItem(items, target.runId, null))
        assertEquals(oldest, detailPendingItem(items - chosen, target.runId, chosen.listKey()))
        assertNull(detailPendingItem(items, "missing", chosen.listKey()))
    }

    @Test fun settingsDraftKeepsEditsWhenSettingsReopensAndUpdatesAfterSave() {
        val saved = requireNotNull(RelayConfig.parse("https://relay.example.com/", "saved-fixture"))
        val draft = SettingsDraftState()
        assertFalse(draft.initialized)
        draft.initialize { saved }
        assertTrue(draft.initialized)
        assertEquals(saved.origin.toString(), draft.baseUrl)
        assertEquals(saved.viewerToken, draft.token)

        draft.baseUrl = " https://next.example.com "
        draft.token = "new-fixture"
        draft.initialize { error("Reopening Settings must keep the in-memory draft") }
        assertEquals(" https://next.example.com ", draft.baseUrl)
        assertEquals("new-fixture", draft.token)

        val next = requireNotNull(RelayConfig.parse(draft.baseUrl, draft.token))
        draft.reset(next)
        assertEquals("https://next.example.com/", draft.baseUrl)
        assertEquals("new-fixture", draft.token)
    }

    @Test fun badgeReflectsRenderedCardsEvenWithDifferentWireSummary() {
        for ((count, badge) in listOf(0 to null, 3 to "3", 99 to "99", 100 to "99+")) {
            val result = queue((0 until count).map { run("r$it", WorkState.FAILED) })
            assertEquals(count, result.approvals.size + result.replies.size + result.failures.size)
            assertEquals(count.toLong(), result.totalCount)
            assertEquals(badge, result.badgeText)
        }
        val empty = buildAttentionQueue(null)
        assertNull(empty.oldestWaitingSince)
        assertNull(empty.badgeText)
        assertFalse(empty.hasFailure)
    }

    @Test fun missingDetailsStillCountOnTheHeadingBannerAndBadge() {
        val summary = MonitorSummary(3, 2, 2, 4, 5)
        val data = base.copy(summary = summary, pendingItems = emptyList(), runs = emptyList())
        val missing = buildAttentionQueue(data)
        assertEquals(5L, missing.unresolvedCount)
        assertEquals(5L, missing.totalBadgeCount)
        assertEquals("5", missing.badgeText)
        assertTrue(missing.hasFailure)
        assertEquals("3 项待处理，2 项失败", missing.countsLabel())
        assertEquals("3 项待处理，2 项失败", overviewConclusion(data, missing, overviewCounts(data), LinkHealth.ONLINE).headline)
        assertEquals("当前快照共 5 项任务，实例明细暂缺", RunFilter.ALL.emptyMessage(data))
        for (filter in RunFilter.entries - RunFilter.ALL) {
            assertTrue(filter.visibleRuns(data).isEmpty())
            assertEquals("当前快照报告有 ${filter.count(summary)} 项匹配任务，实例明细暂缺", filter.emptyMessage(data))
        }
        val pendingOnly = data.copy(summary = MonitorSummary(1, 0, 0, 0, 0))
        assertTrue(RunFilter.ALL.visibleRuns(pendingOnly).isEmpty())
        assertEquals("当前快照有任务，实例明细暂缺", RunFilter.ALL.emptyMessage(pendingOnly))
        assertEquals("当前快照没有符合此筛选的任务。", RunFilter.RUNNING.emptyMessage(pendingOnly))
        val empty = pendingOnly.copy(summary = pendingOnly.summary.copy(pendingAttentionCount = 0))
        assertEquals("当前快照暂无任务。", RunFilter.ALL.emptyMessage(empty))

        val failed = run("failed", WorkState.FAILED)
        val partial = buildAttentionQueue(data.copy(runs = listOf(failed),
            pendingItems = listOf(pending(failed, -20, WorkState.APPROVAL_REQUESTED))))
        assertEquals(3L, partial.unresolvedCount)
        assertEquals(missing.accessibilitySummary(), partial.accessibilitySummary())
        assertEquals("5", partial.badgeText)
        val huge = buildAttentionQueue(data.copy(summary = summary.copy(pendingAttentionCount = Int.MAX_VALUE)))
        assertEquals("99+", huge.badgeText)
        assertEquals(Int.MAX_VALUE.toLong() + 2, huge.unresolvedCount)
    }

    @Test fun allEmptyMessageUsesTotalRunsWhenThereAreMorePendingRequests() {
        val data = base.copy(
            summary = MonitorSummary(2, 0, 0, 0, 1), pendingItems = emptyList(), runs = emptyList(),
        )
        assertEquals("当前快照共 1 项任务，实例明细暂缺", RunFilter.ALL.emptyMessage(data))
    }

    @Test fun emptyMessagesAccountForRecentlyEndedRunsWhenTotalIsZero() {
        val data = base.copy(
            summary = MonitorSummary(0, 0, 0, 1, 0), pendingItems = emptyList(), runs = emptyList(),
        )
        assertEquals("当前快照有任务，实例明细暂缺", RunFilter.ALL.emptyMessage(data))
        assertEquals("当前快照报告有 1 项匹配任务，实例明细暂缺", RunFilter.ENDED.emptyMessage(data))
        val partial = base.copy(
            summary = MonitorSummary(0, 0, 0, 1, 2), pendingItems = emptyList(),
            runs = listOf(run("done", WorkState.COMPLETED)),
        )
        assertEquals("当前快照部分实例明细暂缺或状态未确认，无法确认无匹配任务。", RunFilter.FAILED.emptyMessage(partial))
        val complete = partial.copy(summary = partial.summary.copy(totalRuns = 1))
        assertEquals("当前快照没有符合此筛选的任务。", RunFilter.FAILED.emptyMessage(complete))

        val waiting = run("approval", WorkState.APPROVAL_REQUESTED)
        val matchedItem = pending(waiting, -10, WorkState.APPROVAL_REQUESTED)
        val olderTurn = base.copy(
            summary = MonitorSummary(1, 0, 0, 0, 1), runs = listOf(waiting),
            pendingItems = listOf(matchedItem.copy(turnId = "older-turn")),
        )
        val wrongState = olderTurn.copy(pendingItems = listOf(matchedItem.copy(workState = WorkState.AWAITING_REPLY)))
        val matched = olderTurn.copy(pendingItems = listOf(matchedItem))
        for (mismatch in listOf(olderTurn, wrongState)) {
            assertTrue(mismatch.hasUnpairedWaitingRuns())
            assertTrue(mismatch.hasUnknownOrMissingRuns())
            assertEquals("当前快照部分实例明细暂缺或状态未确认，无法确认无匹配任务。", RunFilter.FAILED.emptyMessage(mismatch))
            assertEquals(1, buildAttentionQueue(mismatch).pendingCount)
        }
        assertFalse(matched.hasUnpairedWaitingRuns())
        assertFalse(matched.hasUnknownOrMissingRuns())
        assertEquals("当前快照没有符合此筛选的任务。", RunFilter.FAILED.emptyMessage(matched))
    }

    @Test fun badgeAddsPendingFromTheSummaryAndFailuresFromDetails() {
        val snapshot = base.copy(summary = MonitorSummary(1, 0, 0, 0, 1),
            runs = listOf(run("failed", WorkState.FAILED)), pendingItems = emptyList())
        val queue = buildAttentionQueue(snapshot)
        assertEquals(2L, queue.totalCount)
        assertEquals(2L, queue.totalBadgeCount)
        assertEquals("2", queue.badgeText)
        assertEquals("1 项待处理，1 项失败，共 2 项", queue.accessibilitySummary())
    }

    @Test fun accessibilitySummaryDescribesPendingAndFailedCountsIndependently() {
        val a = run("a")
        val r = run("r")
        val f = run("failed", WorkState.FAILED)
        val approval = pending(a, -20, WorkState.APPROVAL_REQUESTED)
        val reply = pending(r, -40, WorkState.AWAITING_REPLY)
        assertEquals("无待处理与失败", buildAttentionQueue(null).accessibilitySummary())
        assertEquals("2 项待处理", queue(listOf(a, r), approval, reply).accessibilitySummary())
        assertEquals("1 项失败", queue(listOf(f)).accessibilitySummary())
        assertEquals("1 项待处理，1 项失败，共 2 项", queue(listOf(a, f), approval).accessibilitySummary())
    }

    @Test fun conclusionUsesQueueCountsAndTheSnapshotClockAcrossAttentionCombinations() {
        val a = run("approval", WorkState.APPROVAL_REQUESTED)
        val r = run("reply", WorkState.AWAITING_REPLY)
        val f = run("failed", WorkState.FAILED)
        fun conclusion(approval: Boolean, reply: Boolean, failure: Boolean): OverviewConclusion {
            val runs = listOfNotNull(a.takeIf { approval }, r.takeIf { reply }, f.takeIf { failure })
            val data = base.copy(runs = runs, summary = MonitorSummary(0, 0, 0, 0, runs.size), dataAsOf = time(0),
                pendingItems = listOfNotNull(pending(a, -20, a.workState).takeIf { approval },
                    pending(r, -40, r.workState).takeIf { reply }))
            return overviewConclusion(data, buildAttentionQueue(data), overviewCounts(data), LinkHealth.ONLINE)
        }
        fun alert(title: String, detail: String = "无运行中任务") = OverviewConclusion(title, detail, "查看关注")
        assertEquals(OverviewConclusion("当前无待处理或失败", "全部空闲", null), conclusion(false, false, false))
        assertEquals(alert("1 项待处理", "最久已等 20 秒"), conclusion(true, false, false))
        assertEquals(alert("1 项待处理", "最久已等 40 秒"), conclusion(false, true, false))
        assertEquals(alert("2 项待处理", "最久已等 40 秒"), conclusion(true, true, false))
        assertEquals(alert("1 项失败"), conclusion(false, false, true))
        assertEquals(alert("1 项待处理，1 项失败"), conclusion(true, false, true))
        assertEquals(alert("1 项待处理，1 项失败"), conclusion(false, true, true))
        assertEquals(alert("2 项待处理，1 项失败"), conclusion(true, true, true))
    }

    @Test fun conclusionQualifiesCachedAndUnconfirmedStatesEvenWithKnownActiveRuns() {
        val running = run("running")
        val data = base.copy(runs = listOf(running), pendingItems = emptyList(), summary = MonitorSummary(0, 0, 0, 0, 1))
        fun conclusion(snapshot: MonitorSnapshot, transport: TransportState = TransportState.CONNECTED) =
            overviewConclusion(snapshot, buildAttentionQueue(snapshot), overviewCounts(snapshot),
                DisplayMapper.link(transport, snapshot))
        assertEquals(OverviewConclusion("当前无待处理或失败", "1 项运行中", null), conclusion(data))
        for (unknown in listOf(run("unknown", WorkState.UNKNOWN), run("unpaired", WorkState.AWAITING_REPLY))) {
            assertEquals("部分状态未确认", conclusion(data.copy(runs = listOf(unknown))).detail)
        }
        val partial = data.copy(summary = data.summary.copy(totalRuns = 2))
        assertEquals(OverviewConclusion("尚无已确认的待处理或失败", "1 项运行中 · 部分状态未确认", null), conclusion(partial))
        for (cached in listOf(data to TransportState.DISCONNECTED,
                data.copy(linkHealth = LinkHealth.COLLECTOR_STALE) to TransportState.CONNECTED,
                data.copy(linkHealth = LinkHealth.RELAY_DISCONNECTED) to TransportState.CONNECTED)) {
            assertEquals(OverviewConclusion("无待处理或失败", "1 项运行中", null, qualification = "上次快照"),
                conclusion(cached.first, cached.second))
            val failed = cached.first.copy(runs = listOf(run("failed", WorkState.FAILED)))
            assertEquals(OverviewConclusion("1 项失败", "无运行中任务", "查看关注", qualification = "上次快照"),
                conclusion(failed, cached.second))
        }
    }

    @Test fun conclusionAndChipsReconcileSummaryAndDetailsIndependentlyPerCategory() {
        val failed = run("failed", WorkState.FAILED)
        val running = run("running")
        val requests = listOf("a", "b").map { pending(failed, -20, WorkState.AWAITING_REPLY, it) }
        val snapshot = base.copy(summary = MonitorSummary(1, 4, 0, 7, 2),
            runs = listOf(failed, running), pendingItems = requests)
        val counts = overviewCounts(snapshot)
        val queue = buildAttentionQueue(snapshot)
        assertEquals(listOf("全部", "待处理 2", "运行 4", "失败 1", "最近结束 7"), RunFilter.entries.map { it.chipLabel(counts) })
        assertEquals(queue.pendingCount, counts.pendingAttentionCount)
        assertEquals(queue.failedCount, counts.failedCount)
        assertEquals(OverviewConclusion("2 项待处理，1 项失败", "4 项运行中", "查看关注"),
            overviewConclusion(snapshot, queue, counts, LinkHealth.ONLINE))
    }

    @Test fun waitingUsesSnapshotClockAndOmitsAnUnknowableDuration() {
        assertEquals("已等 20 秒", waitedDurationLabel(time(-20), time(0)))
        assertEquals("已等 5 分", waitedDurationLabel(time(-359), time(0)))
        assertEquals("已等 1 小时 12 分", waitedDurationLabel(time(-4321), time(0)))
        assertNull(waitedDurationLabel(time(1), time(0)))
        assertNull(waitedDurationLabel("invalid", time(0)))
        assertNull(waitedDurationLabel(time(-10), null))
    }

    @Test fun compactTimeUsesTheDeviceLocalCalendarDayIncludingMidnight() {
        assertEquals("22:38", compactObservedTime(time(0), today, local))
        assertEquals("12-05 00:00", compactObservedTime("2026-12-04T16:00:00Z", today, local))
        assertEquals("00:00", compactObservedTime("2026-12-04T16:00:00Z", today.plusDays(1), local))
        assertEquals("—", compactObservedTime(null, today, local))
    }

    @Test fun cachedBannerRequiresAKnownSnapshotAndEitherAClosedRelayOrStaleMac() {
        assertTrue(TransportState.entries.none { showsCachedSnapshot(it, null) })
        for (transport in TransportState.entries) for (link in LinkHealth.entries) {
            val expected = transport == TransportState.DISCONNECTED ||
                link == LinkHealth.COLLECTOR_STALE || link == LinkHealth.RELAY_DISCONNECTED
            assertEquals(expected, showsCachedSnapshot(transport, base.copy(linkHealth = link)))
        }
        val firstSync = base.copy(linkHealth = LinkHealth.UNSYNCED, macLastSeenAt = null)
        assertFalse(showsCachedSnapshot(TransportState.CONNECTED, firstSync))
        assertEquals("同步中", DisplayMapper.link(TransportState.CONNECTED, firstSync).overviewLabel())
        assertEquals("同步中", DisplayMapper.link(TransportState.UNSYNCED, base).overviewLabel())
        assertEquals("中继已断开", DisplayMapper.link(TransportState.DISCONNECTED, base).overviewLabel())
        assertEquals("电脑心跳已过期", LinkHealth.COLLECTOR_STALE.overviewLabel())
        assertEquals("电脑在线", LinkHealth.ONLINE.overviewLabel())
    }

    @Test fun metricsToggleBackToAllAndPreserveFilterSemantics() {
        val running = run("running", at = -10)
        val reply = run("reply", WorkState.AWAITING_REPLY, at = -10)
        val failed = run("failed", WorkState.FAILED, at = -24 * 3600)
        val recent = run("recent", WorkState.COMPLETED, at = -1)
        val old = run("old", WorkState.TURN_ENDED, at = -24 * 3600 - 1)
        val future = run("future", WorkState.CANCELLED, at = 1)
        val snapshot = base.copy(generatedAt = time(0), runs = listOf(running, reply, failed, recent, old, future),
            pendingItems = listOf(pending(running, -40, WorkState.APPROVAL_REQUESTED)))
        val expected = mapOf(
            RunFilter.PENDING to setOf("running", "reply"), RunFilter.RUNNING to setOf("running"),
            RunFilter.FAILED to setOf("failed"), RunFilter.ENDED to setOf("failed", "recent"),
        )
        for ((filter, ids) in expected) {
            assertEquals(filter, RunFilter.ALL.toggle(filter))
            assertEquals(RunFilter.ALL, filter.toggle(filter))
            assertEquals(ids, filter.visibleRuns(snapshot).keys)
            assertTrue(filter.visibleRuns(null).isEmpty())
        }
        assertEquals(RunFilter.FAILED, RunFilter.RUNNING.toggle(RunFilter.FAILED))
        assertEquals(snapshot.runs.map { it.runId }.toSet(), RunFilter.ALL.visibleRuns(snapshot).keys)
    }

    @Test fun overviewKeepsStatusAndTimeThroughTransportAndSnapshotChanges() {
        val snapshot = base.copy(generatedAt = time(0), dataAsOf = time(-180))
        for (transport in TransportState.entries) {
            assertTrue(DisplayMapper.link(transport, null).overviewLabel().isNotBlank())
            for (health in LinkHealth.entries) {
                val latest = snapshot.copy(linkHealth = health)
                assertTrue(DisplayMapper.link(transport, latest).overviewLabel().isNotBlank())
                assertEquals("更新 22:35", overviewHealthTime(latest, today, local))
            }
        }
        assertEquals("快照 22:38", overviewHealthTime(snapshot.copy(dataAsOf = null), today, local))
        assertEquals("快照 —", overviewHealthTime(null, today, local))
    }

    @Test fun attentionFailureUsesTheRunObservationTimeWithOrWithoutACurrentToolError() {
        val failed = run("failed", WorkState.FAILED)
        assertEquals("发生于 22:38", attentionFailureLine(failed, today, local))
        assertNull(failureReasonLine(failed, today, local))
        val error = ToolError("err", time(-86460), failed.turnId, ToolErrorCode.TIMEOUT)
        assertEquals("超时", failureReasonLine(failed.copy(lastToolError = error), today, local))
        assertEquals("超时 · 22:38", attentionFailureLine(failed.copy(lastToolError = error), today, local))
    }

    @Test fun crossTurnFailureAndEarlierToolErrorKeepTheirSeparateObservationTimes() {
        val oldError = ToolError("err", time(-86460), "previous", ToolErrorCode.TIMEOUT)
        val failed = run("failed", WorkState.FAILED).copy(lastToolError = oldError)
        assertEquals("上回合 12-03 22:37 · 超时", failureReasonLine(failed, today, local))
        assertEquals("22:38 · 上回合 12-03 22:37 · 超时", attentionFailureLine(failed, today, local))
        assertEquals("上回合工具报错 · 超时 · 12-03 22:37", oldError.observationLine(failed.turnId, today, local))
    }

    @Test fun completedRunKeepsToolErrorAttributionInBothTurns() {
        val ended = run("completed", WorkState.COMPLETED)
        val error = ToolError("err", time(-86460), ended.turnId, ToolErrorCode.TIMEOUT)
        assertEquals("工具报错 · 超时", failureReasonLine(ended.copy(lastToolError = error), today, local))
        val earlier = ended.copy(lastToolError = error.copy(turnId = "previous"))
        assertEquals("上回合工具报错 12-03 22:37 · 超时", failureReasonLine(earlier, today, local))
    }

    private fun taskTree(members: List<MonitorRun>, collapsed: Boolean = false): List<ProjectTreeRow> {
        val project = MonitorProject("p", listOf(TaskGroup("task", members.map { it.runId })), emptyList())
        return buildProjectTree(listOf(project), members.associateBy { it.runId }, if (collapsed) setOf("p") else emptySet())
    }

    @Test fun nestedBranchesFollowParentAndPreserveSiblingAndRootOrder() {
        val members = listOf(run("grand", parent = "first"), run("orphan", parent = "missing"),
            run("first", parent = "parent"), run("second", parent = "parent"), run("parent"), run("other"))
        val rows = taskTree(members).filterIsInstance<ProjectTreeRow.RunItem>()
        assertEquals(listOf("orphan", "parent", "first", "grand", "second", "other"), rows.map { it.run.runId })
        assertEquals(listOf(0, 0, 1, 2, 1, 0), rows.map { it.depth })
        assertEquals(listOf(emptyList(), emptyList(), listOf(false), listOf(false, true), listOf(false), emptyList()),
            rows.map { it.ancestorGuides })
        assertFalse(rows[2].isLastChild)
        assertTrue(rows[3].isLastChild)
        assertTrue(rows[4].isLastChild)
    }

    @Test fun collapseRetainsVisibleProjectCountsAndSkipsEmptyProjects() {
        val members = listOf(run("active"), run("failed", WorkState.FAILED),
            run("pending", WorkState.APPROVAL_REQUESTED), run("reply", WorkState.AWAITING_REPLY))
        assertEquals(ProjectTreeRow.ProjectHeader("p", 4, 1, 2, 1, true, brands = listOf(WidgetAgentBrand.ANTIGRAVITY)), taskTree(members, true).single())
        assertTrue(taskTree(emptyList()).isEmpty())
    }

    @Test fun visibleCrossGroupParentKeepsChildIndentAndHonestGroupLabels() {
        val a = run("a", parent = "filtered")
        val b = run("b", parent = "a")
        val c = run("c")
        val project = MonitorProject("p", listOf(TaskGroup("t", listOf("filtered", "a", "c"))),
            listOf(SessionGroup("s", listOf("b"))))
        val rows = buildProjectTree(listOf(project), mapOf("a" to a, "b" to b, "c" to c), emptySet())
        assertEquals(listOf("project/p", "group/p/task/t", "run/a", "group/p/sessions", "run/b",
            "group/p/task/t/before/c", "run/c"), rows.map { it.key })
        assertEquals(listOf(0, 1, 0), rows.filterIsInstance<ProjectTreeRow.RunItem>().map { it.depth })
        assertEquals(listOf("确认任务 t", "独立会话", "确认任务 t"),
            rows.filterIsInstance<ProjectTreeRow.GroupHeader>().map { it.label })
        val onlyChild = buildProjectTree(listOf(project), mapOf("b" to b), emptySet())
        assertEquals(0, onlyChild.filterIsInstance<ProjectTreeRow.RunItem>().single().depth)
    }

    @Test fun adjacentIndependentSessionsShareOneConciseHeadingWithoutHashIds() {
        val project = MonitorProject("p", emptyList(),
            listOf(SessionGroup("session-1111aaaa", listOf("a")), SessionGroup("session-2222bbbb", listOf("b"))))
        val rows = buildProjectTree(listOf(project), mapOf("a" to run("a"), "b" to run("b")), emptySet())
        assertEquals(listOf("project/p", "group/p/sessions", "run/a", "run/b"), rows.map { it.key })
        assertEquals(listOf("独立会话"), rows.filterIsInstance<ProjectTreeRow.GroupHeader>().map { it.label })
    }

    @Test fun foldingOneProjectLeavesIndependentSessionsAndOtherProjectsVisible() {
        val hidden = run("hidden")
        val a = run("session-parent")
        val b = run("session-child", parent = a.runId)
        val first = MonitorProject("p", listOf(TaskGroup("task", listOf(hidden.runId))), emptyList())
        val second = MonitorProject("q", emptyList(), listOf(SessionGroup("s", listOf(b.runId, a.runId))))
        val rows = buildProjectTree(listOf(first, second), listOf(hidden, a, b).associateBy { it.runId }, setOf("p"))
        assertEquals(listOf("project/p", "project/q", "group/q/sessions", "run/session-parent", "run/session-child"),
            rows.map { it.key })
        assertEquals(listOf(0, 1), rows.filterIsInstance<ProjectTreeRow.RunItem>().map { it.depth })
    }

    @Test fun cyclesSelfLinksAndTheirDescendantsAppearOnce() {
        val members = listOf(run("leaf", parent = "b"), run("a", parent = "b"), run("b", parent = "a"),
            run("self", parent = "self"), run("root"))
        val rows = taskTree(members).filterIsInstance<ProjectTreeRow.RunItem>()
        assertEquals(members.size, rows.size)
        assertEquals(members.map { it.runId }.toSet(), rows.map { it.run.runId }.toSet())
        assertEquals("root", rows.first().run.runId)
        assertEquals(0, rows.single { it.run.runId == "self" }.depth)
        val leaf = rows.single { it.run.runId == "leaf" }
        assertEquals(rows.single { it.run.runId == "b" }.depth + 1, leaf.depth)
    }

    @Test fun deepHierarchyDoesNotDependOnJvmCallStack() {
        val members = (0 until 4000).map { i -> run("r$i", parent = if (i == 0) null else "r${i - 1}") }
        val rows = taskTree(members.reversed()).filterIsInstance<ProjectTreeRow.RunItem>()
        assertEquals(4000, rows.size)
        assertEquals(3999, rows.last().depth)
    }

    @Test
    fun largeProjectKeepsRunKeysAndRelativeOrderAfterPrependingAndFiltering() {
        val snapshot = base
        val template = snapshot.runs.first()
        val runs = (1..401).map {
            template.copy(runId = "run-$it", workState = if (it % 2 == 0) WorkState.FAILED else WorkState.RUNNING)
        }
        fun items(rows: List<MonitorRun>, filter: RunFilter): List<ProjectTreeRow> {
            val project = MonitorProject("project", listOf(TaskGroup("task", rows.map { it.runId })), emptyList())
            val current = snapshot.copy(projects = listOf(project), runs = rows)
            return buildProjectTree(current.projects, filter.visibleRuns(current), emptySet())
        }

        val initial = items(runs, RunFilter.ALL)
        val prepended = listOf(template.copy(runId = "run-new")) + runs
        val updated = items(prepended, RunFilter.ALL)
        val filtered = items(prepended, RunFilter.FAILED)
        val headerKeys = listOf("project/project", "group/project/task/task")
        val initialKeys = initial.map { it.key }
        assertEquals(headerKeys + runs.map { "run/${it.runId}" }, initialKeys)
        assertEquals(headerKeys + "run/run-new" + initialKeys.drop(headerKeys.size), updated.map { it.key })
        val failedKeys = runs.filter { it.workState == WorkState.FAILED }.map { "run/${it.runId}" }
        assertEquals(headerKeys + failedKeys, filtered.map { it.key })
        assertEquals(updated.map { it.key }, items(prepended, RunFilter.ALL).map { it.key })
    }
}
