package dev.agentmonitor

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.SubcomposeLayout
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import kotlin.math.abs
import kotlin.math.round

private val quotaMiniChipShape = RoundedCornerShape(9.dp)
private val quotaExpandedRowShape = RoundedCornerShape(11.dp)
private val quotaTrackShape = RoundedCornerShape(999.dp)
private val tokenBadgeShape = RoundedCornerShape(7.dp)

internal fun shouldShowQuotaOverflowBadge(
    overflowCount: Int,
    scrollMaxValue: Int,
    canScrollForward: Boolean,
): Boolean = overflowCount > 0 && scrollMaxValue > 0 && canScrollForward

internal fun shouldShowUsageSummary(snapshot: MonitorSnapshot?): Boolean {
    val usage = snapshot?.usageSummary ?: return false
    if (usage.sources.isEmpty()) return false
    val refNow = resolveQuotaReferenceNow(snapshot, usage)
    return buildOverviewQuotaDockUiModel(usage, refNow).items.isNotEmpty()
}

internal fun formatCompactTokens(tokens: Long?): String {
    if (tokens == null || tokens < 0L) return "—"
    return when {
        tokens < 1_000L -> tokens.toString()
        tokens < 999_950L -> String.format(Locale.US, "%.1fK", tokens / 1_000.0)
        tokens < 999_995_000L -> String.format(Locale.US, "%.2fM", tokens / 1_000_000.0)
        else -> String.format(Locale.US, "%.2fB", tokens / 1_000_000_000.0)
    }
}

internal fun formatQuotaPercent(pct: Double?): String {
    if (pct == null || !pct.isFinite()) return "—"
    val clamped = pct.coerceIn(0.0, 100.0)
    val rounded = round(clamped)
    return if (abs(clamped - rounded) < 0.05) {
        "${rounded.toInt()}%"
    } else {
        String.format(Locale.US, "%.1f%%", clamped)
    }
}

internal fun quotaProgressFraction(pct: Double?): Float =
    if (pct == null || !pct.isFinite()) 0f else (pct / 100.0).toFloat().coerceIn(0f, 1f)

internal fun formatUsageTokenBreakdown(source: UsageSourceSummary): String? {
    val breakdownSum = (source.todayInputTokens ?: 0L) + (source.todayCachedInputTokens ?: 0L) + (source.todayOutputTokens ?: 0L)
    if (breakdownSum <= 0L && (source.todayTotalTokens ?: 0L) <= 0L) return null
    val parts = buildList {
        source.todayInputTokens?.let { add("输入 ${formatCompactTokens(it)}") }
        source.todayCachedInputTokens?.let { add("缓存 ${formatCompactTokens(it)}") }
        source.todayOutputTokens?.let { add("输出 ${formatCompactTokens(it)}") }
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

internal fun formatQuotaWindowMeta(
    pct: Double?,
    resetAt: String?,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
): String {
    val pctText = formatQuotaPercent(pct)
    val resetText = resetAt?.let { DisplayMapper.displayMinutes(it, zone, today) }?.takeIf { it != "—" }
    return if (resetText != null) "$pctText · 重置 $resetText" else pctText
}

@Composable
internal fun UsageSummaryCard(
    usage: UsageSummary,
    modifier: Modifier = Modifier,
) {
    var expanded by rememberSaveable { mutableStateOf(false) }
    OverviewQuotaCompactDock(
        usage = usage,
        expanded = expanded,
        onToggle = { expanded = !expanded },
        modifier = modifier,
        attachedToDeck = false,
    )
}

@Composable
internal fun OverviewQuotaCompactDock(
    usage: UsageSummary,
    expanded: Boolean,
    onToggle: () -> Unit,
    modifier: Modifier = Modifier,
    attachedToDeck: Boolean = true,
    referenceNow: Instant? = DisplayMapper.instant(usage.capturedAt),
) {
    val dock = remember(usage, referenceNow) { buildOverviewQuotaDockUiModel(usage, referenceNow) }
    if (dock.items.isEmpty()) return

    val colors = LocalSoftGlassColors.current
    val dark = LocalDarkTheme.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val chevronAngle by animateFloatAsState(
        targetValue = if (expanded) 90f else 0f,
        animationSpec = if (reduceMotion) snap() else AgentMotionSprings.disclosureSpec(),
        label = "额度抽屉展开方向",
    )
    val dockSubtleOverlay = when {
        !tint -> Color.Transparent
        dark -> Color(0xFF0B1018).copy(alpha = 0.18f)
        else -> Color.White.copy(alpha = 0.22f)
    }
    val pressIndication = if (reduceMotion) null else PressScaleIndication.Choice

    V3CardSegment(
        position = if (attachedToDeck) CardSegmentPosition.BOTTOM else CardSegmentPosition.SINGLE,
        cornerRadius = 22.dp,
        modifier = modifier,
        elevated = attachedToDeck,
    ) {
        Column(Modifier.fillMaxWidth().background(dockSubtleOverlay)) {
            if (attachedToDeck) {
                HorizontalDivider(thickness = 0.75.dp, color = colors.dividerSubtle)
            }
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(min = 48.dp)
                    .clickable(
                        interactionSource = null,
                        indication = pressIndication,
                        role = Role.Button,
                        onClick = onToggle,
                    )
                    .semantics {
                        stateDescription = if (expanded) "已展开" else "已折叠"
                        contentDescription = "额度概览，共 ${dock.items.size} 个 Agent"
                    }
                    .padding(start = 11.dp, end = 10.dp, top = 5.dp, bottom = 5.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "额度", color = colors.textSecondary, fontWeight = FontWeight.Bold,
                    style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
                    maxLines = 1, softWrap = false,
                )
                QuotaFittedChipsRow(items = dock.items, tint = tint, modifier = Modifier.weight(1f))
                MonitorChevron(Modifier.graphicsLayer { rotationZ = chevronAngle }, color = colors.textTertiary)
            }

            AnimateCollapsible(expanded = expanded, reducedMotion = reduceMotion) {
                Column(Modifier.fillMaxWidth()) {
                    HorizontalDivider(thickness = 0.75.dp, color = colors.dividerSubtle)
                    Column(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 11.dp, vertical = 9.dp),
                        verticalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        Row(
                            Modifier.fillMaxWidth()
                                .clickable(interactionSource = null, indication = null, role = Role.Button, onClick = onToggle),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                "已接入 ${dock.items.size} 个 Agent · 剩余额度与今日消耗",
                                modifier = Modifier.weight(1f, fill = false).padding(end = 6.dp),
                                color = colors.textTertiary, fontWeight = FontWeight.SemiBold,
                                style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.5.sp),
                                maxLines = 1, overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                dock.capturedTimeLabel, color = colors.textTertiary, fontWeight = FontWeight.SemiBold,
                                style = tabularStyle(MaterialTheme.typography.labelSmall).copy(fontSize = 10.5.sp),
                                maxLines = 1, softWrap = false,
                            )
                        }
                        for (item in dock.items) key(item.key) { QuotaExpandedSourceRow(item = item, tint = tint) }
                        Box(
                            Modifier.fillMaxWidth()
                                .heightIn(min = 42.dp)
                                .clip(SoftGlassShapes.capsule)
                                .background(
                                    if (tint) colors.textPrimary.copy(alpha = 0.045f) else colors.staleSoft,
                                    SoftGlassShapes.capsule,
                                )
                                .clickable(
                                    interactionSource = null,
                                    indication = pressIndication,
                                    role = Role.Button,
                                    onClick = onToggle,
                                )
                                .semantics { contentDescription = "收起额度详情" },
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                "收起额度",
                                color = colors.textSecondary,
                                style = MaterialTheme.typography.labelMedium,
                                fontWeight = FontWeight.SemiBold,
                                maxLines = 1,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun QuotaFittedChipsRow(items: List<QuotaSourceUiModel>, tint: Boolean, modifier: Modifier = Modifier) {
    val colors = LocalSoftGlassColors.current
    val moreBg = if (tint) colors.textPrimary.copy(alpha = 0.055f) else colors.staleSoft
    SubcomposeLayout(modifier) { constraints ->
        val gapPx = 5.dp.roundToPx()
        val availWidth = if (constraints.hasBoundedWidth) constraints.maxWidth else Int.MAX_VALUE / 2
        val unbounded = Constraints(maxHeight = constraints.maxHeight)
        val rawChips = subcompose("chips") {
            for (item in items) key(item.key) { QuotaMiniChip(item = item, tint = tint) }
        }.map { it.measure(unbounded) }
        val chipWidths = IntArray(rawChips.size) { rawChips[it].width }
        val probeW = if (items.size > 1) {
            subcompose("probe") { QuotaOverflowPill(items.size - 1, moreBg, colors.textTertiary) }
                .first().measure(unbounded).width
        } else 0
        val visibleCount = fitQuotaChipCount(chipWidths, availWidth, gapPx) { probeW }
        val overflow = (items.size - visibleCount).coerceAtLeast(0)
        val badge = if (overflow > 0) {
            subcompose("badge-$overflow") { QuotaOverflowPill(overflow, moreBg, colors.textTertiary) }
                .first().measure(unbounded)
        } else null
        val badgeReserve = if (badge != null) gapPx + badge.width else 0
        val shown = if (visibleCount == 1 && rawChips.isNotEmpty() && rawChips[0].width + badgeReserve > availWidth) {
            val maxChipW = (availWidth - badgeReserve).coerceAtLeast(1)
            listOf(
                subcompose("clamped-0") { QuotaMiniChip(item = items[0], tint = tint) }
                    .first().measure(Constraints(maxWidth = maxChipW, maxHeight = constraints.maxHeight)),
            )
        } else rawChips.take(visibleCount)
        val rowH = maxOf(shown.maxOfOrNull { it.height } ?: 0, badge?.height ?: 0, constraints.minHeight)
        val layoutW = if (constraints.hasBoundedWidth) constraints.maxWidth else {
            shown.sumOf { it.width } + gapPx * (shown.size - 1).coerceAtLeast(0) + badgeReserve
        }
        layout(layoutW, rowH) {
            var x = 0
            for (p in shown) {
                p.placeRelative(x, (rowH - p.height) / 2)
                x += p.width + gapPx
            }
            if (badge != null) {
                badge.placeRelative((layoutW - badge.width).coerceAtLeast(x), (rowH - badge.height) / 2)
            }
        }
    }
}

@Composable
private fun QuotaOverflowPill(overflowCount: Int, bg: Color, fg: Color) {
    Text(
        "+$overflowCount",
        Modifier.background(bg, SoftGlassShapes.capsule).padding(horizontal = 5.5.dp, vertical = 2.dp),
        color = fg, fontWeight = FontWeight.Bold,
        style = tabularStyle(MaterialTheme.typography.labelSmall).copy(fontSize = 10.sp),
        maxLines = 1, softWrap = false,
    )
}

@Composable
private fun QuotaMiniChip(
    item: QuotaSourceUiModel,
    tint: Boolean,
) {
    val colors = LocalSoftGlassColors.current
    val isProbeErr = item.stateBadge == QuotaStateBadge.PROBE_ERROR
    val chipBg = when {
        item.severity == QuotaSeverity.CRITICAL || (isProbeErr && item.severity == null) -> colors.failedSoft
        item.severity == QuotaSeverity.WARN || item.isAuthExpired -> colors.attentionSoft
        else -> if (tint) colors.textPrimary.copy(alpha = 0.042f) else colors.staleSoft
    }
    val textColor = when {
        item.severity == QuotaSeverity.CRITICAL || (isProbeErr && item.severity == null) -> colors.failed
        item.severity == QuotaSeverity.WARN || item.isAuthExpired -> colors.attention
        item.severity == QuotaSeverity.NORMAL -> colors.textPrimary
        else -> colors.textSecondary
    }
    val barColor = when (item.severity) {
        QuotaSeverity.CRITICAL -> colors.failed
        QuotaSeverity.WARN -> colors.attention
        QuotaSeverity.NORMAL -> colors.running
        null -> Color.Transparent
    }
    val trackColor = colors.dividerSubtle
    val bottomPad = if (item.showProgressBar) 6.dp else 4.dp
    val meterDraw = if (item.showProgressBar) {
        Modifier.drawWithContent {
            drawContent()
            val insetX = 4.5.dp.toPx()
            val barH = 2.dp.toPx()
            val barW = (size.width - insetX * 2f).coerceAtLeast(0f)
            val barY = (size.height - barH - 2.dp.toPx()).coerceAtLeast(0f)
            val radius = CornerRadius(barH / 2f, barH / 2f)
            if (barW > 0f) {
                drawRoundRect(trackColor, Offset(insetX, barY), Size(barW, barH), radius)
                val fillW = (barW * item.progressFraction).coerceIn(0f, barW)
                if (fillW > 0f) drawRoundRect(barColor, Offset(insetX, barY), Size(fillW, barH), radius)
            }
        }
    } else {
        Modifier
    }

    Row(
        modifier = Modifier
            .clip(quotaMiniChipShape)
            .background(chipBg, quotaMiniChipShape)
            .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, quotaMiniChipShape) else Modifier)
            .then(meterDraw)
            .padding(start = 5.dp, end = 6.5.dp, top = 4.dp, bottom = bottomPad),
        horizontalArrangement = Arrangement.spacedBy(4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        AgentBrandHaloIcon(brand = item.brand, visualSize = 16.dp)
        Text(
            text = item.compactChipText,
            color = textColor,
            style = tabularStyle(MaterialTheme.typography.labelSmall).copy(
                fontSize = if (item.showProgressBar) 11.5.sp else 10.5.sp,
            ),
            fontWeight = if (item.showProgressBar) FontWeight.Bold else FontWeight.SemiBold,
            maxLines = 1,
            softWrap = false,
        )
    }
}

@Composable
private fun QuotaExpandedSourceRow(item: QuotaSourceUiModel, tint: Boolean) {
    val colors = LocalSoftGlassColors.current
    val singleColumnWindows = LocalDensity.current.fontScale >= 1.25f || item.windows.size <= 1
    val rowBg = if (tint) colors.textPrimary.copy(alpha = 0.036f) else colors.staleSoft
    val badgeBg = if (tint) colors.textPrimary.copy(alpha = 0.055f) else colors.cardFillLowFx

    Column(
        modifier = Modifier.fillMaxWidth().clip(quotaExpandedRowShape).background(rowBg, quotaExpandedRowShape)
            .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, quotaExpandedRowShape) else Modifier)
            .padding(horizontal = 9.dp, vertical = 7.dp),
        verticalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            Row(
                Modifier.weight(1f, fill = false).padding(end = 6.dp),
                Arrangement.spacedBy(6.dp),
                Alignment.CenterVertically,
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
                        Modifier.background(stateBg, tokenBadgeShape).padding(horizontal = 5.5.dp, vertical = 1.5.dp),
                        color = stateFg,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        softWrap = false,
                        style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.sp),
                    )
                }
            }
            if (item.todayBadgeText != null) {
                Text(
                    item.todayBadgeText,
                    Modifier.background(badgeBg, tokenBadgeShape).padding(horizontal = 6.dp, vertical = 2.dp),
                    color = colors.textSecondary, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false,
                    style = tabularStyle(MaterialTheme.typography.labelSmall.copy(fontSize = 10.5.sp, fontFamily = FontFamily.Monospace)),
                )
            }
        }

        if (item.windows.isNotEmpty()) {
            if (singleColumnWindows) {
                for (win in item.windows) QuotaRemainingWindowCell(win, Modifier.fillMaxWidth())
            } else {
                for (pair in item.windows.chunked(2)) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        QuotaRemainingWindowCell(pair[0], Modifier.weight(1f))
                        if (pair.size > 1) QuotaRemainingWindowCell(pair[1], Modifier.weight(1f)) else Spacer(Modifier.weight(1f))
                    }
                }
            }
        }

        if (item.detailLine != null) {
            Text(
                item.detailLine, color = colors.textTertiary, maxLines = 2, overflow = TextOverflow.Ellipsis,
                style = tabularStyle(MaterialTheme.typography.labelSmall.copy(fontSize = 10.5.sp)),
            )
        }
    }
}

@Composable
private fun QuotaRemainingWindowCell(window: QuotaWindowUiModel, modifier: Modifier = Modifier) {
    val colors = LocalSoftGlassColors.current
    val accent = when (window.severity) {
        QuotaSeverity.CRITICAL -> colors.failed
        QuotaSeverity.WARN -> colors.attention
        QuotaSeverity.NORMAL -> colors.running
    }
    val metaColor = when (window.severity) {
        QuotaSeverity.CRITICAL -> colors.failed
        QuotaSeverity.WARN -> colors.attention
        QuotaSeverity.NORMAL -> colors.textSecondary
    }
    Column(modifier = modifier, verticalArrangement = Arrangement.spacedBy(3.dp)) {
        Row(Modifier.fillMaxWidth(), Arrangement.SpaceBetween, Alignment.CenterVertically) {
            Text(
                window.label, Modifier.weight(1f, fill = false).padding(end = 4.dp),
                color = colors.textSecondary, maxLines = 1, overflow = TextOverflow.Ellipsis,
                style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.5.sp),
                fontWeight = if (window.isPrimaryPool) FontWeight.Bold else FontWeight.SemiBold,
            )
            Text(
                window.metaText, color = metaColor, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false,
                style = tabularStyle(MaterialTheme.typography.labelSmall.copy(fontSize = 10.5.sp)),
            )
        }
        Box(Modifier.fillMaxWidth().height(4.dp).clip(quotaTrackShape).background(colors.dividerSubtle, quotaTrackShape)) {
            if (window.progressFraction > 0f) {
                Box(Modifier.fillMaxWidth(window.progressFraction).fillMaxHeight().background(accent, quotaTrackShape))
            }
        }
    }
}
