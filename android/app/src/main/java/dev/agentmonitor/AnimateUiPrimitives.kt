package dev.agentmonitor

import android.content.ClipData
import android.content.ClipboardManager
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.SizeTransform
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.semantics.text
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.distinctUntilChanged

internal const val COPY_FEEDBACK_DURATION_MS: Long = 1600L

private val CopyButtonShape = RoundedCornerShape(8.dp)

internal fun packScrollPosition(index: Int, offset: Int): Long =
    (index.toLong() shl 32) or (offset.toLong() and 0xffffffffL)

internal fun unpackScrollIndex(packed: Long): Int = (packed ushr 32).toInt()

internal fun unpackScrollOffset(packed: Long): Int = packed.toInt()

internal data class SlidingDigitSlot(val placeFromRight: Int, val char: Char)

internal data class CompactScrollTrackerState(val compact: Boolean = false, val anchorIndex: Int = 0, val anchorOffset: Int = 0)

private class IntHolder(var value: Int)

internal fun slidingDigitDirection(previous: Int, target: Int): Int = when {
    target > previous -> 1
    target < previous -> -1
    else -> 0
}

internal fun slidingDigitSlots(value: Int): List<SlidingDigitSlot> {
    val text = value.toString()
    val negative = text.startsWith('-')
    val digits = if (negative) text.substring(1) else text
    val result = ArrayList<SlidingDigitSlot>(text.length)
    if (negative) result += SlidingDigitSlot(placeFromRight = -1, char = '-')
    val last = digits.lastIndex
    for (index in digits.indices) {
        result += SlidingDigitSlot(placeFromRight = last - index, char = digits[index])
    }
    return result
}

internal fun stepCompactScrollTracker(
    state: CompactScrollTrackerState,
    firstVisibleItemIndex: Int,
    firstVisibleItemScrollOffset: Int,
    minExpandOffsetPx: Int = 16,
    minCompactOffsetPx: Int = 36,
    hysteresisPx: Int = 8,
): CompactScrollTrackerState {
    if (firstVisibleItemIndex == 0 && firstVisibleItemScrollOffset <= minExpandOffsetPx) {
        return CompactScrollTrackerState(false, firstVisibleItemIndex, firstVisibleItemScrollOffset)
    }
    if (firstVisibleItemIndex != state.anchorIndex) {
        return CompactScrollTrackerState(firstVisibleItemIndex > state.anchorIndex, firstVisibleItemIndex, firstVisibleItemScrollOffset)
    }
    val delta = firstVisibleItemScrollOffset - state.anchorOffset
    return if (!state.compact) {
        when {
            delta < 0 -> state.copy(anchorOffset = firstVisibleItemScrollOffset)
            delta >= hysteresisPx && (firstVisibleItemIndex > 0 || firstVisibleItemScrollOffset > minCompactOffsetPx) ->
                CompactScrollTrackerState(true, firstVisibleItemIndex, firstVisibleItemScrollOffset)
            else -> state
        }
    } else {
        when {
            delta > 0 -> state.copy(anchorOffset = firstVisibleItemScrollOffset)
            delta <= -hysteresisPx -> CompactScrollTrackerState(false, firstVisibleItemIndex, firstVisibleItemScrollOffset)
            else -> state
        }
    }
}

internal fun nextCompactScrollState(
    currentlyCompact: Boolean, firstVisibleItemIndex: Int, firstVisibleItemScrollOffset: Int,
    previousIndex: Int, previousOffset: Int,
    minExpandOffsetPx: Int = 16, minCompactOffsetPx: Int = 36, hysteresisPx: Int = 8,
): Boolean = stepCompactScrollTracker(
    CompactScrollTrackerState(currentlyCompact, previousIndex, previousOffset),
    firstVisibleItemIndex, firstVisibleItemScrollOffset, minExpandOffsetPx, minCompactOffsetPx, hysteresisPx,
).compact

@Composable
internal fun rememberCompactNavOnScroll(listState: LazyListState, resetKey: Any? = Unit): Boolean {
    var compact by remember(resetKey) { mutableStateOf(false) }
    LaunchedEffect(listState, resetKey) {
        var tracker = CompactScrollTrackerState(false, listState.firstVisibleItemIndex, listState.firstVisibleItemScrollOffset)
        compact = false
        snapshotFlow { packScrollPosition(listState.firstVisibleItemIndex, listState.firstVisibleItemScrollOffset) }
            .distinctUntilChanged()
            .collect { packed ->
                tracker = stepCompactScrollTracker(tracker, unpackScrollIndex(packed), unpackScrollOffset(packed))
                compact = tracker.compact
            }
    }
    return compact
}

@Composable
internal fun SlidingNumber(
    value: Int,
    style: TextStyle,
    color: Color,
    reducedMotion: Boolean = false,
    modifier: Modifier = Modifier,
) {
    val effectiveReduced = reducedMotion || LocalResolvedEffect.current.reduceMotion
    val numericStyle = remember(style) { tabularStyle(style) }
    val rendered = value.toString()
    if (effectiveReduced) {
        Text(rendered, modifier = modifier, color = color, style = numericStyle, maxLines = 1, softWrap = false)
        return
    }
    val previousRef = remember { IntHolder(value) }
    val direction = slidingDigitDirection(previousRef.value, value)
    SideEffect { previousRef.value = value }
    val slots = remember(value) { slidingDigitSlots(value) }
    Row(
        modifier = modifier.clearAndSetSemantics { text = AnnotatedString(rendered) },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        for (slot in slots) {
            key(slot.placeFromRight) {
                AnimatedContent(
                    targetState = slot.char,
                    transitionSpec = {
                        if (targetState == initialState) {
                            EnterTransition.None togetherWith ExitTransition.None
                        } else {
                            val dir = if (direction >= 0) 1 else -1
                            (slideInVertically(AgentMotionSprings.numberSpec()) { h -> dir * h } +
                                fadeIn(AgentMotionSprings.swapSpec())) togetherWith
                                (slideOutVertically(AgentMotionSprings.numberSpec()) { h -> -dir * h } +
                                    fadeOut(AgentMotionSprings.swapSpec())) using
                                SizeTransform(clip = true)
                        }
                    },
                    label = "数字滚动",
                ) { glyph ->
                    Text(glyph.toString(), color = color, style = numericStyle, maxLines = 1, softWrap = false)
                }
            }
        }
    }
}

@Composable
internal fun AnimateCopyButton(
    textToCopy: String,
    contentDescription: String,
    reducedMotion: Boolean = false,
    modifier: Modifier = Modifier,
    copiedOverride: Boolean? = null,
) {
    val effectiveReduced = reducedMotion || LocalResolvedEffect.current.reduceMotion
    val colors = LocalSoftGlassColors.current
    val context = LocalContext.current
    val interaction = remember { MutableInteractionSource() }
    var internalCopied by remember(textToCopy) { mutableStateOf(false) }
    var copyGeneration by remember(textToCopy) { mutableIntStateOf(0) }
    val copied = copiedOverride ?: internalCopied

    LaunchedEffect(textToCopy, copyGeneration, copiedOverride) {
        if (copiedOverride == null && copyGeneration > 0) {
            delay(COPY_FEEDBACK_DURATION_MS)
            internalCopied = false
        }
    }

    val containerModifier = if (copiedOverride != null) modifier else modifier
        .defaultMinSize(minWidth = 36.dp, minHeight = 36.dp)
        .animatePressScale(AgentMotionSprings.SCALE_PRESS, enabled = true, effectiveReduced, interaction)
        .clickable(interactionSource = interaction, indication = null, role = Role.Button) {
            val manager = context.getSystemService(ClipboardManager::class.java)
            manager?.setPrimaryClip(ClipData.newPlainText(contentDescription, textToCopy))
            internalCopied = true
            copyGeneration += 1
        }
        .semantics {
            this.contentDescription = contentDescription
            if (copied) {
                stateDescription = "已复制"
                liveRegion = LiveRegionMode.Polite
            }
        }

    Box(modifier = containerModifier, contentAlignment = Alignment.Center) {
        Box(
            modifier = Modifier.size(28.dp).background(
                color = if (copied) colors.endedSoft else colors.textPrimary.copy(alpha = 0.055f),
                shape = CopyButtonShape,
            ),
            contentAlignment = Alignment.Center,
        ) {
            AnimatedContent(
                targetState = copied,
                transitionSpec = {
                    if (effectiveReduced) {
                        EnterTransition.None togetherWith ExitTransition.None
                    } else {
                        (scaleIn(AgentMotionSprings.swapSpec(), initialScale = 0.5f) + fadeIn(AgentMotionSprings.swapSpec())) togetherWith
                            (scaleOut(AgentMotionSprings.swapSpec(), targetScale = 0.5f) + fadeOut(AgentMotionSprings.swapSpec()))
                    }
                },
                label = "复制状态切换",
            ) { isCopied ->
                if (isCopied) CopyCheckGlyph(colors.ended) else CopySheetsGlyph(colors.textSecondary)
            }
        }
    }
}

@Composable
internal fun AnimateCollapsible(
    expanded: Boolean,
    reducedMotion: Boolean = false,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    val effectiveReduced = reducedMotion || LocalResolvedEffect.current.reduceMotion
    AnimatedVisibility(
        visible = expanded,
        modifier = if (expanded) modifier else modifier.clearAndSetSemantics {},
        enter = if (effectiveReduced) EnterTransition.None
        else expandVertically(AgentMotionSprings.disclosureSpec(), Alignment.Top) +
            fadeIn(AgentMotionSprings.disclosureSpec()),
        exit = if (effectiveReduced) ExitTransition.None
        else shrinkVertically(AgentMotionSprings.disclosureSpec(), Alignment.Top) +
            fadeOut(AgentMotionSprings.disclosureSpec()),
    ) { content() }
}

@Composable
internal fun Modifier.animatePressScale(
    pressedScale: Float = AgentMotionSprings.SCALE_CHOICE,
    enabled: Boolean = true,
    reducedMotion: Boolean = false,
    interactionSource: MutableInteractionSource,
): Modifier {
    if (reducedMotion || LocalResolvedEffect.current.reduceMotion) return this
    val pressed by interactionSource.collectIsPressedAsState()
    val scaleState = animateFloatAsState(
        targetValue = if (enabled && pressed) pressedScale else 1f,
        animationSpec = AgentMotionSprings.press(),
        label = "按压缩放",
    )
    return graphicsLayer {
        val currentScale = scaleState.value
        scaleX = currentScale
        scaleY = currentScale
    }
}

@Composable
private fun CopySheetsGlyph(color: Color) {
    val currentColor = rememberUpdatedState(color)
    val drawModifier = remember {
        Modifier.size(14.dp).drawWithCache {
            val stroke = Stroke(width = 1.6.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
            val u = size.width / 24f
            val frontTopLeft = Offset(8.5f * u, 8.5f * u)
            val frontSize = Size(12.5f * u, 12.5f * u)
            val frontRadius = CornerRadius(2.2f * u, 2.2f * u)
            val backSheet = Path().apply {
                moveTo(5.5f * u, 15.5f * u)
                lineTo(5f * u, 15.5f * u)
                quadraticTo(3f * u, 15.5f * u, 3f * u, 13.5f * u)
                lineTo(3f * u, 5f * u)
                quadraticTo(3f * u, 3f * u, 5f * u, 3f * u)
                lineTo(13.5f * u, 3f * u)
                quadraticTo(15.5f * u, 3f * u, 15.5f * u, 5f * u)
                lineTo(15.5f * u, 5.5f * u)
            }
            onDrawBehind {
                val ink = currentColor.value
                drawRoundRect(
                    color = ink, topLeft = frontTopLeft, size = frontSize,
                    cornerRadius = frontRadius, style = stroke,
                )
                drawPath(backSheet, color = ink, style = stroke)
            }
        }
    }
    Spacer(drawModifier)
}

@Composable
private fun CopyCheckGlyph(color: Color) {
    val currentColor = rememberUpdatedState(color)
    val drawModifier = remember {
        Modifier.size(14.dp).drawWithCache {
            val stroke = Stroke(width = 2.0.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
            val u = size.width / 24f
            val check = Path().apply {
                moveTo(4.5f * u, 12.5f * u)
                lineTo(9.5f * u, 17.5f * u)
                lineTo(19.5f * u, 6.5f * u)
            }
            onDrawBehind {
                drawPath(check, color = currentColor.value, style = stroke)
            }
        }
    }
    Spacer(drawModifier)
}
