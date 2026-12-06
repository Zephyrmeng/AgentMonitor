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
    fun navigationArcMaskCacheSeparatesSceneFieldFeatherAndPanelPathInvalidation() {
        var fieldBuilds = 0
        var pathBuilds = 0
        var featherBuilds = 0
        val cache = NavigationArcMaskCache(
            canvasWidth = 1080f,
            radiusPx = 108f,
            featherPx = 24f,
            buildField = { scene ->
                fieldBuilds += 1
                "field-$fieldBuilds-$scene"
            },
            rebuildPath = { _ -> pathBuilds += 1 },
            buildFeather = { start, solidTop ->
                featherBuilds += 1
                start to solidTop
            },
        )
        val scene = Rect(0f, -2180f, 1080f, 220f)

        // Simulate 20 frames of bottom-nav horizontal compact width animation: scene and vertical bounds stay fixed.
        for (frame in 0 until 20) {
            val inset = 48f + frame * 10f
            val panel = Rect(inset, 24f, 1080f - inset, 196f)
            assertTrue(cache.updatePanel(panel))
            cache.fieldFor(scene)
        }
        assertEquals("ambientField must not rebuild during width animation", 1, fieldBuilds)
        assertEquals("vertical feather gradient must not rebuild when bottom/height stay fixed", 1, featherBuilds)
        assertEquals("panel path rebuilds only when panel rect changes", 20, pathBuilds)

        // Steady-state redraws with unchanged scene and panel perform zero rebuilds.
        val finalPanel = Rect(48f + 190f, 24f, 1080f - (48f + 190f), 196f)
        repeat(10) {
            assertTrue(cache.updatePanel(finalPanel))
            cache.fieldFor(scene)
        }
        assertEquals(1, fieldBuilds)
        assertEquals(1, featherBuilds)
        assertEquals(20, pathBuilds)

        // Moving scene rebuilds only the ambient field.
        val shiftedScene = Rect(0f, -2160f, 1080f, 240f)
        cache.fieldFor(shiftedScene)
        assertEquals(2, fieldBuilds)
        assertEquals(1, featherBuilds)
        assertEquals(20, pathBuilds)

        // Changing vertical bottom rebuilds path and feather, keeping ambient field cached.
        val tallerPanel = Rect(finalPanel.left, 24f, finalPanel.right, 210f)
        assertTrue(cache.updatePanel(tallerPanel))
        cache.fieldFor(shiftedScene)
        assertEquals(2, fieldBuilds)
        assertEquals(2, featherBuilds)
        assertEquals(21, pathBuilds)
        assertEquals(210f - 93f, cache.solidTop, 0.001f)
        assertEquals(210f - 93f - 24f, cache.start, 0.001f)
        assertEquals(Rect(0f, cache.start, 1080f, cache.solidTop), cache.band)

        // Empty panel resets panel cache safely and recovers when non-empty again.
        assertFalse(cache.updatePanel(Rect.Zero))
        assertTrue(cache.updatePanel(tallerPanel))
        assertEquals(22, pathBuilds)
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
