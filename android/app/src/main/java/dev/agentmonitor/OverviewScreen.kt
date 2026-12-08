package dev.agentmonitor

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.listSaver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import java.time.Duration
import java.time.Instant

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

internal fun shouldShowOverviewConnectionCard(
    sampleScenario: SampleScenario,
    profile: ConnectionProfile?,
    phase: ConnectionPhase,
): Boolean = sampleScenario == SampleScenario.NONE && (profile == null || phase != ConnectionPhase.CONNECTED)

enum class LiveUpdateNoticeKind { PERMISSION_REQUIRED, DISMISSED_SESSION }

internal fun resolveOverviewLiveUpdateNotice(
    active: Boolean,
    sampleScenario: SampleScenario,
    persistedTrigger: LiveUpdateTrigger,
    diagnostics: LiveUpdateDiagnostics,
    sessionState: LiveUpdateSessionState,
): LiveUpdateNoticeKind? {
    if (!active || sampleScenario != SampleScenario.NONE || persistedTrigger == LiveUpdateTrigger.OFF) {
        return null
    }
    return when {
        diagnostics.apiSupported && !diagnostics.canPostPromoted -> LiveUpdateNoticeKind.PERMISSION_REQUIRED
        sessionState.dismissGeneration > 0L -> LiveUpdateNoticeKind.DISMISSED_SESSION
        else -> null
    }
}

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
    effectiveSnapshot: MonitorSnapshot? = received?.snapshot,
    canSwitchToRemote: Boolean = false,
    switchingRemote: Boolean = false,
    switchError: String? = null,
    onSwitchRemote: () -> Unit = {},
    onConfigureRemote: () -> Unit = {},
    onProfileClick: (() -> Unit)? = null,
    activeDirectRoute: ActiveDirectRoute? = null,
    liveUpdateNotice: LiveUpdateNoticeKind? = null,
    onOpenLiveUpdatePermission: () -> Unit = {},
    onRestoreLiveUpdate: () -> Unit = {},
    onScrollCompactChange: (Boolean) -> Unit = {},
) {
    val snapshot = received?.snapshot
    val displaySnapshot = effectiveSnapshot ?: snapshot
    val treeSnapshot = displaySnapshot
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val collapsedProjectIdsState = rememberSaveable(sampleScenario, stateSaver = collapsedProjectsSaver) {
        mutableStateOf(emptySet<String>())
    }
    val collapsedProjectIds = collapsedProjectIdsState.value
    val titles = remember(treeSnapshot) { SnapshotTitles(treeSnapshot?.runs.orEmpty(), treeSnapshot?.projects.orEmpty()) }
    val allMatchingRuns = remember(treeSnapshot, filter) { filter.visibleRuns(treeSnapshot) }
    val primaryVisibleRuns = remember(allMatchingRuns, filter) {
        if (filter == RunFilter.FAILED) allMatchingRuns.filterValues { !it.failureAcknowledged } else allMatchingRuns
    }
    val ackedFailedRuns = remember(allMatchingRuns, filter) {
        if (filter == RunFilter.FAILED) allMatchingRuns.filterValues { it.failureAcknowledged } else emptyMap()
    }
    val projectItems = remember(titles, primaryVisibleRuns, collapsedProjectIds) {
        buildProjectTree(treeSnapshot?.projects.orEmpty(), primaryVisibleRuns, collapsedProjectIds, titles = titles)
    }
    val childCounts = remember(treeSnapshot?.runs) {
        treeSnapshot?.runs.orEmpty().mapNotNull { run -> run.parentRunId?.takeIf { it != run.runId } }
            .groupingBy { it }.eachCount()
    }
    val highlights = rememberRunHighlights(treeSnapshot, sampleScenario, visible)
    val latestOnRun by rememberUpdatedState(onRun)
    val stableOnRun = remember { { runId: String -> latestOnRun(runId) } }
    val onToggleProject = remember(collapsedProjectIdsState) {
        { projectId: String ->
            collapsedProjectIdsState.value = toggleCollapsedProject(collapsedProjectIdsState.value, projectId)
        }
    }

    ReadingAnchorList(
        projectItems, ReadingContext(treeSnapshot?.authorityId, sampleScenario, filter, collapsedProjectIds),
        contentPadding, ProjectTreeRow::key,
        retainOrder = { order -> buildProjectTree(treeSnapshot?.projects.orEmpty(), primaryVisibleRuns, collapsedProjectIds, order, titles) },
        countInsertion = { it is ProjectTreeRow.RunItem || it is ProjectTreeRow.ProjectHeader && it.collapsed },
    ) { listState, presented ->
        ReportScrollCompact(
            listState = listState,
            active = visible,
            resetKey = filter to sampleScenario,
            onScrollCompactChange = onScrollCompactChange,
        )

        val sections = remember(presented) { groupProjectTreeSections(presented) }
        val uiSections = remember(sections, queue.pendingByRunId, treeSnapshot?.dataAsOf, childCounts, titles, highlights) {
            projectOverviewSections(
                sections = sections,
                pendingByRunId = queue.pendingByRunId,
                dataAsOf = treeSnapshot?.dataAsOf,
                childCounts = childCounts,
                titles = titles,
                highlights = highlights,
            )
        }
        val ackedSegments = remember(
            ackedFailedRuns, treeSnapshot?.projects, collapsedProjectIds,
            queue.pendingByRunId, treeSnapshot?.dataAsOf, childCounts, titles, highlights,
        ) {
            buildAcknowledgedFailedSegments(
                projects = treeSnapshot?.projects.orEmpty(),
                ackedRuns = ackedFailedRuns,
                collapsedProjectIds = collapsedProjectIds,
                pendingByRunId = queue.pendingByRunId,
                dataAsOf = treeSnapshot?.dataAsOf,
                childCounts = childCounts,
                titles = titles,
                highlights = highlights,
            )
        }
        val projectSegments = remember(uiSections, ackedSegments) {
            val primary = flattenOverviewProjectSegments(uiSections)
            if (ackedSegments.isEmpty()) primary else primary + ackedSegments
        }
        val showConnectionCard = shouldShowOverviewConnectionCard(sampleScenario, profile, phase)
        val showSummaryDeck = profile != null || sampleScenario != SampleScenario.NONE
        val usageSnapshot = displaySnapshot ?: snapshot
        val quotaReferenceNow = remember(usageSnapshot, sampleScenario) {
            resolveQuotaReferenceNow(
                snapshot = usageSnapshot,
                usage = usageSnapshot?.usageSummary,
                wallNow = if (sampleScenario == SampleScenario.NONE) Instant.now() else null,
            )
        }
        val showUsageDock = remember(usageSnapshot, quotaReferenceNow) {
            val usage = usageSnapshot?.usageSummary
            usage != null && buildOverviewQuotaDockUiModel(usage, quotaReferenceNow).items.isNotEmpty()
        }
        var quotaExpanded by rememberSaveable(sampleScenario) { mutableStateOf(false) }
        LaunchedEffect(filter) { quotaExpanded = false }
        val sectionGap = Modifier.padding(bottom = SoftGlassSpacing.sectionGap)
        val showTopDeck = shouldShowOverviewTopDeckItem(sampleScenario, showConnectionCard, showSummaryDeck)
        LazyColumn(
            modifier = Modifier.fillMaxSize().statusBarScrollScrim(listState),
            state = listState,
            contentPadding = contentPadding,
        ) {
            if (showTopDeck) item(OVERVIEW_TOP_DECK_ITEM_KEY, contentType = "top-deck") {
                Column(Modifier.fillMaxWidth()) {
                    if (sampleScenario != SampleScenario.NONE) {
                        Column(sectionGap) { SampleModeBanner(sampleScenario, onOpenPreview, onExitSample) }
                    }
                    if (showConnectionCard) {
                        Column(sectionGap) {
                            OverviewConnectionCard(
                                profile = profile,
                                status = ConnectionStatus(phase, resolveConnectionSnapshotInstant(received)),
                                snapshot = displaySnapshot,
                                active = active,
                                canSwitchToRemote = canSwitchToRemote,
                                switchingRemote = switchingRemote,
                                switchError = switchError,
                                onConnect = onConnect,
                                onRetry = onRetry,
                                onOpenDiagnostics = onOpenDiagnostics,
                                onSwitchRemote = onSwitchRemote,
                                onConfigureRemote = onConfigureRemote,
                                onLoadSample = onLoadSample,
                            )
                        }
                    }
                    if (showSummaryDeck) {
                        OverviewSummary(
                            snapshot = displaySnapshot,
                            transport = transport,
                            queue = queue,
                            filter = filter,
                            onFilter = { nextFilter ->
                                quotaExpanded = false
                                onFilter(nextFilter)
                            },
                            onOpenAttention = onOpenAttention,
                            onOpenDiagnostics = onOpenDiagnostics,
                            activeProfile = profile?.takeIf { sampleScenario == SampleScenario.NONE },
                            activeDirectRoute = activeDirectRoute?.takeIf { sampleScenario == SampleScenario.NONE },
                            onProfileClick = onProfileClick?.takeIf { sampleScenario == SampleScenario.NONE },
                            onRetry = onRetry.takeIf { sampleScenario == SampleScenario.NONE },
                            hasAttachedQuotaDock = showUsageDock,
                            modifier = if (showUsageDock) Modifier else sectionGap,
                        )
                    }
                }
            }
            if (showUsageDock) {
                item("usage-summary", contentType = "usage-summary") {
                    OverviewQuotaCompactDock(
                        usage = requireNotNull(usageSnapshot?.usageSummary),
                        expanded = quotaExpanded,
                        onToggle = { quotaExpanded = !quotaExpanded },
                        modifier = sectionGap,
                        attachedToDeck = showSummaryDeck,
                        referenceNow = quotaReferenceNow,
                    )
                }
            }
            if (liveUpdateNotice != null) item("live-update-notice", contentType = "live-update-notice") {
                Column(sectionGap) {
                    OverviewLiveUpdateNoticeStrip(
                        kind = liveUpdateNotice,
                        onOpenPermission = onOpenLiveUpdatePermission,
                        onRestore = onRestoreLiveUpdate,
                    )
                }
            }
            items(
                projectSegments,
                key = OverviewProjectListItem::key,
                contentType = OverviewProjectListItem::contentType,
            ) { segment ->
                val placement = if (reduceMotion) Modifier else Modifier.animateItem(fadeOutSpec = null)
                OverviewProjectSegmentItem(
                    item = segment,
                    modifier = placement,
                    onToggleProject = onToggleProject,
                    onRun = stableOnRun,
                )
            }
            if (treeSnapshot != null && projectSegments.isEmpty()) item("empty-filter", contentType = "empty-filter") {
                OverviewFilterEmptyCard(
                    message = filter.emptyMessage(treeSnapshot),
                    canResetFilter = filter != RunFilter.ALL,
                    onResetFilter = { onFilter(RunFilter.ALL) },
                )
            }
        }
    }
}
