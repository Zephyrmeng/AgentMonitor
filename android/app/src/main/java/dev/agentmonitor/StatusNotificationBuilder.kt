package dev.agentmonitor

import android.app.Notification
import android.app.PendingIntent
import android.content.Context
import android.os.Build
import android.os.Bundle
import androidx.core.app.NotificationCompat
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

private data class IslandFocus(
    val runId: String,
    val state: WorkState,
    val waitingSince: String? = null,
)

private val islandActiveStates = setOf(
    WorkState.APPROVAL_REQUESTED,
    WorkState.AWAITING_REPLY,
    WorkState.FAILED,
    WorkState.RUNNING,
)

internal fun shortIslandWorkLabel(state: WorkState): String = when (state) {
    WorkState.APPROVAL_REQUESTED -> "待批"
    WorkState.AWAITING_REPLY -> "待答"
    WorkState.FAILED -> "失败"
    WorkState.RUNNING -> "运行"
    else -> DisplayMapper.work(state)
}

internal fun compactToolErrorLabel(code: ToolErrorCode?): String? = when (code) {
    ToolErrorCode.TIMEOUT -> "超时"
    ToolErrorCode.NONZERO_EXIT -> "异常退出"
    ToolErrorCode.DENIED -> "权限被拒"
    ToolErrorCode.UNAVAILABLE -> "工具不可用"
    ToolErrorCode.OTHER -> "工具错误"
    null -> null
}

internal fun compactFailureReasonLabel(reason: FailureReason?): String? = when (reason) {
    FailureReason.TOOL_ERROR -> "工具失败"
    FailureReason.RATE_LIMITED -> "接口限流"
    FailureReason.QUOTA_EXCEEDED -> "超出配额"
    FailureReason.MAX_TURNS -> "轮次上限"
    FailureReason.API_ERROR -> "接口异常"
    FailureReason.CONTEXT_OVERFLOW -> "上下文超限"
    FailureReason.INTERRUPTED -> "外部中断"
    FailureReason.UNKNOWN, null -> null
}

internal fun compactIslandWait(waitingSince: String?, dataAsOf: String?): String? {
    val start = DisplayMapper.instant(waitingSince) ?: return null
    val end = DisplayMapper.instant(dataAsOf) ?: return null
    if (end < start) return null
    val wait = Duration.between(start, end)
    return when {
        wait.seconds < 60 -> "等${wait.seconds}秒"
        wait.toMinutes() < 60 -> "等${wait.toMinutes()}分"
        wait.toHours() <= 99 -> "等${wait.toHours()}时"
        else -> "等${wait.toDays()}天"
    }
}

private fun recentIslandRuns(runs: List<MonitorRun>, state: WorkState): List<IslandFocus> =
    runs.asSequence()
        .filter { if (state == WorkState.FAILED) it.isUnreadFailed else it.workState == state }
        .sortedWith(
            compareByDescending<MonitorRun> { DisplayMapper.instant(it.stateObservedAt) ?: Instant.MIN }
                .thenBy { it.runId },
        )
        .map { IslandFocus(it.runId, it.workState) }
        .toList()

private fun collectIslandFocus(snapshot: MonitorSnapshot, counts: EffectiveSnapshotCounts): List<IslandFocus> {
    val topCategoryMissing = when {
        counts.pending > 0 -> counts.pendingItems.isEmpty()
        counts.failed > 0 -> snapshot.runs.none { it.isUnreadFailed }
        counts.running > 0 -> snapshot.runs.none { it.workState == WorkState.RUNNING }
        else -> false
    }
    if (topCategoryMissing) return emptyList()

    val pending = DisplayMapper.pending(counts.pendingItems)
        .map { IslandFocus(it.runId, it.workState, it.waitingSince) }
        .distinctBy { it.runId }
    val failed = recentIslandRuns(snapshot.runs, WorkState.FAILED)
    val running = recentIslandRuns(snapshot.runs, WorkState.RUNNING)

    if (pending.isEmpty() && failed.size >= 2 && running.isNotEmpty()) {
        return listOf(failed.first(), running.first()).distinctBy { it.runId }
    }
    return (pending + failed + running).distinctBy { it.runId }.take(2)
}

private fun islandSyncTimes(snapshot: MonitorSnapshot?, zone: ZoneId, today: LocalDate): String {
    val dataTime = DisplayMapper.displayMinutes(snapshot?.dataAsOf, zone, today)
    val macTime = DisplayMapper.displayMinutes(snapshot?.macLastSeenAt, zone, today)
    val sameDay = dataTime != "—" && dataTime == macTime &&
        DisplayMapper.instant(snapshot?.dataAsOf)?.atZone(zone)?.toLocalDate() ==
        DisplayMapper.instant(snapshot?.macLastSeenAt)?.atZone(zone)?.toLocalDate()
    return if (sameDay) "$dataTime 同步" else "数据 $dataTime · 心跳 $macTime"
}

private fun buildIslandLineWithinBudget(prefix: String, rawTitle: String, suffixTag: String?): String {
    val cleanTitle = rawTitle.trim().ifEmpty { "—" }
    val suffix = suffixTag?.takeIf { it.isNotBlank() }?.let { " · $it" }.orEmpty()
    val reserved = islandDisplayWidth(prefix) + islandDisplayWidth(suffix)
    if (reserved >= ISLAND_LINE_MAX_UNITS - 4) {
        return truncateToIslandWidth(prefix + cleanTitle, ISLAND_LINE_MAX_UNITS)
    }
    val titleBudget = (ISLAND_LINE_MAX_UNITS - reserved).coerceAtLeast(4)
    val fittedTitle = truncateToIslandWidth(cleanTitle, titleBudget)
    return truncateToIslandWidth(prefix + fittedTitle + suffix, ISLAND_LINE_MAX_UNITS)
}

private fun islandRemainingWork(counts: EffectiveSnapshotCounts, shown: List<IslandFocus>): String? {
    val approvals = counts.pendingItems.count { it.workState == WorkState.APPROVAL_REQUESTED }
    val shownByState = shown.groupingBy { it.state }.eachCount()
    val parts = buildList {
        fun addCount(state: WorkState?, label: String, count: Int) {
            val shownCount = state?.let { shownByState[it] ?: 0 } ?: 0
            val remaining = count - shownCount
            if (remaining > 0) add("$label $remaining")
        }
        addCount(WorkState.APPROVAL_REQUESTED, "待批", approvals)
        addCount(WorkState.AWAITING_REPLY, "待答", counts.pendingItems.size - approvals)
        addCount(null, "待办", counts.pending - counts.pendingItems.size)
        addCount(WorkState.FAILED, "失败", counts.failed)
        addCount(WorkState.RUNNING, "运行", counts.running)
    }
    if (parts.isEmpty()) return null
    val prefix = if (shown.isNotEmpty()) "其余 " else ""
    return truncateToIslandWidth(prefix + parts.joinToString(" · "), ISLAND_LINE_MAX_UNITS)
}

private fun buildIslandMetric(
    snapshot: MonitorSnapshot,
    counts: EffectiveSnapshotCounts,
    focused: List<IslandFocus>,
    runsById: Map<String, MonitorRun>,
    zone: ZoneId,
    today: LocalDate,
): IslandMetricSpec? = when {
    counts.pending > 0 -> {
        val oldestWait = DisplayMapper.pending(counts.pendingItems)
            .mapNotNull { DisplayMapper.instant(it.waitingSince) }
            .minOrNull()
        IslandMetricSpec("待处理", counts.pending, "项", "最长已等待", oldestWait, if (oldestWait == null) "待确认" else null)
    }
    counts.failed > 0 -> {
        val newestFailed = focused.firstOrNull { it.state == WorkState.FAILED }?.let { runsById[it.runId] }
            ?: snapshot.runs.filter { it.isUnreadFailed }
                .maxByOrNull { DisplayMapper.instant(it.stateObservedAt) ?: Instant.MIN }
        if (counts.running > 0) {
            IslandMetricSpec("失败", counts.failed, "项", "并行运行", secondaryStaticText = "${counts.running} 项")
        } else {
            val observedLabel = DisplayMapper.displayMinutes(newestFailed?.stateObservedAt, zone, today)
            IslandMetricSpec("失败", counts.failed, "项", "最近观察", secondaryStaticText = observedLabel)
        }
    }
    counts.running > 0 -> {
        val primaryRun = focused.firstOrNull { it.state == WorkState.RUNNING }?.let { runsById[it.runId] }
            ?: snapshot.runs.firstOrNull { it.workState == WorkState.RUNNING }
        val since = DisplayMapper.instant(primaryRun?.stateObservedAt)
        IslandMetricSpec("运行中", counts.running, "项", "本状态持续", since, if (since == null) "进行中" else null)
    }
    else -> null
}

internal fun buildSuperIslandContent(
    snapshot: MonitorSnapshot?,
    transport: TransportState,
    isSamplePreview: Boolean = false,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
    connectionStatus: ConnectionStatus? = null,
): SuperIslandContent {
    if (!isSamplePreview && connectionStatus != null && connectionStatus.phase != ConnectionPhase.CONNECTED) {
        val timeLine = connectionStatus.lastVerifiedAt
            ?.let { "最后更新 ${DisplayMapper.displayMinutes(it.toString(), zone, today)}" } ?: "尚未同步"
        return SuperIslandContent(
            title = connectionStatus.phase.badge,
            metricTitle = connectionStatus.phase.badge,
            subText = if (connectionStatus.stale) "数据已过期" else "电脑连接",
            tone = StatusNotificationTone.MUTED,
            brandSource = null,
            lines = listOf(truncateToIslandWidth(connectionStatus.phase.label), truncateToIslandWidth(timeLine)),
        )
    }

    val link = DisplayMapper.link(transport, snapshot)
    val online = link == LinkHealth.ONLINE
    val counts = snapshot?.let(::effectiveSnapshotCounts)
    val tone = statusNotificationTone(snapshot, transport)
    val heading = when {
        link == LinkHealth.RELAY_DISCONNECTED -> if (snapshot == null) "中继已断开" else "中继已断开 · 上次快照"
        link == LinkHealth.COLLECTOR_STALE -> "心跳已过期 · 上次快照"
        link == LinkHealth.UNSYNCED || snapshot == null || counts == null -> "等待监控快照"
        counts.pending > 0 && counts.failed > 0 -> "${counts.pending} 项待处理 · ${counts.failed} 项失败"
        counts.pending > 0 && counts.running > 0 -> "${counts.pending} 项待处理 · ${counts.running} 项运行中"
        counts.pending > 0 -> "${counts.pending} 项待处理"
        counts.failed > 0 && counts.running > 0 -> "${counts.failed} 项失败 · ${counts.running} 项运行中"
        counts.failed > 0 -> "${counts.failed} 项失败"
        counts.running > 0 -> "${counts.running} 项运行中"
        snapshot.hasUnknownOrMissingRuns() -> "状态未确认"
        else -> "当前空闲"
    }

    val runsById = snapshot?.runs?.associateBy { it.runId }.orEmpty()
    val snapshotTitles = snapshot?.let { SnapshotTitles(it.runs, it.projects) }
    val showProjectNames = snapshot != null && (
        snapshot.projects.any { it.projectName != null } || snapshot.runs.any { it.projectName != null }
    )
    val pendingRunIds = counts?.pendingItems?.mapTo(linkedSetOf()) { it.runId }.orEmpty()
    val activeRuns = snapshot?.runs
        ?.filter { it.runId in pendingRunIds || (it.workState in islandActiveStates && !it.isAcknowledgedFailed) }
        .orEmpty()
    val activeProjects = if (showProjectNames && snapshotTitles != null) {
        activeRuns.mapNotNull { run ->
            snapshotTitles.projectFor(run).takeIf { it.isNotBlank() && it != "未映射项目" }
        }.distinctBy(::visualTitleKey)
    } else emptyList()

    val times = islandSyncTimes(snapshot, zone, today)
    val subText = when {
        !online -> times
        activeProjects.size == 1 -> "${truncateToIslandWidth(activeProjects.single(), 14)} · $times"
        activeProjects.size >= 2 -> "${activeProjects.size} 个项目 · $times"
        else -> "电脑在线 · $times"
    }

    val distinctSources = activeRuns.mapTo(linkedSetOf()) { it.source }
    val brandSource = if (online && distinctSources.size == 1) distinctSources.single() else null
    val focused = if (snapshot != null && counts != null) collectIslandFocus(snapshot, counts) else emptyList()
    val activeStateKinds = if (counts != null) {
        val approvals = counts.pendingItems.count { it.workState == WorkState.APPROVAL_REQUESTED }
        val replies = counts.pendingItems.size - approvals
        val genericPending = counts.pending - counts.pendingItems.size
        listOf(approvals > 0, replies > 0, genericPending > 0, counts.failed > 0, counts.running > 0).count { it }
    } else 0

    fun formatFocus(item: IslandFocus): String {
        val run = runsById[item.runId]
        val rawTitle = run?.let(::runPrimaryTitle) ?: DisplayMapper.alias(item.runId)
        val projectTag = if (activeProjects.size >= 2 && showProjectNames && run != null && snapshotTitles != null) {
            snapshotTitles.projectFor(run)
                .takeIf { it.isNotBlank() && it != "未映射项目" && visualTitleKey(it) != visualTitleKey(rawTitle) }
                ?.let { truncateToIslandWidth(it, 8) }
        } else null

        val prefix = when {
            !online -> "上次${shortIslandWorkLabel(item.state)} · "
            activeStateKinds >= 2 -> "${shortIslandWorkLabel(item.state)} · "
            else -> ""
        }
        val detail = if (!online) projectTag else when (item.state) {
            WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY ->
                compactIslandWait(item.waitingSince, snapshot?.dataAsOf) ?: projectTag
            WorkState.FAILED -> {
                val sameTurnError = run?.lastToolError?.takeIf { it.turnId == run.turnId }
                compactToolErrorLabel(sameTurnError?.errorCode)
                    ?: compactFailureReasonLabel(run?.failureReason)
                    ?: projectTag
                    ?: DisplayMapper.displayMinutes(run?.stateObservedAt, zone, today).takeIf { it != "—" }
            }
            WorkState.RUNNING ->
                run?.activity?.label
                    ?: projectTag
                    ?: run?.source?.takeIf { distinctSources.size >= 2 }?.let(::liveUpdateSourceCode)
            else -> projectTag
        }
        return buildIslandLineWithinBudget(prefix, rawTitle, detail)
    }

    val focusLines = if (focused.isNotEmpty()) {
        val rendered = focused.map(::formatFocus)
        if (rendered.size == 2 && visualTitleKey(rendered[0]) == visualTitleKey(rendered[1])) {
            listOf(truncateToIslandWidth(rendered[0], ISLAND_LINE_MAX_UNITS - 3) + " ×2")
        } else rendered
    } else {
        val fallback = when {
            snapshot == null || counts == null -> "等待监控快照"
            counts.pending > 0 || counts.failed > 0 || counts.running > 0 ||
                (snapshot.summary.totalRuns > 0 && snapshot.runs.isEmpty()) -> "实例明细暂缺"
            snapshot.hasUnknownOrMissingRuns() -> "状态未确认"
            !online -> "上次无运行中任务"
            else -> "暂无运行或待处理任务"
        }
        listOf(truncateToIslandWidth(fallback))
    }

    val remaining = counts?.let { islandRemainingWork(it, focused) }
    val allLines = buildList {
        addAll(focusLines)
        if (remaining != null) add(remaining)
        else if (focused.size == 1 && !online) add(truncateToIslandWidth("恢复连接后自动同步"))
    }

    val primaryFocus = focused.firstOrNull()
    val rawMetricHeading = if (online && primaryFocus != null) {
        val primaryRun = runsById[primaryFocus.runId]
        val name = primaryRun?.let(::runPrimaryTitle) ?: DisplayMapper.alias(primaryFocus.runId)
        val tag = when (primaryFocus.state) {
            WorkState.RUNNING -> primaryRun?.activity?.label ?: "运行中"
            else -> shortIslandWorkLabel(primaryFocus.state)
        }
        truncateToIslandWidth("$tag · $name", 26)
    } else heading

    val samplePrefix = if (isSamplePreview) "样张 · " else ""
    val metric = if (online && snapshot != null && counts != null) {
        buildIslandMetric(snapshot, counts, focused, runsById, zone, today)
    } else null

    return SuperIslandContent(
        title = samplePrefix + heading,
        metricTitle = samplePrefix + rawMetricHeading,
        subText = subText,
        tone = tone,
        brandSource = brandSource,
        lines = allLines,
        metric = metric,
    )
}

internal data class PreparedStatus(
    val content: StatusNotificationContent,
    val islandContent: SuperIslandContent,
    val chips: List<String>,
    val selectedChip: String,
    val requestPromotion: Boolean,
    val ongoing: Boolean,
    val isSamplePreview: Boolean,
    val sampleGeneration: Long,
    val styleMode: LiveUpdateStyleMode,
    val tapRouteOverride: MonitorRoute?,
    val online: Boolean,
    val signature: StatusRenderSignature,
    val quickApprovalSpec: QuickApprovalSpec? = null,
)

internal data class BuiltStatus(
    val notification: Notification,
    val hasPromotableCharacteristics: Boolean,
)

internal fun buildPlatformStatusNotification(
    context: Context,
    channelId: String,
    prepared: PreparedStatus,
    iconFactory: LiveUpdateIconFactory,
    contentIntent: PendingIntent,
    deleteIntent: PendingIntent?,
): BuiltStatus {
    val island = prepared.islandContent
    val useMetric = shouldUseMetricDashboardStyle(
        Build.VERSION.SDK_INT, prepared.requestPromotion, prepared.styleMode, island.metric,
    )
    val effectiveTitle = prepared.quickApprovalSpec?.title ?: if (useMetric) island.metricTitle else island.title
    val iconSpec = resolveIslandIconSpec(island.brandSource, island.tone, prepared.online)
    val largeBadge = runCatching { iconFactory.getOrCreate(context, iconSpec) }.getOrNull()

    val builder = NotificationCompat.Builder(context, channelId)
        .setSmallIcon(R.drawable.ic_agent_monitor)
        .setColor(island.tone.accentColor)
        .setSubText(island.subText)
        .setContentTitle(effectiveTitle)
        .setContentText(island.compactText)
        .setStyle(NotificationCompat.BigTextStyle().setBigContentTitle(effectiveTitle).bigText(island.expandedText))
        .setContentIntent(contentIntent)
        .setOnlyAlertOnce(true)
        .setSilent(true)
        .setOngoing(prepared.ongoing)
        .setShowWhen(false)
        .setVisibility(Notification.VISIBILITY_PUBLIC)
    if (largeBadge != null) builder.setLargeIcon(largeBadge)
    if (deleteIntent != null) builder.setDeleteIntent(deleteIntent)
    if (!prepared.isSamplePreview && prepared.online && prepared.quickApprovalSpec != null) {
        buildQuickApprovalNotificationActions(context, prepared.quickApprovalSpec).forEach(builder::addAction)
    }

    val baseNotification = builder.build()
    val notification = if (prepared.requestPromotion) {
        val promoted = Notification.Builder.recoverBuilder(context, baseNotification)
        if (useMetric && Build.VERSION.SDK_INT >= 37) {
            Api37MetricStyleCompat.apply(promoted, requireNotNull(island.metric))
        }
        requestLiveUpdatePromotion(
            Build.VERSION.SDK_INT, { Build.VERSION.SDK_INT_FULL }, prepared.selectedChip,
            putExtra = { key, value -> promoted.addExtras(Bundle().apply { putBoolean(key, value) }) },
            setRequest = { promoted.setRequestPromotedOngoing(it) },
            setShortText = { promoted.setShortCriticalText(it) },
        )
        promoted.build()
    } else baseNotification

    val promotable = Build.VERSION.SDK_INT >= 36 && notification.hasPromotableCharacteristics()
    return BuiltStatus(notification, promotable)
}
