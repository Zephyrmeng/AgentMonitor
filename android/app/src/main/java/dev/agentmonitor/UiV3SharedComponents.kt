package dev.agentmonitor

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import top.yukonga.miuix.kmp.squircle.SquircleDefaults
import top.yukonga.miuix.kmp.squircle.addSquircleRect
import top.yukonga.miuix.kmp.squircle.isSquircleEnabled
import top.yukonga.miuix.kmp.squircle.squircleBorder
import top.yukonga.miuix.kmp.squircle.squircleSurface

private val V3ChipCompactShape = RoundedCornerShape(7.dp)
private val V3ChipProminentShape = RoundedCornerShape(9.dp)
private val V3ErrorBannerShape = RoundedCornerShape(12.dp)
private val V3ReadOnlyNoticeShape = RoundedCornerShape(14.dp)
private val V3MetaTileShape = RoundedCornerShape(15.dp)
private val V3ZeroPadding = PaddingValues(0.dp)
private val V3TimelineRadius = 18.dp
private val V3TimelineSingleShape = RoundedCornerShape(V3TimelineRadius)
private val V3TimelineFirstShape = RoundedCornerShape(topStart = V3TimelineRadius, topEnd = V3TimelineRadius)
private val V3TimelineLastShape = RoundedCornerShape(bottomStart = V3TimelineRadius, bottomEnd = V3TimelineRadius)
private val V3TimelineMiddleShape = RoundedCornerShape(0.dp)

internal enum class V3Tone { RUNNING, ATTENTION, FAILED, ENDED, MUTED }

@Composable
internal fun v3ToneColors(tone: V3Tone): Pair<Color, Color> {
    val colors = LocalSoftGlassColors.current
    return when (tone) {
        V3Tone.RUNNING -> colors.running to colors.runningSoft
        V3Tone.ATTENTION -> colors.attention to colors.attentionSoft
        V3Tone.FAILED -> colors.failed to colors.failedSoft
        V3Tone.ENDED -> colors.ended to colors.endedSoft
        V3Tone.MUTED -> colors.stale to colors.staleSoft
    }
}

@Composable
internal fun V3StatusChip(
    state: WorkState,
    modifier: Modifier = Modifier,
    prominent: Boolean = false,
) {
    val (ink, fill) = workColors(state)
    val shape = if (prominent) V3ChipProminentShape else V3ChipCompactShape
    val hPad = if (prominent) 10.dp else 7.dp
    val vPad = if (prominent) 4.dp else 2.dp
    Text(
        text = "${DisplayMapper.workSymbol(state)} ${DisplayMapper.work(state)}",
        modifier = modifier.background(fill, shape).padding(horizontal = hPad, vertical = vPad),
        color = ink,
        style = if (prominent) MaterialTheme.typography.labelLarge else MaterialTheme.typography.labelSmall,
        fontWeight = FontWeight.SemiBold,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
}

@Composable
internal fun V3ToneChip(
    text: String,
    tone: V3Tone,
    modifier: Modifier = Modifier,
    prominent: Boolean = false,
) {
    val (ink, fill) = v3ToneColors(tone)
    val shape = if (prominent) V3ChipProminentShape else V3ChipCompactShape
    Text(
        text = text,
        modifier = modifier.background(fill, shape)
            .padding(horizontal = if (prominent) 10.dp else 7.dp, vertical = if (prominent) 4.dp else 2.dp),
        color = ink,
        style = if (prominent) MaterialTheme.typography.labelLarge else MaterialTheme.typography.labelSmall,
        fontWeight = FontWeight.SemiBold,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
}

@Composable
internal fun V3MetaChip(
    text: String,
    modifier: Modifier = Modifier,
    monospace: Boolean = false,
) {
    val colors = LocalSoftGlassColors.current
    val fill = if (LocalResolvedEffect.current.useLightSurfaceTint) {
        colors.textPrimary.copy(alpha = 0.055f)
    } else colors.staleSoft
    val baseStyle = MaterialTheme.typography.labelSmall
    val style = remember(baseStyle, monospace) {
        if (monospace) baseStyle.copy(fontFamily = FontFamily.Monospace) else baseStyle
    }
    Text(
        text = text,
        modifier = modifier.background(fill, V3ChipCompactShape).padding(horizontal = 7.dp, vertical = 2.dp),
        color = colors.textSecondary,
        style = style,
        fontWeight = FontWeight.SemiBold,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
}

@Composable
internal fun V3WorktreeTag(
    worktreeId: String,
    modifier: Modifier = Modifier,
) {
    val colors = LocalSoftGlassColors.current
    val baseStyle = MaterialTheme.typography.labelSmall
    val monoStyle = remember(baseStyle) { baseStyle.copy(fontFamily = FontFamily.Monospace) }
    Row(
        modifier = modifier,
        horizontalArrangement = Arrangement.spacedBy(3.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        V3GitBranchIcon(color = colors.textTertiary, size = 11.dp)
        Text(
            text = DisplayMapper.alias(worktreeId),
            color = colors.textTertiary,
            style = monoStyle,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
internal fun V3ErrorBannerBox(
    text: String,
    modifier: Modifier = Modifier,
    maxLines: Int = 2,
) {
    val colors = LocalSoftGlassColors.current
    val baseStyle = MaterialTheme.typography.bodySmall
    val style = remember(baseStyle) { tabularStyle(baseStyle) }
    Text(
        text = text,
        modifier = modifier
            .fillMaxWidth()
            .background(colors.failedSoft, V3ErrorBannerShape)
            .border(1.dp, colors.failed.copy(alpha = 0.24f), V3ErrorBannerShape)
            .padding(horizontal = 11.dp, vertical = 8.dp),
        color = colors.failed,
        style = style,
        fontWeight = FontWeight.SemiBold,
        maxLines = maxLines,
        overflow = TextOverflow.Ellipsis,
    )
}

@Composable
internal fun V3MetaTile(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    monospace: Boolean = false,
    tabular: Boolean = false,
    valueColor: Color = LocalSoftGlassColors.current.textPrimary,
    trailing: (@Composable () -> Unit)? = null,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val border = remember(colors, tint) {
        if (tint) BorderStroke(.75.dp, colors.cardBorder) else BorderStroke(1.dp, colors.lowFxBorder)
    }
    val baseStyle = MaterialTheme.typography.bodyMedium
    val valueStyle = remember(baseStyle, monospace, tabular) {
        when {
            monospace && tabular -> tabularStyle(baseStyle.copy(fontFamily = FontFamily.Monospace))
            monospace -> baseStyle.copy(fontFamily = FontFamily.Monospace)
            tabular -> tabularStyle(baseStyle)
            else -> baseStyle
        }
    }
    Column(
        modifier = modifier
            .clip(V3MetaTileShape)
            .background(if (tint) colors.cardFill else colors.cardFillLowFx, V3MetaTileShape)
            .border(border, V3MetaTileShape)
            .padding(horizontal = 12.dp, vertical = 11.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Text(
            text = label,
            color = colors.textTertiary,
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = value,
                modifier = Modifier.weight(1f),
                color = valueColor,
                style = valueStyle,
                fontWeight = FontWeight.SemiBold,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            trailing?.invoke()
        }
    }
}

@Composable
internal fun V3ReadOnlyNotice(
    text: String,
    modifier: Modifier = Modifier,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val fill = if (tint) colors.textPrimary.copy(alpha = 0.045f) else colors.staleSoft
    val borderMod = if (tint) Modifier else Modifier.border(1.dp, colors.lowFxBorder, V3ReadOnlyNoticeShape)
    Row(
        modifier = modifier
            .fillMaxWidth()
            .background(fill, V3ReadOnlyNoticeShape)
            .then(borderMod)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        V3LockIcon(color = colors.textSecondary, size = 15.dp)
        Text(
            text = text,
            modifier = Modifier.weight(1f),
            color = colors.textSecondary,
            style = MaterialTheme.typography.bodySmall,
        )
    }
}

@Composable
internal fun V3GroupedCard(
    modifier: Modifier = Modifier,
    elevated: Boolean = false,
    content: @Composable ColumnScope.() -> Unit,
) {
    MonitorCard(
        modifier = modifier,
        elevated = elevated,
        cornerRadius = 20.dp,
        insideMargin = V3ZeroPadding,
        content = content,
    )
}

@Composable
internal fun V3TimelineSegment(
    dotColor: Color,
    first: Boolean,
    last: Boolean,
    modifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val cardFill = if (tint) colors.cardFill else colors.cardFillLowFx
    val ringFill = colors.cardFillLowFx
    val borderColor = if (tint) colors.cardBorder else colors.lowFxBorder
    val guideColor = if (tint) colors.textPrimary.copy(alpha = 0.14f) else colors.lowFxBorder
    val shape = when {
        first && last -> V3TimelineSingleShape
        first -> V3TimelineFirstShape
        last -> V3TimelineLastShape
        else -> V3TimelineMiddleShape
    }
    val topPad = if (first) 12.dp else 7.dp
    val bottomPad = if (last) 14.dp else 7.dp
    val borderColorState = rememberUpdatedState(borderColor)
    val guideColorState = rememberUpdatedState(guideColor)
    val ringFillState = rememberUpdatedState(ringFill)
    val dotColorState = rememberUpdatedState(dotColor)
    val drawModifier = remember(first, last, tint, topPad) {
        Modifier.drawWithCache {
            val strokePx = if (tint) .75.dp.toPx() else 1.dp.toPx()
            val borderStroke = Stroke(width = strokePx)
            val r = V3TimelineRadius.toPx()
            val half = strokePx / 2f
            val outline = Path().apply {
                if (first && last) {
                    addRoundRect(RoundRect(half, half, size.width - half, size.height - half, CornerRadius(r, r)))
                } else if (first) {
                    moveTo(half, size.height)
                    lineTo(half, r)
                    arcTo(Rect(half, half, half + 2 * r, half + 2 * r), 180f, 90f, false)
                    lineTo(size.width - half - r, half)
                    arcTo(Rect(size.width - half - 2 * r, half, size.width - half, half + 2 * r), 270f, 90f, false)
                    lineTo(size.width - half, size.height)
                } else if (last) {
                    moveTo(half, 0f)
                    lineTo(half, size.height - half - r)
                    arcTo(Rect(half, size.height - half - 2 * r, half + 2 * r, size.height - half), 180f, -90f, false)
                    lineTo(size.width - half - r, size.height - half)
                    arcTo(
                        Rect(size.width - half - 2 * r, size.height - half - 2 * r, size.width - half, size.height - half),
                        90f, -90f, false,
                    )
                    lineTo(size.width - half, 0f)
                } else {
                    moveTo(half, 0f)
                    lineTo(half, size.height)
                    moveTo(size.width - half, 0f)
                    lineTo(size.width - half, size.height)
                }
            }
            val lineX = 20.dp.toPx()
            val dotY = topPad.toPx() + 9.dp.toPx()
            val dotCenter = Offset(lineX, dotY)
            val showGuide = !(first && last)
            val guideStart = Offset(lineX, if (first) dotY else 0f)
            val guideEnd = Offset(lineX, if (last) dotY else size.height)
            val guideStrokeWidth = 1.5.dp.toPx()
            val ringRadius = 6.dp.toPx()
            val dotRadius = 4.dp.toPx()
            onDrawBehind {
                drawPath(outline, borderColorState.value, style = borderStroke)
                if (showGuide) {
                    drawLine(guideColorState.value, guideStart, guideEnd, guideStrokeWidth)
                }
                drawCircle(ringFillState.value, ringRadius, dotCenter)
                drawCircle(dotColorState.value, dotRadius, dotCenter)
            }
        }
    }
    Box(
        modifier = modifier
            .fillMaxWidth()
            .clip(shape)
            .background(cardFill, shape)
            .then(drawModifier)
            .padding(start = 34.dp, end = 14.dp, top = topPad, bottom = bottomPad),
    ) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(2.dp), content = content)
    }
}

internal enum class CardSegmentPosition { SINGLE, TOP, MIDDLE, BOTTOM }

/**
 * Pure-vector segmented card container for LazyColumn rows.
 * Renders seamless G2 squircle top/bottom caps and zero-shader rectangular middle rows without CPU Alpha8 bitmaps.
 */
@Composable
internal fun V3CardSegment(
    position: CardSegmentPosition,
    cornerRadius: Dp = 22.dp,
    modifier: Modifier = Modifier,
    elevated: Boolean = false,
    contentPadding: PaddingValues = V3ZeroPadding,
    content: @Composable BoxScope.() -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val squircle = isSquircleEnabled()
    val cardFill = when {
        !tint -> colors.cardFillLowFx
        elevated -> colors.cardElevatedFill
        else -> colors.cardFill
    }
    val borderColor = if (tint) colors.cardBorder else colors.lowFxBorder
    val strokeWidth = if (tint) 0.75.dp else 1.dp
    val borderColorState = rememberUpdatedState(borderColor)

    val surfaceAndBorder = when (position) {
        CardSegmentPosition.SINGLE -> Modifier
            .squircleSurface(cardFill, cornerRadius)
            .squircleBorder(strokeWidth, borderColor, cornerRadius)
        CardSegmentPosition.MIDDLE -> Modifier
            .background(cardFill)
            .then(
                remember(strokeWidth) {
                    Modifier.drawWithCache {
                        val strokePx = strokeWidth.toPx()
                        val half = strokePx / 2f
                        onDrawWithContent {
                            drawContent()
                            val ink = borderColorState.value
                            drawLine(ink, Offset(half, 0f), Offset(half, size.height), strokePx)
                            drawLine(ink, Offset(size.width - half, 0f), Offset(size.width - half, size.height), strokePx)
                        }
                    }
                },
            )
        CardSegmentPosition.TOP -> Modifier
            .squircleSurface(cardFill, topStart = cornerRadius, topEnd = cornerRadius, bottomEnd = 0.dp, bottomStart = 0.dp)
            .then(
                remember(cornerRadius, strokeWidth, squircle) {
                    Modifier.drawWithCache {
                        val strokePx = strokeWidth.toPx()
                        val half = strokePx / 2f
                        val r = (cornerRadius.toPx() - half).coerceAtLeast(0f)
                        val extra = (cornerRadius.toPx() + strokePx * 2f).coerceAtLeast(4f)
                        val w = (size.width - strokePx).coerceAtLeast(0f)
                        val h = (size.height - half + extra).coerceAtLeast(0f)
                        val borderStroke = Stroke(width = strokePx)
                        val path = Path().apply {
                            if (w > 0f && h > 0f) {
                                addSquircleRect(w, h, r, r, 0f, 0f, SquircleDefaults.Extension, squircle)
                            }
                        }
                        onDrawWithContent {
                            drawContent()
                            clipRect(0f, 0f, size.width, size.height) {
                                translate(half, half) { drawPath(path, borderColorState.value, style = borderStroke) }
                            }
                        }
                    }
                },
            )
        CardSegmentPosition.BOTTOM -> Modifier
            .squircleSurface(cardFill, topStart = 0.dp, topEnd = 0.dp, bottomEnd = cornerRadius, bottomStart = cornerRadius)
            .then(
                remember(cornerRadius, strokeWidth, squircle) {
                    Modifier.drawWithCache {
                        val strokePx = strokeWidth.toPx()
                        val half = strokePx / 2f
                        val r = (cornerRadius.toPx() - half).coerceAtLeast(0f)
                        val extra = (cornerRadius.toPx() + strokePx * 2f).coerceAtLeast(4f)
                        val w = (size.width - strokePx).coerceAtLeast(0f)
                        val h = (size.height - half + extra).coerceAtLeast(0f)
                        val borderStroke = Stroke(width = strokePx)
                        val path = Path().apply {
                            if (w > 0f && h > 0f) {
                                addSquircleRect(w, h, 0f, 0f, r, r, SquircleDefaults.Extension, squircle)
                            }
                        }
                        onDrawWithContent {
                            drawContent()
                            clipRect(0f, 0f, size.width, size.height) {
                                translate(half, -extra) { drawPath(path, borderColorState.value, style = borderStroke) }
                            }
                        }
                    }
                },
            )
    }

    Box(
        modifier = modifier.fillMaxWidth().then(surfaceAndBorder).padding(contentPadding),
        content = content,
    )
}
