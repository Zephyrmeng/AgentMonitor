package dev.agentmonitor

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import java.time.Duration

internal enum class RunFilter(val label: String) {
    ALL("全部"), PENDING("待处理"), RUNNING("运行"), FAILED("失败"), ENDED("最近结束");

    fun toggle(choice: RunFilter): RunFilter = if (this == choice) ALL else choice

    fun count(summary: MonitorSummary): Int = when (this) {
        ALL -> summary.totalRuns
        PENDING -> summary.pendingAttentionCount
        RUNNING -> summary.runningCount
        FAILED -> summary.failedCount
        ENDED -> summary.recentEndedCount
    }

    fun chipLabel(counts: MonitorSummary) = if (this == ALL) label else "$label ${count(counts)}"

    fun emptyMessage(snapshot: MonitorSnapshot): String {
        val summary = overviewCounts(snapshot)
        if (this == ALL) {
            return when {
                summary.totalRuns > 0 -> "当前快照共 ${summary.totalRuns} 项任务，实例明细暂缺"
                summary.pendingAttentionCount > 0 || summary.runningCount > 0 ||
                    summary.failedCount > 0 || summary.recentEndedCount > 0 -> "当前快照有任务，实例明细暂缺"
                else -> "当前快照暂无任务。"
            }
        }
        val reportedMatches = count(summary)
        return when {
            reportedMatches > 0 -> "当前快照报告有 $reportedMatches 项匹配任务，实例明细暂缺"
            snapshot.hasUnknownOrMissingRuns() -> "当前快照部分实例明细暂缺或状态未确认，无法确认无匹配任务。"
            else -> "当前快照没有符合此筛选的任务。"
        }
    }

    fun visibleRuns(snapshot: MonitorSnapshot?): Map<String, MonitorRun> {
        val pendingRuns = if (this == PENDING) snapshot?.pendingItems.orEmpty().mapTo(mutableSetOf()) { it.runId } else emptySet()
        val generated = DisplayMapper.instant(snapshot?.generatedAt)
        val recentStart = generated?.minus(Duration.ofHours(24))
        return snapshot?.runs.orEmpty().filter { run ->
            when (this) {
                ALL -> true
                PENDING -> run.runId in pendingRuns || run.workState in pendingStates
                RUNNING -> run.workState == WorkState.RUNNING
                FAILED -> run.workState == WorkState.FAILED
                ENDED -> {
                    val observed = DisplayMapper.instant(run.stateObservedAt)
                    run.workState in terminalStates && generated != null && recentStart != null &&
                        observed != null && observed in recentStart..generated
                }
            }
        }.associateBy { it.runId }
    }
}

private val pendingStates = setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY)
private val terminalStates = setOf(WorkState.TURN_ENDED, WorkState.COMPLETED, WorkState.FAILED, WorkState.CANCELLED)
private val collapsedProjectsSaver = listSaver<Set<String>, String>(save = { it.toList() }, restore = { it.toSet() })

internal fun toggleCollapsedProject(collapsed: Set<String>, projectId: String): Set<String> =
    if (projectId in collapsed) collapsed - projectId else collapsed + projectId

@Composable
internal fun OverviewScreen(
    received: ReceivedSnapshot?,
    transport: TransportState,
    contentPadding: PaddingValues,
    sampleScenario: SampleScenario,
    active: Boolean,
    visible: Boolean,
    queue: AttentionQueue,
    filter: RunFilter,
    onFilter: (RunFilter) -> Unit,
    onOpenPreview: () -> Unit,
    onExitSample: () -> Unit,
    onOpenAttention: () -> Unit,
    onOpenDiagnostics: () -> Unit,
    onLoadSample: () -> Unit,
    profile: ConnectionProfile?,
    phase: ConnectionPhase,
    onConnect: () -> Unit,
    onRetry: () -> Unit,
    onRun: (String) -> Unit,
    onScrollCompactChange: (Boolean) -> Unit = {},
) {
    val snapshot = received?.snapshot
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val collapsedProjectIdsState = rememberSaveable(sampleScenario, stateSaver = collapsedProjectsSaver) {
        mutableStateOf(emptySet<String>())
    }
    val collapsedProjectIds = collapsedProjectIdsState.value
    val titles = remember(snapshot) { SnapshotTitles(snapshot?.runs.orEmpty(), snapshot?.projects.orEmpty()) }
    val visibleRuns = remember(snapshot, filter) { filter.visibleRuns(snapshot) }
    val projectItems = remember(titles, visibleRuns, collapsedProjectIds) {
        buildProjectTree(snapshot?.projects.orEmpty(), visibleRuns, collapsedProjectIds, titles = titles)
    }
    val childCounts = remember(snapshot?.runs) {
        snapshot?.runs.orEmpty().mapNotNull { run -> run.parentRunId?.takeIf { it != run.runId } }
            .groupingBy { it }.eachCount()
    }
    val highlights = rememberRunHighlights(snapshot, sampleScenario, visible)
    val latestOnRun by rememberUpdatedState(onRun)
    val stableOnRun = remember { { runId: String -> latestOnRun(runId) } }
    val onToggleProject = remember(collapsedProjectIdsState) {
        { projectId: String ->
            collapsedProjectIdsState.value = toggleCollapsedProject(collapsedProjectIdsState.value, projectId)
        }
    }

    ReadingAnchorList(
        projectItems, ReadingContext(snapshot?.authorityId, sampleScenario, filter, collapsedProjectIds),
        contentPadding, ProjectTreeRow::key,
        retainOrder = { order -> buildProjectTree(snapshot?.projects.orEmpty(), visibleRuns, collapsedProjectIds, order, titles) },
        countInsertion = { it is ProjectTreeRow.RunItem || it is ProjectTreeRow.ProjectHeader && it.collapsed },
    ) { listState, presented ->
        ReportScrollCompact(
            listState = listState,
            active = visible,
            resetKey = filter to sampleScenario,
            onScrollCompactChange = onScrollCompactChange,
        )

        val sections = remember(presented) { groupProjectTreeSections(presented) }
        val uiSections = remember(sections, queue.pendingByRunId, snapshot?.dataAsOf, childCounts, titles, highlights) {
            projectOverviewSections(
                sections = sections,
                pendingByRunId = queue.pendingByRunId,
                dataAsOf = snapshot?.dataAsOf,
                childCounts = childCounts,
                titles = titles,
                highlights = highlights,
            )
        }
        LazyColumn(
            modifier = Modifier.fillMaxSize().statusBarFeather(listState),
            state = listState,
            contentPadding = contentPadding,
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (sampleScenario != SampleScenario.NONE) item("sample", contentType = "sample-banner") {
                SampleModeBanner(sampleScenario, onOpenPreview, onExitSample)
            }
            if (sampleScenario == SampleScenario.NONE) item("connection", contentType = "connection") {
                OverviewConnectionCard(profile, ConnectionStatus(phase, received?.receivedAt), active,
                    onConnect, onRetry, onLoadSample)
            }
            if (profile != null || sampleScenario != SampleScenario.NONE) {
                item("summary", contentType = "summary-deck") {
                    OverviewSummary(snapshot, transport, queue, filter, onFilter, onOpenAttention, onOpenDiagnostics)
                }
            }
            if (shouldShowUsageSummary(snapshot)) {
                item("usage-summary", contentType = "usage-summary") {
                    UsageSummaryCard(requireNotNull(snapshot?.usageSummary))
                }
            }
            items(uiSections, key = { it.header.key }, contentType = { "project-card" }) { section ->
                val placement = if (reduceMotion) Modifier else Modifier.animateItem(fadeOutSpec = null)
                OverviewProjectCard(
                    section = section,
                    modifier = placement,
                    onToggleProject = onToggleProject,
                    onRun = stableOnRun,
                )
            }
            if (snapshot != null && projectItems.isEmpty()) item("empty-filter", contentType = "empty-filter") {
                OverviewFilterEmptyCard(
                    message = filter.emptyMessage(snapshot),
                    canResetFilter = filter != RunFilter.ALL,
                    onResetFilter = { onFilter(RunFilter.ALL) },
                )
            }
        }
    }
}

@Composable
private fun OverviewFilterEmptyCard(
    message: String,
    canResetFilter: Boolean,
    onResetFilter: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    MonitorCard(
        cornerRadius = 22.dp,
        insideMargin = PaddingValues(horizontal = 18.dp, vertical = 22.dp),
    ) {
        Column(
            Modifier.fillMaxWidth(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                if (canResetFilter) "✓" else "○",
                color = if (canResetFilter) colors.ended else colors.textTertiary,
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
            )
            Text(
                message,
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodyMedium,
                textAlign = TextAlign.Center,
            )
            if (canResetFilter) {
                MonitorActionButton(
                    label = "显示全部会话",
                    onClick = onResetFilter,
                    modifier = Modifier.padding(top = 2.dp),
                    primary = false,
                )
            }
        }
    }
}

@Composable
private fun OverviewConnectionCard(
    profile: ConnectionProfile?,
    status: ConnectionStatus,
    active: Boolean,
    onConnect: () -> Unit,
    onRetry: () -> Unit,
    onLoadSample: () -> Unit,
) {
    if (profile == null) {
        MonitorSection("连接你的电脑") {
            Text("查看电脑上的项目、任务和待处理提醒。")
            if (status.phase == ConnectionPhase.AWAITING_AUTHORIZATION) Text(status.phase.label)
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                MonitorActionButton("连接电脑", onConnect, Modifier.weight(1f))
                MonitorActionButton("体验演示", onLoadSample, Modifier.weight(1f), primary = false)
            }
        }
    } else if (status.phase != ConnectionPhase.CONNECTED) {
        MonitorSection("${profile.displayName} · ${profile.mode.label}") {
            Text(status.phase.label)
            Text(listOfNotNull("数据已过期".takeIf { status.stale }, status.lastUpdateLabel()).joinToString(" · "))
            when (status.phase) {
                ConnectionPhase.AWAITING_AUTHORIZATION -> MonitorActionButton("重新选择电脑", onConnect, Modifier.fillMaxWidth())
                ConnectionPhase.IDENTITY_CHANGED, ConnectionPhase.CREDENTIAL_REVOKED ->
                    MonitorActionButton("重新配对", onConnect, Modifier.fillMaxWidth())
                ConnectionPhase.STOPPED_TIMEOUT, ConnectionPhase.UNREACHABLE, ConnectionPhase.LEFT_LAN_NO_REMOTE ->
                    if (!active) MonitorActionButton("恢复监控", onRetry, Modifier.fillMaxWidth())
                else -> Unit
            }
        }
    }
}
