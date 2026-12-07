package dev.agentmonitor

import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.PressInteraction
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.unit.Dp
import kotlin.math.hypot
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.yield
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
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

    @Test
    fun buildLineageListItemsCoversParentChildrenOnlyParentOnlyChildAndEmpty() {
        val template = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot.runs.first()
        fun run(id: String) = template.copy(runId = id)

        assertEquals(emptyList<LineageListItem>(), buildLineageListItems(null, emptyList(), emptyList(), emptyMap()))

        val parent = run("p-1")
        val child1 = run("c-1")
        val child2 = run("c-2")
        val tags = mapOf("p-1" to "父标签", "c-1" to "子标签1", "c-2" to "子标签2")

        // Parent + multiple children -> Header(TOP), Parent(MIDDLE,first), Child1(MIDDLE), Child2(BOTTOM,last)
        val full = buildLineageListItems("p-1", listOf(child1, child2), listOf(parent, child1, child2), tags)
        assertEquals(4, full.size)
        assertEquals(LineageListItem.Header(3, CardSegmentPosition.TOP, isLastInSection = false), full[0])
        assertEquals(
            LineageListItem.Entry("父实例", "p-1", parent, "父标签", CardSegmentPosition.MIDDLE, isFirstRow = true, isLastInSection = false),
            full[1],
        )
        assertEquals(
            LineageListItem.Entry("子实例", "c-1", child1, "子标签1", CardSegmentPosition.MIDDLE, isFirstRow = false, isLastInSection = false),
            full[2],
        )
        assertEquals(
            LineageListItem.Entry("子实例", "c-2", child2, "子标签2", CardSegmentPosition.BOTTOM, isFirstRow = false, isLastInSection = true),
            full[3],
        )
        assertEquals(listOf("lineage-header", "lineage-row", "lineage-row", "lineage-row"), full.map { it.contentType })
        assertEquals(listOf("lineage-header", "lineage/父实例/p-1", "lineage/子实例/c-1", "lineage/子实例/c-2"), full.map { it.key })

        // Only parent (missing from snapshot runs -> run=null fallback)
        val onlyParent = buildLineageListItems("p-missing", emptyList(), emptyList(), emptyMap())
        assertEquals(2, onlyParent.size)
        assertEquals(LineageListItem.Header(1, CardSegmentPosition.TOP, isLastInSection = false), onlyParent[0])
        assertEquals(
            LineageListItem.Entry("父实例", "p-missing", null, null, CardSegmentPosition.BOTTOM, isFirstRow = true, isLastInSection = true),
            onlyParent[1],
        )

        // Only single child -> Header(1, TOP) + Child(BOTTOM, first & last)
        val onlyOneChild = buildLineageListItems(null, listOf(child1), listOf(child1), tags)
        assertEquals(2, onlyOneChild.size)
        assertEquals(LineageListItem.Header(1, CardSegmentPosition.TOP, isLastInSection = false), onlyOneChild[0])
        assertEquals(
            LineageListItem.Entry("子实例", "c-1", child1, "子标签1", CardSegmentPosition.BOTTOM, isFirstRow = true, isLastInSection = true),
            onlyOneChild[1],
        )

        // Only multiple children -> Header(2, TOP) + Child1(MIDDLE, first) + Child2(BOTTOM, last)
        val onlyTwoChildren = buildLineageListItems(null, listOf(child1, child2), listOf(child1, child2), tags)
        assertEquals(3, onlyTwoChildren.size)
        assertEquals(CardSegmentPosition.MIDDLE, onlyTwoChildren[1].position)
        assertTrue((onlyTwoChildren[1] as LineageListItem.Entry).isFirstRow)
        assertFalse(onlyTwoChildren[1].isLastInSection)
        assertEquals(CardSegmentPosition.BOTTOM, onlyTwoChildren[2].position)
        assertTrue(onlyTwoChildren[2].isLastInSection)
    }

    @Test
    fun shouldCaptureBackdropCoversPrimaryTransitionsSecondaryAndPreview() {
        val overview = MonitorPage.Primary(Tab.OVERVIEW)
        val detail1 = MonitorPage.Detail(DetailVisit("r1"), depth = 1)
        val detail2 = MonitorPage.Detail(DetailVisit("r2"), depth = 2)
        val diagnostics = MonitorPage.Diagnostics

        // Disabled backdrop blur always suppresses capture regardless of page or preview.
        assertFalse(shouldCaptureBackdrop(false, overview, overview, previewVisible = false))
        assertFalse(shouldCaptureBackdrop(false, overview, detail1, previewVisible = true))

        // Primary steady state & transitions touching Primary capture backdrop for floating glass nav bar.
        assertTrue(shouldCaptureBackdrop(true, overview, overview, previewVisible = false))
        assertTrue(shouldCaptureBackdrop(true, overview, detail1, previewVisible = false))
        assertTrue(shouldCaptureBackdrop(true, detail1, overview, previewVisible = false))
        assertTrue(shouldCaptureBackdrop(true, overview, diagnostics, previewVisible = false))
        assertTrue(shouldCaptureBackdrop(true, diagnostics, overview, previewVisible = false))

        // Secondary steady states and nested detail transitions skip full-screen backdrop capture.
        assertFalse(shouldCaptureBackdrop(true, detail1, detail1, previewVisible = false))
        assertFalse(shouldCaptureBackdrop(true, detail1, detail2, previewVisible = false))
        assertFalse(shouldCaptureBackdrop(true, diagnostics, diagnostics, previewVisible = false))

        // Preview overlay requires backdrop capture even on secondary routes.
        assertTrue(shouldCaptureBackdrop(true, detail1, detail1, previewVisible = true))
        assertTrue(shouldCaptureBackdrop(true, diagnostics, diagnostics, previewVisible = true))
    }

    @Test
    fun crossWindowBlurTrackerSkipsColdInitAndDisposeRefreshesOnlyOnRealFlip() {
        assertFalse(shouldRefreshWidgetsOnBlurChange(null, true))
        assertFalse(shouldRefreshWidgetsOnBlurChange(null, false))
        assertFalse(shouldRefreshWidgetsOnBlurChange(true, null))
        assertFalse(shouldRefreshWidgetsOnBlurChange(true, true))
        assertTrue(shouldRefreshWidgetsOnBlurChange(true, false))
        assertTrue(shouldRefreshWidgetsOnBlurChange(false, true))

        fun signals(blur: Boolean?) = SystemEffectSignals(35, powerSaveMode = false, animatorDurationScale = 1f, crossWindowBlurEnabled = blur)
        val tracker = CrossWindowBlurTracker()
        val activityA = Any()
        val activityB = Any()

        // Cold launch null -> true must NOT refresh widgets.
        assertEquals(true to false, tracker.update(activityA, signals(true)))
        // Redundant same-value update must NOT refresh.
        assertEquals(true to false, tracker.update(activityA, signals(true)))
        // Real system toggle true -> false MUST refresh.
        assertEquals(false to true, tracker.update(activityA, signals(false)))
        // Real toggle false -> true MUST refresh.
        assertEquals(true to true, tracker.update(activityA, signals(true)))
        // Activity dispose (null signals) must NOT refresh widgets.
        assertEquals(null to false, tracker.update(activityA, null))
        // Recreated activity observing same last known value must NOT refresh.
        assertEquals(true to false, tracker.update(activityB, signals(true)))
        // Activity handoff: old owner disposes while new owner remains active.
        assertEquals(true to false, tracker.update(activityA, signals(true)))
        assertEquals(true to false, tracker.update(activityB, null))
        // Subsequent real change after handoff still refreshes.
        assertEquals(false to true, tracker.update(activityA, signals(false)))
    }

    @Test
    fun pressScaleIndicationEqualityAndSingletonsStayStable() {
        assertSame(PressScaleIndication.Press, PressScaleIndication.Press)
        assertSame(PressScaleIndication.Choice, PressScaleIndication.Choice)
        assertEquals(PressScaleIndication.Press, PressScaleIndication(AgentMotionSprings.SCALE_PRESS))
        assertEquals(PressScaleIndication.Press.hashCode(), PressScaleIndication(AgentMotionSprings.SCALE_PRESS).hashCode())
        assertEquals(PressScaleIndication.Choice, PressScaleIndication(AgentMotionSprings.SCALE_CHOICE))
        assertEquals(PressScaleIndication.Choice.hashCode(), PressScaleIndication(AgentMotionSprings.SCALE_CHOICE).hashCode())
        assertNotEquals(PressScaleIndication.Press, PressScaleIndication.Choice)
        assertNotEquals(PressScaleIndication.Press, PressScaleIndication(0.95f))
        assertFalse(PressScaleIndication.Press.equals(null))
        assertFalse(PressScaleIndication.Press.equals("not-an-indication"))

        val source = MutableInteractionSource()
        assertTrue(PressScaleIndication.Press.create(source) is PressScaleNode)
        assertEquals(
            PressScaleElement(source, AgentMotionSprings.SCALE_PRESS, enabled = true),
            PressScaleElement(source, AgentMotionSprings.SCALE_PRESS, enabled = true),
        )
        assertNotEquals(
            PressScaleElement(source, AgentMotionSprings.SCALE_PRESS, enabled = true),
            PressScaleElement(source, AgentMotionSprings.SCALE_PRESS, enabled = false),
        )
    }

    @Test
    fun pressScaleControllerCancelsQueuedAnimationAndReboundsWhenDisabled() = runBlocking {
        suspend fun drain() { repeat(4) { yield() } }
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val source = MutableInteractionSource()
        var attached = true
        var invalidations = 0
        val gates = ArrayDeque<CompletableDeferred<Unit>>()
        val targets = mutableListOf<Float>()
        val controller = PressScaleController(
            source, AgentMotionSprings.SCALE_PRESS, enabled = true,
            scopeProvider = { scope }, isAttachedProvider = { attached }, onInvalidate = { invalidations++ },
        ) { _, target, onFrame ->
            targets += target
            CompletableDeferred<Unit>().also { gates.addLast(it) }.await()
            onFrame(target)
        }
        try {
            controller.onAttach()
            // Case 1a: Press queues animJob before it starts, enabled flips false -> cancels queued job cleanly.
            source.emit(PressInteraction.Press(Offset.Zero))
            yield()
            assertTrue(controller.currentScale == 1f && controller.hasActiveAnimation)
            controller.update(source, AgentMotionSprings.SCALE_PRESS, isEnabled = false)
            drain()
            assertTrue("queued job must be cancelled before running", targets.isEmpty())
            assertTrue(controller.currentScale == 1f && !controller.hasActiveAnimation && !controller.hasAnimatable)

            // Case 1b: animJob awaiting first frame (currentScale still 1f), enabled flips false -> cancels cleanly.
            controller.update(source, AgentMotionSprings.SCALE_PRESS, isEnabled = true)
            source.emit(PressInteraction.Press(Offset.Zero))
            drain()
            assertEquals(1, gates.size)
            controller.update(source, AgentMotionSprings.SCALE_PRESS, isEnabled = false)
            gates.removeFirst().complete(Unit); drain()
            assertTrue(controller.currentScale == 1f && !controller.hasActiveAnimation && !controller.hasAnimatable)

            // Case 2: Press reaches 0.97f, enabled flips false -> smoothly rebounds to 1f.
            controller.update(source, AgentMotionSprings.SCALE_PRESS, isEnabled = true)
            source.emit(PressInteraction.Press(Offset.Zero))
            drain(); gates.removeFirst().complete(Unit); drain()
            assertEquals(AgentMotionSprings.SCALE_PRESS, controller.currentScale, 0f)

            controller.update(source, AgentMotionSprings.SCALE_PRESS, isEnabled = false)
            drain()
            assertEquals(1f, targets.last(), 0f)
            gates.removeFirst().complete(Unit); drain()
            assertTrue(controller.currentScale == 1f && !controller.hasAnimatable && invalidations >= 2)
        } finally {
            attached = false; controller.onDetach(); scope.cancel()
        }
    }

    @Test
    fun pressScaleControllerResetsOnSourceChangeAvoidsCleanupRaceAndDetachedInvalidation() = runBlocking {
        suspend fun drain() { repeat(4) { yield() } }
        val scope = CoroutineScope(coroutineContext + SupervisorJob())
        val sourceA = MutableInteractionSource()
        val sourceB = MutableInteractionSource()
        var attached = true
        var invalidationsAfterDetach = 0
        val gates = ArrayDeque<CompletableDeferred<Unit>>()
        val controller = PressScaleController(
            sourceA, AgentMotionSprings.SCALE_PRESS, enabled = true,
            scopeProvider = { scope }, isAttachedProvider = { attached },
            onInvalidate = { if (!attached) invalidationsAfterDetach++ },
        ) { _, target, onFrame ->
            val gate = CompletableDeferred<Unit>().also { gates.addLast(it) }
            try { gate.await(); onFrame(target) } finally { if (!gate.isCompleted) onFrame(target) }
        }
        try {
            controller.onAttach()
            // Source switch while pressed -> rebounds to 1f even though enabled remains true.
            sourceA.emit(PressInteraction.Press(Offset.Zero))
            drain(); gates.removeFirst().complete(Unit); drain()
            assertEquals(AgentMotionSprings.SCALE_PRESS, controller.currentScale, 0f)
            controller.update(sourceB, AgentMotionSprings.SCALE_PRESS, isEnabled = true)
            drain(); gates.removeFirst().complete(Unit); drain()
            assertTrue(controller.currentScale == 1f && !controller.hasAnimatable)

            // Interrupt in-flight release(1f) with a new press -> stale release cancellation must not wipe animatable.
            val pressB1 = PressInteraction.Press(Offset.Zero)
            sourceB.emit(pressB1); drain(); gates.removeFirst().complete(Unit); drain()
            sourceB.emit(PressInteraction.Release(pressB1)); drain()
            val releaseGate = gates.removeFirst()
            val pressB2 = PressInteraction.Press(Offset.Zero)
            sourceB.emit(pressB2); drain()
            assertTrue(!releaseGate.isCompleted && controller.hasAnimatable && controller.hasActiveAnimation)
            gates.removeFirst().complete(Unit); drain()
            assertEquals(AgentMotionSprings.SCALE_PRESS, controller.currentScale, 0f)

            // Detaching mid-animation must never invalidateDraw() after detach and must reset cleanly.
            sourceB.emit(PressInteraction.Release(pressB2)); drain()
            attached = false
            controller.onDetach(); drain()
            assertEquals(0, invalidationsAfterDetach)
            assertTrue(controller.currentScale == 1f && !controller.hasAnimatable && !controller.hasActiveAnimation)
        } finally {
            scope.cancel()
        }
    }
}
