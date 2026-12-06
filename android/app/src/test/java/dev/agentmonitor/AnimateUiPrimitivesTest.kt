package dev.agentmonitor

import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.runtime.MonotonicFrameClock
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.luminance
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AnimateUiPrimitivesTest {

    @Test fun motionTokensPreserveLegacySpringsAndExposeAnimateUiSpecs() {
        val snap = AgentMotionSprings.snap<Float>()
        assertEquals(0.88f, snap.dampingRatio, 0.0001f)
        assertEquals(503.6f, snap.stiffness, 0.01f)

        val glide = AgentMotionSprings.glide<Float>()
        assertEquals(1.0f, glide.dampingRatio, 0.0001f)
        assertEquals(223.8f, glide.stiffness, 0.01f)

        val flow = AgentMotionSprings.flow<Float>()
        assertEquals(1.0f, flow.dampingRatio, 0.0001f)
        assertEquals(157.9f, flow.stiffness, 0.01f)

        val press = AgentMotionSprings.press<Float>()
        assertEquals(0.78f, press.dampingRatio, 0.0001f)
        assertEquals(550f, press.stiffness, 0.01f)

        val selection = AgentMotionSprings.selection<Float>()
        assertEquals(0.87f, selection.dampingRatio, 0.0001f)
        assertEquals(300f, selection.stiffness, 0.01f)

        val reflow = AgentMotionSprings.reflow<Float>()
        assertEquals(0.89f, reflow.dampingRatio, 0.0001f)
        assertEquals(500f, reflow.stiffness, 0.01f)

        val pop = AgentMotionSprings.pop<Float>()
        assertEquals(0.74f, pop.dampingRatio, 0.0001f)
        assertEquals(400f, pop.stiffness, 0.01f)

        assertEquals(0.97f, AgentMotionSprings.SCALE_PRESS, 0.0001f)
        assertEquals(0.985f, AgentMotionSprings.SCALE_CHOICE, 0.0001f)
        assertEquals(1600L, COPY_FEEDBACK_DURATION_MS)
    }

    @Test fun motionTweensMatchAnimateUiDurationsAndCubicBezierCurves() {
        val disclosure = AgentMotionSprings.disclosureSpec<Float>()
        val sheetIn = AgentMotionSprings.sheetInSpec<Float>()
        val dismissOut = AgentMotionSprings.dismissOutSpec<Float>()
        val swap = AgentMotionSprings.swapSpec<Float>()
        val number = AgentMotionSprings.numberSpec<Float>()

        assertEquals(350, disclosure.durationMillis)
        assertEquals(400, sheetIn.durationMillis)
        assertEquals(200, dismissOut.durationMillis)
        assertEquals(150, swap.durationMillis)
        assertEquals(380, number.durationMillis)

        val expectedSoft = CubicBezierEasing(0.215f, 0.61f, 0.355f, 1f)
        val expectedAway = CubicBezierEasing(0.33f, 0.17f, 0.67f, 0.5f)
        val expectedOut = CubicBezierEasing(0.23f, 1f, 0.32f, 1f)

        for (t in listOf(0f, 0.25f, 0.5f, 0.75f, 1f)) {
            assertEquals(expectedSoft.transform(t), disclosure.easing.transform(t), 0.0001f)
            assertEquals(expectedSoft.transform(t), sheetIn.easing.transform(t), 0.0001f)
            assertEquals(expectedSoft.transform(t), number.easing.transform(t), 0.0001f)
            assertEquals(expectedAway.transform(t), dismissOut.easing.transform(t), 0.0001f)
            assertEquals(expectedOut.transform(t), swap.easing.transform(t), 0.0001f)
        }
        assertTrue(swap.easing.transform(0.5f) > disclosure.easing.transform(0.5f))
        assertTrue(disclosure.easing.transform(0.5f) > dismissOut.easing.transform(0.5f))
    }

    @Test fun slidingDigitDirectionTracksIncreaseDecreaseAndNoOp() {
        assertEquals(1, slidingDigitDirection(0, 1))
        assertEquals(1, slidingDigitDirection(9, 10))
        assertEquals(1, slidingDigitDirection(-3, 0))
        assertEquals(-1, slidingDigitDirection(5, 4))
        assertEquals(-1, slidingDigitDirection(10, 9))
        assertEquals(-1, slidingDigitDirection(0, -1))
        assertEquals(0, slidingDigitDirection(7, 7))
        assertEquals(0, slidingDigitDirection(0, 0))
    }

    @Test fun slidingDigitSlotsKeepRightAlignedPlaceKeysStableAcrossCarry() {
        assertEquals(listOf(SlidingDigitSlot(0, '0')), slidingDigitSlots(0))
        assertEquals(listOf(SlidingDigitSlot(0, '9')), slidingDigitSlots(9))

        val ten = slidingDigitSlots(10)
        assertEquals(listOf(SlidingDigitSlot(1, '1'), SlidingDigitSlot(0, '0')), ten)

        val twelve = slidingDigitSlots(12)
        val thirteen = slidingDigitSlots(13)
        // Tens slot keeps key=1 and char='1', only ones slot key=0 changes.
        assertEquals(twelve[0], thirteen[0])
        assertEquals(0, thirteen[1].placeFromRight)
        assertEquals('3', thirteen[1].char)

        val negative = slidingDigitSlots(-42)
        assertEquals(
            listOf(
                SlidingDigitSlot(-1, '-'),
                SlidingDigitSlot(1, '4'),
                SlidingDigitSlot(0, '2'),
            ),
            negative,
        )
    }

    @Test fun compactScrollStateExpandsNearTopCompactsDownAndAppliesHysteresis() {
        // Near top always expands even if previously compact.
        assertFalse(nextCompactScrollState(true, 0, 0, 0, 24))
        assertFalse(nextCompactScrollState(true, 0, 16, 0, 4))

        // Small downward scroll still below compact threshold stays expanded.
        assertFalse(nextCompactScrollState(false, 0, 30, 0, 10))

        // Downward scroll past minCompactOffsetPx with enough delta compacts.
        assertTrue(nextCompactScrollState(false, 0, 48, 0, 32))

        // Small jitter inside hysteresis window preserves current state.
        assertTrue(nextCompactScrollState(true, 0, 44, 0, 48))
        assertFalse(nextCompactScrollState(false, 0, 42, 0, 38))

        // Upward scroll exceeding hysteresis expands immediately.
        assertFalse(nextCompactScrollState(true, 0, 36, 0, 48))
        assertFalse(nextCompactScrollState(true, 2, 10, 2, 20))

        // Item index transitions reflect scroll direction reliably.
        assertTrue(nextCompactScrollState(false, 1, 0, 0, 120))
        assertFalse(nextCompactScrollState(true, 1, 80, 2, 0))
        assertTrue(nextCompactScrollState(false, 2, 24, 2, 10))
    }

    @Test fun compactScrollTrackerAccumulatesSmallHighRefreshStepsBothDirections() {
        // Simulate 120Hz slow 3px/frame downward scroll inside a single tall item (index = 0).
        var state = CompactScrollTrackerState(compact = false, anchorIndex = 0, anchorOffset = 32)
        state = stepCompactScrollTracker(state, 0, 35) // +3px (< 8px hysteresis)
        assertFalse(state.compact)
        assertEquals(32, state.anchorOffset)

        state = stepCompactScrollTracker(state, 0, 38) // +6px (< 8px hysteresis)
        assertFalse(state.compact)
        assertEquals(32, state.anchorOffset)

        state = stepCompactScrollTracker(state, 0, 41) // +9px (>= 8px & > 36px) -> compacts!
        assertTrue(state.compact)
        assertEquals(41, state.anchorOffset)

        // Continuing downward while already compact drags anchor forward to deepest point.
        for (offset in listOf(44, 47, 50, 120)) {
            state = stepCompactScrollTracker(state, 0, offset)
            assertTrue(state.compact)
            assertEquals(offset, state.anchorOffset)
        }

        // Reversing into 3px/frame slow upward scroll expands promptly after 8px from reversal point (120).
        state = stepCompactScrollTracker(state, 0, 117) // -3px
        assertTrue(state.compact)
        assertEquals(120, state.anchorOffset)

        state = stepCompactScrollTracker(state, 0, 114) // -6px
        assertTrue(state.compact)
        assertEquals(120, state.anchorOffset)

        state = stepCompactScrollTracker(state, 0, 111) // -9px -> expands!
        assertFalse(state.compact)
        assertEquals(111, state.anchorOffset)

        // Slow upward scroll while already expanded drags anchor upward so downward reversal starts cleanly.
        state = stepCompactScrollTracker(state, 0, 100)
        assertFalse(state.compact)
        assertEquals(100, state.anchorOffset)

        state = stepCompactScrollTracker(state, 0, 105) // +5px from 100 -> still expanded
        assertFalse(state.compact)
        state = stepCompactScrollTracker(state, 0, 108) // +8px from 100 -> compacts!
        assertTrue(state.compact)

        // Slow downward crawl starting from top (0 -> 37 in 3px steps) compacts once past minCompactOffsetPx.
        var fromTop = CompactScrollTrackerState(compact = false, anchorIndex = 0, anchorOffset = 0)
        for (offset in 3..36 step 3) {
            fromTop = stepCompactScrollTracker(fromTop, 0, offset)
            assertFalse("Should remain expanded at offset=$offset", fromTop.compact)
        }
        fromTop = stepCompactScrollTracker(fromTop, 0, 39)
        assertTrue(fromTop.compact)
    }

    @Test fun bottomNavWidthNarrowsWhenCompactRespectsBadgeAndFontScale() {
        assertEquals(360f, resolveBottomNavWidthDp(360f, compact = false, hasAttentionBadge = false), 0.01f)
        assertEquals(360f, resolveBottomNavWidthDp(360f, compact = false, hasAttentionBadge = true), 0.01f)
        assertEquals(0f, resolveBottomNavWidthDp(-10f, compact = false, hasAttentionBadge = false), 0.01f)

        val compactNoBadge = resolveBottomNavWidthDp(360f, compact = true, hasAttentionBadge = false, fontScale = 1f)
        val compactWithBadge = resolveBottomNavWidthDp(360f, compact = true, hasAttentionBadge = true, fontScale = 1f)
        assertEquals(204f, compactNoBadge, 0.01f)
        assertEquals(228f, compactWithBadge, 0.01f)
        assertTrue(compactNoBadge < compactWithBadge && compactWithBadge < 360f)

        val compactLargeFont = resolveBottomNavWidthDp(360f, compact = true, hasAttentionBadge = true, fontScale = 1.3f)
        assertTrue(compactLargeFont > compactWithBadge)
        assertTrue(compactLargeFont < 360f)

        // Never exceeds available width on narrow screens.
        assertEquals(180f, resolveBottomNavWidthDp(180f, compact = true, hasAttentionBadge = true, fontScale = 1.3f), 0.01f)
    }

    @Test fun compactNavSelectedIconMeetsContrastOnLightAndDarkNavGlass() {
        for (dark in listOf(false, true)) {
            val colors = if (dark) darkColors else lightColors
            val indicator = resolveNavIndicatorColor(
                dark = dark,
                pressed = false,
                running = colors.running,
                darkDefault = Color.White.copy(alpha = 0.12f),
                darkPressed = Color.White.copy(alpha = 0.26f),
            )
            val surface = indicator.compositeOver(colors.glassNavFillLowFx.compositeOver(colors.canvasBase))
            val iconLum = colors.accentPrimary.luminance()
            val surfaceLum = surface.luminance()
            val contrast = (maxOf(iconLum, surfaceLum) + 0.05f) / (minOf(iconLum, surfaceLum) + 0.05f)
            assertTrue("Expected >= 4.5 contrast for dark=$dark, got $contrast", contrast >= 4.5f)
        }
    }

    @Test fun capsuleMotionWithSelectionSpringInterpolatesAndSettlesOnRetarget() {
        val clock = TestStepClock()
        val slots = mapOf(
            Tab.OVERVIEW to Rect(4f, 4f, 104f, 52f),
            Tab.ATTENTION to Rect(108f, 4f, 208f, 52f),
            Tab.SETTINGS to Rect(212f, 4f, 312f, 52f),
        )
        runBlocking(clock) {
            val motion = CapsuleMotion<Tab>(this, AgentMotionSprings.selection())
            motion.update(slots, Tab.OVERVIEW, reduceMotion = false)
            motion.update(slots, Tab.SETTINGS, reduceMotion = false)
            yield()
            repeat(6) { clock.step(); yield() }
            val mid = checkNotNull(motion.rectangle)
            assertTrue(mid.left > slots.getValue(Tab.OVERVIEW).left + 10f)
            assertTrue(mid.left < slots.getValue(Tab.SETTINGS).left - 10f)

            // Retarget mid-flight and confirm clean settlement.
            motion.update(slots, Tab.ATTENTION, reduceMotion = false)
            yield()
            repeat(120) { clock.step(); yield() }
            assertEquals(slots.getValue(Tab.ATTENTION), motion.rectangle)
            assertEquals(1f, motion.proximity(Tab.ATTENTION), 0.001f)
            assertEquals(0f, motion.proximity(Tab.OVERVIEW), 0.001f)
            assertEquals(0f, motion.proximity(Tab.SETTINGS), 0.001f)
        }
    }

    private class TestStepClock : MonotonicFrameClock {
        private val frames = Channel<Long>(Channel.UNLIMITED)
        private var timeNanos = 0L

        fun step() {
            timeNanos += 16_000_000L
            frames.trySend(timeNanos).getOrThrow()
        }

        override suspend fun <R> withFrameNanos(onFrame: (Long) -> R): R = onFrame(frames.receive())
    }
}
