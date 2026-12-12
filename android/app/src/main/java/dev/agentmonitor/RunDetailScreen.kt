package dev.agentmonitor

import android.content.ClipData
import android.content.ClipboardManager
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.calculateEndPadding
import androidx.compose.foundation.layout.calculateStartPadding
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.delay

@Composable
internal fun RunDetailRoute(
    runtime: MonitorRuntime,
    visit: DetailVisit,
    sample: SampleBundle?,
    snapshot: MonitorSnapshot?,
    transport: TransportState,
    contentPadding: PaddingValues,
    onToggleTech: () -> Unit,
    onSelect: (String) -> Unit,
    onBack: () -> Unit,
    controlState: ControlState = ControlState(),
    isDirectLan: Boolean = false,
    inFlightActionIds: Set<String> = emptySet(),
    onOpenControlAction: (PendingControlAction) -> Unit = {},
) {
    val timeline = sample?.timeline ?: runtime.timeline.collectAsStateWithLifecycle().value
    val matchedActions = remember(sample, controlState, isDirectLan, visit.id) {
        if (sample == null) controlState.visibleActions(isDirectLan).filter { it.runId == visit.id } else emptyList()
    }
    RunDetailScreen(
        runId = visit.id, snapshot = snapshot, transport = transport, timeline = timeline,
        contentPadding = contentPadding, sample = sample?.scenario, requestKey = visit.requestKey,
        techExpanded = visit.techExpanded, onToggleTech = onToggleTech, onSelect = onSelect, onBack = onBack,
        pendingControlActions = matchedActions, controlState = controlState, isDirectLan = isDirectLan,
        inFlightActionIds = inFlightActionIds, onOpenControlAction = onOpenControlAction,
    )
}

@Composable
internal fun RunDetailScreen(
    runId: String,
    snapshot: MonitorSnapshot?,
    transport: TransportState,
    timeline: List<TimelineEntry>,
    contentPadding: PaddingValues,
    sample: SampleScenario?,
    requestKey: String?,
    techExpanded: Boolean,
    onToggleTech: () -> Unit,
    onSelect: (String) -> Unit,
    onBack: () -> Unit,
    pendingControlActions: List<PendingControlAction> = emptyList(),
    controlState: ControlState = ControlState(),
    isDirectLan: Boolean = false,
    inFlightActionIds: Set<String> = emptySet(),
    onOpenControlAction: (PendingControlAction) -> Unit = {},
) {
    val link = DisplayMapper.link(transport, snapshot)
    val runs = snapshot?.runs.orEmpty()
    val projects = snapshot?.projects.orEmpty()
    val titles = remember(runs, projects) { SnapshotTitles(runs, projects) }
    val run = runs.firstOrNull { it.runId == runId }
    val children = remember(runs, runId) { runs.filter { it.parentRunId == runId && it.runId != runId } }
    val lineageItems = remember(run?.parentRunId, children, runs, titles.tags) {
        if (run == null) emptyList() else buildLineageListItems(run.parentRunId, children, runs, titles.tags)
    }
    val pending = remember(snapshot?.pendingItems, runId, requestKey) {
        detailPendingItem(snapshot?.pendingItems.orEmpty(), runId, requestKey)
    }
    val history = remember(timeline, runId) { timeline.asReversed().filter { it.event.payload.runId == runId } }
    val gap = Modifier.padding(bottom = SoftGlassSpacing.sectionGap)
    val listState = key(runId, requestKey, sample) { rememberLazyListState() }
    val direction = LocalLayoutDirection.current
    val bodyPadding = PaddingValues(
        start = contentPadding.calculateStartPadding(direction),
        top = 6.dp,
        end = contentPadding.calculateEndPadding(direction),
        bottom = contentPadding.calculateBottomPadding(),
    )
    Column(Modifier.fillMaxSize()) {
        RunDetailStickyTopBar(
            run = run,
            contentPadding = contentPadding,
            scrolled = listState.canScrollBackward,
            onBack = onBack,
        )
        LazyColumn(
            Modifier.weight(1f).fillMaxWidth(),
            state = listState,
            contentPadding = bodyPadding,
        ) {
            if (run == null) {
                item("missing", contentType = "missing-run") { MonitorCard(gap, cornerRadius = 20.dp) { Text("当前快照没有该实例。") } }
            } else {
                val project = projects.find { it.projectId == run.projectId }
                val projectLabel = titles.projectFor(run)
                val staleRef = snapshot?.generatedAt ?: snapshot?.dataAsOf
                item("hero", contentType = "run-hero") {
                    val paired = remember(run, snapshot?.pendingItems) {
                        hasPairedCurrentWait(run, snapshot?.pendingItems.orEmpty())
                    }
                    RunHeroCard(
                        run = run,
                        projectLabel = projectLabel,
                        pending = pending,
                        currentTurnPaired = paired,
                        dataAsOf = snapshot?.dataAsOf,
                        link = link,
                        sample = sample,
                        modifier = gap,
                        timeline = history,
                        referenceAt = staleRef,
                    )
                }
                if (pendingControlActions.isNotEmpty()) {
                    items(pendingControlActions, key = { "run-ctrl:${it.actionId}" }, contentType = { "run-control-action" }) { action ->
                        PendingControlActionCard(
                            action = action,
                            controllable = controlState.isActionControllable(action, isDirectLan),
                            submitting = action.actionId in inFlightActionIds,
                            onOpen = onOpenControlAction,
                            modifier = gap,
                        )
                    }
                }
                val activityLine = DisplayMapper.activityLine(run, staleRef)
                if (activityLine != null) {
                    item("activity", contentType = "run-activity") {
                        RunDetailActivityCard(run.activity, activityLine, gap)
                    }
                }
                item("metadata", contentType = "run-metadata") {
                    val optionalTiles = remember(run, project) { detailOptionalContextTiles(run, project) }
                    RunMetadataSingleColumnCard(
                        run = run,
                        projectLabel = projectLabel,
                        optionalTiles = optionalTiles,
                        modifier = gap,
                    )
                }
                if (lineageItems.isNotEmpty()) {
                    items(
                        lineageItems,
                        key = LineageListItem::key,
                        contentType = LineageListItem::contentType,
                    ) { lineageItem ->
                        LineageSegmentItem(
                            item = lineageItem,
                            onSelect = onSelect,
                        )
                    }
                }
            }
            item("timeline-heading", contentType = "timeline-heading") {
                Row(
                    Modifier.fillMaxWidth().padding(start = 4.dp, end = 4.dp, bottom = 8.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "事件时间轴",
                        Modifier.semantics { heading() },
                        color = LocalSoftGlassColors.current.textSecondary,
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.Bold,
                    )
                    Text(
                        "${history.size} 条",
                        color = LocalSoftGlassColors.current.textTertiary,
                        style = tabularStyle(MaterialTheme.typography.labelMedium),
                        fontWeight = FontWeight.SemiBold,
                    )
                }
            }
            if (history.isEmpty()) {
                item("timeline-empty", contentType = "timeline-empty") {
                    MonitorCard(gap, cornerRadius = 18.dp) {
                        Text(
                            "暂无已同步的事件。",
                            color = LocalSoftGlassColors.current.textSecondary,
                            style = MaterialTheme.typography.bodyMedium,
                        )
                    }
                }
            } else {
                itemsIndexed(history, key = { _, record -> record.cursorSeq }, contentType = { _, _ -> "timeline-row" }) { index, record ->
                    TimelineEventRow(
                        record = record,
                        first = index == 0,
                        last = index == history.lastIndex,
                    )
                }
            }
            if (run != null) {
                item("technical", contentType = "technical-details") {
                    RunTechnicalDetails(run, techExpanded, onToggleTech, Modifier.padding(top = SoftGlassSpacing.sectionGap))
                }
                val blindSpots = detailCapabilityBlindSpots(run.capabilities)
                if (blindSpots.isNotEmpty()) {
                    item("blind-spots", contentType = "blind-spots") {
                        val notice = remember(blindSpots) { "观测能力说明：${blindSpots.joinToString(" · ")}。" }
                        V3ReadOnlyNotice(
                            text = notice,
                            modifier = Modifier.padding(top = SoftGlassSpacing.itemGap),
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun RunTechnicalDetails(run: MonitorRun, expanded: Boolean, onToggle: () -> Unit, modifier: Modifier) {
    val colors = LocalSoftGlassColors.current
    val fields = remember(run) { technicalIdFields(run) }
    val limits = remember(run.capabilities) { detailCapabilityBlindSpots(run.capabilities) }
    MonitorDisclosure("技术标识", "实例 ID、工作树与回合", expanded, onToggle, modifier) {
        for ((label, value) in fields) {
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(label, style = MaterialTheme.typography.labelMedium, color = colors.textSecondary)
                Text(value, style = MaterialTheme.typography.bodyMedium)
            }
        }
        if (limits.isNotEmpty()) {
            Text(limits.joinToString(" · "), color = colors.textSecondary, style = MaterialTheme.typography.bodySmall)
        }
        CopyRunIdButton(run.runId)
    }
}

@Composable
private fun CopyRunIdButton(runId: String) {
    val context = LocalContext.current
    var copies by remember(runId) { mutableIntStateOf(0) }
    LaunchedEffect(runId, copies) {
        if (copies > 0) {
            delay(COPY_FEEDBACK_DURATION_MS)
            copies = 0
        }
    }
    MonitorActionButton(
        if (copies > 0) "已复制完整实例 ID" else "复制实例 ID",
        modifier = Modifier.fillMaxWidth(),
        primary = false,
        onClick = {
            val clipboard = context.getSystemService(ClipboardManager::class.java) ?: return@MonitorActionButton
            clipboard.setPrimaryClip(ClipData.newPlainText("AgentMonitor 实例 ID", runId))
            copies++
        },
    )
    if (copies > 0) {
        Text(
            "已复制实例 ID",
            Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            color = LocalSoftGlassColors.current.textSecondary,
            style = MaterialTheme.typography.bodySmall,
        )
    }
}
