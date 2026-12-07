package dev.agentmonitor

import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.unit.dp

internal const val STATUS_BAR_SCRIM_TOP_ALPHA = 0.72f
internal const val STATUS_BAR_SCRIM_MID_STOP = 0.68f
internal const val STATUS_BAR_SCRIM_MID_ALPHA = 0.50f
internal val statusBarScrimFadeDistance = 20.dp
internal val navigationRadius = 26.dp

@Immutable
internal data class StatusBarScrimGeometry(
    val top: Float,
    val bottom: Float,
    val progress: Float,
    val topAlpha: Float,
    val midStop: Float,
    val midAlpha: Float,
    val bottomAlpha: Float,
)

internal fun statusBarScrimFraction(index: Int, offset: Int, fadeDistancePx: Float): Float = when {
    index > 0 -> 1f
    fadeDistancePx <= 0f -> if (offset > 0) 1f else 0f
    else -> (offset / fadeDistancePx).coerceIn(0f, 1f)
}

internal fun computeStatusBarScrimGeometry(
    topInsetPx: Float,
    firstVisibleItemIndex: Int,
    firstVisibleItemScrollOffset: Int,
    fadeDistancePx: Float,
): StatusBarScrimGeometry {
    val safeBottom = topInsetPx.coerceAtLeast(0f)
    val progress = if (safeBottom <= 0f) {
        0f
    } else {
        statusBarScrimFraction(firstVisibleItemIndex, firstVisibleItemScrollOffset, fadeDistancePx)
    }
    return StatusBarScrimGeometry(
        top = 0f,
        bottom = safeBottom,
        progress = progress,
        topAlpha = STATUS_BAR_SCRIM_TOP_ALPHA * progress,
        midStop = STATUS_BAR_SCRIM_MID_STOP,
        midAlpha = STATUS_BAR_SCRIM_MID_ALPHA * progress,
        bottomAlpha = 0f,
    )
}

@Composable
internal fun Modifier.statusBarScrollScrim(state: LazyListState): Modifier {
    val base = LocalSoftGlassColors.current.canvasBase
    val topInsets = WindowInsets.statusBars.union(WindowInsets.displayCutout)
    return drawWithCache {
        val fadeDistancePx = statusBarScrimFadeDistance.toPx()
        var cachedTop = Float.NaN
        var cachedBrush: Brush? = null
        onDrawWithContent {
            drawContent()
            if (size.isEmpty()) return@onDrawWithContent
            val top = topInsets.getTop(this).toFloat()
            if (top <= 0f) return@onDrawWithContent
            val progress = statusBarScrimFraction(
                state.firstVisibleItemIndex,
                state.firstVisibleItemScrollOffset,
                fadeDistancePx,
            )
            if (progress <= 0f) return@onDrawWithContent
            if (top != cachedTop) {
                cachedTop = top
                cachedBrush = Brush.verticalGradient(
                    0f to base.copy(alpha = STATUS_BAR_SCRIM_TOP_ALPHA),
                    STATUS_BAR_SCRIM_MID_STOP to base.copy(alpha = STATUS_BAR_SCRIM_MID_ALPHA),
                    1f to base.copy(alpha = 0f),
                    startY = 0f,
                    endY = top,
                )
            }
            val brush = cachedBrush ?: return@onDrawWithContent
            drawRect(
                brush = brush,
                topLeft = Offset.Zero,
                size = Size(size.width, top),
                alpha = progress,
            )
        }
    }
}
