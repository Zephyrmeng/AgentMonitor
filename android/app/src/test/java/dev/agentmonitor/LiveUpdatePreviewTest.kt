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

        val empty = preview(idle)
        assertFalse(empty.isSample)
        assertEquals(listOf("空闲"), empty.chips)
        assertEquals("实时 · 1/1", empty.caption(0))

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
        assertStatic(preview(idle), "空闲", "实时 · 1/1")
        for (mode in listOf(LiveUpdateTextMode.TOP_PRIORITY_COUNT, LiveUpdateTextMode.FOCUS_LABEL)) {
            val fixed = preview(live, LiveUpdateConfig(mode = mode))
            assertStatic(fixed, "待批 1", "实时 · 1/1")
        }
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
