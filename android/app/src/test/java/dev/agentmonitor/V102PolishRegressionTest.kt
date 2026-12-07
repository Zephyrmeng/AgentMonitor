package dev.agentmonitor

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlin.math.ceil
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class V102PolishRegressionTest {
    private val zone = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 8)
    private val baseTime = Instant.parse("2026-12-07T17:08:00Z") // 01:08 CST

    private fun time(offsetSec: Long = 0L): String = baseTime.plusSeconds(offsetSec).toString()

    private fun testRun(
        id: String,
        state: WorkState,
        projectId: String = "proj-1",
        projectName: String = "AgentMonitor",
        title: String = "签发 Release APK",
        turnId: String = "turn-1",
        atSec: Long = 0L,
        toolError: ToolError? = null,
        failureReason: FailureReason? = null,
    ): MonitorRun = MonitorRun(
        source = Source.CLAUDE_CODE,
        projectId = projectId,
        worktreeId = "wt-sign-apk",
        taskId = null,
        taskIdConfirmed = false,
        runId = id,
        parentRunId = null,
        sessionId = "sess-$id",
        turnId = turnId,
        workState = state,
        capabilities = Capabilities(Coverage.SUPPORTED, Coverage.SUPPORTED),
        lastToolError = toolError,
        stateObservedAt = time(atSec),
        projectName = projectName,
        taskTitle = null,
        runTitle = title,
        failureReason = failureReason,
    )

    private fun snapshotFor(runs: List<MonitorRun>, dataAsOf: String = time(0)): MonitorSnapshot {
        val projects = runs.groupBy { it.projectId }.map { (pid, members) ->
            MonitorProject(
                projectId = pid,
                projectName = members.first().projectName,
                tasks = emptyList(),
                independentSessions = members.map { SessionGroup(it.sessionId, listOf(it.runId)) },
            )
        }
        return MonitorSnapshot(
            protocolVersion = 1,
            readOnly = true,
            snapshotVersion = 10L,
            generatedAt = time(30),
            macLastSeenAt = dataAsOf,
            dataAsOf = dataAsOf,
            cursorSeq = 20L,
            linkHealth = LinkHealth.ONLINE,
            summary = MonitorSummary(
                pendingAttentionCount = 0,
                runningCount = runs.count { it.workState == WorkState.RUNNING },
                failedCount = runs.count { it.workState == WorkState.FAILED },
                recentEndedCount = runs.count { it.workState == WorkState.COMPLETED || it.workState == WorkState.TURN_ENDED || it.workState == WorkState.FAILED },
                totalRuns = runs.size,
            ),
            pendingItems = emptyList(),
            projects = projects,
            runs = runs,
            capabilitiesSummary = CapabilitiesSummary(CoverageCounts(1, 0, 0), CoverageCounts(1, 0, 0)),
            authorityId = "auth-v102",
        )
    }

    private fun deterministicMeasurer(fontScale: Float, density: Float = 3.0f): MeasureWidgetText = { value, sp, bold ->
        val em = sp * fontScale * density
        val units = value.sumOf { if (it.code > 255) 1.0 else if (it == ' ') 0.3 else 0.58 }
        TextExtent(ceil(units * em * (if (bold) 1.05 else 1.0)).toInt(), ceil(em * 1.4f).toInt())
    }

    @Test
    fun acknowledgedFailureKeepsHonestFailedSemanticsAcrossOverviewDeckArchiveAndWidgets() {
        val fAcked = testRun("f-acked", WorkState.FAILED, title = "签发 Release APK 失败", atSec = -60, failureReason = FailureReason.TOOL_ERROR)
        val done = testRun("r-done", WorkState.COMPLETED, title = "校验 SHA256SUMS.txt", atSec = -120)
        val raw = snapshotFor(listOf(fAcked, done))
        val acks = mapOf(
            fAcked.runId to FailureAckRecord(fAcked.runId, fAcked.turnId, fAcked.stateObservedAt, 1_000L),
        )

        val projected = applyFailureAcksToSnapshot(raw, acks)
        val ackedRun = projected.runs.first { it.runId == "f-acked" }
        // Must NEVER disguise acknowledged failures as green WorkState.TURN_ENDED!
        assertEquals(WorkState.FAILED, ackedRun.workState)
        assertTrue(ackedRun.failureAcknowledged)
        assertTrue(ackedRun.isAcknowledgedFailed)
        assertFalse(ackedRun.isUnreadFailed)

        // Wire JSON serialization ignores @Transient failureAcknowledged completely (zero protocol impact).
        val encoded = Json.encodeToString(ackedRun)
        assertFalse("failureAcknowledged" in encoded)
        assertFalse("failure_acknowledged" in encoded)

        // Alert channels (AttentionQueue, Super Island, Live Update chips, Deck KPI count) drop to 0 and muted gray.
        val queue = buildAttentionQueue(projected)
        assertEquals(0, queue.failedCount)
        assertEquals(0L, queue.totalBadgeCount)
        val kpiCells = buildDeckKpiCells(overviewCounts(projected))
        val failedCell = kpiCells.single { it.filter == RunFilter.FAILED }
        assertEquals(0, failedCell.count)
        assertEquals(KpiCellTone.MUTED, failedCell.tone)
        assertEquals(StatusNotificationTone.IDLE, statusNotificationTone(projected, TransportState.CONNECTED))
        assertEquals("当前空闲", buildSuperIslandContent(projected, TransportState.CONNECTED, zone = zone, today = today).title)

        // Overview RunCard model renders muted "✕ 失败 · 已读" instead of green "✓ 本轮已结束".
        val titles = SnapshotTitles(projected.runs, projected.projects)
        val cardModel = buildOverviewRunUiModel(
            row = ProjectTreeRow.RunItem(ackedRun, isLastChild = false, ancestorGuides = emptyList()),
            pending = null,
            dataAsOf = projected.dataAsOf,
            childCount = 0,
            titles = titles,
            highlight = null,
            today = today,
            zoneId = zone,
        )
        assertEquals("✕ 失败 · 已读", cardModel.stateBadgeText)
        assertTrue(cardModel.failureAcknowledged)

        // FAILED filter keeps acknowledged failure accessible under "已读失败" archive section even when unread count is 0.
        val allFailedVisible = RunFilter.FAILED.visibleRuns(projected)
        assertEquals(setOf("f-acked"), allFailedVisible.keys)
        val archiveSegments = buildAcknowledgedFailedSegments(
            projects = projected.projects,
            ackedRuns = allFailedVisible.filterValues { it.failureAcknowledged },
            collapsedProjectIds = emptySet(),
            pendingByRunId = emptyMap(),
            dataAsOf = projected.dataAsOf,
            childCounts = emptyMap(),
            titles = titles,
            highlights = emptyMap(),
        )
        val heading = archiveSegments.first() as OverviewProjectListItem.SectionHeading
        assertEquals("已读失败", heading.title)
        assertEquals(1, heading.count)
        val archivedRunSegment = archiveSegments.filterIsInstance<OverviewProjectListItem.Run>().single()
        assertEquals("acked/run/f-acked", archivedRunSegment.key)
        assertEquals("✕ 失败 · 已读", archivedRunSegment.model.stateBadgeText)

        // 4x3 & 4x2 widgets show header badge "全部空闲" while row honestly shows muted gray "✕ 失败" (no urgent red bg, no green "✓ 本轮结束").
        val widgetStatus = WidgetStatus(
            snapshot = projected,
            link = LinkHealth.ONLINE,
            isSample = false,
            backgroundRes = R.drawable.widget_pure_white_bg,
            showCounts = true,
            fontScale = 1.0f,
            connection = ConnectionStatus(ConnectionPhase.CONNECTED, baseTime),
        )
        val boardPlan = planBoardWidget(widgetStatus, WidgetFormat.BOARD, 336f, 254f, 3.0f, deterministicMeasurer(1.0f), zone, today)
        assertEquals("全部空闲", boardPlan.headerLines.last().badge?.label)
        val boardAckedRow = boardPlan.rows.first { it.title == "签发 Release APK 失败" }
        assertEquals(0, boardAckedRow.rowBgRes)
        assertEquals("✕ 失败", boardAckedRow.stateText)
        assertEquals(R.color.text_secondary, boardAckedRow.stateColorRes)

        val compactPlan = planBoardWidget(widgetStatus, WidgetFormat.COMPACT, 336f, 158f, 3.0f, deterministicMeasurer(1.0f), zone, today)
        val compactAckedRow = compactPlan.rows.first { it.title == "签发 Release APK 失败" }
        assertEquals(0, compactAckedRow.rowBgRes)
        if (!compactAckedRow.showSecondLine) {
            assertEquals("✕失败", compactAckedRow.inlinePrefix)
            assertEquals(R.color.text_secondary, compactAckedRow.inlinePrefixColorRes)
        }

        // 2x1 & 4x1 active project carousels treat fully acknowledged failures as idle.
        assertTrue(buildWidgetProjectGroups(projected).isEmpty())
    }

    @Test
    fun quotaChipFittingPreventsRightEdgeHalfChipCutAndFontScale125PercentTruncation() {
        // 9 active quota sources: each chip ~165px at 1.0x, ~206px at 1.25x; slot width = 760px, gap = 15px, badge = 82px.
        val widths100 = IntArray(9) { 165 }
        val fitted100 = fitQuotaChipCount(widths100, availableWidthPx = 790, gapPx = 15) { 82 }
        // 4 * 165 + 3 * 15 + 15 + 82 = 660 + 45 + 97 = 802 > 790 -> fits 3 cleanly without exposing half of chip 4/5!
        assertEquals(3, fitted100)
        assertEquals(4, fitQuotaChipCount(widths100, availableWidthPx = 810, gapPx = 15) { 82 })

        // At font_scale=1.25, chips widen to 206px; 4 chips would clip '%', so fitQuotaChipCount drops cleanly to 3 (+6).
        val widths125 = IntArray(9) { 206 }
        val fitted125 = fitQuotaChipCount(widths125, availableWidthPx = 790, gapPx = 15) { 96 }
        assertEquals(3, fitted125)

        // When all 3 sources fit inside the slot without overflow, all 3 are shown with 0 overflow badge needed.
        assertEquals(3, fitQuotaChipCount(intArrayOf(160, 165, 170), availableWidthPx = 790, gapPx = 15) { 82 })

        // Large-font command deck header compacts mode label and attention pill to preserve hostname room.
        val profile = ConnectionProfile(
            profileId = "p1",
            mode = ConnectionMode.REMOTE,
            displayName = "MacBook-Pro-主工作站",
            endpoint = "https://relay.example.com",
        )
        assertEquals("远程中继", resolveDeckHostHeader(profile, LinkHealth.ONLINE, compactMode = false).modeLabel)
        assertEquals("远程", resolveDeckHostHeader(profile, LinkHealth.ONLINE, compactMode = true).modeLabel)
        val queue = AttentionQueue(emptyList(), emptyList(), emptyList(), summaryPendingCount = 2, summaryFailedCount = 2)
        assertEquals("▲2 · ✕2 →", compactAttentionPillText(queue, compactMode = false))
        assertEquals("▲2 ✕2", compactAttentionPillText(queue, compactMode = true))
    }

    @Test
    fun disconnectedTimestampAlignsWithSnapshotAndStatusBarScrimCoversClockWithSoftFeather() {
        val snap = snapshotFor(listOf(testRun("r1", WorkState.RUNNING)), dataAsOf = "2026-12-07T17:08:00Z")
        val receivedLater = ReceivedSnapshot(snap, receivedAt = Instant.parse("2026-12-07T17:13:00Z"))

        // Authoritative snapshot timestamp (01:08) wins over local wall-clock receipt (01:13).
        val resolvedInstant = resolveConnectionSnapshotInstant(receivedLater)
        assertEquals(Instant.parse("2026-12-07T17:08:00Z"), resolvedInstant)
        val status = ConnectionStatus(ConnectionPhase.UNREACHABLE, resolvedInstant)
        assertEquals(
            "截至 ${compactObservedTime(snap.dataAsOf)}",
            status.snapshotAlignedUpdateLabel(snap),
        )

        // Stable top-deck LazyColumn anchor key stays constant ("top-deck") across CONNECTED -> DISCONNECTED
        // and cold-start / sample transitions so OverviewConnectionCard is never pushed above contentPadding.top.
        val profile = ConnectionProfile("p1", ConnectionMode.REMOTE, "MacBook-Pro", "https://relay.example.com")
        for (phase in ConnectionPhase.entries) {
            val showConn = shouldShowOverviewConnectionCard(SampleScenario.NONE, profile, phase)
            assertTrue(shouldShowOverviewTopDeckItem(SampleScenario.NONE, showConn, showSummaryDeck = true))
        }
        assertTrue(shouldShowOverviewTopDeckItem(SampleScenario.NONE, showConnectionCard = true, showSummaryDeck = false))
        assertTrue(shouldShowOverviewTopDeckItem(SampleScenario.RUNNING_AND_PENDING, showConnectionCard = false, showSummaryDeck = true))
        assertFalse(shouldShowOverviewTopDeckItem(SampleScenario.NONE, showConnectionCard = false, showSummaryDeck = false))
        assertEquals("top-deck", OVERVIEW_TOP_DECK_ITEM_KEY)

        // Status-bar scroll scrim reaches high opacity across the status-bar inset and feathers smoothly below it.
        val geom = computeStatusBarScrimGeometry(
            topInsetPx = 140f,
            firstVisibleItemIndex = 1,
            firstVisibleItemScrollOffset = 0,
            fadeDistancePx = 60f,
            featherPx = 48f,
        )
        assertEquals(188f, geom.bottom, 0.001f)
        assertTrue("Top alpha must strongly shield status bar clock", geom.topAlpha >= 0.95f)
        assertTrue("Status bar bottom edge must remain opaque enough to prevent text bleed", geom.midAlpha >= 0.85f)
        assertEquals(140f / 188f, geom.midStop, 0.001f)
        assertEquals(0f, geom.bottomAlpha, 0f)
    }

    @Test
    fun detailFailurePrioritizesRunFailureReasonOrLatestRunFailedOverEarlierToolErrorAndRendersTimelineActivity() {
        val olderToolError = ToolError("err-1", time(-15), "turn-kimi-4", ToolErrorCode.UNAVAILABLE)
        val kimiFailed = testRun(
            id = "run-kimi",
            state = WorkState.FAILED,
            turnId = "turn-kimi-4",
            atSec = 0,
            toolError = olderToolError,
            failureReason = FailureReason.RATE_LIMITED,
        )

        // Explicit non-tool failureReason (RATE_LIMITED) wins over earlier tool.failed (UNAVAILABLE) everywhere.
        assertEquals(
            "失败原因 · 触发接口限流 · 01:08",
            detailExplanation(kimiFailed, pending = null, today = today, zoneId = zone).error,
        )
        assertEquals("触发接口限流", failureReasonLine(kimiFailed, today = today, zoneId = zone))
        assertEquals("失败 · 触发接口限流 · 01:08", attentionErrorBoxText(kimiFailed, today = today, zoneId = zone))

        // Even when run.failureReason is null on snapshot, a newer RUN_FAILED timeline entry with failureReason wins.
        val runWithoutSnapReason = kimiFailed.copy(failureReason = null)
        val runFailedEvent = MonitorEvent(
            protocolVersion = 1,
            eventId = "ev-fail",
            producerId = "p",
            producerEpoch = "e",
            seq = 5L,
            observedAt = time(0),
            eventType = EventType.RUN_FAILED,
            isReplay = true,
            payload = RunPayload(
                source = Source.KIMI_CODE,
                projectId = "proj-1",
                worktreeId = "wt-kimi",
                taskId = null,
                taskIdConfirmed = false,
                runId = runWithoutSnapReason.runId,
                parentRunId = null,
                sessionId = runWithoutSnapReason.sessionId,
                turnId = "turn-kimi-4",
                requestId = null,
                capabilities = runWithoutSnapReason.capabilities,
                activity = ActivityKind.EXECUTING,
                activityDetail = "pytest tests/ -q",
                failureReason = FailureReason.RATE_LIMITED,
            ),
        )
        val entry = TimelineEntry(5L, runFailedEvent, time(0), isReplay = true, shouldAlert = true)
        assertEquals(
            "失败原因 · 触发接口限流 · 01:08",
            detailExplanation(runWithoutSnapReason, pending = null, today = today, zoneId = zone, timeline = listOf(entry)).error,
        )
        assertEquals("执行中 · pytest tests/ -q", timelineEventActivityLine(runFailedEvent))
        assertEquals("失败原因：触发接口限流", timelineEventFailureLine(runFailedEvent))
        assertEquals("Kimi Code · 工作树 wt-kimi · 回合 turn-kimi-4 · 历史同步", timelineEventContextMeta(runFailedEvent, isReplay = true))
    }

    @Test
    fun brandNameTerminologySampleTitlesAndBuildConfigVersionHygieneHold() {
        assertTrue(BuildConfig.VERSION_NAME.isNotBlank())
        assertTrue(BuildConfig.VERSION_CODE > 0)
        assertEquals("待答复", DisplayMapper.work(WorkState.AWAITING_REPLY))
        assertEquals("待答复", EventType.REPLY_REQUESTED.label)
        assertEquals("待答复", WorkState.AWAITING_REPLY.attentionTitle())

        val sample = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
        assertTrue(sample.projects.any { it.projectName == "AgentMonitor" })
        assertFalse(sample.projects.any { it.projectName == "Agent Monitor" })
        // Every sample run has a human-readable title; internal ID "run-ops-done" is never exposed as primary title.
        assertFalse(sample.runs.any { runPrimaryTitle(it) == "run-ops-done" })
    }

    @Test
    fun widgetBoardAndCompactTaskTimeColumnsWrapContentWithoutFixedDpTruncation() {
        assertEquals(55f, widgetTimeColumnWidthDp(360f, 12f, 1f, compact = true), 0f)
        val mainDir = java.io.File("src/main").takeIf { it.isDirectory } ?: java.io.File("android/app/src/main")
        val ns = "http://schemas.android.com/apk/res/android"
        val docFactory = javax.xml.parsers.DocumentBuilderFactory.newInstance().apply { isNamespaceAware = true }
        for ((layoutName, expectedSlots) in listOf("widget_compact_4x2.xml" to 3, "widget_board_4x3.xml" to 4)) {
            val doc = docFactory.newDocumentBuilder().parse(java.io.File(mainDir, "res/layout/$layoutName"))
            val textViews = doc.getElementsByTagName("TextView")
            var matched = 0
            for (i in 0 until textViews.length) {
                val el = textViews.item(i) as org.w3c.dom.Element
                val id = el.getAttributeNS(ns, "id")
                if (id.startsWith("@+id/widget_task_time_")) {
                    matched++
                    assertEquals("$layoutName $id must use wrap_content", "wrap_content", el.getAttributeNS(ns, "layout_width"))
                }
            }
            assertEquals(expectedSlots, matched)
        }
        val rendererSrc = java.io.File(mainDir, "java/dev/agentmonitor/WidgetBoardRenderer.kt").readText()
        assertFalse(rendererSrc.contains("setViewLayoutWidth(slot.timeId"))
    }
}
