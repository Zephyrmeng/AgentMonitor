package dev.agentmonitor

import android.app.NotificationManager
import android.os.Build.VERSION_CODES_FULL
import java.time.LocalDate
import java.time.ZoneId
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class LiveUpdateTest {
    private val mixed = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot

    @Test
    fun statusChannelMigrationPreservesExplicitDisablement() {
        for (legacy in listOf(null, NotificationManager.IMPORTANCE_LOW,
            NotificationManager.IMPORTANCE_DEFAULT, NotificationManager.IMPORTANCE_HIGH)) {
            assertEquals(NotificationManager.IMPORTANCE_DEFAULT, migratedStatusChannelImportance(legacy))
        }
        assertEquals(NotificationManager.IMPORTANCE_NONE,
            migratedStatusChannelImportance(NotificationManager.IMPORTANCE_NONE))
    }

    @Test
    fun mixedDayAndMissingTimesAreFormattedIndependentlyInTheDeviceZone() {
        val zone = ZoneId.of("Asia/Shanghai")
        val today = LocalDate.of(2026, 12, 5)
        val before = "2026-12-04T15:59:58Z"
        val after = "2026-12-04T16:01:02Z"
        assertEquals("截至 00:01 · 电脑 12-04 23:59", DisplayMapper.dualTimeLine(after, before, zone, today))
        for (missing in listOf(null, "", "invalid")) {
            assertEquals("截至 — · 电脑 00:01", DisplayMapper.dualTimeLine(missing, after, zone, today))
        }
    }

    @Test
    fun promotionDispatchUsesOnlyTheApisAvailableOnEachRelease() {
        for ((sdk, full) in listOf(35 to VERSION_CODES_FULL.VANILLA_ICE_CREAM, 36 to VERSION_CODES_FULL.BAKLAVA,
            36 to VERSION_CODES_FULL.BAKLAVA_1, 37 to VERSION_CODES_FULL.CINNAMON_BUN)) {
            val extras = mutableMapOf<String, Boolean>()
            val setters = mutableListOf<Boolean>()
            val texts = mutableListOf<String>()
            requestLiveUpdatePromotion(sdk, { check(sdk >= 36); full }, "同步中",
                putExtra = { key, value -> extras[key] = value }, setRequest = { setters.add(it) },
                setShortText = { texts.add(it) })
            assertEquals(if (full == VERSION_CODES_FULL.BAKLAVA) mapOf("android.requestPromotedOngoing" to true)
                else emptyMap(), extras)
            assertEquals(if (full >= VERSION_CODES_FULL.BAKLAVA_1) listOf(true) else emptyList(), setters)
            assertEquals(if (sdk >= 36) listOf("同步中") else emptyList(), texts)
        }
    }

    @Test
    fun syncingWithoutASnapshotPromotesOnlyInAlwaysMode() {
        assertEquals(listOf("同步中"), buildLiveUpdateChips(null, TransportState.UNSYNCED, LiveUpdateTextMode.ROTATE_SUMMARY))
        for (trigger in LiveUpdateTrigger.entries) {
            assertEquals(trigger == LiveUpdateTrigger.ALWAYS, shouldPromoteLiveUpdate(trigger, null))
        }
    }

    @Test
    fun triggerAndTextMatricesIncludeEmptyMixedAndStaleWork() {
        for (mask in 0..15) {
            val approval = mask and 1 != 0
            val reply = mask and 2 != 0
            val running = mask and 4 != 0
            val failed = mask and 8 != 0
            val pending = mixed.pendingItems.filter { if (it.workState == WorkState.APPROVAL_REQUESTED) approval else reply }
            val runs = mixed.runs.filter { run ->
                when (run.workState) {
                    WorkState.RUNNING -> running
                    WorkState.FAILED -> failed
                    else -> pending.any { it.runId == run.runId }
                }
            }
            for ((link, suffix) in mapOf(LinkHealth.ONLINE to null, LinkHealth.UNSYNCED to "同步中",
                LinkHealth.COLLECTOR_STALE to "过期", LinkHealth.RELAY_DISCONNECTED to "失联")) {
                val snapshot = mixed.copy(linkHealth = link, pendingItems = pending, runs = runs,
                    summary = MonitorSummary(pending.size, if (running) 1 else 0, if (failed) 1 else 0, 0, runs.size))
                val transport = TransportState.CONNECTED
                val attention = approval || reply || failed
                for ((option, promote) in mapOf(LiveUpdateTrigger.ALWAYS to true,
                    LiveUpdateTrigger.ACTIVE_OR_ATTENTION to (running || attention),
                    LiveUpdateTrigger.ATTENTION_ONLY to attention, LiveUpdateTrigger.OFF to false)) {
                    assertEquals("mask=$mask $link $option", promote, shouldPromoteLiveUpdate(option, snapshot))
                }
                val expected = if (suffix != null) listOf(suffix) else listOfNotNull(
                    "待批 1".takeIf { approval }, "待答 1".takeIf { reply }, "失败 1".takeIf { failed },
                    "运行 1".takeIf { running },
                ).ifEmpty { listOf("空闲") }
                assertEquals(expected, buildLiveUpdateChips(snapshot, transport, LiveUpdateTextMode.ROTATE_SUMMARY))
                assertEquals(expected.take(1), buildLiveUpdateChips(snapshot, transport, LiveUpdateTextMode.TOP_PRIORITY_COUNT))
                val focus = if (suffix != null) suffix else when (mask) {
                    1 -> "CX 待批"
                    2 -> "CX 待答"
                    4 -> "AG 运行"
                    8 -> "CX 失败"
                    else -> expected.first()
                }
                assertEquals(listOf(focus), buildLiveUpdateChips(snapshot, transport, LiveUpdateTextMode.FOCUS_LABEL))
            }
        }
        for (mode in LiveUpdateTextMode.entries) {
            assertEquals(listOf("失联"), buildLiveUpdateChips(null, TransportState.DISCONNECTED, mode))
            assertEquals(listOf("同步中"), buildLiveUpdateChips(null, TransportState.CONNECTED, mode))
        }
    }

    @Test
    fun countersClampAtOneHundredAndMissingRequestsKeepTheirPriority() {
        for (count in listOf(1, 99, 100, 101, Int.MAX_VALUE)) {
            val number = if (count < 100) count.toString() else "99+"
            val summary = MonitorSummary(count, count, count, 0, count)
            val snapshot = mixed.copy(summary = summary, pendingItems = emptyList(), runs = emptyList())
            val chips = buildLiveUpdateChips(snapshot, TransportState.CONNECTED, LiveUpdateTextMode.ROTATE_SUMMARY)
            assertEquals(listOf("待办 $number", "失败 $number", "运行 $number"), chips)
            for (mode in listOf(LiveUpdateTextMode.TOP_PRIORITY_COUNT, LiveUpdateTextMode.FOCUS_LABEL)) {
                assertEquals(chips.take(1), buildLiveUpdateChips(snapshot, TransportState.CONNECTED, mode))
            }
        }
        val many = mixed.copy(pendingItems = (1..100).flatMap { index ->
            mixed.pendingItems.map { it.copy(requestId = "request-$index") }
        })
        val chips = buildLiveUpdateChips(many, TransportState.CONNECTED, LiveUpdateTextMode.ROTATE_SUMMARY)
        assertEquals(listOf("待批 99+", "待答 99+", "失败 1", "运行 1"), chips)
        assertTrue(chips.all { it.length <= 7 })
    }

    @Test
    fun focusRequiresMatchingDetailAndIgnoresEndedHistory() {
        fun focus(snapshot: MonitorSnapshot) =
            buildLiveUpdateChips(snapshot, TransportState.CONNECTED, LiveUpdateTextMode.FOCUS_LABEL).single()
        val history = mixed.runs.filter { it.workState == WorkState.COMPLETED || it.workState == WorkState.TURN_ENDED }
        for (source in Source.entries) {
            val prefix = if (source == Source.ANTIGRAVITY) "AG" else "CX"
            for ((state, label) in listOf(WorkState.RUNNING to "运行", WorkState.FAILED to "失败",
                WorkState.AWAITING_REPLY to "待答", WorkState.APPROVAL_REQUESTED to "待批")) {
                val run = mixed.runs.single { it.workState == state }.copy(source = source)
                val items = mixed.pendingItems.filter { it.runId == run.runId }
                val summary = MonitorSummary(items.size, if (state == WorkState.RUNNING) 1 else 0,
                    if (state == WorkState.FAILED) 1 else 0, history.size, history.size + 1)
                val single = mixed.copy(summary = summary, pendingItems = items, runs = history + run)
                assertEquals("$prefix $label", focus(single))
                assertEquals("$label 1", focus(single.copy(runs = history)))
                if (items.isEmpty()) {
                    assertEquals("$label 2", focus(single.copy(runs = single.runs + run.copy(runId = "second"))))
                    assertEquals("待办 1", focus(single.copy(summary = summary.copy(pendingAttentionCount = 1))))
                } else {
                    assertEquals("$label 1", focus(single.copy(summary = summary.copy(pendingAttentionCount = 2))))
                    val request = items.single()
                    assertEquals("$prefix $label", focus(single.copy(pendingItems = items + request)))
                    assertEquals("$label 2", focus(single.copy(pendingItems = items + request.copy(requestId = "second"))))
                }
            }
        }
    }

    @Test
    fun tickerKeepsItsDeadlineAndPublishesWithTheLatestSnapshotWhenOnlyCountsChange() {
        val clock = Clock()
        val eligible = LiveUpdateDiagnostics(true, true, hasPromotableCharacteristics = true, requestedPromotion = true)
        val ticker = LiveUpdateTicker(FakePower(), { eligible }, clock::schedule)
        val config = LiveUpdateConfig()
        val initial = mixed.copy(summary = mixed.summary.copy(pendingAttentionCount = 1, runningCount = 9),
            pendingItems = mixed.pendingItems.filter { it.workState == WorkState.APPROVAL_REQUESTED })
        val posts = mutableListOf<Pair<Int, String>>()
        fun update(snapshot: MonitorSnapshot, transport: TransportState = TransportState.CONNECTED) =
            ticker.update(config, buildLiveUpdateChips(snapshot, transport, config.mode)) {
                posts.add(snapshot.summary.runningCount to it)
            }
        update(initial)
        clock.advance(7_000)
        assertEquals(9 to "失败 1", posts.last())
        val latest = initial.copy(summary = initial.summary.copy(runningCount = 10))
        update(latest)
        assertEquals(10 to "失败 1", posts.last())
        clock.advance(2_999)
        assertEquals(10 to "失败 1", posts.last())
        clock.advance(1)
        assertEquals(10 to "运行 10", posts.last())
        val noApproval = latest.copy(summary = latest.summary.copy(pendingAttentionCount = 0), pendingItems = emptyList())
        update(noApproval)
        assertEquals(10 to "失败 1", posts.last())
        clock.advance(5_000)
        assertEquals(10 to "运行 10", posts.last())
        update(latest)
        assertEquals(10 to "待批 1", posts.last())
        clock.advance(5_000)
        update(latest, TransportState.DISCONNECTED)
        clock.advance(10_000)
        assertEquals(listOf(10 to "失败 1", 10 to "失联"), posts.takeLast(2))
        ticker.close()
    }

    @Test
    fun alertsOpenOnlyWhitelistedDetailsAndStatusUsesTheSnapshotAtTapTime() {
        val id = mixed.runs.first().runId
        val detailEvents = setOf(EventType.APPROVAL_REQUESTED, EventType.REPLY_REQUESTED, EventType.RUN_FAILED,
            EventType.TURN_FAILED, EventType.STOP_FAILURE)
        for (type in EventType.entries) {
            val route = MonitorRoute.forAlert(type, id)
            assertEquals(if (type in detailEvents) MonitorRoute.RunDetail(id) else MonitorRoute.Overview, route)
            for (bad in listOf(null, "", "../run", "run?a", "x".repeat(97))) {
                assertEquals(MonitorRoute.Overview, MonitorRoute.forAlert(type, bad))
            }
        }
        assertEquals(RouteDestination(Tab.ATTENTION, id), MonitorRoute.RunDetail(id).destination(mixed))
        assertEquals(RouteDestination(Tab.ATTENTION), MonitorRoute.RunDetail(id).destination(null))
        assertEquals(RouteDestination(Tab.OVERVIEW), MonitorRoute.Overview.destination(mixed))
        assertEquals(RouteDestination(Tab.ATTENTION), MonitorRoute.StatusSmart.destination(mixed))
        assertEquals(RouteDestination(Tab.OVERVIEW), MonitorRoute.StatusSmart.destination(null))
        assertNull(MonitorRoute.parse("agentmonitor-notice://event/some-id", id))
    }

    @Test
    fun tickerAndSelectionFreezeOnFirstChipWhenUnavailable() {
        val flags = listOf(false, true)
        for (awake in flags) for (saving in flags) for (eligible in flags) {
            for (mode in LiveUpdateTextMode.entries) for (trigger in LiveUpdateTrigger.entries) {
                for (chips in listOf(listOf("空闲"), listOf("待批 2", "运行 3", "失联"))) {
                    val expected = awake && !saving && eligible && chips.size > 1 &&
                        mode == LiveUpdateTextMode.ROTATE_SUMMARY && trigger != LiveUpdateTrigger.OFF
                    assertEquals(expected, shouldRunRotationTicker(trigger, mode, chips, eligible, awake, saving))
                    for (tick in listOf(Int.MIN_VALUE, -1, 0, 1, 8, Int.MAX_VALUE)) {
                        val index = if (awake && !saving) Math.floorMod(tick, chips.size) else 0
                        assertEquals(chips[index], selectChipText(chips, tick, awake, saving))
                    }
                }
            }
        }
    }

    private class FakePower : TickerPower {
        override var interactive = true
        override var powerSave = false
        var listener: (() -> Unit)? = null
        var registrations = 0
        var removals = 0

        override fun listen(onChange: () -> Unit): () -> Unit {
            check(listener == null)
            listener = onChange
            registrations++
            return {
                check(listener != null)
                listener = null
                removals++
            }
        }
    }

    private class Clock {
        private var now = 0L
        private var due = 0L
        private var pending: (() -> Unit)? = null

        fun schedule(delay: Long, tick: () -> Unit): () -> Unit {
            check(pending == null)
            due = now + delay
            pending = tick
            return { pending = null }
        }

        fun advance(millis: Long) {
            val end = now + millis
            while (pending != null && due <= end) {
                now = due
                val tick = requireNotNull(pending)
                pending = null
                tick()
            }
            now = end
        }
    }

    @Test
    fun tickerRotatesAtEachConfiguredDeadline() {
        val intervals = mapOf(
            LiveUpdateRotateInterval.ONE_SECOND to 1_000L,
            LiveUpdateRotateInterval.THREE_SECONDS to 3_000L,
            LiveUpdateRotateInterval.FIVE_SECONDS to 5_000L,
        )
        for ((interval, millis) in intervals) {
            val clock = Clock()
            val eligible = LiveUpdateDiagnostics(true, true, hasPromotableCharacteristics = true, requestedPromotion = true)
            val ticker = LiveUpdateTicker(FakePower(), { eligible }, clock::schedule)
            val posts = mutableListOf<String>()
            val chips = listOf("待批 1", "运行 1")
            ticker.update(LiveUpdateConfig(rotateInterval = interval), chips, posts::add)
            clock.advance(millis - 1)
            assertEquals(chips.take(1), posts)
            clock.advance(1)
            assertEquals(chips, posts)
            ticker.close()
        }
    }

    @Test
    fun changingIntervalCancelsTheOldDeadlineAndStartsANewCycleImmediately() {
        val clock = Clock()
        val eligible = LiveUpdateDiagnostics(true, true, hasPromotableCharacteristics = true, requestedPromotion = true)
        val ticker = LiveUpdateTicker(FakePower(), { eligible }, clock::schedule)
        val posts = mutableListOf<String>()
        val chips = listOf("待批 1", "运行 1")
        val config = LiveUpdateConfig()
        ticker.update(config, chips, posts::add)
        clock.advance(4_500)
        ticker.update(config.copy(rotateInterval = LiveUpdateRotateInterval.ONE_SECOND), chips, posts::add)
        // The old five-second deadline falls inside the first new interval.
        clock.advance(999)
        assertEquals(listOf(chips.first(), chips.first()), posts)
        clock.advance(1)
        assertEquals(listOf(chips.first()) + chips, posts)
        clock.advance(1_000)
        assertEquals(listOf(chips.first()) + chips + chips.first(), posts)
        ticker.close()
    }

    @Test
    fun tickerPublishesOnTimeFreezesResumesAndUnregistersOnClose() {
        val clock = Clock()
        val power = FakePower()
        val eligible = LiveUpdateDiagnostics(true, true, hasPromotableCharacteristics = true, requestedPromotion = true)
        val ticker = LiveUpdateTicker(power, { eligible }, clock::schedule)
        val posts = mutableListOf<String>()
        val chips = listOf("待批 1", "运行 1")
        val rotate = LiveUpdateConfig()
        fun update(config: LiveUpdateConfig) = ticker.update(config, chips, posts::add)
        fun expectQuiet() {
            val count = posts.size
            clock.advance(15_000)
            assertEquals(count, posts.size)
        }
        update(rotate)
        clock.advance(4_999)
        assertEquals(chips.take(1), posts)
        clock.advance(1)
        assertEquals(chips, posts)
        power.interactive = false
        requireNotNull(power.listener).invoke()
        assertEquals(chips.first(), posts.last())
        expectQuiet()
        power.interactive = true
        requireNotNull(power.listener).invoke()
        clock.advance(5_000)
        assertEquals(chips.last(), posts.last())
        power.powerSave = true
        requireNotNull(power.listener).invoke()
        assertEquals(chips.first(), posts.last())
        expectQuiet()
        power.powerSave = false
        requireNotNull(power.listener).invoke()
        clock.advance(5_000)
        assertEquals(chips.last(), posts.last())
        for (fixed in listOf(rotate.copy(mode = LiveUpdateTextMode.TOP_PRIORITY_COUNT),
            rotate.copy(trigger = LiveUpdateTrigger.OFF))) {
            update(fixed)
            assertEquals(chips.first(), posts.last())
            assertNull(power.listener)
            expectQuiet()
            update(rotate)
            clock.advance(5_000)
            assertEquals(chips.last(), posts.last())
        }
        val queuedSignal = requireNotNull(power.listener)
        ticker.close()
        ticker.close()
        val count = posts.size
        queuedSignal()
        expectQuiet()
        assertEquals(count, posts.size)
        assertNull(power.listener)
        assertEquals(power.registrations, power.removals)
    }

    @Test
    fun eachDismissalEmitsSessionStateWhetherInitiallyAlwaysOrOff() = runBlocking {
        for (trigger in listOf(LiveUpdateTrigger.ALWAYS, LiveUpdateTrigger.OFF)) {
            val initial = LiveUpdateConfig(trigger = trigger)
            val ordinary = initial.copy(trigger = LiveUpdateTrigger.OFF)
            val emitted = mutableListOf<LiveUpdateSessionState>()
            val session = LiveUpdateSession(initial)
            val collector = launch(start = CoroutineStart.UNDISPATCHED) {
                session.sessionState.collect { emitted.add(it) }
            }

            session.dismiss()
            yield()
            session.dismiss()
            yield()
            collector.cancelAndJoin()

            assertEquals(trigger.name, listOf(
                LiveUpdateSessionState(initial, 0L),
                LiveUpdateSessionState(ordinary, 1L),
                LiveUpdateSessionState(ordinary, 2L),
            ), emitted)
            session.applyPreferences(initial, resetDismissal = true)
            assertEquals(LiveUpdateSessionState(initial, 0L), session.sessionState.value)
        }
    }

    @Test
    fun dismissedSessionIgnoresTextAndIntervalEditsUntilTriggerReselectionOrRestart() {
        val selected = LiveUpdateConfig()
        val session = LiveUpdateSession(selected)
        session.dismiss()
        assertEquals(LiveUpdateTrigger.OFF, session.config.value.trigger)
        val fixed = selected.copy(
            mode = LiveUpdateTextMode.TOP_PRIORITY_COUNT,
            rotateInterval = LiveUpdateRotateInterval.ONE_SECOND,
        )
        session.applyPreferences(fixed, resetDismissal = false)
        assertEquals(fixed.copy(trigger = LiveUpdateTrigger.OFF), session.config.value)
        session.applyPreferences(fixed, resetDismissal = true)
        assertEquals(fixed, session.config.value)
        session.dismiss()
        session.applyPreferences(selected, resetDismissal = true)
        assertEquals(selected, session.config.value)
    }

    @Test
    fun criticalFailuresAndRequestsRemainHighAndOutcomesAreIndependent() {
        val routes = mapOf(OutcomeAlertLevel.HIGH to "monitor_critical",
            OutcomeAlertLevel.SILENT to "monitor_outcomes_silent", OutcomeAlertLevel.OFF to null)
        for ((turn, turnChannel) in routes) for ((task, taskChannel) in routes) {
            for (type in EventType.entries) {
                val expected = when (type) {
                    EventType.TURN_ENDED -> turnChannel
                    EventType.RUN_COMPLETED -> taskChannel
                    EventType.APPROVAL_REQUESTED, EventType.REPLY_REQUESTED, EventType.RUN_FAILED,
                    EventType.TURN_FAILED, EventType.STOP_FAILURE -> "monitor_critical"
                    else -> null
                }
                assertEquals("$type / $turn / $task", expected, alertChannel(type, turn, task))
            }
        }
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
        assertEquals(LiveUpdateTrigger.ALWAYS, controller.liveUpdateTrigger.value)
        assertEquals(LiveUpdateTextMode.ROTATE_SUMMARY, controller.liveUpdateTextMode.value)
        assertEquals(LiveUpdateRotateInterval.FIVE_SECONDS, controller.liveUpdateRotateInterval.value)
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
        assertEquals(before + 2, widgets)
        assertEquals(3, statuses)
        val saved = mapOf("widget_backdrop_style" to "pure_white", "widget_show_counts" to "false",
            "alert_turn_ended" to "high", "alert_task_completed" to "off",
            "live_update_trigger" to "attention", "live_update_text_mode" to "focus",
            "live_update_rotate_interval" to "3s")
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
        }
    }
}
