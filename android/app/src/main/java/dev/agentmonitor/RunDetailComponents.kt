package dev.agentmonitor

import android.content.ClipData
import android.content.ClipboardManager
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay

private val lineageRowShape = RoundedCornerShape(12.dp)

@Composable
internal fun RunHeroCard(
    run: MonitorRun,
    projectLabel: String,
    pending: PendingItem?,
    currentTurnPaired: Boolean,
    dataAsOf: String?,
    link: LinkHealth,
    sample: SampleScenario?,
    modifier: Modifier,
    timeline: List<TimelineEntry> = emptyList(),
) {
    val colors = LocalSoftGlassColors.current
    val explanation = remember(run, pending, link, currentTurnPaired, timeline) {
        detailExplanation(run, pending, link, currentTurnPaired = currentTurnPaired, timeline = timeline)
    }
    val heroTime = remember(run, pending, dataAsOf) { detailHeroTimeLabel(run, pending, dataAsOf) }
    val timeColor = when (heroTime.tone) {
        V3Tone.ATTENTION -> colors.attention
        V3Tone.FAILED -> colors.failed
        else -> colors.textTertiary
    }
    val waitLines = remember(pending, dataAsOf, link) { detailWaitContext(pending, dataAsOf, link) }
    val primaryTitle = remember(run) { runPrimaryTitle(run) }
    MonitorCard(
        modifier = modifier,
        elevated = true,
        cornerRadius = 20.dp,
        insideMargin = PaddingValues(16.dp),
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (sample != null) {
                Text(
                    "样张演练中 · ${sample.shortLabel}",
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.labelMedium,
                )
            }
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                if (run.isAcknowledgedFailed) {
                    V3ToneChip("✕ 失败 · 已读", V3Tone.MUTED, prominent = true)
                } else {
                    V3StatusChip(run.workState, prominent = true)
                }
                Text(
                    heroTime.label,
                    color = timeColor,
                    style = tabularStyle(MaterialTheme.typography.labelMedium),
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                )
            }
            Text(
                primaryTitle,
                color = colors.textPrimary,
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
            )
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
                itemVerticalAlignment = Alignment.CenterVertically,
            ) {
                V3MetaChip(DisplayMapper.source(run.source))
                V3MetaChip(projectLabel)
                if (link != LinkHealth.ONLINE) {
                    val linkTone = when (link) {
                        LinkHealth.COLLECTOR_STALE -> V3Tone.ATTENTION
                        LinkHealth.RELAY_DISCONNECTED -> V3Tone.FAILED
                        else -> V3Tone.MUTED
                    }
                    V3ToneChip(link.overviewLabel(), linkTone)
                }
            }
            explanation.error?.let { V3ErrorBannerBox(it, maxLines = 3) }
            explanation.status?.let {
                Text(it, color = colors.textPrimary, style = MaterialTheme.typography.bodyMedium)
            }
            if (waitLines.isNotEmpty()) {
                Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    for (line in waitLines) {
                        Text(
                            line,
                            color = colors.textSecondary,
                            style = tabularStyle(MaterialTheme.typography.labelMedium),
                        )
                    }
                }
            }
        }
    }
}

@Composable
internal fun RunMetadataGrid(
    run: MonitorRun,
    projectLabel: String,
    optionalTiles: List<DetailMetaTile>,
    modifier: Modifier,
) {
    val context = LocalContext.current
    val colors = LocalSoftGlassColors.current
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    var copyGeneration by remember(run.sessionId) { mutableIntStateOf(0) }
    val copied = copyGeneration > 0
    LaunchedEffect(run.sessionId, copyGeneration) {
        if (copyGeneration > 0) {
            delay(COPY_FEEDBACK_DURATION_MS)
            copyGeneration = 0
        }
    }
    val copySession: () -> Unit = {
        val clipboard = context.getSystemService(ClipboardManager::class.java)
        if (clipboard != null) {
            clipboard.setPrimaryClip(ClipData.newPlainText("AgentMonitor 会话别名", run.sessionId))
            copyGeneration++
        }
    }

    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            Modifier.fillMaxWidth().height(IntrinsicSize.Min),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            V3MetaTile("归属项目", projectLabel, Modifier.weight(1f).fillMaxHeight())
            V3MetaTile("Git 工作树", detailWorktreeDisplay(run), Modifier.weight(1f).fillMaxHeight(), monospace = true)
        }
        Row(
            Modifier.fillMaxWidth().height(IntrinsicSize.Min),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            V3MetaTile(
                label = if (copied) "会话别名 · 已复制" else "会话别名",
                value = DisplayMapper.alias(run.sessionId),
                modifier = Modifier
                    .weight(1f)
                    .fillMaxHeight()
                    .springPress(onClick = copySession)
                    .semantics {
                        contentDescription = if (copied) "已复制会话别名" else "复制会话别名 ${DisplayMapper.alias(run.sessionId)}"
                        if (copied) liveRegion = LiveRegionMode.Polite
                    },
                monospace = true,
                trailing = {
                    AnimateCopyButton(
                        textToCopy = run.sessionId,
                        contentDescription = "复制会话别名 ${DisplayMapper.alias(run.sessionId)}",
                        reducedMotion = reduceMotion,
                        copiedOverride = copied,
                    )
                },
            )
            V3MetaTile(
                label = "控制权限",
                value = "V1 严格只读",
                modifier = Modifier.weight(1f).fillMaxHeight(),
                trailing = { V3LockIcon(colors.textTertiary, size = 14.dp) },
            )
        }
        if (optionalTiles.isNotEmpty()) {
            Row(
                Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                for (tile in optionalTiles) {
                    V3MetaTile(
                        label = tile.label,
                        value = tile.value,
                        modifier = Modifier.weight(1f).fillMaxHeight(),
                        monospace = tile.monospace,
                    )
                }
            }
        }
    }
}

@Immutable
internal sealed interface LineageListItem {
    val key: String
    val contentType: String
    val position: CardSegmentPosition
    val isLastInSection: Boolean

    @Immutable
    data class Header(
        val totalCount: Int,
        override val position: CardSegmentPosition,
        override val isLastInSection: Boolean,
    ) : LineageListItem {
        override val key: String get() = "lineage-header"
        override val contentType: String get() = "lineage-header"
    }

    @Immutable
    data class Entry(
        val relation: String,
        val id: String,
        val run: MonitorRun?,
        val tag: String?,
        override val position: CardSegmentPosition,
        val isFirstRow: Boolean,
        override val isLastInSection: Boolean,
    ) : LineageListItem {
        override val key: String get() = "lineage/$relation/$id"
        override val contentType: String get() = "lineage-row"
    }
}

internal fun buildLineageListItems(
    parentId: String?,
    children: List<MonitorRun>,
    runs: List<MonitorRun>,
    tags: Map<String, String>,
): List<LineageListItem> {
    val totalCount = (if (parentId != null) 1 else 0) + children.size
    if (totalCount == 0) return emptyList()
    val runsById = if (parentId != null) runs.associateBy { it.runId } else emptyMap()
    return buildList(totalCount + 1) {
        add(LineageListItem.Header(totalCount, CardSegmentPosition.TOP, isLastInSection = false))
        var rowIndex = 0
        if (parentId != null) {
            val isLast = rowIndex == totalCount - 1
            add(
                LineageListItem.Entry(
                    relation = "父实例",
                    id = parentId,
                    run = runsById[parentId],
                    tag = tags[parentId],
                    position = if (isLast) CardSegmentPosition.BOTTOM else CardSegmentPosition.MIDDLE,
                    isFirstRow = true,
                    isLastInSection = isLast,
                ),
            )
            rowIndex++
        }
        for (child in children) {
            val isFirst = rowIndex == 0
            val isLast = rowIndex == totalCount - 1
            add(
                LineageListItem.Entry(
                    relation = "子实例",
                    id = child.runId,
                    run = child,
                    tag = tags[child.runId],
                    position = if (isLast) CardSegmentPosition.BOTTOM else CardSegmentPosition.MIDDLE,
                    isFirstRow = isFirst,
                    isLastInSection = isLast,
                ),
            )
            rowIndex++
        }
    }
}

private val LineageHeaderPadding = PaddingValues(start = 14.dp, end = 14.dp, top = 14.dp, bottom = 8.dp)
private val LineageRowFirstPadding = PaddingValues(start = 14.dp, end = 14.dp, top = 0.dp, bottom = 0.dp)
private val LineageRowFirstLastPadding = PaddingValues(start = 14.dp, end = 14.dp, top = 0.dp, bottom = 14.dp)
private val LineageRowMiddlePadding = PaddingValues(start = 14.dp, end = 14.dp, top = 8.dp, bottom = 0.dp)
private val LineageRowLastPadding = PaddingValues(start = 14.dp, end = 14.dp, top = 8.dp, bottom = 14.dp)

@Composable
internal fun LineageSegmentItem(
    item: LineageListItem,
    onSelect: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = LocalSoftGlassColors.current
    val segmentModifier = if (item.isLastInSection) modifier.padding(bottom = SoftGlassSpacing.sectionGap) else modifier
    when (item) {
        is LineageListItem.Header -> V3CardSegment(
            position = item.position,
            cornerRadius = 18.dp,
            modifier = segmentModifier,
            contentPadding = LineageHeaderPadding,
        ) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "协作血缘",
                    Modifier.semantics { heading() },
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                )
                Text(
                    "${item.totalCount} 项",
                    color = colors.textTertiary,
                    style = tabularStyle(MaterialTheme.typography.labelMedium),
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }
        is LineageListItem.Entry -> V3CardSegment(
            position = item.position,
            cornerRadius = 18.dp,
            modifier = segmentModifier,
            contentPadding = when {
                item.isFirstRow && item.isLastInSection -> LineageRowFirstLastPadding
                item.isFirstRow -> LineageRowFirstPadding
                item.isLastInSection -> LineageRowLastPadding
                else -> LineageRowMiddlePadding
            },
        ) {
            LineageRow(item.relation, item.id, item.run, item.tag, onSelect)
        }
    }
}

@Composable
private fun LineageRow(
    relation: String,
    id: String,
    run: MonitorRun?,
    tag: String?,
    onSelect: (String) -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val state = run?.workState ?: WorkState.UNKNOWN
    val railColor = workColors(state).first
    val rowFill = if (LocalResolvedEffect.current.useLightSurfaceTint) {
        colors.textPrimary.copy(alpha = 0.035f)
    } else colors.staleSoft.copy(alpha = 0.55f)
    val titleText = remember(relation, id, run) {
        "$relation · ${run?.let(::runPrimaryTitle) ?: DisplayMapper.alias(id)}"
    }
    val observedTime = remember(run?.stateObservedAt) {
        if (run == null) "等待观察" else compactObservedTime(run.stateObservedAt)
    }
    Row(
        Modifier
            .fillMaxWidth()
            .heightIn(min = 48.dp)
            .springPress(enabled = run != null) { onSelect(id) }
            .clip(lineageRowShape)
            .background(rowFill, lineageRowShape)
            .padding(horizontal = 10.dp, vertical = 9.dp)
            .drawWithCache {
                val stroke = 3.dp.toPx()
                val x = stroke / 2f
                val startOffset = Offset(x, x)
                val endOffset = Offset(x, (size.height - x).coerceAtLeast(x))
                onDrawBehind {
                    drawLine(railColor, startOffset, endOffset, stroke, StrokeCap.Round)
                }
            }
            .padding(start = 11.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    titleText,
                    Modifier.weight(1f),
                    color = colors.textPrimary,
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    observedTime,
                    color = colors.textTertiary,
                    style = tabularStyle(MaterialTheme.typography.labelSmall),
                    maxLines = 1,
                )
            }
            if (run != null) {
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                    itemVerticalAlignment = Alignment.CenterVertically,
                ) {
                    V3StatusChip(state)
                    tag?.let { V3MetaChip(it) }
                }
            }
        }
        if (run != null) MonitorChevron()
    }
}

@Composable
internal fun TimelineEventRow(record: TimelineEntry, first: Boolean, last: Boolean) {
    val colors = LocalSoftGlassColors.current
    val event = record.event
    val dotColor = v3ToneColors(timelineEventTone(event.eventType)).first
    val failureLine = remember(event) { timelineEventFailureLine(event) }
    val activityLine = remember(event) { timelineEventActivityLine(event) }
    val metaLine = remember(event, record.isReplay) { timelineEventContextMeta(event, record.isReplay) }
    val observedTime = remember(event.observedAt) { compactObservedTime(event.observedAt) }
    V3TimelineSegment(dotColor = dotColor, first = first, last = last) {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                event.eventType.label, Modifier.weight(1f), color = colors.textPrimary,
                style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold,
                maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
            Text(
                observedTime, color = colors.textTertiary, fontWeight = FontWeight.SemiBold,
                style = tabularStyle(MaterialTheme.typography.labelSmall), maxLines = 1,
            )
        }
        if (failureLine != null) {
            Text(
                failureLine, color = colors.failed, fontWeight = FontWeight.Medium,
                style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
        }
        if (activityLine != null) {
            Text(
                activityLine, color = colors.textSecondary, fontWeight = FontWeight.Medium,
                style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
        }
        if (metaLine != null) {
            Text(
                metaLine, color = colors.textTertiary, style = MaterialTheme.typography.labelSmall,
                maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
        }
    }
}
