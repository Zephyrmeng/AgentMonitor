package dev.agentmonitor

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

internal data class LiveUpdateConfig(
    val trigger: LiveUpdateTrigger = LiveUpdateTrigger.ACTIVE_OR_ATTENTION,
    val mode: LiveUpdateTextMode = LiveUpdateTextMode.ROTATE_SUMMARY,
    val rotateInterval: LiveUpdateRotateInterval = LiveUpdateRotateInterval.FIVE_SECONDS,
    val styleMode: LiveUpdateStyleMode = LiveUpdateStyleMode.COMPACT_LIST,
)

internal data class LiveUpdateSessionState(
    val config: LiveUpdateConfig,
    val dismissGeneration: Long = 0L,
)

/** Effective notification options for the current session. Dismissal never changes saved preferences. */
internal class LiveUpdateSession(initial: LiveUpdateConfig) {
    private val effective = MutableStateFlow(initial)
    private val state = MutableStateFlow(LiveUpdateSessionState(initial))
    val config = effective.asStateFlow()
    val sessionState = state.asStateFlow()

    fun dismiss() {
        val current = state.value
        publishState(LiveUpdateSessionState(
            config = current.config.copy(trigger = LiveUpdateTrigger.OFF),
            dismissGeneration = current.dismissGeneration + 1,
        ))
    }

    fun applyPreferences(saved: LiveUpdateConfig, resetDismissal: Boolean) {
        val generation = if (resetDismissal) 0L else state.value.dismissGeneration
        val config = if (generation == 0L) saved else saved.copy(trigger = LiveUpdateTrigger.OFF)
        publishState(LiveUpdateSessionState(config, generation))
    }

    private fun publishState(next: LiveUpdateSessionState) {
        effective.value = next.config
        state.value = next
    }
}

internal data class EffectiveSnapshotCounts(
    val pending: Int,
    val failed: Int,
    val running: Int,
    val pendingItems: List<PendingItem>,
)

internal fun effectiveSnapshotCounts(snapshot: MonitorSnapshot): EffectiveSnapshotCounts {
    val pendingItems = snapshot.pendingItems.filter {
        it.workState == WorkState.APPROVAL_REQUESTED || it.workState == WorkState.AWAITING_REPLY
    }.distinctBy { it.listKey() }
    return EffectiveSnapshotCounts(
        pending = maxOf(snapshot.summary.pendingAttentionCount, pendingItems.size),
        failed = maxOf(snapshot.reportedUnreadFailureCount, snapshot.runs.count { it.isUnreadFailed }),
        running = maxOf(snapshot.summary.runningCount, snapshot.runs.count { it.workState == WorkState.RUNNING }),
        pendingItems = pendingItems,
    )
}

internal fun shouldPromoteLiveUpdate(trigger: LiveUpdateTrigger, snapshot: MonitorSnapshot?): Boolean =
    when (trigger) {
        LiveUpdateTrigger.OFF -> false
        LiveUpdateTrigger.ALWAYS -> true
        LiveUpdateTrigger.ACTIVE_OR_ATTENTION, LiveUpdateTrigger.ATTENTION_ONLY -> {
            val counts = snapshot?.let(::effectiveSnapshotCounts)
            counts != null && (counts.pending > 0 || counts.failed > 0 ||
                (trigger == LiveUpdateTrigger.ACTIVE_OR_ATTENTION && counts.running > 0))
        }
    }

internal fun buildLiveUpdateChips(
    snapshot: MonitorSnapshot?, transport: TransportState, mode: LiveUpdateTextMode,
): List<String> {
    when (DisplayMapper.link(transport, snapshot)) {
        LinkHealth.RELAY_DISCONNECTED -> return listOf("失联")
        LinkHealth.COLLECTOR_STALE -> return listOf("过期")
        LinkHealth.UNSYNCED -> return listOf("同步中")
        LinkHealth.ONLINE -> Unit
    }

    val online = requireNotNull(snapshot)
    val counts = effectiveSnapshotCounts(online)
    val approvals = counts.pendingItems.count { it.workState == WorkState.APPROVAL_REQUESTED }
    val replies = counts.pendingItems.size - approvals
    if (mode == LiveUpdateTextMode.FOCUS_LABEL) {
        focusLabel(online, counts.pendingItems)?.let { return listOf(it) }
    }
    val segments = buildList {
        fun count(label: String, n: Int) {
            if (n > 0) add("$label ${if (n >= 100) "99+" else n.toString()}")
        }
        count("待批", approvals)
        count("待答", replies)
        count("待办", counts.pending - counts.pendingItems.size)
        count("失败", counts.failed)
        count("运行", counts.running)
        if (isEmpty()) add(if (online.hasUnknownOrMissingRuns()) "未确认" else "空闲")
    }
    return if (mode == LiveUpdateTextMode.ROTATE_SUMMARY) segments else segments.take(1)
}

internal fun liveUpdateSourceCode(source: Source): String = when (source) {
    Source.ANTIGRAVITY -> "AG"
    Source.CODEX_CLI, Source.CODEX_DESKTOP -> "CX"
    Source.CLAUDE_CODE -> "CC"
    Source.WORKBUDDY -> "WB"
    Source.CODEBUDDY -> "CB"
    Source.KIMI_CODE -> "KM"
    Source.ZCODE -> "ZC"
    Source.QWEN_CODE -> "QW"
    Source.QODER -> "QD"
    Source.DEEPSEEK_HARNESS -> "DS"
    Source.UNKNOWN -> "AI"
}

internal fun compactActivityChipWord(activity: ActivityKind?): String? = when (activity) {
    ActivityKind.THINKING -> "思考"
    ActivityKind.READING -> "阅读"
    ActivityKind.SEARCHING -> "检索"
    ActivityKind.EDITING -> "编辑"
    ActivityKind.EXECUTING -> "执行"
    ActivityKind.TESTING -> "测试"
    ActivityKind.BROWSING -> "浏览"
    ActivityKind.DELEGATING -> "委派"
    null -> null
}

private fun focusLabel(snapshot: MonitorSnapshot, items: List<PendingItem>): String? {
    val pending = snapshot.summary.pendingAttentionCount
    val running = snapshot.summary.runningCount
    val failed = snapshot.reportedUnreadFailureCount
    if (snapshot.runs.count { it.workState == WorkState.RUNNING } != running ||
        snapshot.runs.count { it.isUnreadFailed } != failed
    ) return null
    val (run, label) = when {
        running == 1 && pending == 0 && failed == 0 && items.isEmpty() -> {
            val single = snapshot.runs.singleOrNull { it.workState == WorkState.RUNNING }
            single to (compactActivityChipWord(single?.activity) ?: "运行")
        }
        running == 0 && pending == 0 && failed == 1 && items.isEmpty() ->
            snapshot.runs.singleOrNull { it.isUnreadFailed } to "失败"
        running == 0 && pending == 1 && failed == 0 && items.size == 1 -> {
            val item = items.single()
            val label = when (item.workState) {
                WorkState.APPROVAL_REQUESTED -> "待批"
                WorkState.AWAITING_REPLY -> "待答"
                else -> return null
            }
            snapshot.runs.singleOrNull { it.runId == item.runId } to label
        }
        else -> return null
    }
    if (run == null) return null
    val source = liveUpdateSourceCode(run.source)
    return "$source $label"
}

private val chipCountSuffix = Regex(" [0-9]+\\+?$")

internal fun liveUpdateChipCategories(chips: List<String>): List<String> = chips.map { it.replace(chipCountSuffix, "") }

internal fun selectChipText(chips: List<String>, tickIndex: Int, interactive: Boolean, powerSave: Boolean): String =
    if (!interactive || powerSave || chips.size <= 1) chips.first()
    else chips[Math.floorMod(tickIndex, chips.size)]

internal fun shouldRunRotationTicker(
    trigger: LiveUpdateTrigger, mode: LiveUpdateTextMode, chips: List<String>,
    promotedEligible: Boolean, interactive: Boolean, powerSave: Boolean, reduceMotion: Boolean = false,
): Boolean = trigger != LiveUpdateTrigger.OFF && promotedEligible && mode == LiveUpdateTextMode.ROTATE_SUMMARY &&
    chips.size >= 2 && interactive && !powerSave && !reduceMotion
