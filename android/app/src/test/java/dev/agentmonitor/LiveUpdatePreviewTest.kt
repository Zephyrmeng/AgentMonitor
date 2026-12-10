package dev.agentmonitor

import kotlin.coroutines.resume
import kotlinx.coroutines.CancellableContinuation
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LiveUpdatePreviewTest {
    private val live = WireProtocol.snapshot(Raw.snapshot(version = 8, cursor = 1))
    private val idle = live.copy(
        summary = MonitorSummary(0, 0, 0, 0, 0),
        pendingItems = emptyList(), projects = emptyList(), runs = emptyList(),
        capabilitiesSummary = CapabilitiesSummary(CoverageCounts(0, 0, 0), CoverageCounts(0, 0, 0)),
    )

    @Test
    fun liveSnapshotTakesPrecedenceIncludingIdleAndDisconnectedStates() {
        val active = preview(live)
        assertFalse(active.isSample)
        assertEquals(listOf("待批 1", "运行 1"), active.chips)
        assertEquals("实时 · 1/2", active.caption(0))
        assertEquals("实时 · 2/2", active.caption(1))

        val emptyDefault = preview(idle)
        assertFalse(emptyDefault.isSample)
        assertTrue(emptyDefault.chips.isEmpty())
        assertEquals("当前状态不触发", emptyDefault.caption(0))

        val emptyAlways = preview(idle, LiveUpdateConfig(trigger = LiveUpdateTrigger.ALWAYS))
        assertFalse(emptyAlways.isSample)
        assertEquals(listOf("空闲"), emptyAlways.chips)
        assertEquals("实时 · 1/1", emptyAlways.caption(0))

        val cached = preview(live, transport = TransportState.DISCONNECTED)
        assertFalse(cached.isSample)
        assertEquals(listOf("失联"), cached.chips)
        assertEquals("实时 · 1/1", cached.caption(0))
    }

    @Test
    fun missingSnapshotUsesOnlySanitizedSampleChipsAndLabelsTheirSource() {
        val sample = preview(null, transport = TransportState.DISCONNECTED)

        assertTrue(sample.isSample)
        assertEquals(listOf("待批 1", "待答 1", "失败 1", "运行 1"), sample.chips)
        assertEquals("示例 · 1/4", sample.caption(0))
        assertEquals("示例 · 4/4", sample.caption(3))
    }

    @Test
    fun rotationAdvancesAtOneThreeAndFiveSecondsAndWrapsToTheFirstFrame() = runBlocking {
        val intervals = listOf(
            LiveUpdateRotateInterval.ONE_SECOND to 1_000L,
            LiveUpdateRotateInterval.THREE_SECONDS to 3_000L,
            LiveUpdateRotateInterval.FIVE_SECONDS to 5_000L,
        )
        val expectedFrames = listOf("待批 1", "待答 1", "失败 1", "运行 1", "待批 1")
        for ((interval, millis) in intervals) {
            val state = preview(null, LiveUpdateConfig(rotateInterval = interval))
            val key = visibleKey(state)
            assertTrue(key.rotating)
            val clock = FakeClock()
            val frames = mutableListOf(state.chipText(0, rotating = true))
            val rotation = launch(start = CoroutineStart.UNDISPATCHED) {
                runLiveUpdatePreviewRotation(key, clock::waitForTick) {
                    frames.add(state.chipText(it, rotating = true))
                }
            }
            for (frameCount in 1..4) {
                clock.advanceBy(millis - 1)
                assertEquals(interval.label, expectedFrames.take(frameCount), frames)
                clock.advanceBy(1)
                assertEquals(interval.label, expectedFrames.take(frameCount + 1), frames)
            }
            rotation.cancelAndJoin()
            assertFalse(clock.hasPendingTick)
        }
    }

    @Test
    fun countRefreshKeepsTheRotationKeyAndUsesTheLatestTextOnTheOriginalDeadline() = runBlocking {
        val state = preview(null)
        val key = visibleKey(state)
        val clock = FakeClock()
        var tick = 0
        val rotation = launch(start = CoroutineStart.UNDISPATCHED) {
            runLiveUpdatePreviewRotation(key, clock::waitForTick) { tick = it }
        }
        clock.advanceBy(12_000)
        assertEquals("失败 1", state.chipText(tick, key.rotating))
        val refreshed = state.copy(chips = listOf("待批 1", "待答 1", "失败 2", "运行 99+"))
        assertEquals(listOf("待批", "待答", "失败", "运行"), key.categories)
        assertEquals(key, visibleKey(refreshed))
        assertEquals("失败 2", refreshed.chipText(tick, key.rotating))
        assertEquals("示例 · 3/4", refreshed.caption(tick))
        assertNotEquals(key, visibleKey(refreshed.copy(chips = refreshed.chips.drop(1))))
        assertNotEquals(key, visibleKey(refreshed.copy(chips = refreshed.chips.reversed())))
        clock.advanceBy(2_999)
        assertEquals("失败 2", refreshed.chipText(tick, key.rotating))
        clock.advanceBy(1)
        assertEquals("运行 99+", refreshed.chipText(tick, key.rotating))
        rotation.cancelAndJoin()
        assertFalse(clock.hasPendingTick)
    }

    @Test
    fun changingTriggerRestartsEvenWhenTheChipsStayTheSame() =
        assertSettingsRestart(LiveUpdateConfig(trigger = LiveUpdateTrigger.ATTENTION_ONLY), 5_000L)

    @Test
    fun changingTextModeResetsTheFrameAndLeavesNoTimerForFixedText() =
        assertSettingsRestart(LiveUpdateConfig(mode = LiveUpdateTextMode.TOP_PRIORITY_COUNT), null)

    @Test
    fun changingIntervalRestartsFromTheChangeAtTheNewCadence() =
        assertSettingsRestart(LiveUpdateConfig(rotateInterval = LiveUpdateRotateInterval.THREE_SECONDS), 3_000L)

    @Test
    fun disabledOrUnmatchedTriggerShowsItsCaptionAndSchedulesNothing() = runBlocking {
        val off = preview(live, LiveUpdateConfig(trigger = LiveUpdateTrigger.OFF))
        assertStatic(off, null, "已关闭")

        val unmatched = preview(idle, LiveUpdateConfig(trigger = LiveUpdateTrigger.ACTIVE_OR_ATTENTION))
        assertStatic(unmatched, null, "当前状态不触发")
    }

    @Test
    fun sessionDismissalAndExplicitOffHaveDistinctCaptions() = runBlocking {
        val session = LiveUpdateSession(LiveUpdateConfig())
        fun state() = buildLiveUpdatePreviewState(live, TransportState.CONNECTED, session.sessionState.value,
            reduceMotion = false, powerSave = false)
        val visible = state()
        assertTrue(visibleKey(visible).rotating)
        assertStatic(visible.copy(dismissed = true), null, "本次已划除")
        session.dismiss()
        assertStatic(state(), null, "本次已划除")
        session.applyPreferences(LiveUpdateConfig(trigger = LiveUpdateTrigger.OFF), resetDismissal = true)
        assertStatic(state(), null, "已关闭")
    }

    @Test
    fun notificationTickerFreezesOnMotionChangeAndStillPublishesNewSnapshots() {
        var reduced = false
        var signal: (() -> Unit)? = null
        val power = object : TickerPower {
            override val interactive = true
            override val powerSave = false
            override val reduceMotion get() = reduced
            override fun listen(onChange: () -> Unit): () -> Unit {
                signal = onChange
                return { signal = null }
            }
        }
        val eligible = LiveUpdateDiagnostics(true, true, hasPromotableCharacteristics = true, requestedPromotion = true)
        var next: (() -> Unit)? = null
        val ticker = LiveUpdateTicker(power, { eligible }) { _, tick ->
            next = tick
            val cancel: () -> Unit = { next = null }
            cancel
        }
        val posts = mutableListOf<String>()
        val config = LiveUpdateConfig()
        ticker.update(config, listOf("待批 1", "运行 1"), posts::add)
        requireNotNull(next).invoke()
        assertEquals("运行 1", posts.last())
        reduced = true
        requireNotNull(signal).invoke()
        assertEquals("待批 1", posts.last())
        assertNull(next)
        ticker.update(config, listOf("失败 2", "运行 3"), posts::add)
        assertEquals("失败 2", posts.last())
        assertNull(next)
        reduced = false
        requireNotNull(signal).invoke()
        requireNotNull(next).invoke()
        assertEquals("运行 3", posts.last())
        reduced = true
        requireNotNull(signal).invoke()
        val beforeDismiss = posts.toList()
        val lateSignal = requireNotNull(signal)
        ticker.close()
        lateSignal()
        assertEquals(beforeDismiss, posts)
        assertNull(signal)
        assertNull(next)
    }

    @Test
    fun singleChipAndFixedTextModesStayOnTheFirstFrame() = runBlocking {
        assertStatic(preview(idle, LiveUpdateConfig(trigger = LiveUpdateTrigger.ALWAYS)), "空闲", "实时 · 1/1")
        for (mode in listOf(LiveUpdateTextMode.TOP_PRIORITY_COUNT, LiveUpdateTextMode.FOCUS_LABEL)) {
            val fixed = preview(live, LiveUpdateConfig(mode = mode))
            assertStatic(fixed, "待批 1", "实时 · 1/1")
        }
    }

    @Test
    fun expandedIslandPreviewPopulatesZeroWrapLinesAndStopwatchFormatting() {
        val state = preview(null, LiveUpdateConfig(styleMode = LiveUpdateStyleMode.METRIC_DASHBOARD))
        assertTrue(state.island.lines.all { islandDisplayWidth(it) <= ISLAND_LINE_MAX_UNITS })
        val t0 = java.time.Instant.parse("2026-12-07T04:00:00Z")
        assertEquals("00:25", formatPreviewStopwatch(t0, t0.plusSeconds(25)))
        assertEquals("1:02:03", formatPreviewStopwatch(t0, t0.plusSeconds(3723)))
        assertEquals("00:05", formatPreviewStopwatch(null, t0))
    }

    @Test
    fun newPreferencesPersistAndPreviewTransitionsNeverWriteSettings() {
        val values = mutableMapOf("widget_backdrop_style" to "unknown", "widget_show_counts" to "invalid")
        val store = object : AppearanceKeyValueStore {
            override fun read(key: String) = values[key]
            override fun write(key: String, value: String) { values[key] = value }
        }
        var widgets = 0; var statuses = 0
        fun start() = AppearanceController(AppearancePreferences(store), { widgets++ }, {}, { statuses++ })
        listOf("translucent", "clear", "unknown").forEach { key ->
            values["widget_backdrop_style"] = key; assertEquals(WidgetBackdropStyle.PURE_WHITE, start().widgetBackdropStyle.value)
        }
        val controller = start()
        assertEquals(WidgetBackdropStyle.PURE_WHITE, controller.widgetBackdropStyle.value); assertTrue(controller.widgetShowCounts.value)
        assertEquals(OutcomeAlertLevel.SILENT, controller.turnEndedAlertLevel.value)
        assertEquals(OutcomeAlertLevel.SILENT, controller.taskCompletedAlertLevel.value)
        assertEquals(LiveUpdateTrigger.ACTIVE_OR_ATTENTION, controller.liveUpdateTrigger.value)
        assertEquals(LiveUpdateTextMode.ROTATE_SUMMARY, controller.liveUpdateTextMode.value)
        assertEquals(LiveUpdateRotateInterval.FIVE_SECONDS, controller.liveUpdateRotateInterval.value)
        assertEquals(LiveUpdateStyleMode.COMPACT_LIST, controller.liveUpdateStyleMode.value)
        assertEquals(LiveUpdateRotateInterval.FIVE_SECONDS, LiveUpdateRotateInterval.fromPref("unknown"))
        LiveUpdateRotateInterval.entries.forEach { assertEquals(it, LiveUpdateRotateInterval.fromPref(it.prefValue)) }
        controller.setSampleScenario(SampleScenario.RUNNING_ONLY)
        val before = widgets
        controller.setWidgetBackdropStyle(WidgetBackdropStyle.PURE_WHITE)
        controller.setWidgetShowCounts(false)
        controller.setTurnEndedAlertLevel(OutcomeAlertLevel.HIGH)
        controller.setTaskCompletedAlertLevel(OutcomeAlertLevel.OFF)
        controller.setLiveUpdateTrigger(LiveUpdateTrigger.ATTENTION_ONLY)
        controller.setLiveUpdateTextMode(LiveUpdateTextMode.FOCUS_LABEL)
        controller.setLiveUpdateRotateInterval(LiveUpdateRotateInterval.THREE_SECONDS)
        controller.setLiveUpdateStyleMode(LiveUpdateStyleMode.METRIC_DASHBOARD)
        assertEquals(before + 2, widgets)
        assertEquals(4, statuses)
        val saved = mapOf("widget_backdrop_style" to "pure_white", "widget_show_counts" to "false",
            "alert_turn_ended" to "high", "alert_task_completed" to "off",
            "live_update_trigger" to "attention", "live_update_text_mode" to "focus",
            "live_update_rotate_interval" to "3s", "live_update_style_mode" to "metric_dashboard")
        assertEquals(saved, values)
        controller.setOverviewThemeMode(ThemeMode.DARK, expectedSampleActive = true)
        controller.setSampleScenario(SampleScenario.STALE_OFFLINE)
        controller.setActive(true)
        assertEquals(saved, values)
        for (state in listOf(controller, start())) {
            assertNull(state.sampleBundle.value)
            assertEquals(WidgetBackdropStyle.PURE_WHITE, state.widgetBackdropStyle.value)
            assertFalse(state.widgetShowCounts.value)
            assertEquals(OutcomeAlertLevel.HIGH, state.turnEndedAlertLevel.value)
            assertEquals(OutcomeAlertLevel.OFF, state.taskCompletedAlertLevel.value)
            assertEquals(LiveUpdateTrigger.ATTENTION_ONLY, state.liveUpdateTrigger.value)
            assertEquals(LiveUpdateTextMode.FOCUS_LABEL, state.liveUpdateTextMode.value)
            assertEquals(LiveUpdateRotateInterval.THREE_SECONDS, state.liveUpdateRotateInterval.value)
            assertEquals(LiveUpdateStyleMode.METRIC_DASHBOARD, state.liveUpdateStyleMode.value)
        }
    }

    @Test
    fun runAlertTrackerAndMetricGatePreserveApprovalAlertsWhileClearingFailures() {
        val tracker = RunAlertTracker(maxTags = 4)
        tracker.record("run-a", "scope:ev-fail-1", EventType.RUN_FAILED)
        tracker.record("run-a", "scope:ev-approval", EventType.APPROVAL_REQUESTED)
        tracker.record("run-b", "scope:ev-turn-fail", EventType.TURN_FAILED)
        tracker.record("run-c", "scope:ev-stop-fail", EventType.STOP_FAILURE)
        assertEquals(setOf("scope:ev-fail-1", "scope:ev-turn-fail"), tracker.removeFailureAlerts(listOf("run-a", "run-b")))
        assertEquals(setOf("scope:ev-approval"), tracker.removeRun("run-a"))
        assertEquals(emptySet<String>(), tracker.removeRun("run-a"))
        assertEquals(setOf("scope:ev-stop-fail"), tracker.removeRun("run-c"))

        val spec = IslandMetricSpec("运行中", 3, "项", "本状态持续", secondaryStaticText = "01:20")
        assertFalse(shouldUseMetricDashboardStyle(36, true, LiveUpdateStyleMode.METRIC_DASHBOARD, spec))
        assertFalse(shouldUseMetricDashboardStyle(37, false, LiveUpdateStyleMode.METRIC_DASHBOARD, spec))
        assertFalse(shouldUseMetricDashboardStyle(37, true, LiveUpdateStyleMode.COMPACT_LIST, spec))
        assertFalse(shouldUseMetricDashboardStyle(37, true, LiveUpdateStyleMode.METRIC_DASHBOARD, null))
        assertTrue(shouldUseMetricDashboardStyle(37, true, LiveUpdateStyleMode.METRIC_DASHBOARD, spec))
    }

    @Test
    fun removingRunAlertsMatchesExactScopeIncludingUnscoped() {
        val tracker = RunAlertTracker()
        val authorityA = "auth:authority-A"
        val authorityB = "auth:authority-B"
        tracker.record("run-1", "$authorityA:ev-1", EventType.RUN_FAILED, authorityA)
        tracker.record("run-1", "$authorityB:ev-1", EventType.RUN_FAILED, authorityB)
        tracker.record("run-1", "ev-1", EventType.RUN_FAILED)

        assertEquals(setOf("$authorityB:ev-1"), tracker.removeRun("run-1", authorityB))
        assertEquals(setOf("ev-1"), tracker.removeRun("run-1"))
        assertEquals(setOf("$authorityA:ev-1"), tracker.removeRun("run-1", authorityA))
    }

    @Test
    fun batchRemovalKeepsFailuresFromOtherScopesAndApprovalAndReplyFromTheSameScope() {
        val tracker = RunAlertTracker()
        val authorityA = "auth:authority-A"
        val authorityB = "auth:authority-B"
        tracker.record("run-1", "$authorityA:failure", EventType.RUN_FAILED, authorityA)
        tracker.record("run-1", "$authorityB:failure", EventType.TURN_FAILED, authorityB)
        tracker.record("run-1", "$authorityB:approval", EventType.APPROVAL_REQUESTED, authorityB)
        tracker.record("run-1", "$authorityB:reply", EventType.REPLY_REQUESTED, authorityB)
        tracker.record("run-1", "failure", EventType.STOP_FAILURE)
        tracker.record("run-2", "$authorityB:other-failure", EventType.RUN_FAILED, authorityB)

        assertEquals(setOf("$authorityB:failure"), tracker.removeFailureAlerts(listOf("run-1"), authorityB))
        assertEquals(setOf("$authorityB:approval", "$authorityB:reply"), tracker.removeRun("run-1", authorityB))
        assertEquals(setOf("$authorityA:failure"), tracker.removeRun("run-1", authorityA))
        assertEquals(setOf("failure"), tracker.removeFailureAlerts(listOf("run-1")))
        assertEquals(setOf("$authorityB:other-failure"), tracker.removeRun("run-2", authorityB))
    }

    @Test
    fun scopedAlertTagsKeepColonBearingScopesAndEventIdsDistinct() {
        val authorityATag = formatAlertNotificationTag("auth:A", "B:e")
        val authorityABTag = formatAlertNotificationTag("auth:A:B", "e")
        assertEquals("s6:auth:A:B:e", authorityATag)
        assertEquals("s8:auth:A:B:e", authorityABTag)
        assertNotEquals(authorityATag, authorityABTag)
        assertEquals("ev-1", formatAlertNotificationTag(null, "ev-1"))

        assertEquals("auth:A", parseScopedAlertTag(authorityATag))
        assertEquals("auth:A:B", parseScopedAlertTag(authorityABTag))
        assertTrue(matchesAlertNotificationScope(null, authorityATag, "auth:A"))
        assertFalse(matchesAlertNotificationScope(null, authorityATag, "auth:A:B"))
        assertTrue(matchesAlertNotificationScope(null, authorityABTag, "auth:A:B"))
        assertFalse(matchesAlertNotificationScope(null, authorityABTag, "auth:A"))
    }

    @Test
    fun activeAlertScopeMatchingPrefersStoredScopeAndPreservesAmbiguousLegacyTagsForScopedTargets() {
        assertTrue(matchesAlertNotificationScope("auth:A", "s8:auth:A:B:e", "auth:A"))
        assertFalse(matchesAlertNotificationScope("auth:A", "s8:auth:A:B:e", "auth:A:B"))
        assertFalse(matchesAlertNotificationScope("auth:A", null, null))
        assertFalse(matchesAlertNotificationScope(null, "auth:A:B:e", "auth:A"))
        assertFalse(matchesAlertNotificationScope(null, "auth:A:B:e", "auth:A:B"))
        assertFalse(matchesAlertNotificationScope(null, "ev-1", "auth:A"))
        assertFalse(matchesAlertNotificationScope(null, null, "auth:A"))
        assertTrue(matchesAlertNotificationScope(null, "ev-1", null))
        assertTrue(matchesAlertNotificationScope(null, null, null))
        assertFalse(matchesAlertNotificationScope(null, "s6:auth:A:ev-1", null))
    }

    @Test
    fun scopedAlertTagParserRejectsMalformedLengthsAndDelimiters() {
        val malformedTags = listOf(
            "s6auth:A:ev-1", "s:auth:A:ev-1", "s+6:auth:A:ev-1", "s-6:auth:A:ev-1",
            "s2147483648:auth:A:ev-1", "s2147483647:auth:A:ev-1", "s6:auth:A", "s5:auth:A:ev-1",
        )
        for (tag in malformedTags) assertNull(tag, parseScopedAlertTag(tag))
    }

    @Test
    fun activeNotificationBatchFilterKeepsApprovalAndReplyAfterTrackerRestart() {
        assertTrue(isFailureAlertNotification(EventType.RUN_FAILED.wireName))
        assertTrue(isFailureAlertNotification(EventType.TURN_FAILED.wireName))
        assertTrue(isFailureAlertNotification(EventType.STOP_FAILURE.wireName))
        assertTrue(isFailureAlertNotification(null))
        assertFalse(isFailureAlertNotification(EventType.APPROVAL_REQUESTED.wireName))
        assertFalse(isFailureAlertNotification(EventType.REPLY_REQUESTED.wireName))
    }

    @Test
    fun reducedMotionPowerSaveAndInvisibleOrPausedPageKeepTheFirstFrame() = runBlocking {
        val state = preview(live)
        assertStatic(preview(live, reduceMotion = true), "待批 1", "实时 · 1/2")
        assertStatic(preview(live, powerSave = true), "待批 1", "实时 · 1/2")
        assertStatic(state, "待批 1", "实时 · 1/2", state.rotationKey(false, true, true))
        assertStatic(state, "待批 1", "实时 · 1/2", state.rotationKey(true, false, true))
    }

    @Test
    fun noninteractiveScreenKeepsTheFirstFrameEvenWithAVisibleResumedPage() = runBlocking {
        val state = preview(live)
        assertStatic(state, "待批 1", "实时 · 1/2", state.rotationKey(true, true, false))
    }

    private fun assertSettingsRestart(config: LiveUpdateConfig, newInterval: Long?) = runBlocking {
        val oldState = preview(live)
        val newState = preview(live, config)
        val oldKey = visibleKey(oldState)
        val newKey = visibleKey(newState)
        assertNotEquals(oldKey, newKey)
        val clock = FakeClock()
        val oldTicks = mutableListOf<Int>()
        val oldRotation = launch(start = CoroutineStart.UNDISPATCHED) {
            runLiveUpdatePreviewRotation(oldKey, clock::waitForTick, oldTicks::add)
        }
        clock.advanceBy(9_500)
        assertEquals(listOf(1), oldTicks)
        assertEquals("运行 1", oldState.chipText(oldTicks.single(), rotating = true))
        assertTrue(clock.hasPendingTick)

        // LaunchedEffect cancels the old key's coroutine and remember starts the new key at frame zero.
        oldRotation.cancelAndJoin()
        assertFalse(clock.hasPendingTick)
        val rotating = newKey.rotating
        assertEquals(newInterval != null, rotating)
        assertEquals("待批 1", newState.chipText(0, rotating))
        assertEquals(if (rotating) "实时 · 1/2" else "实时 · 1/1", newState.caption(0))
        val newTicks = mutableListOf<Int>()
        val newRotation = launch(start = CoroutineStart.UNDISPATCHED) {
            runLiveUpdatePreviewRotation(newKey, clock::waitForTick, newTicks::add)
        }
        assertEquals(rotating, clock.hasPendingTick)
        clock.advanceBy(500) // The previous timer would have fired here.
        assertEquals(listOf(1), oldTicks)
        assertTrue(newTicks.isEmpty())

        if (newInterval != null) {
            clock.advanceBy(newInterval - 501)
            assertTrue(newTicks.isEmpty())
            clock.advanceBy(1)
            assertEquals(listOf(1), newTicks)
            assertEquals("运行 1", newState.chipText(newTicks.single(), rotating))
        } else {
            clock.advanceBy(15_000)
            assertTrue(newTicks.isEmpty())
        }
        assertEquals(listOf(1), oldTicks)
        newRotation.cancelAndJoin()
        assertFalse(clock.hasPendingTick)
    }

    private suspend fun assertStatic(
        state: LiveUpdatePreviewState, firstChip: String?, caption: String, key: LiveUpdatePreviewRotationKey = visibleKey(state),
    ) {
        assertFalse(key.toString(), key.rotating)
        assertEquals(firstChip, state.chipText(0, key.rotating))
        assertEquals(firstChip, state.chipText(1, key.rotating))
        assertEquals(caption, state.caption(0))
        runLiveUpdatePreviewRotation(key, { error("Static preview scheduled a tick for $key") }) {
            error("Static preview emitted tick $it for $key")
        }
    }

    private fun preview(
        snapshot: MonitorSnapshot?,
        config: LiveUpdateConfig = LiveUpdateConfig(),
        transport: TransportState = TransportState.CONNECTED,
        reduceMotion: Boolean = false,
        powerSave: Boolean = false,
    ) = buildLiveUpdatePreviewState(snapshot, transport, LiveUpdateSessionState(config), reduceMotion, powerSave)

    private fun visibleKey(state: LiveUpdatePreviewState) =
        state.rotationKey(resumed = true, pageVisible = true, screenInteractive = true)

    private class FakeClock {
        private var now = 0L
        private var deadline = 0L
        private var pending: CancellableContinuation<Unit>? = null
        val hasPendingTick get() = pending != null

        suspend fun waitForTick(millis: Long) = suspendCancellableCoroutine<Unit> { continuation ->
            check(millis > 0 && pending == null)
            deadline = now + millis
            pending = continuation
            continuation.invokeOnCancellation { pending = null }
        }

        suspend fun advanceBy(millis: Long) {
            val end = now + millis
            while (hasPendingTick && deadline <= end) {
                now = deadline
                val tick = requireNotNull(pending)
                pending = null
                tick.resume(Unit)
                yield()
            }
            now = end
        }
    }
}
