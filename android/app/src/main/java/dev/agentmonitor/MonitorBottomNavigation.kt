package dev.agentmonitor

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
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
import androidx.compose.ui.graphics.drawOutline
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.LayoutCoordinates
import androidx.compose.ui.layout.findRootCoordinates
import androidx.compose.ui.layout.layout
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.onPlaced
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.constrainWidth
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.toSize
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.cos
import kotlin.math.sin
import top.yukonga.miuix.kmp.blur.LayerBackdrop
import top.yukonga.miuix.kmp.glass.GlassNavigationBarDefaults

internal enum class Tab(val label: String) {
    OVERVIEW("总览"), ATTENTION("关注"), SETTINGS("设置"),
}

internal fun resolveNavIndicatorColor(
    dark: Boolean,
    pressed: Boolean,
    running: Color,
    darkDefault: Color,
    darkPressed: Color,
): Color = when {
    dark && pressed -> darkPressed
    dark -> darkDefault
    pressed -> running.copy(alpha = .16f)
    else -> running.copy(alpha = .09f)
}

internal fun resolveBottomNavWidthDp(
    availableWidthDp: Float,
    compact: Boolean,
    hasAttentionBadge: Boolean,
    fontScale: Float = 1f,
): Float {
    val safeAvailable = availableWidthDp.coerceAtLeast(0f)
    if (!compact) return safeAvailable
    val base = if (hasAttentionBadge) 228f else 204f
    val extraScale = (fontScale - 1f).coerceAtLeast(0f) * if (hasAttentionBadge) 48f else 20f
    return (base + extraScale).coerceAtMost(safeAvailable)
}

private class CoordinatesRef(var value: LayoutCoordinates? = null)
private class ReportedHeightRef(var value: Int = 0)

@Composable
internal fun MonitorBottomNavigation(
    backdrop: LayerBackdrop?,
    dark: Boolean,
    tab: String,
    queue: AttentionQueue,
    navBottom: Dp,
    enabled: Boolean,
    onHeight: (Int) -> Unit,
    onSelect: (Tab) -> Unit,
    compact: Boolean = false,
) {
    val colors = LocalSoftGlassColors.current
    val effect = LocalResolvedEffect.current
    val reduceMotion = effect.reduceMotion
    val tint = effect.useLightSurfaceTint
    val outer = remember { CoordinatesRef() }
    val panelState = remember { mutableStateOf(Rect.Zero) }
    val sceneState = remember { mutableStateOf(Rect.Zero) }
    val reportedHeight = remember { ReportedHeightRef() }
    val arcMaskModifier = remember(colors, tint) {
        Modifier.navigationArcMask(colors, tint, { sceneState.value }, { panelState.value })
    }

    Box(
        Modifier.fillMaxWidth()
            .onPlaced { outer.value = it }
            .onGloballyPositioned { local ->
                val root = local.findRootCoordinates()
                val nextScene = Rect(local.localPositionOf(root, Offset.Zero), root.size.toSize())
                if (nextScene != sceneState.value) sceneState.value = nextScene
            }
            .then(arcMaskModifier),
        contentAlignment = Alignment.BottomCenter,
    ) {
        BoxWithConstraints(
            Modifier.fillMaxWidth()
                .windowInsetsPadding(WindowInsets.safeDrawing.only(WindowInsetsSides.Horizontal))
                .padding(start = SoftGlassSpacing.screenHorizontal, end = SoftGlassSpacing.screenHorizontal, bottom = navBottom),
            contentAlignment = Alignment.BottomCenter,
        ) {
            val fontScale = LocalDensity.current.fontScale
            val targetWidth = resolveBottomNavWidthDp(
                availableWidthDp = maxWidth.value,
                compact = compact,
                hasAttentionBadge = queue.badgeText != null,
                fontScale = fontScale,
            ).dp
            val animatedWidthState = animateDpAsState(
                targetValue = targetWidth,
                animationSpec = if (reduceMotion) snap() else AgentMotionSprings.disclosureSpec(),
                label = "底栏紧凑宽度",
            )
            FloatingGlassPanel(
                backdrop, dark, navigationRadius,
                Modifier.layout { measurable, constraints ->
                    val widthPx = constraints.constrainWidth(animatedWidthState.value.roundToPx())
                    val placeable = measurable.measure(constraints.copy(minWidth = widthPx, maxWidth = widthPx))
                    layout(placeable.width, placeable.height) {
                        placeable.placeRelative(0, 0)
                    }
                }
                    .onPlaced { inner ->
                        outer.value?.takeIf { it.isAttached }?.let { host ->
                            val nextPanel = host.localBoundingBoxOf(inner, clipBounds = false)
                            if (nextPanel != panelState.value) panelState.value = nextPanel
                        }
                    }
                    .onSizeChanged { size ->
                        if ((!compact || reportedHeight.value == 0) && size.height != reportedHeight.value) {
                            reportedHeight.value = size.height
                            onHeight(size.height)
                        }
                    },
                navigationBar = true,
            ) {
                val selected = Tab.entries.firstOrNull { it.name == tab } ?: Tab.OVERVIEW
                val select by rememberUpdatedState(onSelect)
                val rtl = LocalLayoutDirection.current == LayoutDirection.Rtl
                val inset = 4.dp
                val gap = 4.dp
                val swipe = if (!enabled) Modifier else Modifier.pointerInput(selected, rtl) {
                    val count = Tab.entries.size
                    awaitEachGesture {
                        val down = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
                        val slotWidth = (size.width - 2 * inset.roundToPx() - (count - 1) * gap.roundToPx()) / count.toFloat()
                        var claimed = false
                        var yielded = false
                        do {
                            // Intercept before selectable sees the up, including a release over the original slot.
                            val event = awaitPointerEvent(PointerEventPass.Initial)
                            val change = event.changes.firstOrNull { it.id == down.id } ?: break
                            if (change.isConsumed || event.changes.size != 1) break
                            val delta = change.position - down.position
                            if (!claimed && !yielded) {
                                claimed = claimsTabSwipe(delta.x, delta.y, viewConfiguration.touchSlop)
                                yielded = !claimed && abs(delta.y) > viewConfiguration.touchSlop
                            }
                            if (claimed) {
                                change.consume()
                                if (!change.pressed) {
                                    adjacentTabOnRelease(selected.ordinal, count, delta.x, slotWidth, 32.dp.toPx(), rtl)
                                        ?.let { select(Tab.entries[it]) }
                                }
                            } else if (yielded && !change.pressed) {
                                // An unclaimed vertical drag passes through without becoming a slot tap on release.
                                change.consume()
                            }
                        } while (change.pressed)
                    }
                }
                SharedCapsuleTrack(
                    Tab.entries, selected, Tab::label, onSelect, modifier = swipe, enabled = { enabled },
                    role = Role.Tab, inset = inset, gap = gap,
                    indicator = if (backdrop == null) null else { shape, pressed ->
                        val target = resolveNavIndicatorColor(
                            dark = dark,
                            pressed = pressed,
                            running = colors.running,
                            darkDefault = GlassNavigationBarDefaults.indicatorColor(),
                            darkPressed = GlassNavigationBarDefaults.indicatorPressedColor(),
                        )
                        val colorState = if (reduceMotion) null else animateColorAsState(target, label = "底栏选中态")
                        val fallbackColor = rememberUpdatedState(target)
                        val indicatorModifier = remember(shape, colorState) {
                            Modifier.drawWithCache {
                                val outline = shape.createOutline(size, layoutDirection, this)
                                onDrawBehind {
                                    drawOutline(outline, color = colorState?.value ?: fallbackColor.value)
                                }
                            }
                        }
                        Spacer(indicatorModifier)
                    },
                    description = { if (it == Tab.ATTENTION) queue.accessibilitySummary() else null },
                    compact = compact,
                    icon = { item, iconTint -> TabNavIcon(item, iconTint) },
                    badge = { item ->
                        if (item == Tab.ATTENTION) {
                            AttentionNavBadge(queue = queue, reduceMotion = reduceMotion)
                        }
                    },
                )
            }
        }
    }
}

@Composable
private fun AttentionNavBadge(queue: AttentionQueue, reduceMotion: Boolean) {
    val colors = LocalSoftGlassColors.current
    var renderedText by remember { mutableStateOf(queue.badgeText) }
    var renderedFailure by remember { mutableStateOf(queue.hasFailure) }
    if (queue.badgeText != null) {
        renderedText = queue.badgeText
        renderedFailure = queue.hasFailure
    }
    AnimatedVisibility(
        visible = queue.badgeText != null,
        enter = if (reduceMotion) EnterTransition.None else {
            scaleIn(initialScale = 0.6f, animationSpec = AgentMotionSprings.pop()) +
                fadeIn(animationSpec = AgentMotionSprings.swapSpec())
        },
        exit = if (reduceMotion) ExitTransition.None else {
            scaleOut(targetScale = 0.6f, animationSpec = AgentMotionSprings.swapSpec()) +
                fadeOut(animationSpec = AgentMotionSprings.swapSpec())
        },
    ) {
        val text = renderedText ?: return@AnimatedVisibility
        val (ink, fill) = if (renderedFailure) colors.failed to colors.failedSoft
        else colors.attention to colors.attentionSoft
        Text(
            text = text,
            modifier = Modifier.padding(start = 4.dp)
                .clearAndSetSemantics {}
                .background(fill, SoftGlassShapes.capsule)
                .padding(horizontal = 6.dp, vertical = 2.dp),
            color = ink,
            style = tabularStyle(MaterialTheme.typography.labelMedium),
            maxLines = 1,
            softWrap = false,
        )
    }
}

@Composable
private fun TabNavIcon(tab: Tab, color: Color) {
    val currentColor = rememberUpdatedState(color)
    val drawModifier = remember(tab) {
        Modifier.size(18.dp).drawWithCache {
            val stroke = Stroke(width = 1.65.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
            val u = size.width / 24f
            when (tab) {
                Tab.OVERVIEW -> {
                    val r = CornerRadius(2.2f * u, 2.2f * u)
                    val topLeft1 = Offset(3f * u, 3f * u)
                    val size1 = Size(7.2f * u, 9.2f * u)
                    val topLeft2 = Offset(13.8f * u, 3f * u)
                    val size2 = Size(7.2f * u, 5.4f * u)
                    val topLeft3 = Offset(13.8f * u, 11.8f * u)
                    val size3 = Size(7.2f * u, 9.2f * u)
                    val topLeft4 = Offset(3f * u, 15.6f * u)
                    val size4 = Size(7.2f * u, 5.4f * u)
                    onDrawBehind {
                        val ink = currentColor.value
                        drawRoundRect(ink, topLeft1, size1, r, style = stroke)
                        drawRoundRect(ink, topLeft2, size2, r, style = stroke)
                        drawRoundRect(ink, topLeft3, size3, r, style = stroke)
                        drawRoundRect(ink, topLeft4, size4, r, style = stroke)
                    }
                }
                Tab.ATTENTION -> {
                    val bell = Path().apply {
                        moveTo(6.2f * u, 9.2f * u)
                        cubicTo(6.2f * u, 5.6f * u, 8.8f * u, 3.2f * u, 12f * u, 3.2f * u)
                        cubicTo(15.2f * u, 3.2f * u, 17.8f * u, 5.6f * u, 17.8f * u, 9.2f * u)
                        cubicTo(17.8f * u, 13.8f * u, 19.6f * u, 16.2f * u, 20.4f * u, 17.2f * u)
                        lineTo(3.6f * u, 17.2f * u)
                        cubicTo(4.4f * u, 16.2f * u, 6.2f * u, 13.8f * u, 6.2f * u, 9.2f * u)
                        close()
                    }
                    val clapper = Path().apply {
                        moveTo(9.8f * u, 20.1f * u)
                        quadraticTo(12f * u, 22f * u, 14.2f * u, 20.1f * u)
                    }
                    onDrawBehind {
                        val ink = currentColor.value
                        drawPath(bell, ink, style = stroke)
                        drawPath(clapper, ink, style = stroke)
                    }
                }
                Tab.SETTINGS -> {
                    val center = Offset(12f * u, 12f * u)
                    val innerR = 3.2f * u
                    val outerR = 7.0f * u
                    val starts = Array(8) { i ->
                        val rad = (i * 45.0) * PI / 180.0
                        Offset(center.x + 7.2f * u * cos(rad).toFloat(), center.y + 7.2f * u * sin(rad).toFloat())
                    }
                    val ends = Array(8) { i ->
                        val rad = (i * 45.0) * PI / 180.0
                        Offset(center.x + 9.4f * u * cos(rad).toFloat(), center.y + 9.4f * u * sin(rad).toFloat())
                    }
                    onDrawBehind {
                        val ink = currentColor.value
                        drawCircle(ink, radius = innerR, center = center, style = stroke)
                        drawCircle(ink, radius = outerR, center = center, style = stroke)
                        for (i in 0 until 8) {
                            drawLine(
                                color = ink,
                                start = starts[i],
                                end = ends[i],
                                strokeWidth = stroke.width,
                                cap = StrokeCap.Round,
                            )
                        }
                    }
                }
            }
        }
    }
    Spacer(drawModifier)
}
