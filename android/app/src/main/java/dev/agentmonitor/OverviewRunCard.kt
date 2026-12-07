package dev.agentmonitor

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val activityPillShape = RoundedCornerShape(8.dp)
private val runRowShape = RoundedCornerShape(14.dp)
private val compactChipShape = RoundedCornerShape(7.dp)

@Composable
internal fun OverviewRunCard(
    model: OverviewRunUiModel,
    modifier: Modifier,
    onRun: (String) -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val guideColor = if (tint) colors.textPrimary.copy(alpha = 0.14f) else colors.lowFxBorder
    val indent = treeIndent(model.depth)
    val sourceFill = if (tint) colors.textPrimary.copy(alpha = 0.055f) else colors.staleSoft
    val (railColor, stateBg) = if (model.failureAcknowledged) {
        colors.textSecondary to sourceFill
    } else {
        workColors(model.workState)
    }
    val timeColor = when {
        model.isWaitingLabel -> colors.attention
        model.workState == WorkState.FAILED && !model.failureAcknowledged -> colors.failed
        else -> colors.textTertiary
    }
    val failureTextColor = if (model.failureAcknowledged) colors.textSecondary else colors.failed
    val guideModifier = if (model.depth > 0) {
        Modifier.drawWithCache {
            val ancestorXs = collectAncestorGuideXs(model.ancestorGuides)
            val edge = indent.toPx()
            val x = edge - 6.dp.toPx()
            val centerY = size.height / 2f
            val radius = 5.dp.toPx()
            val strokeWidth = 1.5.dp.toPx()
            val connectorStroke = Stroke(strokeWidth)
            val connector = Path().apply {
                moveTo(x, 0f)
                lineTo(x, centerY - radius)
                quadraticTo(x, centerY, x + radius, centerY)
                lineTo(edge, centerY)
            }
            onDrawBehind {
                for (gx in ancestorXs) {
                    drawLine(guideColor, Offset(gx, 0f), Offset(gx, size.height), strokeWidth)
                }
                if (!model.isLastChild) {
                    drawLine(guideColor, Offset(x, centerY - radius), Offset(x, size.height), strokeWidth)
                }
                drawPath(connector, guideColor, style = connectorStroke)
            }
        }
    } else Modifier

    Box(modifier.fillMaxWidth().then(guideModifier)) {
        Column(
            Modifier.fillMaxWidth()
                .padding(start = indent)
                .clip(runRowShape)
                .choicePressScale { onRun(model.runId) }
                .runHighlight(model.highlight)
                .heightIn(min = 54.dp)
                .padding(start = 10.dp, end = 10.dp, top = 9.dp, bottom = 9.dp)
                .drawWithCache {
                    val stroke = 3.dp.toPx()
                    val half = stroke / 2f
                    val x = if (layoutDirection == LayoutDirection.Rtl) size.width - half else half
                    val startOffset = Offset(x, half)
                    val endOffset = Offset(x, (size.height - half).coerceAtLeast(half))
                    onDrawBehind {
                        drawLine(railColor, startOffset, endOffset, stroke, StrokeCap.Round)
                    }
                }
                .padding(start = 13.dp),
            verticalArrangement = Arrangement.spacedBy(5.dp, Alignment.CenterVertically),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    model.title,
                    Modifier.weight(1f),
                    color = colors.textPrimary,
                    style = MaterialTheme.typography.bodyMedium.copy(fontSize = 14.5.sp),
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    model.observedLabel,
                    color = timeColor,
                    style = tabularStyle(MaterialTheme.typography.labelSmall),
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                )
            }
            FlowRow(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
                itemVerticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    model.stateBadgeText,
                    Modifier.background(stateBg, compactChipShape)
                        .padding(horizontal = 7.dp, vertical = 2.dp),
                    color = railColor,
                    style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                )
                Row(
                    Modifier.background(sourceFill, compactChipShape)
                        .padding(start = 6.dp, end = 7.dp, top = 2.dp, bottom = 2.dp),
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    AgentBrandHaloIcon(model.brand, visualSize = 14.dp)
                    Text(
                        model.sourceLabel,
                        color = colors.textSecondary,
                        style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                    )
                }
                model.worktreeAlias?.let { WorktreeTag(it) }
                model.disambiguation?.let { disambiguation ->
                    Text(
                        disambiguation,
                        color = colors.textSecondary,
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.Medium,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                if (model.childCount > 0 && model.worktreeAlias == null && model.disambiguation == null) {
                    Text(
                        "含 ${model.childCount} 子项",
                        color = colors.textTertiary,
                        style = tabularStyle(MaterialTheme.typography.labelSmall),
                        maxLines = 1,
                    )
                }
            }
            model.activityLine?.let { OverviewRunActivitySubline(it) }
            model.failureReason?.let { failureReason ->
                Text(
                    failureReason,
                    color = failureTextColor,
                    style = tabularStyle(MaterialTheme.typography.labelSmall),
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Composable
private fun WorktreeTag(alias: String) {
    val colors = LocalSoftGlassColors.current
    Row(
        Modifier.widthIn(max = 190.dp),
        horizontalArrangement = Arrangement.spacedBy(3.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        GitBranchIcon(colors.textTertiary)
        Text(
            alias,
            color = colors.textTertiary,
            style = MaterialTheme.typography.labelSmall.copy(
                fontFamily = FontFamily.Monospace,
                fontSize = 11.sp,
            ),
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun GitBranchIcon(color: Color) {
    Spacer(
        Modifier.size(11.dp).drawWithCache {
            val strokeWidth = 1.4.dp.toPx()
            val circleStroke = Stroke(strokeWidth)
            val branchStroke = Stroke(strokeWidth, cap = StrokeCap.Round, join = StrokeJoin.Round)
            val r = 1.6.dp.toPx()
            val leftX = size.width * 0.28f
            val rightX = size.width * 0.74f
            val topY = size.height * 0.22f
            val bottomY = size.height * 0.78f
            val lineStart = Offset(leftX, topY)
            val lineEnd = Offset(leftX, bottomY - r)
            val bottomCenter = Offset(leftX, bottomY)
            val topCenter = Offset(rightX, topY)
            val branch = Path().apply {
                moveTo(rightX, topY + r)
                cubicTo(rightX, size.height * 0.56f, leftX, size.height * 0.44f, leftX, bottomY - r)
            }
            onDrawBehind {
                drawLine(color, lineStart, lineEnd, strokeWidth, cap = StrokeCap.Round)
                drawCircle(color, r, bottomCenter, style = circleStroke)
                drawCircle(color, r, topCenter, style = circleStroke)
                drawPath(branch, color, style = branchStroke)
            }
        },
    )
}

@Composable
internal fun OverviewRunActivitySubline(
    activityText: String,
    modifier: Modifier = Modifier,
) {
    val colors = LocalSoftGlassColors.current
    Row(
        modifier = modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(5.dp).background(colors.running.copy(alpha = 0.72f), CircleShape))
        Text(
            text = activityText,
            color = colors.textSecondary,
            style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.5.sp),
            fontWeight = FontWeight.Medium,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
internal fun RunDetailActivityCard(
    activity: ActivityKind?,
    activityText: String,
    modifier: Modifier = Modifier,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    MonitorCard(
        modifier = modifier,
        cornerRadius = 18.dp,
        insideMargin = PaddingValues(horizontal = 14.dp, vertical = 11.dp),
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = "当前进展",
                modifier = Modifier
                    .background(colors.runningSoft, activityPillShape)
                    .then(
                        if (!tint) Modifier.border(0.75.dp, colors.running.copy(alpha = 0.28f), activityPillShape)
                        else Modifier,
                    )
                    .padding(horizontal = 8.dp, vertical = 3.dp),
                color = colors.running,
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
            )
            Text(
                text = activityText,
                modifier = Modifier.weight(1f),
                color = colors.textPrimary,
                style = if (activity != null && activityText != activity.label) {
                    MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.SansSerif)
                } else MaterialTheme.typography.bodySmall,
                fontWeight = FontWeight.Medium,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}
