package dev.agentmonitor

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.time.LocalDate
import java.time.ZoneId
import kotlin.math.pow

private val monogramShape = RoundedCornerShape(9.dp)

@Immutable
internal data class OverviewRunUiModel(
    val key: String,
    val runId: String,
    val title: String,
    val workState: WorkState,
    val stateBadgeText: String,
    val sourceLabel: String,
    val observedLabel: String,
    val isWaitingLabel: Boolean,
    val worktreeAlias: String?,
    val disambiguation: String?,
    val childCount: Int,
    val activityLine: String?,
    val failureReason: String?,
    val depth: Int,
    val isLastChild: Boolean,
    val ancestorGuides: List<Boolean>,
    val highlight: RunHighlight?,
)

internal fun buildOverviewRunUiModel(
    row: ProjectTreeRow.RunItem,
    pending: PendingItem?,
    dataAsOf: String?,
    childCount: Int,
    titles: SnapshotTitles,
    highlight: RunHighlight?,
    today: LocalDate? = null,
    zoneId: ZoneId = ZoneId.systemDefault(),
): OverviewRunUiModel {
    val run = row.run
    val waitLabel = pending?.takeUnless { run.workState == WorkState.FAILED }?.let {
        waitedDurationLabel(it.waitingSince, dataAsOf)
            ?: "等待自 ${compactObservedTime(it.waitingSince, today, zoneId)}"
    }
    return OverviewRunUiModel(
        key = row.key,
        runId = run.runId,
        title = row.title,
        workState = run.workState,
        stateBadgeText = "${DisplayMapper.workSymbol(run.workState)} ${DisplayMapper.work(run.workState)}",
        sourceLabel = DisplayMapper.source(run.source),
        observedLabel = waitLabel ?: compactObservedTime(run.stateObservedAt, today, zoneId),
        isWaitingLabel = waitLabel != null,
        worktreeAlias = run.worktreeId?.let(DisplayMapper::alias),
        disambiguation = titles.overviewDisambiguation(run),
        childCount = childCount,
        activityLine = DisplayMapper.activityLine(run),
        failureReason = failureReasonLine(run, today, zoneId),
        depth = row.depth,
        isLastChild = row.isLastChild,
        ancestorGuides = row.ancestorGuides,
        highlight = highlight,
    )
}

@Immutable
internal sealed interface OverviewProjectUiRow {
    val key: String

    @Immutable
    data class GroupHeading(val row: ProjectTreeRow.GroupHeader) : OverviewProjectUiRow {
        override val key: String get() = row.key
    }

    @Immutable
    data class RunCard(val model: OverviewRunUiModel) : OverviewProjectUiRow {
        override val key: String get() = model.key
    }
}

@Immutable
internal data class OverviewProjectUiSection(
    val header: ProjectTreeRow.ProjectHeader,
    val rows: List<OverviewProjectUiRow>,
)

internal fun projectOverviewSections(
    sections: List<ProjectCardSection>,
    pendingByRunId: Map<String, PendingItem>,
    dataAsOf: String?,
    childCounts: Map<String, Int>,
    titles: SnapshotTitles,
    highlights: Map<String, RunHighlight>,
    today: LocalDate? = null,
    zoneId: ZoneId = ZoneId.systemDefault(),
): List<OverviewProjectUiSection> = sections.map { section ->
    OverviewProjectUiSection(
        header = section.header,
        rows = section.rows.mapNotNull { row ->
            when (row) {
                is ProjectTreeRow.GroupHeader -> OverviewProjectUiRow.GroupHeading(row)
                is ProjectTreeRow.RunItem -> OverviewProjectUiRow.RunCard(
                    buildOverviewRunUiModel(
                        row = row,
                        pending = pendingByRunId[row.run.runId],
                        dataAsOf = dataAsOf,
                        childCount = childCounts[row.run.runId] ?: 0,
                        titles = titles,
                        highlight = highlights[row.run.runId],
                        today = today,
                        zoneId = zoneId,
                    ),
                )
                is ProjectTreeRow.ProjectHeader -> null
            }
        },
    )
}

@Composable
internal fun Modifier.choicePressScale(enabled: Boolean = true, onClick: () -> Unit): Modifier {
    val interaction = remember { MutableInteractionSource() }
    return animatePressScale(
        pressedScale = AgentMotionSprings.SCALE_CHOICE,
        enabled = enabled,
        interactionSource = interaction,
    ).clickable(interactionSource = interaction, indication = null, enabled = enabled, role = Role.Button, onClick = onClick)
}

@Composable
internal fun OverviewSummary(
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
    OverviewCommandDeck(
        snapshot, transport, queue, filter, onFilter, onOpenAttention, onOpenDiagnostics,
        activeProfile = activeProfile, onProfileClick = onProfileClick,
    )
}

@Composable
internal fun OverviewConclusionCard(queue: AttentionQueue, onOpenAttention: () -> Unit) {
    DeckAttentionStrip(queue, onOpenAttention)
}

@Composable
internal fun RunFilterBar(counts: MonitorSummary, filter: RunFilter, onFilter: (RunFilter) -> Unit) {
    KpiSlidingFilterRail(counts, filter, onFilter)
}

@Composable
internal fun OverviewProjectCard(
    section: OverviewProjectUiSection,
    modifier: Modifier = Modifier,
    onToggleProject: (String) -> Unit,
    onRun: (String) -> Unit,
) {
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val rowCache = remember(section.header.projectId) {
        object {
            var rows: List<OverviewProjectUiRow> = section.rows
        }
    }
    if (!section.header.collapsed && section.rows.isNotEmpty()) {
        rowCache.rows = section.rows
    }
    val displayRows = if (!section.header.collapsed) section.rows else rowCache.rows

    MonitorCard(
        modifier = modifier,
        cornerRadius = 22.dp,
        insideMargin = PaddingValues(0.dp),
    ) {
        OverviewProjectHeader(
            row = section.header,
            modifier = Modifier.fillMaxWidth(),
            onToggle = { onToggleProject(section.header.projectId) },
        )
        AnimateCollapsible(
            expanded = !section.header.collapsed && displayRows.isNotEmpty(),
            reducedMotion = reduceMotion,
        ) {
            Column(
                Modifier.fillMaxWidth().padding(start = 8.dp, end = 8.dp, bottom = 8.dp),
                verticalArrangement = Arrangement.spacedBy(3.dp),
            ) {
                for (row in displayRows) {
                    key(row.key) {
                        when (row) {
                            is OverviewProjectUiRow.GroupHeading -> OverviewGroupHeading(row.row, Modifier.fillMaxWidth())
                            is OverviewProjectUiRow.RunCard -> OverviewRunCard(
                                model = row.model,
                                modifier = Modifier.fillMaxWidth(),
                                onRun = onRun,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
internal fun OverviewProjectHeader(row: ProjectTreeRow.ProjectHeader, modifier: Modifier, onToggle: () -> Unit) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val angleState = animateFloatAsState(
        targetValue = if (row.collapsed) 0f else 90f,
        animationSpec = if (reduceMotion) snap() else AgentMotionSprings.disclosureSpec(),
        label = "项目展开方向",
    )
    val monogram = remember(row.title) { projectMonogram(row.title) }
    val badge = remember(row.totalCount, row.runningCount, row.attentionCount, row.failedCount) {
        projectSummaryBadge(row)
    }
    val (badgeFg, badgeBg) = when (badge.tone) {
        SummaryBadgeTone.FAIL -> colors.failed to colors.failedSoft
        SummaryBadgeTone.WARN -> colors.attention to colors.attentionSoft
        SummaryBadgeTone.RUN -> colors.running to colors.runningSoft
        SummaryBadgeTone.NEUTRAL -> colors.textSecondary to if (tint) colors.textPrimary.copy(alpha = 0.055f) else colors.staleSoft
    }
    val monogramBg = if (tint) colors.textPrimary.copy(alpha = 0.06f) else colors.staleSoft
    val monogramIsWide = remember(monogram) { monogram.any { it.code > 0x7F } && monogram.codePointCount(0, monogram.length) > 1 }

    Row(
        modifier.fillMaxWidth()
            .clickable(onClick = onToggle, role = Role.Button)
            .heightIn(min = 52.dp)
            .semantics { stateDescription = if (row.collapsed) "已折叠" else "已展开" }
            .padding(horizontal = 14.dp, vertical = 12.dp),
        horizontalArrangement = Arrangement.spacedBy(9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier.sizeIn(minWidth = 28.dp, minHeight = 28.dp)
                .background(monogramBg, monogramShape)
                .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, monogramShape) else Modifier)
                .padding(horizontal = 4.dp, vertical = 2.dp),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                monogram,
                color = colors.textSecondary,
                style = MaterialTheme.typography.labelSmall.copy(fontSize = if (monogramIsWide) 10.sp else 11.5.sp),
                fontWeight = FontWeight.Bold,
                maxLines = 1,
                softWrap = false,
            )
        }
        Text(
            row.title,
            Modifier.weight(1f),
            color = colors.textPrimary,
            style = MaterialTheme.typography.titleSmall.copy(fontSize = 15.5.sp),
            fontWeight = FontWeight.Bold,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        Text(
            badge.text,
            Modifier.background(badgeBg, SoftGlassShapes.capsule)
                .padding(horizontal = 8.dp, vertical = 3.dp),
            color = badgeFg,
            style = tabularStyle(MaterialTheme.typography.labelSmall),
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
        )
        MonitorChevron(Modifier.graphicsLayer { rotationZ = angleState.value }, color = colors.textTertiary)
    }
}

@Composable
internal fun OverviewGroupHeading(row: ProjectTreeRow.GroupHeader, modifier: Modifier) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val guideColor = if (tint) colors.textPrimary.copy(alpha = 0.14f) else colors.lowFxBorder
    val indent = treeIndent(row.depth)
    val guideModifier = if (row.depth > 0) {
        Modifier.drawWithCache {
            val stroke = 1.5.dp.toPx()
            val ancestorXs = collectAncestorGuideXs(row.ancestorGuides)
            val x = (indent - 6.dp).toPx()
            onDrawBehind {
                for (gx in ancestorXs) {
                    drawLine(guideColor, Offset(gx, 0f), Offset(gx, size.height), stroke)
                }
                drawLine(guideColor, Offset(x, 0f), Offset(x, size.height), stroke)
            }
        }
    } else Modifier
    Box(modifier.fillMaxWidth().then(guideModifier)) {
        Text(
            row.label,
            Modifier.padding(start = 8.dp + indent, top = 4.dp, bottom = 2.dp),
            color = colors.textTertiary,
            style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

internal fun treeIndent(depth: Int): Dp = if (depth <= 2) 16.dp * depth
    else 32.dp + 32.dp * (1f - 0.5f.pow(depth - 2))

internal fun Density.collectAncestorGuideXs(guides: List<Boolean>): FloatArray {
    var count = 0
    for (continues in guides) if (continues) count++
    if (count == 0) return EMPTY_GUIDE_XS
    val xs = FloatArray(count)
    var pos = 0
    guides.forEachIndexed { level, continues ->
        if (continues) xs[pos++] = (treeIndent(level) - 6.dp).toPx()
    }
    return xs
}

private val EMPTY_GUIDE_XS = FloatArray(0)
