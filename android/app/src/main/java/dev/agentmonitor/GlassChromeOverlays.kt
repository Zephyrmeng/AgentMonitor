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

internal const val STATUS_BAR_SCRIM_TOP_ALPHA = 0.96f
internal const val STATUS_BAR_SCRIM_MID_STOP = 0.72f
internal const val STATUS_BAR_SCRIM_MID_ALPHA = 0.88f
internal val statusBarScrimFadeDistance = 20.dp
internal val statusBarScrimFeatherDistance = 16.dp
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
    featherPx: Float = 0f,
): StatusBarScrimGeometry {
    val safeTopInset = topInsetPx.coerceAtLeast(0f)
    val safeFeather = if (safeTopInset > 0f) featherPx.coerceAtLeast(0f) else 0f
    val totalBottom = safeTopInset + safeFeather
    val progress = if (safeTopInset <= 0f) {
        0f
    } else {
        statusBarScrimFraction(firstVisibleItemIndex, firstVisibleItemScrollOffset, fadeDistancePx)
    }
    val resolvedMidStop = if (totalBottom > 0f && safeFeather > 0f) {
        (safeTopInset / totalBottom).coerceIn(STATUS_BAR_SCRIM_MID_STOP, 0.92f)
    } else {
        STATUS_BAR_SCRIM_MID_STOP
    }
    return StatusBarScrimGeometry(
        top = 0f,
        bottom = totalBottom,
        progress = progress,
        topAlpha = STATUS_BAR_SCRIM_TOP_ALPHA * progress,
        midStop = resolvedMidStop,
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
        val featherPx = statusBarScrimFeatherDistance.toPx()
        var cachedBottom = Float.NaN
        var cachedMidStop = Float.NaN
        var cachedBrush: Brush? = null
        onDrawWithContent {
            drawContent()
            if (size.isEmpty()) return@onDrawWithContent
            val topInset = topInsets.getTop(this).toFloat()
            if (topInset <= 0f) return@onDrawWithContent
            val geom = computeStatusBarScrimGeometry(
                topInsetPx = topInset,
                firstVisibleItemIndex = state.firstVisibleItemIndex,
                firstVisibleItemScrollOffset = state.firstVisibleItemScrollOffset,
                fadeDistancePx = fadeDistancePx,
                featherPx = featherPx,
            )
            if (geom.progress <= 0f || geom.bottom <= 0f) return@onDrawWithContent
            if (geom.bottom != cachedBottom || geom.midStop != cachedMidStop) {
                cachedBottom = geom.bottom
                cachedMidStop = geom.midStop
                cachedBrush = Brush.verticalGradient(
                    0f to base.copy(alpha = STATUS_BAR_SCRIM_TOP_ALPHA),
                    geom.midStop to base.copy(alpha = STATUS_BAR_SCRIM_MID_ALPHA),
                    1f to base.copy(alpha = 0f),
                    startY = 0f,
                    endY = geom.bottom,
                )
            }
            val brush = cachedBrush ?: return@onDrawWithContent
            drawRect(
                brush = brush,
                topLeft = Offset.Zero,
                size = Size(size.width, geom.bottom),
                alpha = geom.progress,
            )
        }
    }
}
