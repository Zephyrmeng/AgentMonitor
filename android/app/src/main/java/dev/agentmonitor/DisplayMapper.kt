package dev.agentmonitor

import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter

enum class TransportState(val label: String) {
    DISCONNECTED("中继未连接"),
    UNSYNCED("正在同步"),
    CONNECTED("中继已连接"),
}

object DisplayMapper {
    private val timeFormat = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm:ss z")
    private val compactTimeFormat = DateTimeFormatter.ofPattern("MM-dd HH:mm:ss")
    private val clockMinutes = DateTimeFormatter.ofPattern("HH:mm")
    private val datedMinutes = DateTimeFormatter.ofPattern("MM-dd HH:mm")
    private val endedStates = setOf(WorkState.TURN_ENDED, WorkState.COMPLETED, WorkState.CANCELLED)
    private val inactiveActivityStates = setOf(
        WorkState.IDLE, WorkState.TURN_ENDED, WorkState.COMPLETED, WorkState.FAILED, WorkState.CANCELLED,
    )
    internal const val STALE_RUNNING_HINT_SECONDS = 1800L
    internal const val STALE_WAITING_HINT_SECONDS = 7200L
    internal const val STALE_ACTIVITY_HINT = "较久无更新，建议确认本机"

    private data class ZoneFormatters(
        val zone: ZoneId,
        val full: DateTimeFormatter,
        val compact: DateTimeFormatter,
    )

    @Volatile
    private var defaultZoneFormatters: ZoneFormatters? = null

    private fun formattersFor(zone: ZoneId): ZoneFormatters {
        val cached = defaultZoneFormatters
        if (cached != null && cached.zone == zone) return cached
        val created = ZoneFormatters(zone, timeFormat.withZone(zone), compactTimeFormat.withZone(zone))
        if (zone == ZoneId.systemDefault()) defaultZoneFormatters = created
        return created
    }

    fun alias(value: String?): String = when {
        value == null -> "—"
        !SnapshotValidator.id.matches(value) -> "已隐藏"
        value.length > 32 -> value.take(29) + "…"
        else -> value
    }

    internal fun instant(value: String?): Instant? = SnapshotValidator.instant(value)

    fun time(value: String?, zone: ZoneId = ZoneId.systemDefault()): String =
        time(instant(value), zone)

    fun time(value: Instant?, zone: ZoneId = ZoneId.systemDefault()): String =
        value?.let { formattersFor(zone).full.format(it) } ?: "—"

    fun compactTime(value: String?, zone: ZoneId = ZoneId.systemDefault()): String =
        instant(value)?.let { formattersFor(zone).compact.format(it) } ?: "—"

    fun displayMinutes(
        value: String?, zone: ZoneId = ZoneId.systemDefault(), today: LocalDate = LocalDate.now(zone),
    ): String {
        val local = instant(value)?.atZone(zone) ?: return "—"
        return local.format(if (local.toLocalDate() == today) clockMinutes else datedMinutes)
    }

    fun dualTimeLine(
        dataAsOf: String?, macLastSeenAt: String?, zone: ZoneId = ZoneId.systemDefault(),
        today: LocalDate = LocalDate.now(zone),
    ): String = "截至 ${displayMinutes(dataAsOf, zone, today)} · 电脑 ${displayMinutes(macLastSeenAt, zone, today)}"

    fun work(state: WorkState): String = when (state) {
        WorkState.RUNNING -> "运行中"
        WorkState.APPROVAL_REQUESTED -> "待审批"
        WorkState.AWAITING_REPLY -> "待答复"
        WorkState.IDLE -> "空闲"
        WorkState.TURN_ENDED -> "本轮已结束"
        WorkState.COMPLETED -> "任务已完成"
        WorkState.FAILED -> "失败"
        WorkState.CANCELLED -> "已取消"
        WorkState.UNKNOWN -> "未知"
    }

    fun workSymbol(state: WorkState): String = when (state) {
        WorkState.RUNNING -> "●"
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> "▲"
        WorkState.FAILED -> "✕"
        WorkState.TURN_ENDED, WorkState.COMPLETED -> "✓"
        WorkState.IDLE, WorkState.CANCELLED, WorkState.UNKNOWN -> "○"
    }

    fun source(source: Source): String = when (source) {
        Source.CODEX_CLI -> "Codex CLI"
        Source.CODEX_DESKTOP -> "Codex 桌面"
        Source.ANTIGRAVITY -> "Antigravity"
        Source.CLAUDE_CODE -> "Claude Code"
        Source.WORKBUDDY -> "WorkBuddy"
        Source.CODEBUDDY -> "CodeBuddy CLI"
        Source.KIMI_CODE -> "Kimi Code"
        Source.ZCODE -> "ZCode"
        Source.QWEN_CODE -> "Qwen Code"
        Source.QODER -> "Qoder"
        Source.DEEPSEEK_HARNESS -> "DeepSeek Harness"
        Source.UNKNOWN -> "其他来源"
    }

    fun staleSilenceHint(workState: WorkState, observedAt: String?, referenceAt: String?): String? {
        val thresholdSeconds = when (workState) {
            WorkState.RUNNING -> STALE_RUNNING_HINT_SECONDS
            WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> STALE_WAITING_HINT_SECONDS
            else -> return null
        }
        val start = instant(observedAt) ?: return null
        val end = instant(referenceAt) ?: return null
        return if (!end.isBefore(start) && Duration.between(start, end).seconds >= thresholdSeconds) {
            STALE_ACTIVITY_HINT
        } else null
    }

    fun activityLine(run: MonitorRun): String? = activityLine(run, referenceAt = null)

    fun activityLine(
        run: MonitorRun,
        referenceAt: String?,
        observedAt: String? = run.stateObservedAt,
    ): String? {
        if (run.workState in inactiveActivityStates) return null
        val base = activityLine(run.activity, run.activityDetail)
        val hint = staleSilenceHint(run.workState, observedAt, referenceAt) ?: return base
        return if (base != null) "$base · $hint" else hint
    }

    fun activityLine(activity: ActivityKind?, detail: String?): String? {
        val cleanDetail = detail?.trim()?.takeIf { it.isNotEmpty() }
        val dedupDetail = when (activity) {
            ActivityKind.EDITING -> cleanDetail?.removePrefix("编辑 ")?.trim()
            ActivityKind.READING -> cleanDetail?.removePrefix("阅读 ")?.trim()
            ActivityKind.EXECUTING -> cleanDetail?.removePrefix("执行 ")?.trim()
            else -> cleanDetail
        }?.takeIf { it.isNotEmpty() }
        return when {
            activity != null && dedupDetail != null ->
                if (dedupDetail == activity.label) activity.label else "${activity.label} · $dedupDetail"
            activity != null -> activity.label
            else -> cleanDetail
        }
    }

    fun health(health: LinkHealth): String = when (health) {
        LinkHealth.ONLINE -> "电脑在线"
        LinkHealth.COLLECTOR_STALE -> "电脑心跳已过期"
        LinkHealth.RELAY_DISCONNECTED -> "中继已断开，显示上次状态"
        LinkHealth.UNSYNCED -> "尚未同步"
    }

    fun healthSymbol(health: LinkHealth): String = if (isStaleOrOffline(health)) "○" else "●"

    fun isStaleOrOffline(health: LinkHealth): Boolean = health != LinkHealth.ONLINE

    fun error(code: ToolErrorCode): String = when (code) {
        ToolErrorCode.TIMEOUT -> "超时"
        ToolErrorCode.NONZERO_EXIT -> "异常退出"
        ToolErrorCode.DENIED -> "权限被拒"
        ToolErrorCode.UNAVAILABLE -> "工具不可用"
        ToolErrorCode.OTHER -> "其他工具错误"
    }

    fun failureReason(reason: FailureReason): String = when (reason) {
        FailureReason.TOOL_ERROR -> "工具执行失败"
        FailureReason.RATE_LIMITED -> "触发接口限流"
        FailureReason.QUOTA_EXCEEDED -> "超出配额预算"
        FailureReason.MAX_TURNS -> "达到最大轮次上限"
        FailureReason.API_ERROR -> "模型接口或执行异常"
        FailureReason.CONTEXT_OVERFLOW -> "超出上下文长度限制"
        FailureReason.INTERRUPTED -> "执行被外部中断"
        FailureReason.UNKNOWN -> "回合异常中止"
    }

    fun coverage(value: Coverage): String = when (value) {
        Coverage.SUPPORTED -> "可观察"
        Coverage.UNSUPPORTED -> "不可观察"
        Coverage.UNKNOWN -> "覆盖未知"
    }

    fun link(transport: TransportState, snapshot: MonitorSnapshot?): LinkHealth = when (transport) {
        TransportState.DISCONNECTED -> LinkHealth.RELAY_DISCONNECTED
        TransportState.UNSYNCED -> LinkHealth.UNSYNCED
        TransportState.CONNECTED -> snapshot?.linkHealth ?: LinkHealth.UNSYNCED
    }

    fun pending(items: List<PendingItem>): List<PendingItem> = items.sortedWith(
        compareBy<PendingItem> { it.workState != WorkState.APPROVAL_REQUESTED }
            .thenBy { instant(it.waitingSince) }
            .thenBy { it.runId }
            .thenBy { it.turnId }
            .thenBy { it.requestId.orEmpty() },
    )

    fun runLine(run: MonitorRun): String = "${work(run.workState)} · ${alias(run.runId)}"

    fun pendingLine(item: PendingItem): String = "${work(item.workState)} · ${alias(item.runId)}"

    fun dataLine(snapshot: MonitorSnapshot?): String = "数据截至 ${time(snapshot?.dataAsOf)}"

    fun macLine(snapshot: MonitorSnapshot?): String = "电脑最近连接 ${time(snapshot?.macLastSeenAt)}"

    fun counts(snapshot: MonitorSnapshot?): String = snapshot?.summary?.let {
        "运行 ${it.runningCount} · 失败 ${it.failedCount} · 最近结束 ${it.recentEndedCount}"
    } ?: "运行 — · 失败 — · 最近结束 —"

    fun attention(snapshot: MonitorSnapshot?): String =
        "待处理 ${snapshot?.summary?.pendingAttentionCount ?: "—"}"

    fun primaryRuns(snapshot: MonitorSnapshot?): List<String> = representativeRuns(snapshot).map(::runLine)

    internal fun representativeRuns(snapshot: MonitorSnapshot?): List<MonitorRun> {
        if (snapshot == null) return emptyList()
        val generated = instant(snapshot.generatedAt)
        val recentEnd = generated?.minus(Duration.ofHours(24))
        val running = snapshot.runs.firstOrNull { it.workState == WorkState.RUNNING }
        val failed = snapshot.runs.firstOrNull { it.workState == WorkState.FAILED }
        val ended = snapshot.runs.filter {
            it.workState in endedStates
        }.filter { run ->
            val observed = instant(run.stateObservedAt)
            observed != null && generated != null && recentEnd != null &&
                observed >= recentEnd && observed <= generated
        }.maxByOrNull { instant(it.stateObservedAt) ?: Instant.MIN }
        return listOfNotNull(running, failed, ended)
    }
}
