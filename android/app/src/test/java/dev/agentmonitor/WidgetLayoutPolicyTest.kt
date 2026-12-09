package dev.agentmonitor

import java.time.Instant
import java.time.ZoneId
import kotlin.math.ceil
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.runners.Parameterized

// Deterministic font metrics for local JVM geometry tests. The widget supplies Android TextPaint metrics.
internal fun testHeader(
    metrics: WidgetMetrics,
    format: WidgetFormat,
    times: WidgetTimes = WidgetTimes("09:09", "09:09", sameMinute = true),
    online: Boolean = true,
) = planWidgetHeader(
    metrics, format,
    widgetHealth(if (online) LinkHealth.ONLINE else LinkHealth.COLLECTOR_STALE, true),
    online, times, "待处理 2",
) { value, sp, bold ->
    val em = sp * metrics.fontScale * metrics.density
    val width = value.sumOf { if (it.code > 255) 1.0 else if (it == ' ') .3 else .58 }
    TextExtent(ceil(width * em * (if (bold) 1.05 else 1.0)).toInt(), ceil(em * 1.4f).toInt())
}

internal fun testLayout(metrics: WidgetMetrics, format: WidgetFormat) =
    WidgetLayoutPolicy.plan(metrics, format, testHeader(metrics, format))

@RunWith(Parameterized::class)
internal class WidgetLayoutBudgetTest(
    private val format: WidgetFormat, private val density: Float,
    private val scale: Float, private val counts: Boolean,
) {
    companion object {
        @JvmStatic
        @Parameterized.Parameters(name = "{0} density={1} font={2} counts={3}")
        fun sizes(): List<Array<Any>> = buildList {
            for (format in WidgetFormat.entries) for (density in listOf(1f, 1.5f, 2.625f, 3f)) {
                for (scale in listOf(1f, 1.3f, 2f)) for (counts in listOf(false, true))
                    add(arrayOf(format, density, scale, counts))
            }
        }
    }

    @Test fun independentlyRoundedCardEdgesStayInsideBothSafeInsets() {
        val board = format == WidgetFormat.BOARD
        for (w in listOf(250f, 360f)) for (h in listOf(108f, 154f, 170f, 260f, 199.5f)) {
            val m = WidgetMetrics(w, h, scale, counts, density)
            val header = testHeader(m, format, WidgetTimes("12-04 09:09", "12-03 09:09"), online = false)
            val p = WidgetLayoutPolicy.plan(m, format, header)
            assertEquals(if (board) 11 else 9, p.verticalPaddingDp)
            assertEquals(if (board) 15 else 14, p.horizontalPaddingDp)
            val inset = m.px(p.verticalPaddingDp)
            var y = inset + header.lineHeightsPx.sum()
            if (p.overviewMode != OverviewMode.NONE) y += m.px(p.sectionGapDp) + m.px(p.overviewHeightDp)
            if (p.maxRows > 0) y += m.px(p.sectionGapDp) + 2 * m.px(p.listVerticalInsetDp)
            repeat(p.maxRows) { index ->
                if (index > 0) y += m.px(p.rowGapDp)
                assertTrue(y >= inset)
                y += m.px(p.rowHeightDp)
            }
            assertTrue("last edge $y at ${w}x$h", y + inset <= (h * density).toInt())
            if (p.maxRows > 0) assertTrue(y + inset + m.px(2) <= (h * density).toInt())
            if (!counts) assertEquals(OverviewMode.NONE, p.overviewMode)
        }
    }
}

class WidgetLayoutPolicyTest {
    private val snapshot = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
    private val full = testLayout(WidgetMetrics(360f, 260f, 1f, true, 1f), WidgetFormat.BOARD)

    @Test
    fun zeroRowsHasNoEmptyLabelEvenWithCachedTasks() {
        val small = testLayout(WidgetMetrics(210f, 70f, 1.3f, true, 1f), WidgetFormat.COMPACT)
        assertEquals(0, small.maxRows)
        assertEquals(OverviewMode.NONE, small.overviewMode)
        for (data in listOf(snapshot, null)) for (link in LinkHealth.entries) {
            val section = planWidgetTasks(data, link, small)
            assertTrue(section.rows.isEmpty())
            assertEquals(WidgetEmptyReason.SPACE_LIMITED, section.emptyReason)
            assertNull(section.emptyReason?.label)
        }
        assertEquals(WidgetEmptyReason.UNSYNCED, planWidgetTasks(null, LinkHealth.UNSYNCED, full).emptyReason)
        for (offline in listOf(LinkHealth.COLLECTOR_STALE, LinkHealth.RELAY_DISCONNECTED)) {
            assertEquals(WidgetEmptyReason.OFFLINE_NO_CACHE, planWidgetTasks(null, offline, full).emptyReason)
        }
        val idle = snapshot.copy(runs = emptyList(), pendingItems = emptyList(), summary = MonitorSummary(0, 0, 0, 0, 0))
        assertEquals(WidgetEmptyReason.ALL_IDLE, planWidgetTasks(idle, LinkHealth.ONLINE, full).emptyReason)
    }

    @Test
    fun onlineUnconfirmedStateOnlyShowsAnEmptyLabelWhenRowsFit() {
        val idle = snapshot.copy(runs = emptyList(), pendingItems = emptyList(), summary = MonitorSummary(0, 0, 0, 0, 0))
        val totalOnly = idle.copy(summary = idle.summary.copy(totalRuns = 1))
        val run = snapshot.runs.first()
        val idleRun = totalOnly.copy(runs = listOf(run.copy(workState = WorkState.IDLE)))
        val unknown = totalOnly.copy(runs = listOf(run.copy(workState = WorkState.UNKNOWN)))
        val oldCompleted = totalOnly.copy(
            generatedAt = "2026-12-05T12:00:00Z",
            runs = listOf(run.copy(workState = WorkState.COMPLETED, stateObservedAt = "2026-12-04T11:59:59Z")),
        )
        for (data in listOf(unknown, totalOnly)) {
            assertEquals(WidgetBadge("状态未确认", R.color.stale, MonitorRoute.Overview),
                resolveWidgetBadge(data, LinkHealth.ONLINE))
        }
        val unconfirmed = listOf(
            idle.copy(summary = idle.summary.copy(totalRuns = 1, runningCount = 1)),
            idle.copy(summary = idle.summary.copy(runningCount = 1)),
            idle.copy(summary = idle.summary.copy(pendingAttentionCount = 1)),
            idle.copy(summary = idle.summary.copy(failedCount = 1)),
            totalOnly,
            unknown,
        )
        val cases = unconfirmed.map { it to WidgetEmptyReason.UNKNOWN_STATE } + listOf(
            idle to WidgetEmptyReason.ALL_IDLE,
            idleRun to WidgetEmptyReason.ALL_IDLE,
            oldCompleted to WidgetEmptyReason.ALL_IDLE,
        )
        for (format in WidgetFormat.entries) {
            val small = testLayout(WidgetMetrics(210f, 70f, 1.3f, true, 1f), format)
            val roomy = testLayout(WidgetMetrics(360f, 260f, 1f, true, 1f), format)
            assertEquals(0, small.maxRows)
            assertTrue(roomy.maxRows > 0)
            for ((data, reason) in cases) {
                val limited = planWidgetTasks(data, LinkHealth.ONLINE, small)
                assertEquals(WidgetTaskSection(emptyList(), WidgetEmptyReason.SPACE_LIMITED), limited)
                assertNull(limited.emptyReason?.label)
                for (link in listOf(LinkHealth.ONLINE, LinkHealth.COLLECTOR_STALE, LinkHealth.RELAY_DISCONNECTED)) {
                    assertEquals("$format $link ${data.summary} runs=${data.runs.size}",
                        WidgetTaskSection(emptyList(), reason), planWidgetTasks(data, link, roomy))
                }
            }
        }
    }

    @Test fun headerUsesFullThenShortThenMovesBadgeBeforeSplittingTheTimes() {
        val format = WidgetFormat.BOARD
        val m = WidgetMetrics(360f, 260f, 1f, true, 2.625f)
        val diffMinuteTimes = WidgetTimes("09:09", "09:12", sameMinute = false)
        // Online healthy headers collapse differing minutes to concise "同步 HH:mm" while preserving dual accessibility description.
        assertEquals("同步 09:12", diffMinuteTimes.together(false, online = true))
        assertEquals("同步 09:12", diffMinuteTimes.together(true, online = true))
        assertEquals("数据 09:09 · 心跳 09:12", diffMinuteTimes.together(false, online = false))
        assertFalse(testHeader(m.copy(widthDp = 250f, fontScale = 2f), format, diffMinuteTimes, online = true).splitTimes)

        // Offline/stale headers retain dual timestamps and degrade progressively from full -> short -> badge below -> split.
        val variants = (360 downTo 190).map { testHeader(m.copy(widthDp = it.toFloat()), format, diffMinuteTimes, online = false) }
        val modes = variants.map { Triple(it.short, it.badgeBelow, it.splitTimes) }.distinct()
        assertEquals(listOf(Triple(false, false, false), Triple(true, false, false),
            Triple(true, true, false), Triple(true, true, true)), modes)
        assertTrue(testHeader(m, WidgetFormat.COMPACT, diffMinuteTimes, online = false).short)
        val splitTimes = WidgetTimes("12-04 09:09", "12-03 08:08", sameMinute = false)
        val extreme = testHeader(m.copy(widthDp = 250f, fontScale = 2f), format, splitTimes, online = false)
        assertTrue(extreme.splitTimes && extreme.badgeBelow)
        assertTrue(extreme.lineHeightsPx.size >= 2 && extreme.lineHeightsPx.all { it > 0 })
        assertEquals("数 12-04 09:09", splitTimes.dataLabel(extreme.short))
        assertEquals("心 12-03 08:08", splitTimes.macLabel(extreme.short))
        assertEquals("数据截至12-04 09:09，电脑最后心跳12-03 08:08", splitTimes.description)
        assertEquals("数 — · 心 —", widgetTimes(null).together(true))
        val same = widgetTimes(
            snapshot.copy(dataAsOf = "2026-12-05T13:17:01Z", macLastSeenAt = "2026-12-05T13:17:58Z"),
            ZoneId.of("Asia/Shanghai"), java.time.LocalDate.of(2026, 12, 5),
        )
        assertTrue(same.sameMinute)
        assertEquals("同步 21:17", same.together(false))
        assertEquals("同步 21:17", same.together(true))
        assertEquals("○ 中继断开 · 样张", widgetHealth(LinkHealth.RELAY_DISCONNECTED, true))
        assertEquals("○ 心跳过期", widgetHealth(LinkHealth.COLLECTOR_STALE, false))
    }

    @Test
    fun hyperOsHeightClampAndVerticalRhythmPreserveRowsWithoutClipping() {
        assertEquals(STANDARD_WIDGET_2ROW_HEIGHT_DP, resolveWidgetCardHeightDp(WidgetFormat.COMPACT, 175.9f), 0f)
        assertEquals(STANDARD_WIDGET_3ROW_HEIGHT_DP, resolveWidgetCardHeightDp(WidgetFormat.COMPACT, 271.1f), 0f)
        assertEquals(140f, resolveWidgetCardHeightDp(WidgetFormat.COMPACT, 140f), 0f)
        assertEquals(320f, resolveWidgetCardHeightDp(WidgetFormat.COMPACT, 320f), 0f)
        assertEquals(STANDARD_WIDGET_3ROW_HEIGHT_DP, resolveWidgetCardHeightDp(WidgetFormat.BOARD, 271.1f), 0f)
        assertEquals(STANDARD_WIDGET_2ROW_HEIGHT_DP, resolveWidgetCardHeightDp(WidgetFormat.BOARD, 175.9f), 0f)
        assertEquals(230f, resolveWidgetCardHeightDp(WidgetFormat.BOARD, 230f), 0f)
        assertEquals(340f, resolveWidgetCardHeightDp(WidgetFormat.BOARD, 340f), 0f)

        val board100 = testLayout(WidgetMetrics(335f, STANDARD_WIDGET_3ROW_HEIGHT_DP, 1.0f, true, 3.25f), WidgetFormat.BOARD)
        assertTrue("4x3 @ 254dp 1.0x must preserve 4 double rows", board100.showSecondLine && board100.maxRows == 4)
        assertTrue("4x3 @ 254dp row height ${board100.rowHeightDp}", board100.rowHeightDp >= 38)
        val board115 = testLayout(WidgetMetrics(335f, STANDARD_WIDGET_3ROW_HEIGHT_DP, 1.15f, true, 3.25f), WidgetFormat.BOARD)
        assertTrue("4x3 @ 254dp 1.15x must preserve 4 double rows", board115.showSecondLine && board115.maxRows == 4)

        for (scale in listOf(1.0f, 1.15f, 1.30f)) {
            val compact = testLayout(WidgetMetrics(335f, STANDARD_WIDGET_2ROW_HEIGHT_DP, scale, true, 3.25f), WidgetFormat.COMPACT)
            assertEquals("4x2 @ 158dp scale=$scale must keep 3 rows", 3, compact.maxRows)
            assertEquals(OverviewMode.INLINE_SUMMARY, compact.overviewMode)
        }
        val compactNoCounts = testLayout(WidgetMetrics(335f, STANDARD_WIDGET_2ROW_HEIGHT_DP, 1.0f, false, 3.25f), WidgetFormat.COMPACT)
        assertEquals(3, compactNoCounts.maxRows)
        assertTrue("4x2 without counts should expand rows for dual-line display", compactNoCounts.rowHeightDp >= 30)
    }

    @Test fun prioritizesWholeRowsBeforeRichCardsAndTiles() {
        val m = WidgetMetrics(360f, 260f, 1f, true, 1f)
        val board = WidgetFormat.BOARD
        assertEquals(OverviewMode.SEGMENTED_DECK, testLayout(m, board).overviewMode)
        assertTrue(testLayout(m.copy(showCounts = false), board).showSecondLine)
        val shorter = m.copy(heightDp = 220f)
        val singleLineBoard = testLayout(shorter, board)
        assertFalse(singleLineBoard.showSecondLine)
        assertEquals(4, singleLineBoard.maxRows)
        assertFalse(testLayout(shorter.copy(heightDp = 200f, showCounts = false), board).showSecondLine)
        assertTrue(testLayout(m.copy(heightDp = 154f), board).maxRows < 4)

        val compact = testLayout(WidgetMetrics(360f, 184f, 1f, true, 3f), WidgetFormat.COMPACT)
        assertFalse(compact.showSecondLine)
        assertEquals(3, compact.maxRows)
        assertTrue("compact rows should expand to eliminate dead space: ${compact.rowHeightDp}", compact.rowHeightDp >= 30)
    }

    @Test
    fun badgePrioritizesLinkThenPendingThenFailure() {
        fun badge(label: String, color: Int, route: MonitorRoute, s: MonitorSnapshot?, link: LinkHealth) {
            assertEquals(WidgetBadge(label, color, route), resolveWidgetBadge(s, link))
        }
        badge("未同步", R.color.stale, MonitorRoute.Overview, snapshot, LinkHealth.UNSYNCED)
        for (offline in listOf(LinkHealth.COLLECTOR_STALE, LinkHealth.RELAY_DISCONNECTED)) {
            badge("上次状态", R.color.stale, MonitorRoute.Overview, snapshot, offline)
            badge("离线", R.color.stale, MonitorRoute.Overview, null, offline)
        }
        val online = LinkHealth.ONLINE
        badge("待处理 2", R.color.attention, MonitorRoute.Attention, snapshot, online)
        val unreported = snapshot.copy(summary = snapshot.summary.copy(pendingAttentionCount = 0, failedCount = 0, runningCount = 0))
        badge("待处理 2", R.color.attention, MonitorRoute.Attention, unreported, online)
        val failed = unreported.copy(pendingItems = emptyList())
        badge("失败 1", R.color.failed, MonitorRoute.Attention, failed, online)
        assertEquals(Triple(1, 1, failed.summary.recentEndedCount), widgetOverviewCounts(failed))
        val activeRunning = failed.runs.single { it.workState == WorkState.RUNNING }
        for (waitState in listOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY)) {
            val waiting = failed.runs.first { it.workState == waitState }
            val runningWithUnpaired = failed.copy(
                runs = listOf(activeRunning, waiting),
                summary = failed.summary.copy(totalRuns = 2),
            )
            badge("状态未确认", R.color.stale, MonitorRoute.Overview, runningWithUnpaired, online)
        }
        val withoutFailedOrWaiting = failed.runs.filter {
            it.workState != WorkState.FAILED &&
                it.workState != WorkState.APPROVAL_REQUESTED &&
                it.workState != WorkState.AWAITING_REPLY
        }
        val running = failed.copy(runs = withoutFailedOrWaiting, summary = failed.summary.copy(totalRuns = withoutFailedOrWaiting.size))
        badge("无需关注", R.color.ended, MonitorRoute.Overview, running, online)
        val terminalRuns = withoutFailedOrWaiting.filter { it.workState != WorkState.RUNNING }
        val missingRuns = running.copy(runs = terminalRuns)
        badge("状态未确认", R.color.stale, MonitorRoute.Overview, missingRuns, online)
        val idle = running.copy(runs = terminalRuns, summary = running.summary.copy(totalRuns = terminalRuns.size))
        badge("全部空闲", R.color.ended, MonitorRoute.Overview, idle, online)
    }

    @Test
    fun taskRowsUseSnapshotTimeAndKeepTheOriginalObservationAcrossMidnight() {
        val zone = ZoneId.of("Asia/Shanghai")
        val s = snapshot.copy(dataAsOf = "2026-12-04T16:00:20Z", pendingItems = snapshot.pendingItems.map {
            it.copy(waitingSince = if (it.workState == WorkState.APPROVAL_REQUESTED) "2026-12-04T16:00:00Z" else "2026-12-04T15:52:10Z")
        }, runs = snapshot.runs.map { it.copy(stateObservedAt = "2026-12-04T15:52:15Z") })
        val online = planWidgetTasks(s, LinkHealth.ONLINE, full, zone)
        assertNull(online.emptyReason)
        assertEquals(listOf("等 20 秒", "等 8 分", "23:52", "23:52"), online.rows.map { it.auxiliaryTime })
        assertEquals(listOf("run-codex-ui", "run-ops-reply", "run-ops-check", "run-ag-main"), online.rows.map { it.route.runId })
        for (link in listOf(LinkHealth.COLLECTOR_STALE, LinkHealth.RELAY_DISCONNECTED, LinkHealth.UNSYNCED)) {
            assertTrue(planWidgetTasks(s, link, full, zone).rows.all { it.auxiliaryTime == "23:52" })
        }
        val ended = s.runs.first { it.workState == WorkState.COMPLETED }
        assertEquals("23:52", widgetAuxiliaryTime(WidgetTaskRow(ended), null, s.dataAsOf, LinkHealth.ONLINE, zone))
    }

    @Test
    fun waitUsesChineseUnitsAtMinuteAndHourBoundaries() {
        val start = Instant.parse("2026-12-04T16:00:00Z")
        val zone = ZoneId.of("UTC")
        val cases = mapOf(0L to "等 0 秒", 59L to "等 59 秒", 60L to "等 1 分",
            3599L to "等 59 分", 3600L to "等 1 小时", 7201L to "等 2 小时",
            99 * 3600L to "等 99 小时", 100 * 3600L to "等 4 天", 120 * 3600L to "等 5 天")
        val row = WidgetTaskRow(snapshot.runs.first(), WorkState.APPROVAL_REQUESTED)
        for ((seconds, expected) in cases) {
            assertEquals(expected, widgetAuxiliaryTime(
                row, start.toString(), start.plusSeconds(seconds).toString(), LinkHealth.ONLINE, zone,
            ))
        }
    }

    @Test
    fun railLayoutLeavesWideTitleSpaceAtDoubleFontScale() {
        val plan = testLayout(WidgetMetrics(250f, 260f, 2f, true, 1f), WidgetFormat.BOARD)
        assertTrue(plan.maxRows > 0)
        val padding = plan.horizontalPaddingDp.toFloat()
        val timeBoard = widgetTimeColumnWidthDp(250f, padding, 2f, compact = false)
        val timeCompact = widgetTimeColumnWidthDp(250f, padding, 2f, compact = true)
        val boardTitle = 250f - 2 * padding - BOARD_ROW_CHROME_DP - timeBoard
        val compactTitle = 250f - 2 * padding - COMPACT_ROW_CHROME_DP - timeCompact
        assertTrue(timeBoard > 0 && timeCompact > 0)
        assertTrue("board title width $boardTitle", boardTitle >= 72f)
        assertTrue("compact title width $compactTitle", compactTitle >= 72f)
        assertEquals(55f, widgetTimeColumnWidthDp(360f, 15f, 1f, compact = false), 0f)
    }

    @Test
    fun widgetProjectionTracksSingleRowGroupsBeyondTopFourWithoutActivityChurn() {
        val zone = ZoneId.of("Asia/Shanghai")
        val today = java.time.LocalDate.of(2026, 12, 5)
        val template = snapshot.runs.first { it.workState == WorkState.RUNNING }
        val runs = (1..6).map { idx ->
            template.copy(
                projectId = "proj-$idx",
                projectName = "Project $idx",
                runId = "run-$idx",
                parentRunId = null,
                sessionId = "session-$idx",
                turnId = "turn-$idx",
                workState = WorkState.RUNNING,
                stateObservedAt = "2026-12-05T02:10:0${9 - idx}Z",
                runTitle = "Task $idx",
            )
        }
        val base = snapshot.copy(
            dataAsOf = "2026-12-05T02:10:09Z",
            macLastSeenAt = "2026-12-05T02:10:09Z",
            pendingItems = emptyList(),
            runs = runs,
            projects = runs.map { MonitorProject(it.projectId, emptyList(), listOf(SessionGroup(it.sessionId, listOf(it.runId))), it.projectName) },
            summary = MonitorSummary(0, runs.size, 0, 0, runs.size),
        )
        val activityOnly = base.copy(runs = runs.mapIndexed { idx, run ->
            if (idx == 5) run.copy(activity = ActivityKind.READING, activityDetail = "读取文档") else run
        })
        val sixthGroupChanged = base.copy(runs = runs.mapIndexed { idx, run ->
            if (idx == 5) run.copy(runTitle = "Task 6 Updated") else run
        })
        val projBase = buildWidgetProjection(base, TransportState.CONNECTED, zone, today)
        val projActivity = buildWidgetProjection(activityOnly, TransportState.CONNECTED, zone, today)
        val projSixth = buildWidgetProjection(sixthGroupChanged, TransportState.CONNECTED, zone, today)
        assertEquals(6, projBase.singleRowGroups.size)
        assertEquals(projBase, projActivity)
        assertNotEquals(projBase, projSixth)
    }

    @Test
    fun onlyWhitelistedActionsAndKnownRunIdsNavigate() {
        val id = snapshot.runs.first().runId
        val routes = listOf(MonitorRoute.Overview, MonitorRoute.Attention, MonitorRoute.StatusSmart, MonitorRoute.RunDetail(id))
        assertEquals(4, routes.map { it.action }.distinct().size)
        for (route in routes) assertEquals(route, MonitorRoute.parse(route.action, id))
        for (action in listOf(null, "android.intent.action.VIEW", "dev.agentmonitor.action.RETRY")) {
            assertNull(MonitorRoute.parse(action, id))
        }
        for (bad in listOf(null, "", "../run", "x".repeat(97))) {
            assertEquals(MonitorRoute.Attention, MonitorRoute.parse(MonitorRoute.ACTION_OPEN_RUN, bad))
        }
        assertEquals(RouteDestination(Tab.OVERVIEW), MonitorRoute.Overview.destination(snapshot))
        assertEquals(RouteDestination(Tab.ATTENTION), MonitorRoute.Attention.destination(null))
        assertEquals(RouteDestination(Tab.ATTENTION, id), MonitorRoute.RunDetail(id).destination(snapshot))
        assertEquals(RouteDestination(Tab.ATTENTION), MonitorRoute.RunDetail("missing").destination(snapshot))
        for ((pending, failed) in listOf(0 to 0, 1 to 0, 0 to 1, 1 to 1)) {
            val summary = snapshot.summary.copy(pendingAttentionCount = pending, failedCount = failed)
            assertEquals(RouteDestination(if (pending + failed > 0) Tab.ATTENTION else Tab.OVERVIEW),
                MonitorRoute.StatusSmart.destination(snapshot.copy(summary = summary, runs = emptyList(), pendingItems = emptyList())))
        }
        assertEquals(RouteDestination(Tab.OVERVIEW), MonitorRoute.StatusSmart.destination(null))
    }

    @Test
    fun realFailureAlertExitsSampleAndFindsOnlyLiveRunDetails() {
        val bundle = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING))
        var sample: SampleBundle? = bundle
        val sampleFailure = bundle.received.snapshot.runs.single { it.workState == WorkState.FAILED }
        val liveFailure = sampleFailure.copy(runId = "live-failure")
        val live = bundle.received.snapshot.copy(
            runs = listOf(liveFailure), pendingItems = emptyList(), summary = MonitorSummary(0, 0, 1, 0, 1),
        )
        val alert = MonitorRoute.forAlert(EventType.RUN_FAILED, liveFailure.runId)
        fun consume(route: MonitorRoute, snapshot: MonitorSnapshot?): ResolvedMonitorRoute =
            route.consume(exitSample = { sample = null }, readLiveSnapshot = {
                assertNull("Sample mode must exit before reading the live snapshot", sample)
                snapshot
            })

        assertEquals(ResolvedMonitorRoute(true, RouteDestination(Tab.ATTENTION, liveFailure.runId)), consume(alert, live))
        assertEquals(ResolvedMonitorRoute(true, RouteDestination(Tab.ATTENTION)), consume(alert, null))
        sample = bundle
        assertEquals(ResolvedMonitorRoute(true, RouteDestination(Tab.ATTENTION)),
            consume(MonitorRoute.RunDetail(sampleFailure.runId), live))

        val idleLive = live.copy(runs = emptyList(), summary = MonitorSummary(0, 0, 0, 0, 0))
        sample = bundle
        assertEquals(ResolvedMonitorRoute(true, RouteDestination(Tab.OVERVIEW)), consume(MonitorRoute.StatusSmart, idleLive))
        sample = bundle
        assertEquals(ResolvedMonitorRoute(false, RouteDestination(Tab.OVERVIEW)), consume(MonitorRoute.Overview, live))
        assertEquals(ResolvedMonitorRoute(false, RouteDestination(Tab.ATTENTION)), consume(MonitorRoute.Attention, live))
        assertSame(bundle, sample)
    }

    @Test
    fun runRouteAcceptsAWhitelistedLegacyIdentifierOnlyWhenTheExtraIsAbsent() {
        val action = MonitorRoute.ACTION_OPEN_RUN
        assertEquals(MonitorRoute.RunDetail("legacy-run"), MonitorRoute.parse(action, null, identifier = "legacy-run"))
        assertEquals(MonitorRoute.RunDetail("current-run"), MonitorRoute.parse(action, "current-run", "legacy-run"))
        assertEquals(MonitorRoute.Attention, MonitorRoute.parse(action, "", "legacy-run"))
        assertEquals(MonitorRoute.Attention, MonitorRoute.parse(action, null, identifier = "../run"))
    }

    @Test
    fun inlineTitleOnlyAppliesWeightWhenTitleAndTrailingOverflowRowSlot() {
        assertFalse("Short title + project must stay tight without dead center gap", shouldWeightInlineTitle(60, 88, 220))
        assertFalse("Exact boundary width fits without weighting title", shouldWeightInlineTitle(132, 88, 220))
        assertTrue("Overflowing title must take defaultWeight to preserve trailing project", shouldWeightInlineTitle(133, 88, 220))
        assertTrue("Missing trailing label always weights title", shouldWeightInlineTitle(60, 0, 220))
    }
}
