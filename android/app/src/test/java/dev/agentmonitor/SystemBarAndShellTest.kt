package dev.agentmonitor

import androidx.compose.ui.unit.dp
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SystemBarAndShellTest {

    @Test
    fun topShellPaddingTightensTo4DpAndStatusScrimHasZeroContentIntrusion() {
        assertEquals(49.dp, computeShellTopPadding(45.dp))
        assertEquals(4.dp, computeShellTopPadding(0.dp))

        val idle = computeStatusBarScrimGeometry(
            topInsetPx = 146.25f,
            firstVisibleItemIndex = 0,
            firstVisibleItemScrollOffset = 0,
            fadeDistancePx = 65f,
        )
        assertEquals(0f, idle.top, 0f)
        assertEquals("Scrim must stay strictly inside [0, topInset] with 0px intrusion", 146.25f, idle.bottom, 0f)
        assertEquals(0f, idle.progress, 0f)
        assertEquals(0f, idle.topAlpha, 0f)
        assertEquals(0f, idle.midAlpha, 0f)
        assertEquals(0f, idle.bottomAlpha, 0f)

        val scrolled = computeStatusBarScrimGeometry(
            topInsetPx = 146.25f,
            firstVisibleItemIndex = 0,
            firstVisibleItemScrollOffset = 65,
            fadeDistancePx = 65f,
        )
        assertEquals(0f, scrolled.top, 0f)
        assertEquals(146.25f, scrolled.bottom, 0f)
        assertEquals(1f, scrolled.progress, 0f)
        assertEquals(STATUS_BAR_SCRIM_TOP_ALPHA, scrolled.topAlpha, 0.0001f)
        assertEquals(STATUS_BAR_SCRIM_MID_STOP, scrolled.midStop, 0.0001f)
        assertEquals(STATUS_BAR_SCRIM_MID_ALPHA, scrolled.midAlpha, 0.0001f)
        assertEquals(0f, scrolled.bottomAlpha, 0f)
    }

    @Test
    fun bottomNavigationCapsuleTargets52DpWhileKeeping48DpTouchTarget() {
        assertEquals(2.dp, BOTTOM_NAV_TRACK_INSET)
        assertEquals(48.dp, BOTTOM_NAV_SLOT_MIN_HEIGHT)
        assertEquals(52.dp, BOTTOM_NAV_CAPSULE_MIN_HEIGHT)
        assertEquals(26.dp, navigationRadius)
    }

    @Test
    fun gestureNavigationSitsSnugAboveHomeIndicatorWithoutWastedGap() {
        val xiaomi17Pro = computeShellBottomPadding(
            navHeight = 52.dp,
            navBottom = 6.dp,
            navBarBottom = 21.dp,
            imeBottom = 0.dp,
        )
        assertEquals(21.dp, xiaomi17Pro.navBottomInset)
        assertEquals(89.dp, xiaomi17Pro.primaryBottom)
        assertEquals(33.dp, xiaomi17Pro.detailBottom)

        val narrowGesture = computeShellBottomPadding(
            navHeight = 52.dp,
            navBottom = 6.dp,
            navBarBottom = 12.dp,
            imeBottom = 0.dp,
        )
        assertEquals(16.dp, narrowGesture.navBottomInset)
        assertEquals(84.dp, narrowGesture.primaryBottom)
        assertEquals(24.dp, narrowGesture.detailBottom)

        val boundaryGesture = computeShellBottomPadding(
            navHeight = 52.dp,
            navBottom = 6.dp,
            navBarBottom = 32.dp,
            imeBottom = 0.dp,
        )
        assertEquals(32.dp, boundaryGesture.navBottomInset)
        assertEquals(100.dp, boundaryGesture.primaryBottom)
        assertEquals(44.dp, boundaryGesture.detailBottom)
    }

    @Test
    fun threeButtonNavigationLiftsFloatingNavAboveSystemButtons() {
        val result = computeShellBottomPadding(
            navHeight = 52.dp,
            navBottom = 6.dp,
            navBarBottom = 48.dp,
            imeBottom = 0.dp,
        )
        assertEquals(54.dp, result.navBottomInset)
        assertEquals(122.dp, result.primaryBottom)
        assertEquals(60.dp, result.detailBottom)
    }

    @Test
    fun imeOpenKeepsBottomNavAnchoredAndAvoidsDoubleBottomSpacing() {
        val closed = computeShellBottomPadding(
            navHeight = 52.dp,
            navBottom = 6.dp,
            navBarBottom = 24.dp,
            imeBottom = 0.dp,
        )
        val open = computeShellBottomPadding(
            navHeight = 52.dp,
            navBottom = 6.dp,
            navBarBottom = 24.dp,
            imeBottom = 300.dp,
        )
        assertEquals("Bottom nav inset must stay decoupled from IME", closed.navBottomInset, open.navBottomInset)
        assertEquals(24.dp, closed.navBottomInset)
        assertEquals(92.dp, closed.primaryBottom)
        assertEquals(36.dp, closed.detailBottom)
        assertEquals(312.dp, open.primaryBottom)
        assertEquals(312.dp, open.detailBottom)
        assertTrue(
            "Primary list padding should not stack nav height on top of IME",
            open.primaryBottom < 300.dp + 52.dp + closed.navBottomInset,
        )

        val animating = computeShellBottomPadding(
            navHeight = 52.dp,
            navBottom = 6.dp,
            navBarBottom = 24.dp,
            imeBottom = 60.dp,
        )
        assertEquals(24.dp, animating.navBottomInset)
        assertEquals(92.dp, animating.primaryBottom)
        assertEquals(72.dp, animating.detailBottom)
    }

    @Test
    fun freeformWindowWithZeroNavBarBottomKeepsCleanBaseline() {
        val closed = computeShellBottomPadding(
            navHeight = 52.dp,
            navBottom = 6.dp,
            navBarBottom = 0.dp,
            imeBottom = 0.dp,
        )
        assertEquals(10.dp, closed.navBottomInset)
        assertEquals(78.dp, closed.primaryBottom)
        assertEquals(12.dp, closed.detailBottom)

        val withIme = computeShellBottomPadding(
            navHeight = 52.dp,
            navBottom = 6.dp,
            navBarBottom = 0.dp,
            imeBottom = 240.dp,
        )
        assertEquals(10.dp, withIme.navBottomInset)
        assertEquals(252.dp, withIme.primaryBottom)
        assertEquals(252.dp, withIme.detailBottom)
    }
}
