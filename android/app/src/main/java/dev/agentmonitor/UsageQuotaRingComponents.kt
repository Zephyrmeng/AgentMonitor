package dev.agentmonitor

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val quotaExpandedRowShape = RoundedCornerShape(11.dp)
private val quotaPoolPodShape = RoundedCornerShape(8.5.dp)
private val quotaMetricCellShape = RoundedCornerShape(6.5.dp)
private val quotaTokenBadgeShape = RoundedCornerShape(7.dp)

@Composable
internal fun QuotaExpandedSourceRow(item: QuotaSourceUiModel, tint: Boolean, reduceMotion: Boolean) {
    val colors = LocalSoftGlassColors.current
    val dark = LocalDarkTheme.current
    val rowBg = if (tint) colors.textPrimary.copy(alpha = 0.036f) else colors.staleSoft
    val badgeBg = if (tint) colors.textPrimary.copy(alpha = 0.055f) else colors.cardFillLowFx

    Column(
        modifier = Modifier.fillMaxWidth().clip(quotaExpandedRowShape).background(rowBg, quotaExpandedRowShape)
            .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, quotaExpandedRowShape) else Modifier)
            .padding(horizontal = 8.5.dp, vertical = 6.5.dp),
        verticalArrangement = Arrangement.spacedBy(4.5.dp),
    ) {
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            Row(
                Modifier.weight(1f, fill = false).padding(end = 6.dp),
                Arrangement.spacedBy(6.dp), Alignment.CenterVertically,
            ) {
                AgentBrandHaloIcon(brand = item.brand, visualSize = 18.dp)
                Text(
                    item.displayName, color = colors.textPrimary, fontWeight = FontWeight.Bold,
                    style = MaterialTheme.typography.labelMedium.copy(fontSize = 12.sp),
                    maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
                if (item.stateBadge != null) {
                    val (stateFg, stateBg) = v3ToneColors(item.stateBadge.tone)
                    Text(
                        item.stateBadge.label,
                        Modifier.background(stateBg, quotaTokenBadgeShape).padding(horizontal = 5.5.dp, vertical = 1.5.dp),
                        color = stateFg, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false,
                        style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.sp),
                    )
                }
            }
            if (item.todayBadgeText != null) {
                Text(
                    item.todayBadgeText,
                    Modifier.background(badgeBg, quotaTokenBadgeShape).padding(horizontal = 6.dp, vertical = 2.dp),
                    color = colors.textSecondary, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false,
                    style = tabularStyle(MaterialTheme.typography.labelSmall.copy(fontSize = 10.5.sp, fontFamily = FontFamily.Monospace)),
                )
            }
        }

        if (item.poolGroups.isNotEmpty()) {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(3.5.dp)) {
                for (group in item.poolGroups) {
                    key(group.poolKey) { QuotaPoolMatrixRow(group, tint, dark, reduceMotion) }
                }
            }
        }

        if (shouldRenderQuotaDetailLine(item) && item.detailLine != null) {
            Text(
                item.detailLine, color = colors.textTertiary, maxLines = 2, overflow = TextOverflow.Ellipsis,
                style = tabularStyle(MaterialTheme.typography.labelSmall.copy(fontSize = 10.5.sp)),
            )
        }
    }
}

@Composable
private fun QuotaPoolMatrixRow(group: QuotaPoolGroupUiModel, tint: Boolean, dark: Boolean, reduceMotion: Boolean) {
    val colors = LocalSoftGlassColors.current
    val largeFont = LocalDensity.current.fontScale >= 1.25f
    val stacked = largeFont || group.windows.size > 2
    val podBg = when {
        !tint -> colors.cardFillLowFx
        dark -> Color.White.copy(alpha = 0.038f)
        else -> Color.White.copy(alpha = 0.64f)
    }
    val podBorder = if (tint) colors.dividerSubtle else colors.lowFxBorder
    val containerMod = Modifier.fillMaxWidth().clip(quotaPoolPodShape)
        .background(podBg, quotaPoolPodShape).border(0.75.dp, podBorder, quotaPoolPodShape)

    if (!stacked) {
        Row(
            modifier = containerMod.padding(horizontal = 6.5.dp, vertical = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(5.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (group.poolLabel != null) {
                QuotaPoolNameBadge(group.poolLabel, group.isPrimaryPool, Modifier.width(74.dp))
            }
            val wins = group.windows
            if (wins.size == 2) {
                QuotaRingMetricCell(wins[0], group.poolLabel, dark, reduceMotion, Modifier.weight(1f))
                QuotaRingMetricCell(wins[1], group.poolLabel, dark, reduceMotion, Modifier.weight(1f))
            } else if (wins.size == 1) {
                QuotaRingMetricCell(wins[0], group.poolLabel, dark, reduceMotion, Modifier.weight(1f))
                if (group.poolLabel != null) Spacer(Modifier.weight(1f))
            }
        }
    } else {
        Column(
            modifier = containerMod.padding(horizontal = 7.dp, vertical = 5.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (group.poolLabel != null) QuotaPoolNameBadge(group.poolLabel, group.isPrimaryPool)
            if (largeFont) {
                for (win in group.windows) QuotaRingMetricCell(win, group.poolLabel, dark, reduceMotion, Modifier.fillMaxWidth())
            } else {
                for (pair in group.windows.chunked(2)) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        QuotaRingMetricCell(pair[0], group.poolLabel, dark, reduceMotion, Modifier.weight(1f))
                        if (pair.size > 1) QuotaRingMetricCell(pair[1], group.poolLabel, dark, reduceMotion, Modifier.weight(1f))
                        else Spacer(Modifier.weight(1f))
                    }
                }
            }
        }
    }
}

@Composable
private fun QuotaPoolNameBadge(label: String, isPrimary: Boolean, modifier: Modifier = Modifier) {
    val colors = LocalSoftGlassColors.current
    val dotColor = if (isPrimary) colors.running else colors.textTertiary.copy(alpha = 0.65f)
    Row(modifier, Arrangement.spacedBy(4.dp), Alignment.CenterVertically) {
        Box(Modifier.size(5.dp).background(dotColor, CircleShape))
        Text(
            label, color = if (isPrimary) colors.textPrimary else colors.textSecondary,
            fontWeight = if (isPrimary) FontWeight.Bold else FontWeight.SemiBold,
            style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.5.sp),
            maxLines = 1, overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun QuotaRingMetricCell(
    window: QuotaWindowUiModel, poolLabel: String?, dark: Boolean, reduceMotion: Boolean, modifier: Modifier = Modifier,
) {
    val colors = LocalSoftGlassColors.current
    val palette = quotaTierPalette(window.colorTier, colors, dark)
    val valueText = formatQuotaRingValueText(window.remainingPct, window.severity, window.metaText)
    val a11yDesc = buildString {
        if (!poolLabel.isNullOrBlank()) append(poolLabel).append(" ")
        append(quotaWindowFullLabel(window.windowKind)).append(" ")
        if (window.remainingPct != null) append("剩余 ${window.remainingPct}%") else append(window.metaText)
        if (!window.compactResetText.isNullOrBlank()) append("，重置 ${window.compactResetText}")
    }

    Row(
        modifier = modifier.clip(quotaMetricCellShape)
            .then(if (palette.cellSoftBg != Color.Transparent) Modifier.background(palette.cellSoftBg, quotaMetricCellShape) else Modifier)
            .semantics(mergeDescendants = true) { contentDescription = a11yDesc }
            .padding(horizontal = 4.5.dp, vertical = 2.dp),
        horizontalArrangement = Arrangement.spacedBy(5.5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        QuotaRingGauge(window.remainingPct, window.progressFraction, palette, reduceMotion)
        Column(verticalArrangement = Arrangement.spacedBy(0.5.dp)) {
            Row(horizontalArrangement = Arrangement.spacedBy(3.5.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(
                    window.shortLabel, color = colors.textTertiary, fontWeight = FontWeight.SemiBold,
                    style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.sp), maxLines = 1, softWrap = false,
                )
                Text(
                    valueText, color = palette.textColor,
                    fontWeight = if (window.remainingPct != null) FontWeight.Bold else FontWeight.SemiBold,
                    style = tabularStyle(MaterialTheme.typography.labelSmall).copy(
                        fontSize = if (window.remainingPct != null) 11.5.sp else 10.sp,
                    ),
                    maxLines = 1, softWrap = false,
                )
            }
            if (window.remainingPct != null && !window.compactResetText.isNullOrBlank()) {
                val sub = if (window.id == "credits") window.compactResetText else "${window.compactResetText} 重置"
                Text(
                    sub, color = colors.textTertiary, fontWeight = FontWeight.Medium,
                    style = tabularStyle(MaterialTheme.typography.labelSmall).copy(fontSize = 9.sp),
                    maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Composable
internal fun QuotaRingGauge(
    remainingPct: Int?, progressFraction: Float, palette: QuotaTierPalette,
    reduceMotion: Boolean, size: Dp = 22.dp, strokeWidth: Dp = 2.8.dp,
) {
    val targetSweep = if (remainingPct != null) (progressFraction.coerceIn(0f, 1f) * 360f) else 0f
    val sweep by animateFloatAsState(
        targetValue = targetSweep,
        animationSpec = if (reduceMotion) snap() else AgentMotionSprings.numberSpec(),
        label = "配额圆环弧度",
    )
    val density = LocalDensity.current
    val strokePx = with(density) { strokeWidth.toPx() }
    val radius = ((with(density) { size.toPx() } - strokePx) / 2f).coerceAtLeast(1f)
    val solidStroke = remember(strokePx) { Stroke(width = strokePx, cap = StrokeCap.Round) }
    val dashedStroke = remember(strokePx, radius) {
        val seg = ((2.0 * Math.PI * radius) / 8.0).toFloat()
        Stroke(width = strokePx, cap = StrokeCap.Round, pathEffect = PathEffect.dashPathEffect(floatArrayOf(seg * 0.54f, seg * 0.46f), 0f))
    }

    Canvas(Modifier.size(size)) {
        val halfStroke = strokePx / 2f
        val d = (this.size.minDimension - strokePx).coerceAtLeast(1f)
        val topLeft = Offset(halfStroke, halfStroke)
        val arcSize = Size(d, d)
        if (remainingPct == null) {
            drawArc(palette.ringColor, -90f, 360f, false, topLeft, arcSize, style = dashedStroke)
        } else {
            drawArc(palette.trackColor, -90f, 360f, false, topLeft, arcSize, style = solidStroke)
            if (sweep > 0.5f) drawArc(palette.ringColor, -90f, sweep, false, topLeft, arcSize, style = solidStroke)
        }
    }
}
