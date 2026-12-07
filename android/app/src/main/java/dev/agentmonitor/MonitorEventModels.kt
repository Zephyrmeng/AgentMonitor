package dev.agentmonitor

import androidx.compose.runtime.Immutable
import kotlinx.serialization.DeserializationStrategy
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonContentPolymorphicSerializer
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.jsonObject

@Serializable(with = EventTypeSerializer::class)
enum class EventType(val label: String, val critical: Boolean = false, internal val wireName: String) {
    @SerialName("collector.heartbeat") HEARTBEAT("电脑心跳", wireName = "collector.heartbeat"),
    @SerialName("run.observed") RUN_OBSERVED("观察到实例", wireName = "run.observed"),
    @SerialName("run.started") RUN_STARTED("实例启动", wireName = "run.started"),
    @SerialName("turn.started") TURN_STARTED("回合开始", wireName = "turn.started"),
    @SerialName("tool.started") TOOL_STARTED("工具开始", wireName = "tool.started"),
    @SerialName("tool.finished") TOOL_FINISHED("工具结束", wireName = "tool.finished"),
    @SerialName("tool.failed") TOOL_FAILED("工具报错", wireName = "tool.failed"),
    @SerialName("run.idle") RUN_IDLE("实例空闲", wireName = "run.idle"),
    @SerialName("approval.requested") APPROVAL_REQUESTED("需要审批", true, "approval.requested"),
    @SerialName("approval.resolved") APPROVAL_RESOLVED("审批已处理", wireName = "approval.resolved"),
    @SerialName("reply.requested") REPLY_REQUESTED("等待答复", true, "reply.requested"),
    @SerialName("reply.received") REPLY_RECEIVED("收到答复", wireName = "reply.received"),
    @SerialName("activity.confirmed") ACTIVITY_CONFIRMED("确认继续执行", wireName = "activity.confirmed"),
    @SerialName("turn.ended") TURN_ENDED("本轮已结束", true, "turn.ended"),
    @SerialName("run.completed") RUN_COMPLETED("任务已完成", true, "run.completed"),
    @SerialName("run.failed") RUN_FAILED("实例失败", true, "run.failed"),
    @SerialName("turn.failed") TURN_FAILED("回合失败", true, "turn.failed"),
    @SerialName("stop_failure") STOP_FAILURE("执行失败", true, "stop_failure"),
    @SerialName("run.cancelled") RUN_CANCELLED("实例已取消", wireName = "run.cancelled"),
    @SerialName("unknown") UNKNOWN("其他事件", wireName = "unknown"),
}

internal object EventTypeSerializer : LenientEnumSerializer<EventType>(
    "dev.agentmonitor.EventType", EventType.entries.toTypedArray(), EventType.UNKNOWN, EventType::wireName,
)

@Immutable
@Serializable(with = EventPayloadSerializer::class)
sealed interface EventPayload {
    val runId: String? get() = null
    val errorCode: ToolErrorCode? get() = null
    val failureReason: FailureReason? get() = null
}

@Immutable
@Serializable
data class HeartbeatPayload(
    val status: String,
    @SerialName("usage_summary") val usageSummary: UsageSummary? = null,
) : EventPayload

@Immutable
@Serializable
data class RunPayload(
    val source: Source,
    @SerialName("project_id") val projectId: String,
    @SerialName("worktree_id") val worktreeId: String?,
    @SerialName("task_id") val taskId: String?,
    @SerialName("task_id_confirmed") val taskIdConfirmed: Boolean,
    @SerialName("run_id") override val runId: String,
    @SerialName("parent_run_id") val parentRunId: String?,
    @SerialName("session_id") val sessionId: String,
    @SerialName("turn_id") val turnId: String,
    @SerialName("request_id") val requestId: String?,
    val capabilities: Capabilities,
    @SerialName("wait_state") val waitState: WorkState? = null,
    @SerialName("error_code") override val errorCode: ToolErrorCode? = null,
    @SerialName("project_name") val projectName: String? = null,
    @SerialName("task_title") val taskTitle: String? = null,
    @SerialName("run_title") val runTitle: String? = null,
    @Serializable(with = NullableActivityKindSerializer::class)
    val activity: ActivityKind? = null,
    @SerialName("activity_detail") val activityDetail: String? = null,
    @SerialName("failure_reason")
    @Serializable(with = NullableFailureReasonSerializer::class)
    override val failureReason: FailureReason? = null,
) : EventPayload

internal object EventPayloadSerializer : JsonContentPolymorphicSerializer<EventPayload>(EventPayload::class) {
    override fun selectDeserializer(element: JsonElement): DeserializationStrategy<EventPayload> =
        if ("status" in element.jsonObject) HeartbeatPayload.serializer() else RunPayload.serializer()
}

@Immutable
@Serializable
data class MonitorEvent(
    @SerialName("protocol_version") val protocolVersion: Int,
    @SerialName("event_id") val eventId: String,
    @SerialName("producer_id") val producerId: String,
    @SerialName("producer_epoch") val producerEpoch: String,
    val seq: Long,
    @SerialName("observed_at") val observedAt: String,
    @SerialName("event_type") val eventType: EventType,
    @SerialName("is_replay") val isReplay: Boolean = false,
    val payload: EventPayload,
)

@Immutable
@Serializable
data class TimelineEntry(
    @SerialName("cursor_seq") val cursorSeq: Long,
    val event: MonitorEvent,
    @SerialName("received_at") val receivedAt: String,
    @SerialName("is_replay") val isReplay: Boolean,
    @SerialName("should_alert") val shouldAlert: Boolean,
)

@Immutable
@Serializable
internal data class HealthResponse(
    val status: String,
    @SerialName("read_only") val readOnly: Boolean,
    @SerialName("authority_id") val authorityId: String? = null,
    @SerialName("snapshot_version") val snapshotVersion: Long,
    @SerialName("cursor_seq") val cursorSeq: Long,
    @SerialName("link_health") val linkHealth: LinkHealth,
    @SerialName("mac_last_seen_at") val macLastSeenAt: String?,
    @SerialName("quarantined_count") val quarantinedCount: Long = 0L,
)

@Immutable
@Serializable
internal data class EventsPageResponse(
    @SerialName("authority_id") val authorityId: String? = null,
    val events: List<TimelineEntry>,
    @SerialName("cursor_seq") val cursorSeq: Long,
    @SerialName("page_last_cursor") val pageLastCursor: Long?,
    @SerialName("has_more") val hasMore: Boolean,
    @SerialName("cursor_valid") val cursorValid: Boolean,
    @SerialName("reset_required") val resetRequired: Boolean,
)

@Serializable(with = ResetReasonSerializer::class)
internal enum class ResetReason(val wireName: String) {
    @SerialName("authority_mismatch") AUTHORITY_MISMATCH("authority_mismatch"),
    @SerialName("cursor_ahead") CURSOR_AHEAD("cursor_ahead"),
}

internal object ResetReasonSerializer : LenientEnumSerializer<ResetReason>(
    "dev.agentmonitor.ResetReason", ResetReason.entries.toTypedArray(), ResetReason.CURSOR_AHEAD, ResetReason::wireName,
)

@Immutable
@Serializable
internal sealed interface StreamFrame {
    val authorityId: String?
    val cursorSeq: Long

    @Immutable
    @Serializable
    @SerialName("snapshot")
    data class Initial(
        val snapshot: MonitorSnapshot,
        @SerialName("authority_id") override val authorityId: String? = null,
        @SerialName("cursor_seq") override val cursorSeq: Long,
        @SerialName("server_broadcast_at") val serverBroadcastAt: String? = null,
    ) : StreamFrame

    @Immutable
    @Serializable
    @SerialName("snapshot_update")
    data class Update(
        val snapshot: MonitorSnapshot,
        @SerialName("authority_id") override val authorityId: String? = null,
        @SerialName("cursor_seq") override val cursorSeq: Long,
        @SerialName("server_broadcast_at") val serverBroadcastAt: String,
    ) : StreamFrame

    @Immutable
    @Serializable
    @SerialName("critical_update")
    data class Critical(
        val snapshot: MonitorSnapshot,
        @SerialName("authority_id") override val authorityId: String? = null,
        @SerialName("cursor_seq") override val cursorSeq: Long,
        @SerialName("server_broadcast_at") val serverBroadcastAt: String,
        @SerialName("server_received_at") val serverReceivedAt: String,
        @SerialName("alert_event") val event: MonitorEvent,
    ) : StreamFrame

    @Immutable
    @Serializable
    @SerialName("replay_events")
    data class Replay(
        val events: List<TimelineEntry>,
        @SerialName("authority_id") override val authorityId: String? = null,
        @SerialName("cursor_seq") override val cursorSeq: Long,
        @SerialName("should_alert") val shouldAlert: Boolean,
    ) : StreamFrame

    @Immutable
    @Serializable
    @SerialName("cursor_reset_required")
    data class Reset(
        val reason: ResetReason,
        val snapshot: MonitorSnapshot,
        @SerialName("authority_id") override val authorityId: String? = null,
        @SerialName("cursor_seq") override val cursorSeq: Long,
    ) : StreamFrame
}
