package dev.agentmonitor

import android.app.Application
import android.content.Context
import androidx.compose.runtime.Immutable
import java.time.Duration
import java.time.Instant
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext

internal enum class WidgetFormat { BOARD, COMPACT, STRIP_4X1, MINI_2X1 }

internal enum class WidgetAgentBrand(val iconRes: Int, val label: String) {
    ANTIGRAVITY(R.drawable.ic_halo_agent_antigravity, "Antigravity"),
    CODEX(R.drawable.ic_halo_agent_codex, "Codex"),
    CLAUDE(R.drawable.ic_halo_agent_claude, "Claude Code"),
    WORKBUDDY(R.drawable.ic_halo_agent_workbuddy, "WorkBuddy"),
    CODEBUDDY(R.drawable.ic_halo_agent_codebuddy, "CodeBuddy CLI"),
    KIMI_CODE(R.drawable.ic_halo_agent_kimi, "Kimi Code"),
    ZCODE(R.drawable.ic_halo_agent_zcode, "ZCode"),
    QWEN_CODE(R.drawable.ic_halo_agent_qwen, "Qwen Code"),
    QODER(R.drawable.ic_halo_agent_qoder, "Qoder"),
    DEEPSEEK_HARNESS(R.drawable.ic_halo_agent_deepseek, "DeepSeek"),
    UNKNOWN(R.drawable.ic_halo_agent_unknown, "其他来源");

    companion object {
        fun from(source: Source): WidgetAgentBrand = when (source) {
            Source.ANTIGRAVITY -> ANTIGRAVITY
            Source.CODEX_CLI, Source.CODEX_DESKTOP -> CODEX
            Source.CLAUDE_CODE -> CLAUDE
            Source.WORKBUDDY -> WORKBUDDY
            Source.CODEBUDDY -> CODEBUDDY
            Source.KIMI_CODE -> KIMI_CODE
            Source.ZCODE -> ZCODE
            Source.QWEN_CODE -> QWEN_CODE
            Source.QODER -> QODER
            Source.DEEPSEEK_HARNESS -> DEEPSEEK_HARNESS
            Source.UNKNOWN -> UNKNOWN
        }
    }
}

internal fun widgetSystemIconRes(online: Boolean): Int =
    if (online) R.drawable.ic_halo_agent_system_idle else R.drawable.ic_halo_agent_system_muted

internal fun widgetUrgentRowBgColorRes(state: WorkState, failureAcknowledged: Boolean = false): Int? = when {
    state == WorkState.APPROVAL_REQUESTED || state == WorkState.AWAITING_REPLY -> R.color.widget_row_attention_bg
    state == WorkState.FAILED && !failureAcknowledged -> R.color.widget_row_failed_bg
    else -> null
}

internal fun resolveWidgetBackdropRes(style: WidgetBackdropStyle, surface: WidgetSurfaceStyle): Int = when {
    surface == WidgetSurfaceStyle.LOW_EFFECT -> R.drawable.widget_low_fx_bg
    else -> R.drawable.widget_pure_white_bg
}

internal fun resolveSingleRowBackdropRes(style: WidgetBackdropStyle, surface: WidgetSurfaceStyle): Int = when {
    surface == WidgetSurfaceStyle.LOW_EFFECT -> R.drawable.widget_single_low_fx_bg
    else -> R.drawable.widget_single_pure_white_bg
}

internal fun resolveWidgetMetricBgColorRes(style: WidgetBackdropStyle, surface: WidgetSurfaceStyle): Int = when {
    surface == WidgetSurfaceStyle.LOW_EFFECT -> R.color.widget_metric_bg
    else -> R.color.widget_pure_white_metric_bg
}

internal fun resolveSingleRowRightZoneBgRes(style: WidgetBackdropStyle, surface: WidgetSurfaceStyle): Int =
    R.drawable.widget_single_right_zone_pure_white_bg

internal data class WidgetTaskRow(val run: MonitorRun, val state: WorkState = run.workState)

internal fun selectWidgetRows(snapshot: MonitorSnapshot?, maxRows: Int): List<WidgetTaskRow> {
    if (snapshot == null || maxRows <= 0) return emptyList()
    val runs = snapshot.runs.associateBy { it.runId }
    val generated = DisplayMapper.instant(snapshot.generatedAt)
    val recentStart = generated?.minus(Duration.ofHours(24))
    val rows = sequence {
        for (pending in DisplayMapper.pending(snapshot.pendingItems)) {
            runs[pending.runId]?.let { yield(WidgetTaskRow(it, pending.workState)) }
        }
        for (state in listOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY, WorkState.FAILED, WorkState.RUNNING)) {
            yieldAll(
                snapshot.runs.asSequence()
                    .filter { if (state == WorkState.FAILED) it.isUnreadFailed else it.workState == state }
                    .map { WidgetTaskRow(it) },
            )
        }
        if (generated != null && recentStart != null) {
            val ended = setOf(WorkState.TURN_ENDED, WorkState.COMPLETED, WorkState.CANCELLED)
            yieldAll(snapshot.runs.asSequence()
                .filter { it.workState in ended || it.isAcknowledgedFailed }
                .mapNotNull { run -> DisplayMapper.instant(run.stateObservedAt)?.let { it to run } }
                .filter { (observed, _) -> observed in recentStart..generated }
                .sortedByDescending { (observed, _) -> observed }
                .map { (_, run) -> WidgetTaskRow(run) })
        }
    }
    return rows.distinctBy { it.run.runId }.take(maxRows).toList()
}

internal fun widgetOverviewCounts(snapshot: MonitorSnapshot?): Triple<Int?, Int?, Int?> {
    val counts = snapshot?.let(::effectiveSnapshotCounts)
    return Triple(counts?.running, counts?.failed, snapshot?.summary?.recentEndedCount)
}

internal data class WidgetStatus(
    val snapshot: MonitorSnapshot?, val link: LinkHealth, val isSample: Boolean, val backgroundRes: Int,
    val showCounts: Boolean, val fontScale: Float, val connection: ConnectionStatus?,
    val surfaceStyle: WidgetSurfaceStyle = WidgetSurfaceStyle.SOFT_GLASS_STATIC,
    val backdropStyle: WidgetBackdropStyle = WidgetBackdropStyle.PURE_WHITE,
    val hostShortName: String? = null,
) {
    val singleRowBackgroundRes: Int get() = resolveSingleRowBackdropRes(backdropStyle, surfaceStyle)
    val metricBgColorRes: Int get() = resolveWidgetMetricBgColorRes(backdropStyle, surfaceStyle)
    val singleRowRightZoneBgRes: Int get() = resolveSingleRowRightZoneBgRes(backdropStyle, surfaceStyle)
}

private fun buildWidgetStatus(
    sample: SampleBundle?, current: ReceivedSnapshot?, transport: TransportState, phase: ConnectionPhase,
    mode: EffectMode, style: WidgetBackdropStyle, showCounts: Boolean, signals: WidgetSystemSignals, fontScale: Float,
    forcedBackdrop: WidgetBackdropStyle? = null,
    acks: FailureAckState = FailureAckState(),
    activeProfileId: String? = null,
    hostShortName: String? = null,
): WidgetStatus {
    val display = sample.display(current, transport)
    val rawSnapshot = display.received?.snapshot
    val scenario = sample?.scenario ?: SampleScenario.NONE
    val scope = failureAckScope(rawSnapshot?.authorityId, activeProfileId, scenario)
    val snapshot = rawSnapshot?.let { applyFailureAcksToSnapshot(it, acks.acksFor(scope)) }
    val effectiveStyle = forcedBackdrop ?: WidgetBackdropStyle.PURE_WHITE
    val surface = resolveWidgetBackground(mode, signals)
    return WidgetStatus(
        snapshot, DisplayMapper.link(display.transport, snapshot), sample != null,
        resolveWidgetBackdropRes(effectiveStyle, surface), showCounts, fontScale,
        if (sample == null) ConnectionStatus(phase, resolveConnectionSnapshotInstant(current)) else null,
        surface, effectiveStyle, if (sample == null) hostShortName else null,
    )
}

internal fun readWidgetStatus(context: Context, forcedBackdrop: WidgetBackdropStyle? = null): WidgetStatus {
    val monitor = context.monitor
    val signals = readWidgetSystemSignals(context, lastKnownCrossWindowBlur = monitor.lastKnownCrossWindowBlur.value)
    val profilesState = monitor.profiles.value
    val activeProfile = profilesState.active
    val sample = monitor.appearance.sampleBundle.value
    val hostShortName = resolveWidgetHostShortName(
        displayName = activeProfile?.displayName,
        endpoint = activeProfile?.endpoint,
        profileCount = profilesState.profiles.size,
        isSample = sample != null,
    )
    return buildWidgetStatus(
        sample, monitor.store.current.value, monitor.connection.value,
        monitor.phase.value, monitor.appearance.effectiveEffectMode.value, monitor.appearance.widgetBackdropStyle.value,
        monitor.appearance.widgetShowCounts.value, signals, context.resources.configuration.fontScale, forcedBackdrop,
        monitor.failureAcks.value, profilesState.activeProfileId, hostShortName,
    )
}

internal data class OfflineWidgetBanner(val health: String, val times: WidgetTimes, val badge: WidgetBadge)

internal fun offlineWidgetBanner(status: ConnectionStatus, hostShortName: String? = null): OfflineWidgetBanner {
    val resume = status.phase == ConnectionPhase.STOPPED_TIMEOUT
    val label = when {
        resume && status.stale -> "已过期 · 恢复"
        resume -> "恢复监控"
        status.stale -> "数据已过期"
        else -> "打开应用"
    }
    val host = hostShortName?.trim()?.takeIf { it.isNotEmpty() }
    val healthLabel = if (host != null) "○ $host · ${status.phase.badge.removePrefix("○ ").trim()}" else status.phase.badge
    return OfflineWidgetBanner(
        healthLabel,
        WidgetTimes(DisplayMapper.displayMinutes(status.lastVerifiedAt?.toString()), "—", sameMinute = true, verified = true),
        WidgetBadge(label, R.color.stale, if (resume) MonitorRoute.ResumeMonitoring else MonitorRoute.Overview),
    )
}

@Immutable
internal data class WidgetProjectGroup(
    val projectKey: String, val brand: WidgetAgentBrand, val projectName: String,
    val totalCount: Int, val approvalCount: Int, val replyCount: Int, val failedCount: Int, val runningCount: Int,
    val highestState: WorkState, val focusRun: MonitorRun, val focusTitle: String, val focusState: WorkState,
) {
    val attentionCount: Int get() = approvalCount + replyCount
}

private val activeWidgetStates = setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY, WorkState.FAILED, WorkState.RUNNING)
private val waitingWidgetStates = setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY)

private fun activeStateRank(state: WorkState): Int = when (state) {
    WorkState.APPROVAL_REQUESTED -> 0
    WorkState.AWAITING_REPLY -> 1
    WorkState.FAILED -> 2
    WorkState.RUNNING -> 3
    else -> 4
}

private fun widgetProjectKey(run: MonitorRun, titles: SnapshotTitles): String =
    if (run.projectId == UNMAPPED_PROJECT) {
        titles.unmappedProjectName(run)?.let(::visualTitleKey)?.takeIf { it.isNotEmpty() }
            ?.let { "$UNMAPPED_PROJECT/name/$it" } ?: UNMAPPED_PROJECT
    } else run.projectId

private data class ActiveGroupMember(val run: MonitorRun, val state: WorkState, val waitingSince: Instant?, val observedAt: Instant)
private data class RankedProjectGroup(val group: WidgetProjectGroup, val earliestWaitingSince: Instant?, val latestObservedAt: Instant)

internal fun buildWidgetProjectGroups(
    snapshot: MonitorSnapshot,
    titles: SnapshotTitles = SnapshotTitles(snapshot.runs, snapshot.projects),
): List<WidgetProjectGroup> {
    if (snapshot.runs.isEmpty()) return emptyList()
    val prioritizedPending = buildMap<String, PendingItem> {
        for (item in DisplayMapper.pending(snapshot.pendingItems)) {
            if (item.workState in waitingWidgetStates && item.runId !in this) put(item.runId, item)
        }
    }
    val projectsById = snapshot.projects.associateBy { it.projectId }
    val activeMembers = snapshot.runs.asSequence().distinctBy { it.runId }.mapNotNull { run ->
        val pending = prioritizedPending[run.runId]
        val state = pending?.workState ?: run.workState
        if (pending == null && run.isAcknowledgedFailed) return@mapNotNull null
        if (state !in activeWidgetStates) return@mapNotNull null
        ActiveGroupMember(
            run, state, pending?.waitingSince?.let(DisplayMapper::instant),
            DisplayMapper.instant(run.stateObservedAt) ?: Instant.MIN,
        )
    }.toList()
    if (activeMembers.isEmpty()) return emptyList()

    return activeMembers.groupBy { widgetProjectKey(it.run, titles) to WidgetAgentBrand.from(it.run.source) }
        .map { (keyPair, members) ->
            val (projectKey, brand) = keyPair
            val focus = members.minWith(
                compareBy<ActiveGroupMember> { activeStateRank(it.state) }
                    .thenBy { it.waitingSince ?: Instant.MAX }
                    .thenByDescending { it.observedAt }
                    .thenBy { it.run.runId },
            )
            val projectName = if (focus.run.projectId != UNMAPPED_PROJECT && focus.run.projectName == null) {
                projectsById[focus.run.projectId]?.let(titles::header) ?: titles.projectFor(focus.run)
            } else titles.projectFor(focus.run)
            val group = WidgetProjectGroup(
                projectKey, brand, projectName, members.size,
                members.count { it.state == WorkState.APPROVAL_REQUESTED },
                members.count { it.state == WorkState.AWAITING_REPLY },
                members.count { it.state == WorkState.FAILED },
                members.count { it.state == WorkState.RUNNING },
                focus.state, focus.run, runPrimaryTitle(focus.run), focus.state,
            )
            RankedProjectGroup(group, members.mapNotNull { it.waitingSince }.minOrNull(), members.maxOf { it.observedAt })
        }.sortedWith(
            compareBy<RankedProjectGroup> { activeStateRank(it.group.highestState) }
                .thenBy { it.earliestWaitingSince ?: Instant.MAX }
                .thenByDescending { it.latestObservedAt }
                .thenBy { it.group.projectKey }
                .thenBy { it.group.brand.ordinal }
                .thenBy { it.group.focusRun.runId },
        ).map { it.group }
}

private inline fun runProviderRefresh(
    label: String,
    onFailure: (String) -> Unit,
    action: () -> Boolean,
): Boolean = try {
    action()
} catch (e: CancellationException) {
    throw e
} catch (_: Exception) {
    onFailure("Widget $label 更新请求失败")
    false
}

internal suspend fun refreshAllMonitorWidgets(
    app: Application,
    mutex: Mutex,
    singleRowRefresher: ((Application) -> Boolean)? = null,
    onFailure: (String) -> Unit = {},
): Boolean = withContext(Dispatchers.Default) {
    mutex.withLock {
        val boardUpdated = listOf(
            "AgentStatusWidgetReceiver" to { AgentStatusWidgetReceiver.refreshAll(app) },
            "AgentCompactWidgetReceiver" to { AgentCompactWidgetReceiver.refreshAll(app) },
            "AgentStatusWhiteWidgetReceiver" to { AgentStatusWhiteWidgetReceiver.refreshAll(app) },
            "AgentCompactWhiteWidgetReceiver" to { AgentCompactWhiteWidgetReceiver.refreshAll(app) },
        ).fold(false) { acc, (name, action) ->
            runProviderRefresh(name, onFailure, action) || acc
        }
        val singleRowUpdated = if (singleRowRefresher != null) {
            runProviderRefresh("单行小组件", onFailure) { singleRowRefresher(app) }
        } else {
            val mini = runProviderRefresh("AgentMiniWidgetProvider", onFailure) {
                AgentMiniWidgetProvider.refreshAll(app)
            }
            val strip = runProviderRefresh("AgentStripWidgetProvider", onFailure) {
                AgentStripWidgetProvider.refreshAll(app)
            }
            val miniWhite = runProviderRefresh("AgentMiniWhiteWidgetProvider", onFailure) {
                AgentMiniWhiteWidgetProvider.refreshAll(app)
            }
            val stripWhite = runProviderRefresh("AgentStripWhiteWidgetProvider", onFailure) {
                AgentStripWhiteWidgetProvider.refreshAll(app)
            }
            mini || strip || miniWhite || stripWhite
        }
        boardUpdated || singleRowUpdated
    }
}
