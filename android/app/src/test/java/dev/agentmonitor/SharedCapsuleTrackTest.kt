package dev.agentmonitor

import androidx.compose.ui.unit.dp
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
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import top.yukonga.miuix.kmp.material.GlassColorBlendMode
import top.yukonga.miuix.kmp.material.GlassDefaults
import top.yukonga.miuix.kmp.material.GlassMaterials

class SharedCapsuleTrackTest {
    private val choices = listOf("a", "b", "c", "d")
    private val bounds = mapOf(
        "b" to Rect(110f, 4f, 208f, 58f), "a" to Rect(4f, 4f, 106f, 58f),
        "d" to Rect(110f, 62f, 208f, 126f), "c" to Rect(4f, 62f, 106f, 126f),
    )

    @Test fun selectedLabelHasFullWeightBeforeFirstPlacement() = runBlocking {
        val motion = CapsuleMotion<String>(this)
        assertEquals(1f, motion.proximity("b", isSelected = true), 0f)
        assertEquals(0f, motion.proximity("a", isSelected = false), 0f)
        motion.update(bounds, "missing", reduceMotion = true)
        assertNull(motion.rectangle)
        assertEquals(1f, motion.proximity("b", isSelected = true), 0f)
        assertEquals(0f, motion.proximity("a"), 0f)
    }

    @Test fun statusBarScrollScrimFadesOverFirst20DpWithOpaqueCanvasBase() {
        assertEquals(20.dp, statusBarScrimFadeDistance)
        for (palette in listOf(lightColors, darkColors)) assertEquals(1f, palette.canvasBase.alpha, 0f)
        for (density in listOf(1f, 2f, 3f)) {
            val px = statusBarScrimFadeDistance.value * density
            assertEquals(0f, statusBarScrimFraction(0, 0, px), 0f)
            assertEquals(0f, statusBarScrimFraction(0, -10, px), 0f)
            assertEquals(.5f, statusBarScrimFraction(0, (px / 2).toInt(), px), 0f)
            assertEquals(1f, statusBarScrimFraction(0, 999, px), 0f)
            assertEquals(1f, statusBarScrimFraction(1, 0, px), 0f)
        }
    }

    @Test fun glassNavigationSelectionMeetsContrastOnCanvasAndListCards() {
        // miuix-glass rc04 indicatorColor and indicatorPressedColor in the app's static MiuixTheme.
        for (dark in listOf(false, true)) {
            val colors = if (dark) darkColors else lightColors
            val tint = if (dark) Color.White else Color.Black
            val alphas = if (dark) listOf(.12f, .26f) else listOf(.06f, .16f)
            val ink = colors.textPrimary.luminance()
            for (alpha in alphas) for (backdrop in listOf(colors.canvasBase,
                    colors.cardFill.compositeOver(colors.canvasBase), colors.cardElevatedFill.compositeOver(colors.canvasBase))) {
                val glass = tint.copy(alpha = alpha).compositeOver(backdrop).luminance()
                assertTrue((maxOf(ink, glass) + .05f) / (minOf(ink, glass) + .05f) >= 4.5f)
            }
        }
    }

    @Test fun previewKeepsBackgroundBlockedFromEntryThroughInterruptedExit() {
        assertFalse(previewBlocksBackground(false, false, true))
        assertTrue(previewBlocksBackground(true, false, true))
        assertTrue(previewBlocksBackground(true, true, true))
        assertTrue(previewBlocksBackground(false, true, false))
        assertTrue(previewBlocksBackground(false, false, false))
    }

    @Test fun firstPlacementAndReflowUseMeasuredSlotWithoutRequestingAFrame() = runBlocking {
        val motion = CapsuleMotion<String>(this)
        motion.update(bounds, "d", reduceMotion = false)
        assertEquals(bounds.getValue("d"), motion.rectangle)
        val reflowed = bounds + ("d" to Rect(235f, 80f, 455f, 165f))
        motion.update(reflowed, "d", reduceMotion = false)
        assertEquals(reflowed.getValue("d"), motion.rectangle)
    }

    @Test fun gridKeepsChoiceOrderAndSupportsSingleRow() {
        val grid = capsuleRows(choices, twoColumns = true)
        assertEquals(listOf(listOf("a", "b"), listOf("c", "d")), grid)
        for (count in 2..4) {
            assertEquals(listOf(choices.take(count)), capsuleRows(choices.take(count), twoColumns = false))
        }
    }

    @Test fun capsuleLabelBalancesAOneCharacterLastLine() {
        assertEquals("最高优先", LiveUpdateTextMode.TOP_PRIORITY_COUNT.label)
        assertEquals("多态\n轮播", capsuleLabelLines(listOf("多态轮", "播")))
        assertEquals("多态\n轮播", capsuleLabelLines(listOf("多态", "轮播")))
        assertEquals("运行或\n待处\n理时", capsuleLabelLines(listOf("运行或", "待处理", "时")))
    }

    @Test fun rapidRetargetContinuesFromVisibleRectAndSettlesOnLatestSlot() {
        val clock = StepClock()
        runBlocking(clock) {
            val start = bounds.getValue("a")
            val diagonal = bounds.getValue("d")
            val last = bounds.getValue("c")
            val motion = CapsuleMotion<String>(this)
            motion.update(bounds, "a", reduceMotion = false)
            motion.update(bounds, "d", reduceMotion = false)
            yield()
            repeat(4) { clock.step(); yield() }
            val interrupted = checkNotNull(motion.rectangle)
            assertTrue(interrupted.left in (start.left + 1f)..(diagonal.left - 1f))
            assertTrue(interrupted.top in (start.top + 1f)..(diagonal.top - 1f))
            assertTrue(interrupted.width < start.width && interrupted.height > start.height)
            val weights = choices.map(motion::proximity)
            assertTrue(weights[0] in 0.001f..0.999f)
            assertTrue(weights[3] in 0.001f..0.999f)
            motion.update(bounds, "c", reduceMotion = false)
            assertEquals(weights, choices.map(motion::proximity))
            assertEquals(interrupted, motion.rectangle)
            yield()
            repeat(100) { clock.step(); yield() }
            assertEquals(last, motion.rectangle)
            assertEquals(listOf(0f, 0f, 1f, 0f), choices.map(motion::proximity))
        }
    }

    @Test fun reflowCancelsAnInFlightSpringAndPlacesTheNewRectImmediately() {
        val clock = StepClock()
        runBlocking(clock) {
            val motion = CapsuleMotion<String>(this)
            motion.update(bounds, "a", reduceMotion = false)
            motion.update(bounds, "b", reduceMotion = false)
            yield()
            repeat(4) { clock.step(); yield() }
            assertTrue(checkNotNull(motion.rectangle).left < bounds.getValue("b").left)
            val newRect = Rect(125f, 4f, 245f, 66f)
            motion.update(bounds + ("b" to newRect), "b", reduceMotion = false)
            assertEquals(newRect, motion.rectangle)
            clock.step()
            yield()
            assertEquals(newRect, motion.rectangle)
        }
    }

    @Test fun reducedMotionRelocatesWithoutRequestingAFrame() = runBlocking {
        val motion = CapsuleMotion<String>(this)
        motion.update(bounds, "d", reduceMotion = false)
        motion.update(bounds, "b", reduceMotion = true)
        assertEquals(bounds.getValue("b"), motion.rectangle)
        assertEquals(listOf(0f, 1f, 0f, 0f), choices.map(motion::proximity))
    }

    @Test fun detailVisitsPreserveRequestContextAndBoundCyclicPaths() {
        val first = DetailVisit("parent", "request")
        val path = visitDetail(visitDetail(emptyList(), first), DetailVisit("child"))
        assertEquals(listOf(first), path.dropLast(1))
        assertEquals(listOf(first), visitDetail(path, DetailVisit("parent")))
        val deep = (0..9).fold(emptyList<DetailVisit>()) { visits, index ->
            visitDetail(visits, DetailVisit("run-$index"))
        }
        assertEquals((2..9).map { DetailVisit("run-$it") }, deep)
    }

    @Test fun primaryTabEntranceFollowsLayoutDirectionInBothDirections() {
        assertEquals(1, primaryTabSlideDirection(0, 1, rtl = false))
        assertEquals(-1, primaryTabSlideDirection(1, 0, rtl = false))
        assertEquals(-1, primaryTabSlideDirection(0, 1, rtl = true))
        assertEquals(1, primaryTabSlideDirection(1, 0, rtl = true))
    }

    @Test fun dragRequiresBothSlopAndHorizontalDominance() {
        assertFalse(claimsTabSwipe(8f, 0f, 8f))
        assertFalse(claimsTabSwipe(-15f, -10f, 8f))
        assertFalse(claimsTabSwipe(4f, 100f, 8f))
        assertTrue(claimsTabSwipe(8.01f, 1f, 8f))
        assertTrue(claimsTabSwipe(-15.01f, 10f, 8f))
    }

    @Test fun releaseUsesLargerDistanceThresholdAndOnlyOneAdjacentIndex() {
        fun release(dx: Float, width: Float) = adjacentTabOnRelease(1, 4, dx, width, 32f, false)
        assertNull(release(31.9f, 80f))
        assertEquals(0, release(32f, 80f))
        assertNull(release(-55.9f, 200f))
        assertEquals(2, release(-56f, 200f))
        assertEquals(2, release(-1000f, 200f))
    }

    @Test fun rtlReversesStepAndNeitherEndWraps() {
        for (rtl in listOf(false, true)) {
            val forward = if (rtl) 80f else -80f
            fun release(from: Int, dx: Float) = adjacentTabOnRelease(from, 3, dx, 90f, 32f, rtl)
            assertEquals(2, release(1, forward))
            assertEquals(0, release(1, -forward))
            assertNull(release(0, -forward))
            assertNull(release(2, forward))
        }
    }

    @Test fun selectedTextMeetsContrastOnWorstCaseBackdrops() {
        for (dark in listOf(false, true)) {
            val ink = (if (dark) darkColors else lightColors).textPrimary.luminance()
            val backing = if (dark) Color.White else Color.Black
            for (tinted in listOf(false, true)) {
                val color = capsuleFill(dark, tinted)
                if (!tinted) assertEquals(1f, color.alpha, 0f)
                val fill = color.compositeOver(backing).luminance()
                assertTrue((maxOf(ink, fill) + .05f) / (minOf(ink, fill) + .05f) >= 4.5f)
            }
        }
    }

    @Test fun lightGlassPanelDisablesOpaqueLowLightShadingAndHardLightMist() {
        val spec = resolveGlassPanelSpec(dark = false)
        assertFalse(spec.shading)
        assertEquals(14.dp, spec.material.blurRadius)
        assertEquals(GlassColorBlendMode.PlusDarker, spec.material.first.mode)
        assertEquals(GlassColorBlendMode.SoftLight, spec.material.second?.mode)
        assertNull(spec.material.third)
        val modes = listOfNotNull(spec.material.first.mode, spec.material.second?.mode, spec.material.third?.mode)
        assertFalse(GlassColorBlendMode.HardLight in modes)
    }

    @Test fun darkGlassPanelKeepsPuredThinGlassShading() {
        val spec = resolveGlassPanelSpec(dark = true)
        assertTrue(spec.shading)
        assertEquals(GlassDefaults.style(true), spec.style)
        assertEquals(GlassMaterials.puredThinGlass(true), spec.material)
    }

    @Test fun navIndicatorUsesSubtleRunningTintInLightAndNativeColorsInDark() {
        val darkDefault = Color(0x1FFFFFFF)
        val darkPressed = Color(0x33FFFFFF)
        val lightIdle = resolveNavIndicatorColor(false, false, lightColors.running, darkDefault, darkPressed)
        val lightPress = resolveNavIndicatorColor(false, true, lightColors.running, darkDefault, darkPressed)
        assertEquals(lightColors.running.copy(alpha = .09f), lightIdle)
        assertEquals(lightColors.running.copy(alpha = .16f), lightPress)
        assertEquals(darkDefault, resolveNavIndicatorColor(true, false, darkColors.running, darkDefault, darkPressed))
        assertEquals(darkPressed, resolveNavIndicatorColor(true, true, darkColors.running, darkDefault, darkPressed))
        val ink = lightColors.textPrimary.luminance()
        for (tint in listOf(lightIdle, lightPress)) {
            val fill = tint.compositeOver(Color.White).luminance()
            assertTrue((maxOf(ink, fill) + .05f) / (minOf(ink, fill) + .05f) >= 4.5f)
        }
    }

    private class StepClock : MonotonicFrameClock {
        private val frames = Channel<Long>(Channel.UNLIMITED)
        private var time = 0L

        fun step() {
            time += 16_000_000L
            frames.trySend(time).getOrThrow()
        }

        override suspend fun <R> withFrameNanos(onFrame: (Long) -> R): R = onFrame(frames.receive())
    }
}
