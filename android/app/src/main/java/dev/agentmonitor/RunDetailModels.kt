package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.LocalDate
import java.time.ZoneId

@Immutable
internal data class DetailExplanation(val status: String?, val error: String?)

@Immutable
internal data class DetailHeroTime(val label: String, val tone: V3Tone)

@Immutable
internal data class DetailMetaTile(
    val label: String,
    val value: String,
    val monospace: Boolean = false,
)

internal fun hasPairedCurrentWait(run: MonitorRun, pendingItems: List<PendingItem>): Boolean =
    pendingItems.any { it.runId == run.runId && it.turnId == run.turnId && it.workState == run.workState }

private val terminalFailureEventTypes = setOf(EventType.RUN_FAILED, EventType.TURN_FAILED, EventType.STOP_FAILURE)

internal fun resolveLatestRunFailureReason(run: MonitorRun, timeline: List<TimelineEntry>): Pair<FailureReason, String>? {
    if (run.workState != WorkState.FAILED) return null
    run.failureReason?.let { return it to run.stateObservedAt }
    val matchingEvents = timeline.asSequence()
        .map { it.event }
        .filter { event ->
            val p = event.payload as? RunPayload
            event.eventType in terminalFailureEventTypes && p != null && p.runId == run.runId && p.turnId == run.turnId
        }
        .toList()
    val latest = matchingEvents.maxByOrNull { DisplayMapper.instant(it.observedAt)?.toEpochMilli() ?: Long.MIN_VALUE }
        ?: return null
    val reason = latest.payload.failureReason ?: return null
    val sameTurnToolAt = run.lastToolError?.takeIf { it.turnId == run.turnId }?.let { DisplayMapper.instant(it.observedAt) }
    val eventAt = DisplayMapper.instant(latest.observedAt)
    if (sameTurnToolAt != null && eventAt != null && eventAt.isBefore(sameTurnToolAt)) return null
    return reason to latest.observedAt
}

internal fun detailExplanation(
    run: MonitorRun,
    pending: PendingItem?,
    link: LinkHealth = LinkHealth.ONLINE,
    today: LocalDate? = null,
    zoneId: ZoneId = ZoneId.systemDefault(),
    currentTurnPaired: Boolean = pending != null && pending.turnId == run.turnId && pending.workState == run.workState,
    timeline: List<TimelineEntry> = emptyList(),
): DetailExplanation {
    val resolvedFailure = resolveLatestRunFailureReason(run, timeline)
    val sameTurnToolError = run.lastToolError?.takeIf { it.turnId == run.turnId }
    val toolNewerThanFailure = if (resolvedFailure != null && sameTurnToolError != null) {
        val failAt = DisplayMapper.instant(resolvedFailure.second)
        val errAt = DisplayMapper.instant(sameTurnToolError.observedAt)
        failAt != null && errAt != null && errAt.isAfter(failAt)
    } else false
    val preferFailureReason = resolvedFailure != null && !toolNewerThanFailure &&
        (resolvedFailure.first != FailureReason.TOOL_ERROR || sameTurnToolError == null)
    val error = when {
        preferFailureReason -> {
            val (reason, at) = requireNotNull(resolvedFailure)
            "失败原因 · ${DisplayMapper.failureReason(reason)} · ${compactObservedTime(at, today, zoneId)}"
        }
        run.lastToolError != null -> {
            val it = run.lastToolError
            val turn = if (it.turnId == run.turnId) "本回合" else "其他回合"
            val observed = compactObservedTime(it.observedAt, today, zoneId)
            "${turn}工具报错 · ${DisplayMapper.error(it.errorCode)} · $observed"
        }
        run.workState == WorkState.FAILED -> {
            resolvedFailure?.let { (reason, at) ->
                "失败原因 · ${DisplayMapper.failureReason(reason)} · ${compactObservedTime(at, today, zoneId)}"
            } ?: "未上报具体失败原因"
        }
        else -> null
    }
    val runWaiting = run.workState == WorkState.APPROVAL_REQUESTED || run.workState == WorkState.AWAITING_REPLY
    val status = if (pending != null) {
        val base = when (pending.workState) {
            WorkState.APPROVAL_REQUESTED -> "等待你在电脑端确认审批 · 当前协议未上报具体审批内容"
            WorkState.AWAITING_REPLY -> "等待你在电脑端回复 · 当前协议未上报具体提问内容"
            else -> "状态尚未确认"
        }
        val unpairedNote = if (runWaiting && !currentTurnPaired) "；当前回合等待状态尚未确认" else ""
        base + unpairedNote
    } else when (run.workState) {
        WorkState.APPROVAL_REQUESTED -> "快照标记为待审批，但缺少对应待办明细，当前状态尚未确认"
        WorkState.AWAITING_REPLY -> "快照标记为待答复，但缺少对应待办明细，当前状态尚未确认"
        WorkState.RUNNING -> when (link) {
            LinkHealth.ONLINE -> "正在电脑端执行，等待后续观察事件"
            LinkHealth.UNSYNCED -> "同步中 · 快照记录为运行中，等待确认当前状态"
            LinkHealth.COLLECTOR_STALE, LinkHealth.RELAY_DISCONNECTED -> "快照记录为运行中，等待同步当前状态"
        }
        WorkState.TURN_ENDED -> "当前回合已结束，可继续在电脑端查看"
        WorkState.COMPLETED -> "任务已完成，可继续在电脑端查看"
        WorkState.CANCELLED -> "实例已取消，可在电脑端查看"
        WorkState.IDLE -> "实例处于空闲状态，等待后续观察事件"
        WorkState.UNKNOWN -> "状态尚未确认"
        WorkState.FAILED -> null
    }
    val otherTurn = pending != null && pending.turnId != run.turnId
    val alreadyQualified = pending == null && run.workState == WorkState.RUNNING
    val qualification = when {
        link == LinkHealth.UNSYNCED && otherTurn -> "同步中 · 快照中的其他回合 · "
        link == LinkHealth.UNSYNCED && !alreadyQualified -> "同步中 · 快照记录 · "
        link != LinkHealth.ONLINE && otherTurn -> "快照中的其他回合 · "
        link != LinkHealth.ONLINE && !alreadyQualified -> "快照记录 · "
        otherTurn -> "其他回合 · "
        else -> ""
    }
    return DetailExplanation(status?.let { qualification + it }, error)
}

internal fun detailWaitContext(
    pending: PendingItem?,
    dataAsOf: String?,
    link: LinkHealth,
    today: LocalDate? = null,
    zoneId: ZoneId = ZoneId.systemDefault(),
): List<String> = buildList {
    val waited = waitedDurationLabel(pending?.waitingSince, dataAsOf)
    if (pending != null) add("等待自 ${compactObservedTime(pending.waitingSince, today, zoneId)}")
    if (link != LinkHealth.ONLINE) {
        val tag = if (link == LinkHealth.UNSYNCED) "同步中" else "上次快照"
        val time = compactObservedTime(dataAsOf, today, zoneId)
        add(when {
            waited != null -> "截至 $time $waited（$tag）"
            time != "—" -> "截至数据时间 $time（$tag）"
            else -> "$tag · 数据时间未上报"
        })
    } else if (waited != null) add(waited)
}

internal fun detailHeroTimeLabel(
    run: MonitorRun,
    pending: PendingItem?,
    dataAsOf: String?,
    today: LocalDate? = null,
    zoneId: ZoneId = ZoneId.systemDefault(),
    referenceAt: String? = dataAsOf,
): DetailHeroTime {
    if (run.workState == WorkState.FAILED) {
        val tone = if (run.failureAcknowledged) V3Tone.MUTED else V3Tone.FAILED
        return DetailHeroTime("失败时间 ${compactObservedTime(run.stateObservedAt, today, zoneId)}", tone)
    }
    val effectiveRef = referenceAt ?: dataAsOf
    if (pending != null && pending.turnId == run.turnId) {
        val waited = waitedDurationLabel(pending.waitingSince, effectiveRef)
            ?: "等待自 ${compactObservedTime(pending.waitingSince, today, zoneId)}"
        val hint = DisplayMapper.staleSilenceHint(pending.workState, pending.waitingSince, effectiveRef)
        return DetailHeroTime(if (hint != null) "$waited · $hint" else waited, V3Tone.ATTENTION)
    }
    val tone = when (run.workState) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> V3Tone.ATTENTION
        else -> V3Tone.MUTED
    }
    val base = "观察时间 ${compactObservedTime(run.stateObservedAt, today, zoneId)}"
    val hint = DisplayMapper.staleSilenceHint(run.workState, run.stateObservedAt, effectiveRef)
    return DetailHeroTime(if (hint != null) "$base · $hint" else base, tone)
}

internal fun detailWorktreeDisplay(run: MonitorRun): String =
    run.worktreeId?.takeIf { it.isNotBlank() }?.let(DisplayMapper::alias) ?: "主仓库根目录"

internal fun detailFullWorktreeDisplay(run: MonitorRun): String =
    run.worktreeId?.trim()?.takeIf { it.isNotEmpty() } ?: "主仓库根目录"

internal fun detailOptionalContextTiles(run: MonitorRun, project: MonitorProject?): List<DetailMetaTile> = buildList {
    val taskId = run.taskId?.takeIf { run.taskIdConfirmed && it.isNotBlank() }
    if (taskId != null) {
        val title = run.taskTitle ?: project?.tasks?.find { it.taskId == taskId }?.taskTitle
        add(DetailMetaTile("所属任务", title ?: DisplayMapper.alias(taskId), monospace = title == null))
    }
    if (run.turnId.isNotBlank()) {
        add(DetailMetaTile("当前回合", DisplayMapper.alias(run.turnId), monospace = true))
    }
}

internal fun detailCapabilityBlindSpots(capabilities: Capabilities): List<String> = buildList {
    if (capabilities.approvalWait != Coverage.SUPPORTED) {
        add("审批等待${DisplayMapper.coverage(capabilities.approvalWait)}")
    }
    if (capabilities.parentRelation != Coverage.SUPPORTED) {
        add("父子关联${DisplayMapper.coverage(capabilities.parentRelation)}")
    }
}

internal fun timelineEventTone(type: EventType): V3Tone = when (type) {
    EventType.TOOL_FAILED, EventType.RUN_FAILED, EventType.TURN_FAILED, EventType.STOP_FAILURE -> V3Tone.FAILED
    EventType.APPROVAL_REQUESTED, EventType.REPLY_REQUESTED -> V3Tone.ATTENTION
    EventType.TURN_ENDED, EventType.RUN_COMPLETED, EventType.APPROVAL_RESOLVED, EventType.REPLY_RECEIVED -> V3Tone.ENDED
    EventType.RUN_IDLE, EventType.RUN_CANCELLED, EventType.HEARTBEAT -> V3Tone.MUTED
    else -> V3Tone.RUNNING
}

internal fun timelineEventActivityLine(event: MonitorEvent): String? {
    val payload = event.payload as? RunPayload ?: return null
    return DisplayMapper.activityLine(payload.activity, payload.activityDetail)
}

internal fun timelineEventFailureLine(event: MonitorEvent): String? {
    val parts = buildList {
        event.payload.failureReason?.let { add("失败原因：${DisplayMapper.failureReason(it)}") }
        event.payload.errorCode?.let { add("错误码：${DisplayMapper.error(it)}") }
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

internal fun timelineEventContextMeta(event: MonitorEvent, isReplay: Boolean = event.isReplay): String? {
    val parts = buildList {
        val payload = event.payload as? RunPayload
        if (payload != null) {
            add(DisplayMapper.source(payload.source))
            payload.worktreeId?.takeIf { it.isNotBlank() }?.let { add("工作树 ${DisplayMapper.alias(it)}") }
            if (payload.turnId.isNotBlank()) add("回合 ${DisplayMapper.alias(payload.turnId)}")
        }
        if (isReplay) add("历史同步")
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

internal fun timelineEventSubtitle(event: MonitorEvent, isReplay: Boolean = event.isReplay): String? {
    val parts = buildList {
        event.payload.errorCode?.let { add("错误码：${DisplayMapper.error(it)}") }
        event.payload.failureReason?.let { add("失败原因：${DisplayMapper.failureReason(it)}") }
        timelineEventActivityLine(event)?.let(::add)
        timelineEventContextMeta(event, isReplay)?.let(::add)
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

internal fun detailTaskContext(run: MonitorRun): Pair<String, String> {
    val taskId = run.taskId?.takeIf { run.taskIdConfirmed && it.isNotBlank() }
    return if (taskId != null) "所属任务" to taskId else "会话" to run.sessionId
}

internal fun detailTaskLabel(run: MonitorRun, project: MonitorProject?): Pair<String, String> {
    val (label, id) = detailTaskContext(run)
    val title = if (run.taskIdConfirmed) run.taskTitle ?: project?.tasks?.find { it.taskId == id }?.taskTitle else null
    return label to (title ?: DisplayMapper.alias(id))
}

internal fun technicalIdFields(run: MonitorRun): List<Pair<String, String>> = buildList {
    add("完整实例 ID" to run.runId)
    run.parentRunId?.let { add("父实例 ID" to it) }
    add("项目 ID" to run.projectId)
    add("工作树" to (run.worktreeId ?: "—"))
    run.taskId?.let { add("任务 ID" to it) }
    add("会话 ID" to run.sessionId)
    add("回合" to run.turnId)
}
