package dev.agentmonitor

import android.content.res.Configuration
import android.view.ViewGroup
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlin.math.ceil
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WidgetBoardRendererTest {
    private val shanghai = ZoneId.of("Asia/Shanghai")
    private val today = LocalDate.of(2026, 12, 7)
    private val density = 3.0f
    private val baseEnv = WidgetEnvironmentStamp(
        nightModeBits = Configuration.UI_MODE_NIGHT_NO,
        fontScaleBits = 1.0f.toRawBits(),
        densityBits = density.toRawBits(),
    )

    private fun deterministicMeasurer(fontScale: Float): MeasureWidgetText = { value, sp, bold ->
        val em = sp * fontScale * density
        val units = value.sumOf { if (it.code > 255) 1.0 else if (it == ' ') 0.3 else 0.58 }
        TextExtent(ceil(units * em * (if (bold) 1.05 else 1.0)).toInt(), ceil(em * 1.4f).toInt())
    }

    private fun statusFor(
        snapshot: MonitorSnapshot?,
        link: LinkHealth = LinkHealth.ONLINE,
        isSample: Boolean = false,
        fontScale: Float = 1.0f,
        showCounts: Boolean = true,
        surface: WidgetSurfaceStyle = WidgetSurfaceStyle.SOFT_GLASS_STATIC,
        connection: ConnectionStatus? = ConnectionStatus(ConnectionPhase.CONNECTED, Instant.parse("2026-12-07T06:00:05Z")),
    ): WidgetStatus = WidgetStatus(
        snapshot = snapshot,
        link = link,
        isSample = isSample,
        backgroundRes = resolveWidgetBackdropRes(WidgetBackdropStyle.PURE_WHITE, surface),
        showCounts = showCounts,
        fontScale = fontScale,
        connection = connection,
        surfaceStyle = surface,
        backdropStyle = WidgetBackdropStyle.PURE_WHITE,
    )

    private fun plan(
        status: WidgetStatus,
        format: WidgetFormat = WidgetFormat.BOARD,
        widthDp: Float = DEFAULT_BOARD_WIDGET_WIDTH_DP,
        heightDp: Float = if (format == WidgetFormat.BOARD) STANDARD_WIDGET_3ROW_HEIGHT_DP else STANDARD_WIDGET_2ROW_HEIGHT_DP,
    ): BoardWidgetUiState = planBoardWidget(
        status = status,
        format = format,
        hostWidthDp = widthDp,
        hostHeightDp = heightDp,
        density = density,
        measure = deterministicMeasurer(status.fontScale),
        zone = shanghai,
        today = today,
    )

    @Test
    fun sameMinuteHeartbeatHitsRenderFingerprintWithZeroRefreshWhileForceStillUpdates() {
        val sampleSnap = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
        val t0Snap = sampleSnap.copy(
            snapshotVersion = 10,
            cursorSeq = 42,
            generatedAt = "2026-12-07T06:15:02Z",
            dataAsOf = "2026-12-07T06:15:01Z",
            macLastSeenAt = "2026-12-07T06:15:02Z",
        )
        // 30s later within the exact same minute (14:15 CST): version, cursor, timestamps, and receivedAt advance.
        val t30Snap = t0Snap.copy(
            snapshotVersion = 11,
            cursorSeq = 43,
            generatedAt = "2026-12-07T06:15:32Z",
            macLastSeenAt = "2026-12-07T06:15:32Z",
        )

        val cache = WidgetRenderFingerprintStore()
        for (format in listOf(WidgetFormat.BOARD, WidgetFormat.COMPACT)) {
            val state0 = plan(
                statusFor(t0Snap, connection = ConnectionStatus(ConnectionPhase.CONNECTED, Instant.parse("2026-12-07T06:15:02Z"))),
                format = format,
            )
            val fp0 = StampedWidgetFingerprint(state0, baseEnv)
            assertFalse(cache.shouldSkip(appWidgetId = 101, format = format, fingerprint = fp0, force = false))
            cache.record(appWidgetId = 101, format = format, fingerprint = fp0)

            val state30 = plan(
                statusFor(t30Snap, connection = ConnectionStatus(ConnectionPhase.CONNECTED, Instant.parse("2026-12-07T06:15:32Z"))),
                format = format,
            )
            val fp30 = StampedWidgetFingerprint(state30, baseEnv)
            assertEquals("Same-minute 30s heartbeat must produce identical UI state for $format", state0, state30)
            assertTrue("Background refresh must short-circuit with 0 IPC on identical fingerprint",
                cache.shouldSkip(appWidgetId = 101, format = format, fingerprint = fp30, force = false))
            assertFalse("Launcher onUpdate/onAppWidgetOptionsChanged (force=true) must never skip",
                cache.shouldSkip(appWidgetId = 101, format = format, fingerprint = fp30, force = true))
        }
    }

    @Test
    fun minuteRolloverStateSizeNightModeFontScaleLowFxAnd3aAckInvalidateFingerprint() {
        val baseSnap = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot.copy(
            generatedAt = "2026-12-07T06:15:10Z",
            dataAsOf = "2026-12-07T06:15:05Z",
            macLastSeenAt = "2026-12-07T06:15:10Z",
        )
        val cache = WidgetRenderFingerprintStore()
        val baseStatus = statusFor(baseSnap)
        val baseState = plan(baseStatus, WidgetFormat.BOARD)
        val baseFp = StampedWidgetFingerprint(baseState, baseEnv)
        cache.record(202, WidgetFormat.BOARD, baseFp)
        assertTrue(cache.shouldSkip(202, WidgetFormat.BOARD, baseFp, force = false))

        // 1. Cross-minute heartbeat (06:16Z -> 14:16 CST) changes header clock text -> must refresh.
        val nextMinuteState = plan(statusFor(baseSnap.copy(macLastSeenAt = "2026-12-07T06:16:02Z")), WidgetFormat.BOARD)
        assertNotEquals(baseState, nextMinuteState)
        assertFalse(cache.shouldSkip(202, WidgetFormat.BOARD, StampedWidgetFingerprint(nextMinuteState, baseEnv), force = false))

        // 2. Run state transition -> must refresh.
        val completedFirst = baseSnap.copy(runs = baseSnap.runs.mapIndexed { i, r ->
            if (i == 0) r.copy(workState = WorkState.COMPLETED) else r
        })
        assertFalse(cache.shouldSkip(202, WidgetFormat.BOARD,
            StampedWidgetFingerprint(plan(statusFor(completedFirst)), baseEnv), force = false))

        // 3. Host size resize -> must refresh.
        val resizedState = plan(baseStatus, WidgetFormat.BOARD, widthDp = 280f, heightDp = 220f)
        assertFalse(cache.shouldSkip(202, WidgetFormat.BOARD, StampedWidgetFingerprint(resizedState, baseEnv), force = false))

        // 4. Night mode toggle -> environment stamp changes -> must refresh.
        val nightEnv = baseEnv.copy(nightModeBits = Configuration.UI_MODE_NIGHT_YES)
        assertFalse(cache.shouldSkip(202, WidgetFormat.BOARD, StampedWidgetFingerprint(baseState, nightEnv), force = false))

        // 5. Font scale change -> must refresh.
        val scaledStatus = statusFor(baseSnap, fontScale = 1.3f)
        val scaledEnv = baseEnv.copy(fontScaleBits = 1.3f.toRawBits())
        assertFalse(cache.shouldSkip(202, WidgetFormat.BOARD,
            StampedWidgetFingerprint(plan(scaledStatus), scaledEnv), force = false))

        // 6. Low-FX surface switch -> background & tray drawables change -> must refresh.
        val lowFxState = plan(statusFor(baseSnap, surface = WidgetSurfaceStyle.LOW_EFFECT))
        assertEquals(R.drawable.widget_low_fx_bg, lowFxState.backgroundRes)
        assertEquals(R.drawable.widget_tray_low_fx_bg, lowFxState.trayBgRes)
        assertFalse(cache.shouldSkip(202, WidgetFormat.BOARD, StampedWidgetFingerprint(lowFxState, baseEnv), force = false))

        // 7. 3A failure acknowledgment clears unread failure count & changes KPI route -> must refresh.
        val failedRun = baseSnap.runs.first { it.workState == WorkState.FAILED }
        val ackRecord = FailureAckRecord(
            runId = failedRun.runId,
            turnId = failedRun.turnId.orEmpty(),
            stateObservedAt = failedRun.stateObservedAt,
            ackedAtEpochMs = 1_700_000_000_000L,
        )
        val ackedSnap = applyFailureAcksToSnapshot(baseSnap, mapOf(failedRun.runId to ackRecord))
        val ackedState = plan(statusFor(ackedSnap))
        assertNotEquals(baseState.overview, ackedState.overview)
        assertFalse(cache.shouldSkip(202, WidgetFormat.BOARD, StampedWidgetFingerprint(ackedState, baseEnv), force = false))
    }

    @Test
    fun onDeletedEvictsOnlyRemovedWidgetIdsWithoutDisturbingActiveInstances() {
        val snap = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
        val cache = WidgetRenderFingerprintStore()
        val fpBoard = StampedWidgetFingerprint(plan(statusFor(snap), WidgetFormat.BOARD), baseEnv)
        val fpCompact = StampedWidgetFingerprint(plan(statusFor(snap), WidgetFormat.COMPACT), baseEnv)

        cache.record(11, WidgetFormat.BOARD, fpBoard)
        cache.record(11, WidgetFormat.COMPACT, fpCompact)
        cache.record(22, WidgetFormat.BOARD, fpBoard)
        assertEquals(3, cache.size())

        cache.evict(intArrayOf(11))
        assertEquals(1, cache.size())
        assertFalse("Deleted widgetId 11 must not skip if re-bound", cache.shouldSkip(11, WidgetFormat.BOARD, fpBoard, force = false))
        assertFalse(cache.shouldSkip(11, WidgetFormat.COMPACT, fpCompact, force = false))
        assertTrue("Active widgetId 22 must keep its cached fingerprint", cache.shouldSkip(22, WidgetFormat.BOARD, fpBoard, force = false))
    }

    @Test
    fun boardAndCompactStatesPreserveEmptyIdlePausedUrgentDividersAnd3aClickRoutes() {
        val base = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot

        // 1. Online ALL_IDLE empty state uses Candidate 1 minimal monitor idle halo icon.
        val idleSnap = base.copy(runs = emptyList(), pendingItems = emptyList(), summary = MonitorSummary(0, 0, 0, 0, 0))
        val boardIdle = plan(statusFor(idleSnap), WidgetFormat.BOARD)
        assertTrue(boardIdle.rows.isEmpty())
        val idleEmpty = requireNotNull(boardIdle.emptyState)
        assertEquals(R.drawable.ic_halo_agent_system_idle, idleEmpty.iconRes)
        assertEquals("当前无活跃对话 · 全部空闲", idleEmpty.label)
        assertEquals(MonitorRoute.Overview, boardIdle.cardRoute)

        val narrowCompactIdle = plan(statusFor(idleSnap), WidgetFormat.COMPACT, widthDp = 280f)
        assertEquals("当前空闲", narrowCompactIdle.emptyState?.label)

        // 2. Offline STOPPED_TIMEOUT without cache uses muted monitor icon and ResumeMonitoring card route.
        val pausedConn = ConnectionStatus(ConnectionPhase.STOPPED_TIMEOUT, null)
        val pausedState = plan(statusFor(null, link = LinkHealth.RELAY_DISCONNECTED, connection = pausedConn), WidgetFormat.BOARD)
        assertEquals(MonitorRoute.ResumeMonitoring, pausedState.cardRoute)
        assertEquals(R.drawable.ic_halo_agent_system_muted, pausedState.emptyState?.iconRes)
        assertEquals("监控已暂停 · 点击恢复", pausedState.emptyState?.label)

        // 3. Full active rows, urgent rounded row drawables, divider suppression, and 3A single-failure KPI route.
        val boardFull = plan(statusFor(base), WidgetFormat.BOARD)
        assertEquals(4, boardFull.rows.size)
        assertTrue(boardFull.rows.all { it.showSecondLine })
        // First 3 rows in SampleScenario.RUNNING_AND_PENDING are APPROVAL, REPLY, FAILED (all urgent) -> no gray divider lines!
        assertEquals(R.drawable.widget_row_urgent_attention_bg, boardFull.rows[0].rowBgRes)
        assertEquals(R.drawable.widget_row_urgent_attention_bg, boardFull.rows[1].rowBgRes)
        assertEquals(R.drawable.widget_row_urgent_failed_bg, boardFull.rows[2].rowBgRes)
        assertEquals(0, boardFull.rows[3].rowBgRes)
        assertFalse(boardFull.rows[1].showTopDividerLine)
        assertFalse(boardFull.rows[2].showTopDividerLine)
        assertFalse("Row below urgent row must also suppress gray divider line", boardFull.rows[3].showTopDividerLine)
        // When pending items coexist with 1 failure, KPI routes to Attention so pending items are not bypassed.
        assertEquals(MonitorRoute.Attention, boardFull.overview!!.cells[1].route)
        assertEquals(MonitorRoute.RunDetail((boardFull.rows[0].route as MonitorRoute.RunDetail).runId), boardFull.rows[0].route)

        // When no pending items exist and exactly 1 unread failure remains, 3A routes Failed KPI directly to RunDetail.
        val singleFailedRun = base.runs.single { it.workState == WorkState.FAILED }
        val onlySingleFailure = base.copy(
            pendingItems = emptyList(),
            runs = base.runs.filter { it.workState != WorkState.APPROVAL_REQUESTED && it.workState != WorkState.AWAITING_REPLY },
            summary = base.summary.copy(pendingAttentionCount = 0, failedCount = 1),
        )
        assertEquals(
            MonitorRoute.RunDetail(singleFailedRun.runId),
            plan(statusFor(onlySingleFailure), WidgetFormat.BOARD).overview!!.cells[1].route,
        )

        // Multiple unread failures route Failed KPI to Attention tab; sample mode urgent rows also route to Attention.
        val twoFailures = base.copy(
            runs = base.runs + base.runs.first { it.workState == WorkState.FAILED }.copy(runId = "second-fail"),
            summary = base.summary.copy(failedCount = 2, totalRuns = base.summary.totalRuns + 1),
        )
        assertEquals(MonitorRoute.Attention, plan(statusFor(twoFailures), WidgetFormat.BOARD).overview!!.cells[1].route)
        val sampleBoard = plan(statusFor(base, isSample = true), WidgetFormat.BOARD)
        assertEquals(MonitorRoute.Attention, sampleBoard.overview!!.cells[1].route)
        assertEquals(MonitorRoute.Attention, sampleBoard.rows[0].route)
        assertEquals(MonitorRoute.Overview, sampleBoard.rows[3].route)

        // Two adjacent non-urgent running rows DO render the 1dp gray divider line and keep tight/weighted title widths.
        val twoRunning = idleSnap.copy(
            runs = listOf(
                base.runs.first { it.workState == WorkState.RUNNING }.copy(runId = "r-1", runTitle = "短标题"),
                base.runs.first { it.workState == WorkState.RUNNING }.copy(
                    runId = "r-2",
                    runTitle = "非常非常长的一段需要自动截断并保留右侧消歧标签的任务主标题文案测试",
                ),
            ),
            summary = MonitorSummary(0, 2, 0, 0, 2),
        )
        val compactRunning = plan(statusFor(twoRunning), WidgetFormat.COMPACT)
        assertEquals(2, compactRunning.rows.size)
        assertTrue(compactRunning.rows[1].showTopDivider)
        assertTrue("Adjacent non-urgent rows must render the gray divider line", compactRunning.rows[1].showTopDividerLine)
        assertEquals(ViewGroup.LayoutParams.WRAP_CONTENT, compactRunning.rows[0].titleLayoutWidthPx)
        assertTrue(compactRunning.rows[1].titleLayoutWidthPx > 0 || compactRunning.rows[1].titleLayoutWidthPx == ViewGroup.LayoutParams.MATCH_PARENT)
    }
}
