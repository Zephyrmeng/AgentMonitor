package dev.agentmonitor

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.SpringSpec
import androidx.compose.animation.core.VectorConverter
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.core.spring
import androidx.compose.animation.expandHorizontally
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkHorizontally
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.snapshots.Snapshot
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.lerp
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.layout.MultiMeasureLayout
import androidx.compose.ui.layout.Placeable
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.semantics.text
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.font.lerp
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.constrainHeight
import androidx.compose.ui.unit.constrainWidth
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.offset
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.roundToInt

internal fun <T> capsuleRows(choices: List<T>, twoColumns: Boolean): List<List<T>> = when {
    !twoColumns -> listOf(choices)
    choices.size == 4 -> choices.chunked(2)
    choices.size == 5 -> listOf(choices.subList(0, 3), choices.subList(3, 5))
    choices.size > 3 -> choices.chunked(3)
    else -> listOf(choices)
}

internal fun capsuleLabelLines(lines: List<String>): String {
    val last = lines.lastOrNull()?.trimEnd().orEmpty()
    val previous = lines.getOrNull(lines.lastIndex - 1)
    val balanced = if (previous != null && !previous.endsWith('\n') && last.codePointCount(0, last.length) == 1) {
        val tail = previous + last
        val midpoint = tail.offsetByCodePoints(0, (tail.codePointCount(0, tail.length) + 1) / 2)
        lines.dropLast(2) + tail.substring(0, midpoint) + tail.substring(midpoint).trimStart()
    } else lines
    return balanced.joinToString("\n") { it.trimEnd() }
}

internal fun claimsTabSwipe(dx: Float, dy: Float, touchSlop: Float): Boolean =
    abs(dx) > touchSlop && abs(dx) > 1.5f * abs(dy)

internal fun adjacentTabOnRelease(
    current: Int, count: Int, dx: Float, slotWidth: Float, minimumDistance: Float, rtl: Boolean,
): Int? {
    if (abs(dx) < maxOf(minimumDistance, slotWidth * .28f)) return null
    val forward = if (rtl) dx > 0 else dx < 0
    val next = current + if (forward) 1 else -1
    return next.takeIf { it in 0 until count }
}

internal class CapsuleMotion<T>(
    private val scope: CoroutineScope,
    private val springSpec: SpringSpec<Rect> = spring(dampingRatio = .86f, stiffness = 560f),
) {
    private var bounds by mutableStateOf(emptyMap<T, Rect>())
    private var selectedKey: T? = null
    private var target by mutableStateOf<Rect?>(null)
    private var animation by mutableStateOf<Animatable<Rect, *>?>(null)
    private var job: Job? = null

    val rectangle: Rect? get() = animation?.value ?: target

    fun proximity(key: T, isSelected: Boolean = false): Float {
        val slot = bounds[key]
        val slider = rectangle
        if (slot == null || slider == null) return if (isSelected) 1f else 0f
        if (slot.isEmpty || slider.isEmpty) return 0f
        val delta = slider.center - slot.center
        val dx = 2f * delta.x / (slot.width + slider.width)
        val dy = 2f * delta.y / (slot.height + slider.height)
        return (1f - hypot(dx, dy)).coerceIn(0f, 1f)
    }

    fun update(bounds: Map<T, Rect>, selectedKey: T, reduceMotion: Boolean) {
        val destination = bounds[selectedKey]?.takeUnless { it.isEmpty }
        if (bounds != this.bounds || reduceMotion || destination == null) {
            cancelAnimation()
        } else if (selectedKey != this.selectedKey && target != null) {
            val start = checkNotNull(rectangle)
            cancelAnimation()
            if (start != destination) {
                val travel = Animatable(start, Rect.VectorConverter)
                animation = travel
                job = scope.launch { travel.animateTo(destination, springSpec) }
            }
        }
        this.bounds = bounds
        this.selectedKey = selectedKey
        target = destination
    }

    fun cancelAnimation() {
        job?.cancel()
        job = null
        animation = null
    }
}

private data class MeasuredSlot(val content: Placeable, val x: Int, val rowTop: Int, val rowHeight: Int)

@Composable
internal fun <T> SharedCapsuleTrack(
    choices: List<T>, selected: T, label: (T) -> String, onSelect: (T) -> Unit,
    modifier: Modifier = Modifier, twoColumns: Boolean = false,
    enabled: (T) -> Boolean = { true }, role: Role = Role.RadioButton,
    inset: Dp = 4.dp, gap: Dp = 2.dp, trackColor: Color = Color.Transparent,
    description: (T) -> String? = { null },
    indicator: (@Composable (Shape, Boolean) -> Unit)? = null, badge: (@Composable (T) -> Unit)? = null,
    compact: Boolean = false,
    icon: (@Composable (T, Color) -> Unit)? = null,
    selectionSpec: SpringSpec<Rect> = AgentMotionSprings.selection(),
) {
    val rows = remember(choices, twoColumns) { capsuleRows(choices, twoColumns) }
    val trackShape = if (rows.size > 1) SoftGlassShapes.card else SoftGlassShapes.capsule
    val slotShape = if (rows.size > 1) SoftGlassShapes.control else SoftGlassShapes.capsule
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val scope = rememberCoroutineScope()
    val density = LocalDensity.current
    val direction = LocalLayoutDirection.current
    val motion = remember(density.density, density.fontScale, direction, selectionSpec) { CapsuleMotion<T>(scope, selectionSpec) }
    val interactions = remember(choices) { choices.associateWith { MutableInteractionSource() } }
    DisposableEffect(motion) { onDispose { motion.cancelAnimation() } }
    // A flat row takes at most two measurements per slot: natural height, then its taller sibling's height.
    @Suppress("DEPRECATION")
    MultiMeasureLayout(
        modifier = modifier.fillMaxWidth().clip(trackShape).background(trackColor).selectableGroup(),
        content = {
            CapsuleSliderHost(
                motion = motion,
                slotShape = slotShape,
                indicator = indicator,
                selectedInteraction = interactions[selected],
            )
            for (choice in choices) key(choice) {
                CapsuleSlot(
                    label(choice), choice == selected, enabled(choice), role, description(choice), reduceMotion = reduceMotion,
                    interaction = interactions.getValue(choice),
                    shape = slotShape, proximity = { motion.proximity(choice, choice == selected) },
                    onSelect = { onSelect(choice) },
                    compact = compact,
                    icon = icon?.let { render -> { tint -> render(choice, tint) } },
                    badge = { badge?.invoke(choice) },
                )
            }
        },
    ) { measurables, constraints ->
        val padding = inset.roundToPx()
        val spacing = gap.roundToPx()
        val inner = constraints.offset(-2 * padding, -2 * padding)
        val slots = ArrayList<MeasuredSlot>(choices.size)
        var contentWidth = 0
        var rowTop = 0
        for ((rowIndex, row) in rows.withIndex()) {
            if (row.isEmpty()) continue
            if (rowIndex > 0) rowTop += spacing
            val rowGap = if (inner.hasBoundedWidth && row.size > 1) minOf(spacing, inner.maxWidth / (row.size - 1))
            else spacing
            val slotSpace = if (inner.hasBoundedWidth) inner.maxWidth - (row.size - 1) * rowGap else 0
            val maxHeight = if (inner.hasBoundedHeight) (inner.maxHeight - rowTop).coerceAtLeast(0) else Constraints.Infinity
            val rowSlots = ArrayList<Placeable>(row.size)
            val firstSlot = 1 + slots.size
            for (column in row.indices) {
                val width = slotSpace / row.size + if (column < slotSpace % row.size) 1 else 0
                val slotConstraints = if (inner.hasBoundedWidth) Constraints(width, width, maxHeight = maxHeight)
                else Constraints(maxHeight = maxHeight)
                rowSlots += measurables[firstSlot + column].measure(slotConstraints)
            }
            var rowHeight = 0
            for (placeable in rowSlots) {
                if (placeable.height > rowHeight) rowHeight = placeable.height
            }
            var x = padding
            for (column in rowSlots.indices) {
                val natural = rowSlots[column]
                val slot = if (natural.height == rowHeight) natural else
                    measurables[firstSlot + column].measure(Constraints.fixed(natural.width, rowHeight))
                slots += MeasuredSlot(slot, x, padding + rowTop, rowHeight)
                x += slot.width + rowGap
            }
            contentWidth = maxOf(contentWidth, x - padding - rowGap)
            rowTop += rowHeight
        }
        val width = constraints.constrainWidth(contentWidth + 2 * padding)
        val height = constraints.constrainHeight(rowTop + 2 * padding)
        val bounds = LinkedHashMap<T, Rect>(choices.size)
        for (index in choices.indices) {
            val slot = slots[index]
            val slotWidth = slot.content.width
            val left = if (layoutDirection == LayoutDirection.Rtl) width - slot.x - slotWidth else slot.x
            bounds[choices[index]] = Rect(
                left.toFloat(), slot.rowTop.toFloat(),
                (left + slotWidth).toFloat(), (slot.rowTop + slot.rowHeight).toFloat(),
            )
        }
        // Update motion outside read observation so slider spring ticks only relayout CapsuleSliderHost, not slots.
        Snapshot.withoutReadObservation {
            motion.update(bounds, selected, reduceMotion)
        }
        val sliderHost = measurables[0].measure(Constraints.fixed(width, height))
        layout(width, height) {
            sliderHost.place(0, 0)
            for (index in slots.indices) {
                val slot = slots[index]
                slot.content.placeRelative(slot.x, slot.rowTop)
            }
        }
    }
}

@Composable
private fun <T> CapsuleSliderHost(
    motion: CapsuleMotion<T>,
    slotShape: Shape,
    indicator: (@Composable (Shape, Boolean) -> Unit)?,
    selectedInteraction: MutableInteractionSource?,
) {
    Layout(
        content = {
            Box(propagateMinConstraints = true) {
                if (indicator == null) CapsuleSlider(slotShape)
                else indicator(slotShape, selectedInteraction?.collectIsPressedAsState()?.value == true)
            }
        },
    ) { measurables, constraints ->
        val rect = motion.rectangle
        if (rect == null || rect.isEmpty) {
            layout(constraints.maxWidth, constraints.maxHeight) {}
        } else {
            val sliderWidth = rect.width.roundToInt().coerceAtLeast(0)
            val sliderHeight = rect.height.roundToInt().coerceAtLeast(0)
            val placeable = measurables[0].measure(Constraints.fixed(sliderWidth, sliderHeight))
            layout(constraints.maxWidth, constraints.maxHeight) {
                placeable.place(rect.left.roundToInt(), rect.top.roundToInt())
            }
        }
    }
}

internal fun capsuleFill(dark: Boolean, tinted: Boolean): Color {
    val fill = if (dark) Color(0xCA354965) else Color(0xFAF9FBFF)
    return if (tinted) fill else fill.copy(alpha = 1f)
}

@Composable
private fun CapsuleSlider(shape: Shape) {
    val colors = LocalSoftGlassColors.current
    val tinted = LocalResolvedEffect.current.useLightSurfaceTint
    val dark = colors == darkColors
    val fill = capsuleFill(dark, tinted)
    val base = Modifier.background(fill, shape)
    val surface = if (tinted) {
        val rim = remember(dark) {
            Brush.verticalGradient(0f to Color.White.copy(alpha = if (dark) .55f else 1f),
                .5f to Color.Transparent, 1f to Color.Transparent)
        }
        Modifier.shadow(if (dark) 0.dp else 1.dp, shape).then(base).border(1.dp, rim, shape)
    } else {
        base.border(1.dp, colors.lowFxBorder, shape)
    }
    Spacer(surface)
}

@Composable
private fun CapsuleSlot(
    label: String, selected: Boolean, enabled: Boolean, role: Role, description: String?,
    interaction: MutableInteractionSource, reduceMotion: Boolean, shape: Shape, proximity: () -> Float,
    onSelect: () -> Unit, compact: Boolean = false, icon: (@Composable (Color) -> Unit)? = null,
    badge: @Composable () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val pressed by interaction.collectIsPressedAsState()
    val focused by interaction.collectIsFocusedAsState()
    val scaleState = animateFloatAsState(
        targetValue = if (pressed && enabled && !reduceMotion) AgentMotionSprings.SCALE_PRESS else 1f,
        animationSpec = if (reduceMotion) snap() else AgentMotionSprings.press(),
        label = "胶囊按压",
    )
    val hideLabel = compact && icon != null
    Box(
        Modifier.heightIn(min = 48.dp)
            .then(if (focused) Modifier.border(1.dp, colors.accentPrimary, shape) else Modifier)
            .selectable(selected, interactionSource = interaction, indication = null, enabled = enabled, role = role,
                onClick = onSelect)
            .semantics {
                if (hideLabel) contentDescription = label
                if (description != null) stateDescription = description
            }
            .padding(horizontal = 4.dp, vertical = 6.dp),
        contentAlignment = Alignment.Center,
    ) {
        Row(
            Modifier.graphicsLayer {
                val currentScale = if (reduceMotion) 1f else scaleState.value
                scaleX = currentScale
                scaleY = currentScale
            },
            horizontalArrangement = Arrangement.Center,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val style = MaterialTheme.typography.labelLarge
            if (icon != null) {
                CapsuleProximityIcon(enabled = enabled, colors = colors, proximity = proximity, icon = icon)
                AnimatedVisibility(
                    visible = !compact,
                    modifier = Modifier.weight(1f, fill = false),
                    enter = if (reduceMotion) EnterTransition.None else {
                        expandHorizontally(AgentMotionSprings.disclosureSpec(), expandFrom = Alignment.Start) +
                            fadeIn(AgentMotionSprings.swapSpec())
                    },
                    exit = if (reduceMotion) ExitTransition.None else {
                        shrinkHorizontally(AgentMotionSprings.disclosureSpec(), shrinkTowards = Alignment.Start) +
                            fadeOut(AgentMotionSprings.swapSpec())
                    },
                ) {
                    CapsuleProximityCompactLabel(
                        label = label,
                        enabled = enabled,
                        colors = colors,
                        style = style,
                        proximity = proximity,
                    )
                }
            } else {
                val measurer = rememberTextMeasurer()
                BoxWithConstraints(Modifier.weight(1f, fill = false)) {
                    // Reserve the heaviest label's line breaks at large font scales throughout the spring.
                    val width = constraints.maxWidth
                    val wrapped = remember(label, style, width, measurer) {
                        val lines = measurer.measure(label, style.copy(fontWeight = FontWeight.SemiBold),
                            constraints = Constraints(maxWidth = width))
                        capsuleLabelLines(List(lines.lineCount) { line ->
                            label.substring(lines.getLineStart(line), lines.getLineEnd(line))
                        })
                    }
                    CapsuleProximityWrappedLabel(
                        wrapped = wrapped,
                        label = label,
                        enabled = enabled,
                        colors = colors,
                        style = style,
                        proximity = proximity,
                    )
                }
            }
            badge()
        }
    }
}

@Composable
private fun CapsuleProximityIcon(
    enabled: Boolean,
    colors: SoftGlassColors,
    proximity: () -> Float,
    icon: @Composable (Color) -> Unit,
) {
    val iconColor = if (enabled) lerp(colors.textSecondary, colors.accentPrimary, proximity()) else colors.textTertiary
    icon(iconColor)
}

@Composable
private fun CapsuleProximityCompactLabel(
    label: String,
    enabled: Boolean,
    colors: SoftGlassColors,
    style: TextStyle,
    proximity: () -> Float,
) {
    val weight = proximity()
    val labelColor = if (enabled) lerp(colors.textSecondary, colors.textPrimary, weight) else colors.textTertiary
    val labelWeight = lerp(FontWeight.Normal, FontWeight.SemiBold, weight)
    Text(
        label,
        Modifier.padding(start = 5.dp).clearAndSetSemantics { text = AnnotatedString(label) },
        style = style,
        maxLines = 1,
        softWrap = false,
        overflow = TextOverflow.Ellipsis,
        color = labelColor,
        fontWeight = labelWeight,
    )
}

@Composable
private fun CapsuleProximityWrappedLabel(
    wrapped: String,
    label: String,
    enabled: Boolean,
    colors: SoftGlassColors,
    style: TextStyle,
    proximity: () -> Float,
) {
    val weight = proximity()
    val labelColor = if (enabled) lerp(colors.textSecondary, colors.textPrimary, weight) else colors.textTertiary
    val labelWeight = lerp(FontWeight.Normal, FontWeight.SemiBold, weight)
    Text(
        wrapped,
        Modifier.clearAndSetSemantics { text = AnnotatedString(label) },
        style = style,
        textAlign = TextAlign.Center,
        softWrap = false,
        color = labelColor,
        fontWeight = labelWeight,
    )
}
