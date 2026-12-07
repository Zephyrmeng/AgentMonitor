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

private val kpiRailShape = RoundedCornerShape(13.dp)
private val kpiCellShape = RoundedCornerShape(10.dp)
private val deckBannerShape = RoundedCornerShape(10.dp)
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
    hasAttachedQuotaDock: Boolean = false,
    modifier: Modifier = Modifier,
) {
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val link = DisplayMapper.link(transport, snapshot)
    val showOffline = showsCachedSnapshot(transport, snapshot)
    val segmentPosition = if (hasAttachedQuotaDock) CardSegmentPosition.TOP else CardSegmentPosition.SINGLE

    V3CardSegment(position = segmentPosition, cornerRadius = 22.dp, modifier = modifier, elevated = true) {
        Column(Modifier.fillMaxWidth()) {
            DeckSingleTopBar(
                link, snapshot, queue, activeProfile, reduceMotion,
                onHostClick = onProfileClick ?: onOpenDiagnostics,
                onOpenAttention = onOpenAttention, onOpenDiagnostics = onOpenDiagnostics,
            )
            AnimateCollapsible(expanded = showOffline, reducedMotion = reduceMotion) {
                DeckOfflineBanner(link, snapshot, onOpenDiagnostics)
            }
            if (snapshot != null) {
                val counts = remember(snapshot) { overviewCounts(snapshot) }
                Box(Modifier.fillMaxWidth().padding(start = 10.dp, end = 10.dp, bottom = 5.dp)) {
                    RunFilterBar(counts, filter, onFilter)
                }
            }
        }
    }
}

@Composable
private fun DeckSingleTopBar(
    link: LinkHealth,
    snapshot: MonitorSnapshot?,
    queue: AttentionQueue,
    activeProfile: ConnectionProfile?,
    reduceMotion: Boolean,
    onHostClick: () -> Unit,
    onOpenAttention: () -> Unit,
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
    val compactHeader = LocalDensity.current.fontScale >= 1.2f
    val hostHeader = remember(activeProfile, link, compactHeader) { resolveDeckHostHeader(activeProfile, link, compactHeader) }
    val syncTime = remember(snapshot?.dataAsOf, snapshot?.generatedAt) { commandDeckSyncTime(snapshot) }
    val pillText = remember(snapshot != null, queue, compactHeader) {
        if (snapshot != null) compactAttentionPillText(queue, compactHeader) else null
    }

    Row(
        Modifier.fillMaxWidth().heightIn(min = 48.dp)
            .padding(start = if (compactHeader) 9.dp else 11.dp, end = if (compactHeader) 8.dp else 10.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            Modifier.weight(1f, fill = false)
                .heightIn(min = 48.dp)
                .springPress(onClick = onHostClick)
                .padding(end = if (compactHeader) 3.dp else 6.dp),
            horizontalArrangement = Arrangement.spacedBy(if (compactHeader) 4.dp else 5.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(Modifier.size(13.dp).background(dotGlow, CircleShape), contentAlignment = Alignment.Center) {
                Box(Modifier.size(7.dp).background(dotInk, CircleShape))
            }
            AnimatedContent(
                targetState = hostHeader.title,
                modifier = Modifier.weight(1f, fill = false),
                transitionSpec = {
                    if (reduceMotion) EnterTransition.None togetherWith ExitTransition.None
                    else fadeIn(AgentMotionSprings.swapSpec()) togetherWith fadeOut(AgentMotionSprings.swapSpec())
                },
                label = "主机与链路状态切换",
            ) { title ->
                Text(
                    title, color = colors.textPrimary, fontWeight = FontWeight.Bold,
                    style = MaterialTheme.typography.labelLarge.copy(fontSize = 13.sp),
                    maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
            }
            if (hostHeader.modeLabel != null) {
                AnimatedContent(
                    targetState = hostHeader.modeLabel,
                    transitionSpec = {
                        if (reduceMotion) EnterTransition.None togetherWith ExitTransition.None
                        else fadeIn(AgentMotionSprings.swapSpec()) togetherWith fadeOut(AgentMotionSprings.swapSpec())
                    },
                    label = "通道状态切换",
                ) { mode ->
                    Text(
                        "· $mode", color = colors.textSecondary, fontWeight = FontWeight.Medium,
                        style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.5.sp),
                        maxLines = 1, softWrap = false,
                    )
                }
            }
            MonitorChevron(color = colors.textTertiary)
        }

        Row(
            horizontalArrangement = Arrangement.spacedBy(if (compactHeader) 3.dp else 5.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Row(
                Modifier.heightIn(min = 48.dp)
                    .springPress(onClick = onOpenDiagnostics)
                    .semantics { contentDescription = "只读监控，同步时间 $syncTime" }
                    .padding(horizontal = 3.dp),
                horizontalArrangement = Arrangement.spacedBy(3.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                V3LockIcon(color = colors.textTertiary, size = 11.dp)
                Text(
                    syncTime, color = colors.textTertiary, fontWeight = FontWeight.Medium,
                    style = tabularStyle(MaterialTheme.typography.labelSmall).copy(fontSize = 11.sp),
                    maxLines = 1, softWrap = false,
                )
            }
            if (pillText != null) {
                val pillFg = if (queue.hasFailure) colors.failed else colors.attention
                val pillBg = if (queue.hasFailure) colors.failedSoft else colors.attentionSoft
                val fullAttentionDesc = remember(queue) { attentionStripText(queue) ?: pillText }
                Box(
                    Modifier.heightIn(min = 48.dp).springPress(onClick = onOpenAttention)
                        .semantics { contentDescription = "$fullAttentionDesc，查看关注" },
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        pillText,
                        Modifier.background(pillBg, SoftGlassShapes.capsule)
                            .then(if (!tint) Modifier.border(0.75.dp, pillFg, SoftGlassShapes.capsule) else Modifier)
                            .padding(horizontal = 7.dp, vertical = 3.dp),
                        color = pillFg, fontWeight = FontWeight.Bold,
                        style = tabularStyle(MaterialTheme.typography.labelSmall).copy(fontSize = 11.sp),
                        maxLines = 1, softWrap = false,
                    )
                }
            }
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
        val twoColumns = maxWidth < 300.dp || density.fontScale >= 1.25f
        val rows = remember(twoColumns) { capsuleRows(DECK_KPI_FILTERS, twoColumns) }
        val trackFill = if (tint) colors.textPrimary.copy(alpha = 0.038f) else colors.staleSoft

        @Suppress("DEPRECATION")
        MultiMeasureLayout(
            modifier = Modifier.fillMaxWidth().selectableGroup(),
            content = {
                Box(
                    Modifier.clip(kpiRailShape)
                        .background(trackFill, kpiRailShape)
                        .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, kpiRailShape) else Modifier),
                )
                Box(propagateMinConstraints = true) { KpiSliderSurface(kpiCellShape) }
                for (cell in cells) key(cell.filter) {
                    KpiRailCellView(
                        cell = cell,
                        selected = cell.filter == selected,
                        twoColumns = twoColumns,
                        reduceMotion = reduceMotion,
                        interaction = interactions.getValue(cell.filter),
                        onClick = { onFilter(filter.toggle(cell.filter)) },
                    )
                }
            },
        ) { measurables, constraints ->
            val padPx = 3.dp.roundToPx()
            val gapPx = 2.dp.roundToPx()
            val touchInsetY = if (twoColumns) 0 else 5.dp.roundToPx()
            val inner = constraints.offset(-2 * padPx, 0)
            val placed = ArrayList<MeasuredKpiCell>(cells.size)
            var contentWidth = 0
            var rowTop = 0
            for ((rowIndex, row) in rows.withIndex()) {
                if (rowIndex > 0) rowTop += gapPx
                val rowGap = if (inner.hasBoundedWidth && row.size > 1) minOf(gapPx, inner.maxWidth / (row.size - 1)) else gapPx
                val slotSpace = if (inner.hasBoundedWidth) inner.maxWidth - (row.size - 1) * rowGap else 0
                val maxHeight = if (inner.hasBoundedHeight) (inner.maxHeight - rowTop).coerceAtLeast(0) else Constraints.Infinity
                val firstSlot = 2 + placed.size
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
                    placed += MeasuredKpiCell(slot, x, rowTop, rowHeight)
                    x += slot.width + rowGap
                }
                contentWidth = maxOf(contentWidth, x - padPx - rowGap)
                rowTop += rowHeight
            }
            val width = constraints.constrainWidth(contentWidth + 2 * padPx)
            val height = constraints.constrainHeight(rowTop)
            val trackTop = (touchInsetY - padPx).coerceAtLeast(0)
            val trackBottom = (height - (touchInsetY - padPx).coerceAtLeast(0)).coerceAtLeast(trackTop)
            val trackPlaceable = measurables[0].measure(
                Constraints.fixed(width.coerceAtLeast(0), (trackBottom - trackTop).coerceAtLeast(0)),
            )
            val bounds = DECK_KPI_FILTERS.zip(placed).associate { (choice, slot) ->
                val left = if (layoutDirection == LayoutDirection.Rtl) width - slot.x - slot.placeable.width else slot.x
                val pillTop = (slot.y + touchInsetY).coerceAtMost(slot.y + slot.rowHeight)
                val pillBottom = (slot.y + slot.rowHeight - touchInsetY).coerceAtLeast(pillTop)
                choice to Rect(
                    left.toFloat(),
                    pillTop.toFloat(),
                    (left + slot.placeable.width).toFloat(),
                    pillBottom.toFloat(),
                )
            }
            layout(width, height) {
                trackPlaceable.place(0, trackTop)
                motion.update(bounds, selected, reduceMotion)
                motion.rectangle?.let { rect ->
                    measurables[1].measure(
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
                0.5f to Color.Transparent,
                1f to Color.Transparent,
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
    twoColumns: Boolean,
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
        KpiCellTone.MUTED -> colors.textTertiary
    }

    Box(
        Modifier.heightIn(min = 48.dp)
            .then(if (focused) Modifier.border(1.dp, colors.accentPrimary, kpiCellShape) else Modifier)
            .selectable(selected, interactionSource = interaction, indication = null, role = Role.Tab, onClick = onClick)
            .semantics { contentDescription = "${cell.label} ${cell.count}" }
            .padding(horizontal = if (twoColumns) 8.dp else 3.dp),
        contentAlignment = Alignment.Center,
    ) {
        Row(
            Modifier.animatePressScale(
                pressedScale = AgentMotionSprings.SCALE_PRESS,
                reducedMotion = reduceMotion,
                interactionSource = interaction,
            ),
            horizontalArrangement = Arrangement.spacedBy(3.5.dp, Alignment.CenterHorizontally),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                cell.label, Modifier.weight(1f, fill = false),
                color = if (selected) colors.textPrimary else colors.textSecondary,
                style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.5.sp),
                fontWeight = if (selected) FontWeight.Bold else FontWeight.SemiBold,
                maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
            Text(
                cell.count.toString(), color = numColor, fontWeight = FontWeight.Bold,
                style = tabularStyle(MaterialTheme.typography.labelMedium).copy(fontSize = 12.5.sp),
                maxLines = 1, softWrap = false,
            )
        }
    }
}

@Composable
private fun DeckOfflineBanner(
    link: LinkHealth,
    snapshot: MonitorSnapshot?,
    onOpenDiagnostics: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val fg = if (link == LinkHealth.COLLECTOR_STALE) colors.attention else colors.textPrimary
    val fill = if (link == LinkHealth.COLLECTOR_STALE) colors.attentionSoft else colors.staleSoft
    val label = remember(link, snapshot?.dataAsOf, snapshot?.generatedAt) { offlineBannerLabel(link, snapshot) }
    Box(
        Modifier.fillMaxWidth()
            .padding(horizontal = 10.dp)
            .heightIn(min = 48.dp)
            .choicePressScale(onClick = onOpenDiagnostics),
        contentAlignment = Alignment.Center,
    ) {
        Row(
            Modifier.fillMaxWidth()
                .clip(deckBannerShape)
                .background(fill, deckBannerShape)
                .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, deckBannerShape) else Modifier)
                .padding(horizontal = 10.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                label, Modifier.weight(1f), color = fg, fontWeight = FontWeight.SemiBold,
                style = tabularStyle(MaterialTheme.typography.labelSmall).copy(fontSize = 11.sp),
                maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
            Text(
                "诊断 →", color = colors.accentPrimary, fontWeight = FontWeight.Bold,
                style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
                maxLines = 1, softWrap = false,
            )
        }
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
            .heightIn(min = 48.dp)
            .padding(horizontal = 12.dp, vertical = 9.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text,
            Modifier.weight(1f),
            color = foreground,
            style = tabularStyle(MaterialTheme.typography.labelMedium),
            fontWeight = FontWeight.SemiBold,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        Text(
            "查看 →",
            color = foreground,
            style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
        )
    }
}
