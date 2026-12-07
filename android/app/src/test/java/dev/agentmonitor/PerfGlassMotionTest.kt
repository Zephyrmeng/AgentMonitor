package dev.agentmonitor

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.unit.Dp
import kotlin.math.hypot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class PerfGlassMotionTest {

    @Test
    fun packAndUnpackScrollPositionPreservesAllBoundaryValues() {
        val samples = listOf(
            0 to 0,
            0 to 1,
            0 to 4096,
            15 to 288,
            Int.MAX_VALUE to Int.MAX_VALUE,
            Int.MIN_VALUE to Int.MIN_VALUE,
            -1 to -1,
            42 to -7,
            -3 to 999_999,
            1024 to 0,
        )
        for ((index, offset) in samples) {
            val packed = packScrollPosition(index, offset)
            assertEquals("index mismatch for ($index, $offset)", index, unpackScrollIndex(packed))
            assertEquals("offset mismatch for ($index, $offset)", offset, unpackScrollOffset(packed))
        }
    }

    @Test
    fun packedScrollStreamMatchesCompactTrackerTransitions() {
        val direct = V3ScrollCompactTracker(compactThresholdPx = 90, expandTopPx = 40, deltaThresholdPx = 10)
        val viaPacked = V3ScrollCompactTracker(compactThresholdPx = 90, expandTopPx = 40, deltaThresholdPx = 10)
        val positions = listOf(
            0 to 0,
            0 to 35,
            0 to 95,
            0 to 120,
            1 to 10,
            1 to 4,
            0 to 100,
            0 to 20,
        )
        for ((index, offset) in positions) {
            val packed = packScrollPosition(index, offset)
            val expected = direct.update(index, offset)
            val actual = viaPacked.update(unpackScrollIndex(packed), unpackScrollOffset(packed))
            assertEquals(expected, actual)
        }
    }

    @Test
    fun radialGlowClippedRectBoundsGlowExactlyAndSkipsOffscreenRegions() {
        assertNull(radialGlowClippedRect(Offset(10f, 10f), 50f, Size.Zero))
        assertNull(radialGlowClippedRect(Offset(10f, 10f), 0f, Size(100f, 100f)))

        // Completely offscreen glow above a bottom navigation mask band.
        assertNull(radialGlowClippedRect(Offset(86f, -1800f), 1729f, Size(1080f, 220f)))

        // Partially intersecting glow clamps strictly to the canvas bounds.
        val screen = Size(1080f, 2400f)
        val coolCenter = Offset(screen.width * 0.08f, screen.height * 0.18f)
        val coolRadius = screen.maxDimension * 0.72f + 1f
        val coolRect = checkNotNull(radialGlowClippedRect(coolCenter, coolRadius, screen))
        assertEquals(0f, coolRect.left, 0.001f)
        assertEquals(0f, coolRect.top, 0.001f)
        assertEquals(screen.width, coolRect.right, 0.001f)
        assertTrue("Cool glow should clip vertically above screen bottom", coolRect.bottom < screen.height)

        // Every pixel outside the clipped rect inside the canvas has distance strictly > radius (zero alpha).
        val testPoints = listOf(
            Offset(0f, coolRect.bottom + 1f),
            Offset(coolCenter.x, coolRect.bottom + 1f),
            Offset(screen.width, screen.height),
        )
        for (point in testPoints) {
            val distance = hypot(point.x - coolCenter.x, point.y - coolCenter.y)
            assertTrue("Point $point should lie outside glow radius $coolRadius (d=$distance)", distance > coolRadius)
        }

        // Warm glow clips cleanly on top and left.
        val warmCenter = Offset(screen.width * 1f, screen.height * 0.66f)
        val warmRadius = screen.maxDimension * 0.57f + 1f
        val warmRect = checkNotNull(radialGlowClippedRect(warmCenter, warmRadius, screen))
        assertEquals(0f, warmRect.left, 0.001f)
        assertTrue("Warm glow should clip below screen top", warmRect.top > 0f)
        assertEquals(screen.width, warmRect.right, 0.001f)
        assertEquals(screen.height, warmRect.bottom, 0.001f)
    }

    @Test
    fun statusBarScrollScrimStaysInsideTopInsetAndScalesStopsLinearly() {
        val topInsetPx = 146.25f
        val fadePx = 65f

        // Resting at top: completely transparent, zero content intrusion.
        val rest = computeStatusBarScrimGeometry(topInsetPx, 0, 0, fadePx)
        assertEquals(0f, rest.top, 0f)
        assertEquals(topInsetPx, rest.bottom, 0f)
        assertEquals(0f, rest.progress, 0f)
        assertEquals(0f, rest.topAlpha, 0f)
        assertEquals(0f, rest.midAlpha, 0f)
        assertEquals(0f, rest.bottomAlpha, 0f)

        // Halfway through the 20dp fade window: stops scale proportionally and terminate at topInsetPx.
        val half = computeStatusBarScrimGeometry(topInsetPx, 0, 32, fadePx)
        val expectedProgress = 32f / fadePx
        assertEquals(topInsetPx, half.bottom, 0f)
        assertEquals(expectedProgress, half.progress, 0.0001f)
        assertEquals(STATUS_BAR_SCRIM_TOP_ALPHA * expectedProgress, half.topAlpha, 0.0001f)
        assertEquals(STATUS_BAR_SCRIM_MID_STOP, half.midStop, 0.0001f)
        assertEquals(STATUS_BAR_SCRIM_MID_ALPHA * expectedProgress, half.midAlpha, 0.0001f)
        assertEquals(0f, half.bottomAlpha, 0f)

        // Past first item: clamped to full scrim alpha while still 0px below topInsetPx.
        val full = computeStatusBarScrimGeometry(topInsetPx, 1, 0, fadePx)
        assertEquals(topInsetPx, full.bottom, 0f)
        assertEquals(1f, full.progress, 0f)
        assertEquals(STATUS_BAR_SCRIM_TOP_ALPHA, full.topAlpha, 0.0001f)
        assertEquals(STATUS_BAR_SCRIM_MID_ALPHA, full.midAlpha, 0.0001f)
        assertEquals(0f, full.bottomAlpha, 0f)

        // Zero top inset or non-positive fade distance never produces NaN or draws below 0.
        val noInset = computeStatusBarScrimGeometry(0f, 1, 50, fadePx)
        assertEquals(0f, noInset.bottom, 0f)
        assertEquals(0f, noInset.progress, 0f)
        assertEquals(1f, statusBarScrimFraction(0, 1, 0f), 0f)
        assertEquals(0f, statusBarScrimFraction(0, 0, 0f), 0f)
    }

    @Test
    fun delayedRefCountedRegistrationAvoidsChurnAcrossTransientReleases() {
        var registerCount = 0
        var unregisterCount = 0
        var scheduled: Runnable? = null
        val reg = DelayedRefCountedRegistration(
            register = { registerCount += 1 },
            unregister = { unregisterCount += 1 },
            scheduleUnregister = { task -> scheduled = task },
            cancelScheduled = { task -> if (scheduled === task) scheduled = null },
        )

        // Safe no-op release before any acquire.
        reg.release()
        assertFalse(reg.isRegistered)
        assertEquals(0, registerCount)
        assertEquals(0, unregisterCount)

        // Initial acquire registers once.
        reg.acquire()
        assertTrue(reg.isRegistered)
        assertEquals(1, registerCount)
        assertEquals(0, unregisterCount)

        // Release schedules deferred unregister; re-acquiring before grace timeout cancels it with zero churn.
        reg.release()
        assertTrue(reg.isRegistered)
        assertNotNull(scheduled)
        assertEquals(0, unregisterCount)

        reg.acquire()
        assertNull(scheduled)
        assertTrue(reg.isRegistered)
        assertEquals(1, registerCount)
        assertEquals(0, unregisterCount)

        // Nested acquires keep registration active until all are released.
        reg.acquire()
        reg.release()
        assertNull(scheduled)
        assertTrue(reg.isRegistered)

        // Final release triggers deferred unregister once timeout fires.
        reg.release()
        val pending = checkNotNull(scheduled)
        pending.run()
        assertFalse(reg.isRegistered)
        assertEquals(1, unregisterCount)

        // Acquiring after timeout re-registers cleanly.
        reg.acquire()
        assertTrue(reg.isRegistered)
        assertEquals(2, registerCount)
    }

    @Test
    fun motionSpringsReuseImmutableSpecInstances() {
        assertSame(AgentMotionSprings.press<Float>(), AgentMotionSprings.press<Float>())
        assertSame(AgentMotionSprings.selection<Rect>(), AgentMotionSprings.selection<Rect>())
        assertSame(AgentMotionSprings.disclosureSpec<Dp>(), AgentMotionSprings.disclosureSpec<Dp>())
        assertSame(AgentMotionSprings.swapSpec<Float>(), AgentMotionSprings.swapSpec<Float>())
        assertSame(AgentMotionSprings.numberSpec<Int>(), AgentMotionSprings.numberSpec<Int>())
    }
}
