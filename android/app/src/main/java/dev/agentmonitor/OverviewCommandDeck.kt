package dev.agentmonitor

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.layout.MultiMeasureLayout
import androidx.compose.ui.layout.Placeable
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.constrainHeight
import androidx.compose.ui.unit.constrainWidth
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.offset
import androidx.compose.ui.unit.sp
import kotlin.math.roundToInt

private val kpiRailShape = RoundedCornerShape(16.dp)
private val kpiCellShape = RoundedCornerShape(12.dp)
private val deckBannerShape = RoundedCornerShape(14.dp)
private val deckStripShape = RoundedCornerShape(13.dp)

@Composable
internal fun OverviewCommandDeck(
    snapshot: MonitorSnapshot?,
    transport: TransportState,
    queue: AttentionQueue,
    filter: RunFilter,
    onFilter: (RunFilter) -> Unit,
    onOpenAttention: () -> Unit,
    onOpenDiagnostics: () -> Unit,
    activeProfile: ConnectionProfile? = null,
    onProfileClick: (() -> Unit)? = null,
) {
    val colors = LocalSoftGlassColors.current
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val link = DisplayMapper.link(transport, snapshot)
    val showOffline = showsCachedSnapshot(transport, snapshot)
    val attentionText = remember(queue) { attentionStripText(queue) }
    val computerLabel = remember(activeProfile) { activeComputerChipLabel(activeProfile) }

    MonitorCard(
        cornerRadius = 24.dp,
        insideMargin = PaddingValues(horizontal = 14.dp, vertical = 12.dp),
        tintedFill = colors.cardElevatedFill,
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            DeckTopBar(link, snapshot, reduceMotion, onOpenDiagnostics)
            if (computerLabel != null) {
                DeckActiveComputerChip(computerLabel, onProfileClick)
            }
            if (snapshot != null) {
                val counts = remember(snapshot) { overviewCounts(snapshot) }
                RunFilterBar(counts, filter, onFilter)
            }
            AnimateCollapsible(expanded = showOffline, reducedMotion = reduceMotion) {
                DeckOfflineBanner(link, snapshot, onOpenDiagnostics)
            }
            AnimateCollapsible(expanded = snapshot != null && attentionText != null, reducedMotion = reduceMotion) {
                OverviewConclusionCard(queue, onOpenAttention)
            }
        }
    }
}

@Composable
private fun DeckActiveComputerChip(label: String, onClick: (() -> Unit)?) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val pillFill = if (tint) colors.textPrimary.copy(alpha = 0.05f) else colors.staleSoft
    val pressMod = if (onClick != null) Modifier.springPress(onClick = onClick) else Modifier
    Row(
        Modifier.clip(SoftGlassShapes.capsule)
            .background(pillFill, SoftGlassShapes.capsule)
            .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, SoftGlassShapes.capsule) else Modifier)
            .then(pressMod)
            .heightIn(min = 28.dp)
            .padding(horizontal = 10.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            label,
            Modifier.weight(1f, fill = false),
            color = colors.textSecondary,
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        if (onClick != null) MonitorChevron(color = colors.textTertiary)
    }
}

@Composable
private fun DeckTopBar(
    link: LinkHealth,
    snapshot: MonitorSnapshot?,
    reduceMotion: Boolean,
    onOpenDiagnostics: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val (dotInk, dotGlow) = when (link) {
        LinkHealth.ONLINE -> colors.running to colors.runningSoft
        LinkHealth.COLLECTOR_STALE -> colors.attention to colors.attentionSoft
        LinkHealth.RELAY_DISCONNECTED -> colors.failed to colors.failedSoft
        LinkHealth.UNSYNCED -> colors.stale to colors.staleSoft
    }
    val pillFill = if (tint) colors.textPrimary.copy(alpha = 0.055f) else colors.staleSoft
    val syncTime = remember(snapshot?.dataAsOf, snapshot?.generatedAt) { commandDeckSyncTime(snapshot) }

    Row(
        Modifier.fillMaxWidth().heightIn(min = 38.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            Modifier.weight(1f, fill = false)
                .clip(SoftGlassShapes.capsule)
                .background(pillFill, SoftGlassShapes.capsule)
                .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, SoftGlassShapes.capsule) else Modifier)
                .springPress(onClick = onOpenDiagnostics)
                .heightIn(min = 36.dp)
                .padding(start = 8.dp, end = 10.dp, top = 5.dp, bottom = 5.dp),
            horizontalArrangement = Arrangement.spacedBy(7.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(Modifier.size(14.dp).background(dotGlow, CircleShape), contentAlignment = Alignment.Center) {
                Box(Modifier.size(8.dp).background(dotInk, CircleShape))
            }
            AnimatedContent(
                targetState = link.overviewLabel(),
                transitionSpec = {
                    if (reduceMotion) EnterTransition.None togetherWith ExitTransition.None
                    else fadeIn(AgentMotionSprings.swapSpec()) togetherWith fadeOut(AgentMotionSprings.swapSpec())
                },
                label = "链路状态切换",
            ) { label ->
                Text(
                    label, color = colors.textPrimary, style = MaterialTheme.typography.labelLarge,
                    fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
            }
            MonitorChevron(color = colors.textTertiary)
        }

        Row(
            Modifier.padding(start = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "只读",
                Modifier.background(pillFill, SoftGlassShapes.capsule).padding(horizontal = 7.dp, vertical = 2.dp),
                color = colors.textSecondary, style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.SemiBold, maxLines = 1,
            )
            Text(
                syncTime, color = colors.textSecondary,
                style = tabularStyle(MaterialTheme.typography.labelMedium), fontWeight = FontWeight.Medium, maxLines = 1,
            )
        }
    }
}

private data class MeasuredKpiCell(val placeable: Placeable, val x: Int, val y: Int, val rowHeight: Int)

@Composable
internal fun KpiSlidingFilterRail(
    counts: MonitorSummary,
    filter: RunFilter,
    onFilter: (RunFilter) -> Unit,
) {
    val cells = remember(counts) { buildDeckKpiCells(counts) }
    val selected = activeDeckFilter(filter)
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val density = LocalDensity.current
    val direction = LocalLayoutDirection.current
    val scope = rememberCoroutineScope()
    val motion = remember(density.density, density.fontScale, direction) {
        CapsuleMotion<RunFilter>(scope, AgentMotionSprings.selection())
    }
    val interactions = remember { DECK_KPI_FILTERS.associateWith { MutableInteractionSource() } }
    DisposableEffect(motion) { onDispose { motion.cancelAnimation() } }

    BoxWithConstraints(Modifier.fillMaxWidth()) {
        val twoColumns = maxWidth < 300.dp || (density.fontScale >= 1.25f && maxWidth < 370.dp)
        val rows = remember(twoColumns) { capsuleRows(DECK_KPI_FILTERS, twoColumns) }
        val trackFill = if (tint) colors.textPrimary.copy(alpha = 0.05f) else colors.staleSoft

        @Suppress("DEPRECATION")
        MultiMeasureLayout(
            modifier = Modifier.fillMaxWidth()
                .clip(kpiRailShape)
                .background(trackFill, kpiRailShape)
                .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, kpiRailShape) else Modifier)
                .selectableGroup(),
            content = {
                Box(propagateMinConstraints = true) { KpiSliderSurface(kpiCellShape) }
                for (cell in cells) key(cell.filter) {
                    KpiRailCellView(
                        cell = cell, selected = cell.filter == selected, reduceMotion = reduceMotion,
                        interaction = interactions.getValue(cell.filter),
                        onClick = { onFilter(filter.toggle(cell.filter)) },
                    )
                }
            },
        ) { measurables, constraints ->
            val padPx = 4.dp.roundToPx()
            val gapPx = 4.dp.roundToPx()
            val inner = constraints.offset(-2 * padPx, -2 * padPx)
            val placed = ArrayList<MeasuredKpiCell>(cells.size)
            var contentWidth = 0
            var rowTop = 0
            for ((rowIndex, row) in rows.withIndex()) {
                if (rowIndex > 0) rowTop += gapPx
                val rowGap = if (inner.hasBoundedWidth && row.size > 1) minOf(gapPx, inner.maxWidth / (row.size - 1)) else gapPx
                val slotSpace = if (inner.hasBoundedWidth) inner.maxWidth - (row.size - 1) * rowGap else 0
                val maxHeight = if (inner.hasBoundedHeight) (inner.maxHeight - rowTop).coerceAtLeast(0) else Constraints.Infinity
                val firstSlot = 1 + placed.size
                val naturalRow = row.indices.map { col ->
                    val width = slotSpace / row.size + if (col < slotSpace % row.size) 1 else 0
                    val slotConstraints = if (inner.hasBoundedWidth) Constraints(width, width, maxHeight = maxHeight)
                    else Constraints(maxHeight = maxHeight)
                    measurables[firstSlot + col].measure(slotConstraints)
                }
                val rowHeight = naturalRow.maxOf { it.height }
                var x = padPx
                for ((col, natural) in naturalRow.withIndex()) {
                    val slot = if (natural.height == rowHeight) natural
                    else measurables[firstSlot + col].measure(Constraints.fixed(natural.width, rowHeight))
                    placed += MeasuredKpiCell(slot, x, padPx + rowTop, rowHeight)
                    x += slot.width + rowGap
                }
                contentWidth = maxOf(contentWidth, x - padPx - rowGap)
                rowTop += rowHeight
            }
            val width = constraints.constrainWidth(contentWidth + 2 * padPx)
            val height = constraints.constrainHeight(rowTop + 2 * padPx)
            val bounds = DECK_KPI_FILTERS.zip(placed).associate { (choice, slot) ->
                val left = if (layoutDirection == LayoutDirection.Rtl) width - slot.x - slot.placeable.width else slot.x
                choice to Rect(left.toFloat(), slot.y.toFloat(),
                    (left + slot.placeable.width).toFloat(), (slot.y + slot.rowHeight).toFloat())
            }
            layout(width, height) {
                motion.update(bounds, selected, reduceMotion)
                motion.rectangle?.let { rect ->
                    measurables[0].measure(
                        Constraints.fixed(rect.width.roundToInt().coerceAtLeast(0), rect.height.roundToInt().coerceAtLeast(0)),
                    ).place(rect.left.roundToInt(), rect.top.roundToInt())
                }
                for (slot in placed) slot.placeable.placeRelative(slot.x, slot.y)
            }
        }
    }
}

@Composable
private fun KpiSliderSurface(shape: Shape) {
    val colors = LocalSoftGlassColors.current
    val tinted = LocalResolvedEffect.current.useLightSurfaceTint
    val dark = colors == darkColors
    val base = Modifier.background(kpiSliderFill(dark, tinted), shape)
    val surface = if (tinted) {
        val rim = remember(dark) {
            Brush.verticalGradient(
                0f to Color.White.copy(alpha = if (dark) 0.16f else 0.95f),
                0.5f to Color.Transparent, 1f to Color.Transparent,
            )
        }
        Modifier.shadow(if (dark) 0.dp else 1.5.dp, shape).then(base).border(0.75.dp, rim, shape)
    } else {
        base.border(1.dp, colors.lowFxBorder, shape)
    }
    Spacer(surface)
}

@Composable
private fun KpiRailCellView(
    cell: DeckKpiCell,
    selected: Boolean,
    reduceMotion: Boolean,
    interaction: MutableInteractionSource,
    onClick: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val focused by interaction.collectIsFocusedAsState()
    val numColor = when (cell.tone) {
        KpiCellTone.NEUTRAL -> colors.textPrimary
        KpiCellTone.WARN -> colors.attention
        KpiCellTone.RUN -> colors.running
        KpiCellTone.FAIL -> colors.failed
    }

    Box(
        Modifier.heightIn(min = 52.dp)
            .then(if (focused) Modifier.border(1.dp, colors.accentPrimary, kpiCellShape) else Modifier)
            .selectable(selected, interactionSource = interaction, indication = null, role = Role.Tab, onClick = onClick)
            .semantics { contentDescription = "${cell.label} ${cell.count}" }
            .padding(horizontal = 9.dp, vertical = 7.dp),
        contentAlignment = Alignment.CenterStart,
    ) {
        Column(
            Modifier.animatePressScale(
                pressedScale = AgentMotionSprings.SCALE_PRESS,
                reducedMotion = reduceMotion,
                interactionSource = interaction,
            ),
            verticalArrangement = Arrangement.spacedBy(2.dp),
        ) {
            Text(
                cell.label, color = if (selected) colors.textPrimary else colors.textSecondary,
                style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
                fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Medium,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
            KpiCountText(cell.count, numColor, reduceMotion)
        }
    }
}

@Composable
private fun KpiCountText(count: Int, color: Color, reduceMotion: Boolean) {
    val style = tabularStyle(MaterialTheme.typography.titleLarge).copy(
        fontSize = 20.sp, lineHeight = 24.sp, fontWeight = FontWeight.Bold,
    )
    SlidingNumber(value = count, style = style, color = color, reducedMotion = reduceMotion)
}

@Composable
private fun DeckOfflineBanner(
    link: LinkHealth,
    snapshot: MonitorSnapshot?,
    onOpenDiagnostics: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val fill = if (link == LinkHealth.COLLECTOR_STALE) colors.attentionSoft else colors.staleSoft
    val label = remember(link, snapshot?.dataAsOf, snapshot?.generatedAt) { offlineBannerLabel(link, snapshot) }
    Row(
        Modifier.fillMaxWidth()
            .clip(deckBannerShape)
            .background(fill, deckBannerShape)
            .border(1.dp, if (tint) colors.cardBorder else colors.lowFxBorder, deckBannerShape)
            .choicePressScale(onClick = onOpenDiagnostics)
            .heightIn(min = 44.dp)
            .padding(horizontal = 12.dp, vertical = 9.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            label, Modifier.weight(1f), color = colors.textPrimary,
            style = tabularStyle(MaterialTheme.typography.bodySmall), fontWeight = FontWeight.Medium,
            maxLines = 2, overflow = TextOverflow.Ellipsis,
        )
        Text("诊断 →", color = colors.accentPrimary, style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.SemiBold, maxLines = 1)
    }
}

@Composable
internal fun DeckAttentionStrip(queue: AttentionQueue, onOpenAttention: () -> Unit) {
    val text = remember(queue) { attentionStripText(queue) } ?: return
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val foreground = if (queue.hasFailure) colors.failed else colors.attention
    val background = if (queue.hasFailure) colors.failedSoft else colors.attentionSoft
    Row(
        Modifier.fillMaxWidth()
            .clip(deckStripShape)
            .background(background, deckStripShape)
            .border(1.dp, if (tint) foreground.copy(alpha = 0.28f) else foreground, deckStripShape)
            .choicePressScale(onClick = onOpenAttention)
            .heightIn(min = 44.dp)
            .padding(horizontal = 12.dp, vertical = 9.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text, Modifier.weight(1f), color = foreground,
            style = tabularStyle(MaterialTheme.typography.labelMedium), fontWeight = FontWeight.SemiBold,
            maxLines = 2, overflow = TextOverflow.Ellipsis,
        )
        Text("查看 →", color = foreground, style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.SemiBold, maxLines = 1)
    }
}
