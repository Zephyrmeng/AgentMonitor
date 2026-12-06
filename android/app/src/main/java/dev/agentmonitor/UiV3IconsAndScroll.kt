package dev.agentmonitor

import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.flow.distinctUntilChanged

internal class V3ScrollCompactTracker(
    private val compactThresholdPx: Int = 96,
    private val expandTopPx: Int = 40,
    private val deltaThresholdPx: Int = 12,
) {
    private var initialized = false
    private var state = CompactScrollTrackerState()
    val compact: Boolean
        get() = state.compact

    fun update(firstVisibleItemIndex: Int, firstVisibleItemScrollOffset: Int): Boolean {
        val index = firstVisibleItemIndex.coerceAtLeast(0)
        val offset = firstVisibleItemScrollOffset.coerceAtLeast(0)
        if (!initialized) {
            initialized = true
            state = CompactScrollTrackerState(compact = false, anchorIndex = index, anchorOffset = offset)
            return state.compact
        }
        state = stepCompactScrollTracker(
            state = state,
            firstVisibleItemIndex = index,
            firstVisibleItemScrollOffset = offset,
            minExpandOffsetPx = expandTopPx,
            minCompactOffsetPx = compactThresholdPx,
            hysteresisPx = deltaThresholdPx,
        )
        return state.compact
    }

    fun reset() {
        initialized = false
        state = CompactScrollTrackerState()
    }
}

@Composable
internal fun ReportScrollCompact(
    listState: LazyListState,
    active: Boolean = true,
    resetKey: Any? = Unit,
    onScrollCompactChange: (Boolean) -> Unit,
) {
    val density = LocalDensity.current
    val callback by rememberUpdatedState(onScrollCompactChange)
    val tracker = remember(listState, density) {
        with(density) {
            V3ScrollCompactTracker(
                compactThresholdPx = 36.dp.roundToPx(),
                expandTopPx = 16.dp.roundToPx(),
                deltaThresholdPx = 4.dp.roundToPx(),
            )
        }
    }
    LaunchedEffect(listState, tracker, active, resetKey) {
        tracker.reset()
        if (!active) {
            callback(false)
            return@LaunchedEffect
        }
        var lastReported: Boolean? = null
        snapshotFlow { packScrollPosition(listState.firstVisibleItemIndex, listState.firstVisibleItemScrollOffset) }
            .distinctUntilChanged()
            .collect { packed ->
                val next = tracker.update(unpackScrollIndex(packed), unpackScrollOffset(packed))
                if (next != lastReported) {
                    lastReported = next
                    callback(next)
                }
            }
    }
    DisposableEffect(listState) {
        onDispose { callback(false) }
    }
}

@Composable
internal fun V3GitBranchIcon(color: Color, size: Dp = 11.dp) {
    val iconSize = size
    val currentColor = rememberUpdatedState(color)
    val drawModifier = remember(iconSize) {
        Modifier.size(iconSize).drawWithCache {
            val px = iconSize.toPx()
            val stroke = Stroke(width = px * 0.14f, cap = StrokeCap.Round, join = StrokeJoin.Round)
            val u = px / 24f
            val lineStart = Offset(6f * u, 3f * u)
            val lineEnd = Offset(6f * u, 15f * u)
            val circleRadius = 3f * u
            val topCircleCenter = Offset(18f * u, 6f * u)
            val bottomCircleCenter = Offset(6f * u, 18f * u)
            val curve = Path().apply {
                moveTo(18f * u, 9f * u)
                quadraticTo(18f * u, 18f * u, 9f * u, 18f * u)
            }
            onDrawBehind {
                val ink = currentColor.value
                drawLine(ink, lineStart, lineEnd, stroke.width, StrokeCap.Round)
                drawCircle(ink, circleRadius, topCircleCenter, style = stroke)
                drawCircle(ink, circleRadius, bottomCircleCenter, style = stroke)
                drawPath(curve, ink, style = stroke)
            }
        }
    }
    Spacer(drawModifier)
}

@Composable
internal fun V3LockIcon(color: Color, size: Dp = 15.dp) {
    val iconSize = size
    val currentColor = rememberUpdatedState(color)
    val drawModifier = remember(iconSize) {
        Modifier.size(iconSize).drawWithCache {
            val u = iconSize.toPx() / 24f
            val stroke = Stroke(width = 2f * u, cap = StrokeCap.Round, join = StrokeJoin.Round)
            val bodyTopLeft = Offset(3f * u, 11f * u)
            val bodySize = Size(18f * u, 11f * u)
            val bodyRadius = CornerRadius(2.5f * u, 2.5f * u)
            val shackle = Path().apply {
                moveTo(7f * u, 11f * u)
                lineTo(7f * u, 7f * u)
                arcTo(Rect(7f * u, 2f * u, 17f * u, 12f * u), 180f, 180f, false)
                lineTo(17f * u, 11f * u)
            }
            onDrawBehind {
                val ink = currentColor.value
                drawRoundRect(
                    color = ink,
                    topLeft = bodyTopLeft,
                    size = bodySize,
                    cornerRadius = bodyRadius,
                    style = stroke,
                )
                drawPath(shackle, ink, style = stroke)
            }
        }
    }
    Spacer(drawModifier)
}

@Composable
internal fun V3CheckIcon(color: Color, size: Dp = 14.dp) {
    val iconSize = size
    val currentColor = rememberUpdatedState(color)
    val drawModifier = remember(iconSize) {
        Modifier.size(iconSize).drawWithCache {
            val u = iconSize.toPx() / 24f
            val stroke = Stroke(width = 2.4f * u, cap = StrokeCap.Round, join = StrokeJoin.Round)
            val check = Path().apply {
                moveTo(20f * u, 6f * u)
                lineTo(9.5f * u, 17f * u)
                lineTo(4f * u, 11.5f * u)
            }
            onDrawBehind {
                drawPath(check, currentColor.value, style = stroke)
            }
        }
    }
    Spacer(drawModifier)
}
