package dev.agentmonitor

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.material3.TextFieldDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ClipOp
import androidx.compose.ui.graphics.addOutline
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.layout
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import top.yukonga.miuix.kmp.basic.Card
import top.yukonga.miuix.kmp.basic.CardDefaults
import top.yukonga.miuix.kmp.blur.LayerBackdrop
import top.yukonga.miuix.kmp.glass.GlassFloatingToolbarDefaults
import top.yukonga.miuix.kmp.glass.glassShadow
import top.yukonga.miuix.kmp.material.GlassShadows
import top.yukonga.miuix.kmp.glass.glassPanel
import top.yukonga.miuix.kmp.material.GlassColorBlendMode
import top.yukonga.miuix.kmp.material.GlassColorLayer
import top.yukonga.miuix.kmp.material.GlassDefaults
import top.yukonga.miuix.kmp.material.GlassMaterial
import top.yukonga.miuix.kmp.material.GlassMaterials
import top.yukonga.miuix.kmp.material.GlassShape
import top.yukonga.miuix.kmp.material.GlassStyle
import top.yukonga.miuix.kmp.squircle.squircleBorder

private const val RADIAL_GLOW_PAD_PX = 1f
private val DefaultCardPadding = PaddingValues(SoftGlassSpacing.cardPadding)
private val ActionButtonPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp)

internal fun radialGlowClippedRect(center: Offset, radius: Float, canvasSize: Size): Rect? {
    if (canvasSize.width <= 0f || canvasSize.height <= 0f || radius <= 0f) return null
    val extent = radius + RADIAL_GLOW_PAD_PX
    val left = maxOf(0f, center.x - extent)
    val top = maxOf(0f, center.y - extent)
    val right = minOf(canvasSize.width, center.x + extent)
    val bottom = minOf(canvasSize.height, center.y + extent)
    return if (left < right && top < bottom) Rect(left, top, right, bottom) else null
}

private fun DrawScope.drawClippedRadialGlow(
    brush: Brush,
    rawLeft: Float,
    rawTop: Float,
    rawRight: Float,
    rawBottom: Float,
) {
    val left = maxOf(0f, rawLeft)
    val top = maxOf(0f, rawTop)
    val right = minOf(size.width, rawRight)
    val bottom = minOf(size.height, rawBottom)
    if (left < right && top < bottom) {
        drawRect(brush = brush, topLeft = Offset(left, top), size = Size(right - left, bottom - top))
    }
}

// The scene and the navigation mask cache identical brushes in the scene's coordinate system.
internal fun ambientField(colors: SoftGlassColors, tint: Boolean, scene: Rect): DrawScope.() -> Unit {
    if (!tint) {
        return { drawRect(colors.canvasBase) }
    }
    val coolCenter = scene.topLeft + Offset(scene.width * .08f, scene.height * .18f)
    val coolRadius = scene.size.maxDimension * .72f + 1f
    val coolBrush = Brush.radialGradient(
        listOf(colors.canvasGlowPrimary, colors.canvasGlowPrimary.copy(alpha = 0f)),
        center = coolCenter,
        radius = coolRadius,
    )
    val coolExtent = coolRadius + RADIAL_GLOW_PAD_PX
    val coolLeft = coolCenter.x - coolExtent
    val coolTop = coolCenter.y - coolExtent
    val coolRight = coolCenter.x + coolExtent
    val coolBottom = coolCenter.y + coolExtent

    val warmCenter = scene.topLeft + Offset(scene.width * 1f, scene.height * .66f)
    val warmRadius = scene.size.maxDimension * .57f + 1f
    val warmBrush = Brush.radialGradient(
        listOf(colors.canvasGlowWarm, colors.canvasGlowWarm.copy(alpha = 0f)),
        center = warmCenter,
        radius = warmRadius,
    )
    val warmExtent = warmRadius + RADIAL_GLOW_PAD_PX
    val warmLeft = warmCenter.x - warmExtent
    val warmTop = warmCenter.y - warmExtent
    val warmRight = warmCenter.x + warmExtent
    val warmBottom = warmCenter.y + warmExtent

    return {
        drawRect(colors.canvasBase)
        drawClippedRadialGlow(coolBrush, coolLeft, coolTop, coolRight, coolBottom)
        drawClippedRadialGlow(warmBrush, warmLeft, warmTop, warmRight, warmBottom)
    }
}

@Composable
internal fun SoftGlassAmbientCanvas(modifier: Modifier) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    Box(modifier.drawWithCache {
        onDrawBehind(ambientField(colors, tint, Rect(Offset.Zero, size)))
    })
}

internal data class GlassPanelSpec(
    val style: GlassStyle,
    val material: GlassMaterial,
    val shading: Boolean,
)

internal val lightClearFrostedGlass = GlassMaterial(
    blurRadius = 14.dp,
    first = GlassColorLayer(Color(0x05000000), GlassColorBlendMode.PlusDarker),
    second = GlassColorLayer(Color(0x40FFFFFF), GlassColorBlendMode.SoftLight),
)

// Miuix CommonMediumRegularLowLight (shading=true in light mode) overlays ~78% flat #E6E6E6 mist.
// Match Miuix GlassNavigationBar/GlassFloatingToolbar by using shading=false with a light frosted material.
internal fun resolveGlassPanelSpec(dark: Boolean): GlassPanelSpec = if (dark) {
    GlassPanelSpec(
        style = GlassDefaults.style(true),
        material = GlassMaterials.puredThinGlass(true),
        shading = true,
    )
} else {
    GlassPanelSpec(
        style = GlassDefaults.style(false),
        material = lightClearFrostedGlass,
        shading = false,
    )
}

@Composable
internal fun FloatingGlassPanel(
    backdrop: LayerBackdrop?,
    dark: Boolean,
    radius: Dp,
    modifier: Modifier = Modifier,
    navigationBar: Boolean = false,
    shadowTargetWidth: Dp? = null,
    content: @Composable () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val shape = remember(radius) { GlassShape(radius) }
    val spec = remember(dark) { resolveGlassPanelSpec(dark) }
    val material = if (backdrop != null) {
        Modifier.glassPanel(
            backdrop = backdrop,
            shape = shape,
            style = spec.style,
            material = spec.material,
            stroke = GlassFloatingToolbarDefaults.stroke(),
            shadow = if (navigationBar) null else GlassShadows.Regular,
            shading = spec.shading,
        )
    } else {
        Modifier.background(colors.glassNavFillLowFx, shape).border(1.dp, colors.lowFxBorder, shape)
    }
    Box(modifier) {
        if (navigationBar && backdrop != null) {
            val shadowClipPath = remember { Path() }
            val shadowModifier = remember(shape) {
                Modifier.drawWithCache {
                    shadowClipPath.rewind()
                    shadowClipPath.addOutline(shape.createOutline(size, layoutDirection, this@drawWithCache))
                    onDrawWithContent {
                        clipPath(shadowClipPath, ClipOp.Difference) { this@onDrawWithContent.drawContent() }
                    }
                }.glassShadow(shape, GlassShadows.Float)
            }
            // Pin CachedGlassShadowDrawer to target width during compact-width transitions to avoid per-frame offscreen re-records.
            val stableShadowLayout = if (shadowTargetWidth != null) {
                Modifier.layout { measurable, constraints ->
                    val currentWidth = constraints.maxWidth
                    val targetPx = shadowTargetWidth.roundToPx().coerceAtLeast(1)
                    val placeable = measurable.measure(Constraints.fixed(targetPx, constraints.maxHeight))
                    val xOffset = (currentWidth - targetPx) / 2
                    layout(currentWidth, placeable.height) {
                        if (currentWidth == targetPx) {
                            placeable.place(xOffset, 0)
                        } else {
                            placeable.placeWithLayer(xOffset, 0) {
                                scaleX = currentWidth.toFloat() / targetPx.toFloat()
                            }
                        }
                    }
                }
            } else Modifier
            // The Float shader paints its silhouette too. Keep only the elevation outside the glass.
            Box(Modifier.matchParentSize().then(stableShadowLayout).then(shadowModifier))
        }
        Box(Modifier.matchParentSize().then(material))
        content()
    }
}

@Composable
internal fun MonitorCard(
    modifier: Modifier = Modifier,
    elevated: Boolean = false,
    cornerRadius: Dp = if (elevated) 24.dp else 18.dp,
    insideMargin: PaddingValues = DefaultCardPadding,
    tintedFill: Color = if (elevated) LocalSoftGlassColors.current.cardElevatedFill else LocalSoftGlassColors.current.cardFill,
    content: @Composable ColumnScope.() -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val borderWidth = if (tint) 0.75.dp else 1.dp
    val borderColor = if (tint) colors.cardBorder else colors.lowFxBorder
    Card(
        // Card's squircleSurface clips its own content; squircleBorder draws pure-vector strokes with zero Alpha8 bitmaps.
        modifier = modifier.fillMaxWidth().squircleBorder(borderWidth, borderColor, cornerRadius),
        cornerRadius = cornerRadius,
        insideMargin = insideMargin,
        colors = CardDefaults.defaultColors(color = if (tint) tintedFill else colors.cardFillLowFx, contentColor = colors.textPrimary),
        content = content,
    )
}

@Composable
internal fun MonitorSection(title: String, content: @Composable ColumnScope.() -> Unit) {
    MonitorCard {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title, style = MaterialTheme.typography.titleMedium)
            content()
        }
    }
}

@Composable
internal fun MonitorPageHeading(title: String, trailing: (@Composable () -> Unit)? = null) {
    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(title, Modifier.weight(1f), style = MaterialTheme.typography.headlineMedium)
        trailing?.invoke()
    }
}

@Composable
internal fun MonitorActionButton(
    label: String, onClick: () -> Unit, modifier: Modifier = Modifier,
    primary: Boolean = true, enabled: Boolean = true,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val interaction = remember { MutableInteractionSource() }
    val border = remember(primary, colors, tint) {
        if (primary) null else BorderStroke(1.dp, if (tint) colors.dividerSubtle else colors.lowFxBorder)
    }
    Button(
        onClick = onClick,
        modifier = modifier
            .heightIn(min = 48.dp)
            .animatePressScale(AgentMotionSprings.SCALE_PRESS, enabled = enabled, interactionSource = interaction),
        enabled = enabled,
        interactionSource = interaction,
        shape = SoftGlassShapes.capsule,
        colors = if (primary) ButtonDefaults.buttonColors() else ButtonDefaults.buttonColors(
            containerColor = colors.textPrimary.copy(alpha = .055f),
            contentColor = colors.accentPrimary,
        ),
        border = border,
        contentPadding = ActionButtonPadding,
    ) {
        Text(label, textAlign = TextAlign.Center)
    }
}

@Composable
internal fun MonitorBackButton(onBack: () -> Unit) {
    val colors = LocalSoftGlassColors.current
    Box(
        Modifier.heightIn(min = 48.dp).widthIn(min = 48.dp).springPress(onClick = onBack),
        contentAlignment = Alignment.Center,
    ) {
        MonitorHeaderCapsule {
            MonitorChevron(Modifier.rotate(180f), color = colors.accentPrimary)
            Text("返回", color = colors.accentPrimary, style = MaterialTheme.typography.labelLarge, maxLines = 1)
        }
    }
}

@Composable
internal fun MonitorHeaderCapsule(content: @Composable () -> Unit) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val shape = SoftGlassShapes.capsule
    Row(
        Modifier.heightIn(min = 36.dp)
            .background(colors.textPrimary.copy(alpha = .055f), shape)
            .border(1.dp, if (tint) colors.dividerSubtle else colors.lowFxBorder, shape)
            .padding(horizontal = 10.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) { content() }
}

@Composable
internal fun StatusPill(
    symbol: String,
    label: String,
    foreground: Color,
    background: Color,
    modifier: Modifier = Modifier,
) {
    Text(
        "$symbol $label",
        modifier = modifier.background(background, SoftGlassShapes.badge).padding(horizontal = 8.dp, vertical = 4.dp),
        color = foreground,
        style = MaterialTheme.typography.labelMedium,
    )
}

@Composable
internal fun LinkStatusDot(ink: Color) {
    Box(Modifier.size(7.dp).background(ink, CircleShape))
}

@Composable
internal fun MonitorChevron(modifier: Modifier = Modifier, color: Color = LocalSoftGlassColors.current.textTertiary) {
    val currentColor = rememberUpdatedState(color)
    val drawModifier = remember {
        Modifier.drawWithCache {
            val chevron = Path().apply {
                moveTo(size.width * .35f, size.height * .2f)
                lineTo(size.width * .65f, size.height * .5f)
                lineTo(size.width * .35f, size.height * .8f)
            }
            val stroke = Stroke(width = 1.5.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
            onDrawBehind {
                drawPath(chevron, currentColor.value, style = stroke)
            }
        }
    }
    Spacer(modifier.size(12.dp).then(drawModifier))
}

@Composable
internal fun <T> SegmentedChoiceTrack(
    choices: List<T>, selected: T, label: (T) -> String, onSelect: (T) -> Unit,
    modifier: Modifier = Modifier, enabled: Boolean = true,
) {
    val colors = LocalSoftGlassColors.current
    SharedCapsuleTrack(choices, selected, label, onSelect,
        modifier, trackColor = colors.textPrimary.copy(alpha = .065f),
        twoColumns = choices.size == 4, enabled = { enabled })
}

@Composable
internal fun SoftFilledField(
    value: String, onValueChange: (String) -> Unit, label: String, modifier: Modifier = Modifier,
    placeholder: String? = null, password: Boolean = false, enabled: Boolean = true,
    keyboardType: KeyboardType = if (password) KeyboardType.Password else KeyboardType.Text,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val interaction = remember { MutableInteractionSource() }
    val focused by interaction.collectIsFocusedAsState()
    val activeFocus = focused && enabled
    val outline = when {
        activeFocus -> colors.accentPrimary
        !tint -> colors.lowFxBorder
        else -> colors.cardBorder
    }
    val fill = colors.textPrimary.copy(alpha = .055f)
    TextField(
        value, onValueChange,
        modifier = modifier.fillMaxWidth().border(if (activeFocus) 1.5.dp else 1.dp, outline, SoftGlassShapes.control),
        enabled = enabled, singleLine = true, shape = SoftGlassShapes.control, interactionSource = interaction,
        label = { Text(label) }, placeholder = placeholder?.let { { Text(it) } },
        visualTransformation = if (password) PasswordVisualTransformation() else VisualTransformation.None,
        keyboardOptions = KeyboardOptions(keyboardType = keyboardType),
        colors = TextFieldDefaults.colors(
            focusedContainerColor = fill, unfocusedContainerColor = fill, disabledContainerColor = fill,
            focusedIndicatorColor = Color.Transparent, unfocusedIndicatorColor = Color.Transparent,
            disabledIndicatorColor = Color.Transparent,
            focusedLabelColor = colors.accentPrimary, unfocusedLabelColor = colors.textSecondary,
        ),
    )
}

@Composable
internal fun WorkPill(state: WorkState) {
    val (foreground, background) = workColors(state)
    StatusPill(DisplayMapper.workSymbol(state), DisplayMapper.work(state), foreground, background)
}

@Composable
internal fun workColors(state: WorkState): Pair<Color, Color> {
    val colors = LocalSoftGlassColors.current
    return when (state) {
        WorkState.RUNNING -> colors.running to colors.runningSoft
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> colors.attention to colors.attentionSoft
        WorkState.FAILED -> colors.failed to colors.failedSoft
        WorkState.TURN_ENDED, WorkState.COMPLETED -> colors.ended to colors.endedSoft
        else -> colors.stale to colors.staleSoft
    }
}
