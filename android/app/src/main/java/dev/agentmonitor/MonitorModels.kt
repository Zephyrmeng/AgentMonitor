package dev.agentmonitor

import androidx.compose.runtime.Immutable
import kotlinx.serialization.ExperimentalSerializationApi
import kotlinx.serialization.KSerializer
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.Transient
import kotlinx.serialization.descriptors.PrimitiveKind
import kotlinx.serialization.descriptors.PrimitiveSerialDescriptor
import kotlinx.serialization.descriptors.SerialDescriptor
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive

internal open class LenientEnumSerializer<E : Enum<E>>(
    serialName: String,
    values: Array<E>,
    private val fallback: E,
    private val wireName: (E) -> String,
    private val aliases: Map<String, E> = emptyMap(),
) : KSerializer<E> {
    private val byWire = values.associateBy(wireName)
    override val descriptor: SerialDescriptor = PrimitiveSerialDescriptor(serialName, PrimitiveKind.STRING)
    override fun serialize(encoder: Encoder, value: E) = encoder.encodeString(wireName(value))
    override fun deserialize(decoder: Decoder): E {
        val raw = if (decoder is JsonDecoder) {
            val primitive = decoder.decodeJsonElement() as? JsonPrimitive
                ?: throw IllegalArgumentException("Expected string enum for $descriptor")
            require(primitive.isString) { "Expected string enum for $descriptor" }
            primitive.content
        } else {
            decoder.decodeString()
        }
        return byWire[raw] ?: aliases[raw] ?: fallback
    }
}

interface ReadOnlyCommandCapability {
    companion object {
        const val READ_ONLY_V1 = true
    }
}

@Serializable(with = WorkStateSerializer::class)
enum class WorkState(internal val wireName: String) {
    @SerialName("running") RUNNING("running"),
    @SerialName("approval_requested") APPROVAL_REQUESTED("approval_requested"),
    @SerialName("awaiting_reply") AWAITING_REPLY("awaiting_reply"),
    @SerialName("idle") IDLE("idle"),
    @SerialName("turn_ended") TURN_ENDED("turn_ended"),
    @SerialName("completed") COMPLETED("completed"),
    @SerialName("failed") FAILED("failed"),
    @SerialName("cancelled") CANCELLED("cancelled"),
    @SerialName("unknown") UNKNOWN("unknown"),
}

internal object WorkStateSerializer : LenientEnumSerializer<WorkState>(
    "dev.agentmonitor.WorkState", WorkState.entries.toTypedArray(), WorkState.UNKNOWN, WorkState::wireName,
)

@Serializable(with = LinkHealthSerializer::class)
enum class LinkHealth(internal val wireName: String) {
    @SerialName("online") ONLINE("online"),
    @SerialName("collector_stale") COLLECTOR_STALE("collector_stale"),
    @SerialName("relay_disconnected") RELAY_DISCONNECTED("relay_disconnected"),
    @SerialName("unsynced") UNSYNCED("unsynced");

    companion object {
        internal val knownWireNames = entries.mapTo(linkedSetOf(), LinkHealth::wireName)
    }
}

internal object LinkHealthSerializer : LenientEnumSerializer<LinkHealth>(
    "dev.agentmonitor.LinkHealth", LinkHealth.entries.toTypedArray(), LinkHealth.UNSYNCED, LinkHealth::wireName,
)

@Serializable(with = SourceSerializer::class)
enum class Source(internal val wireName: String) {
    @SerialName("codex_cli") CODEX_CLI("codex_cli"),
    @SerialName("codex_desktop") CODEX_DESKTOP("codex_desktop"),
    @SerialName("antigravity") ANTIGRAVITY("antigravity"),
    @SerialName("claude_code") CLAUDE_CODE("claude_code"),
    @SerialName("workbuddy") WORKBUDDY("workbuddy"),
    @SerialName("codebuddy") CODEBUDDY("codebuddy"),
    @SerialName("kimi_code") KIMI_CODE("kimi_code"),
    @SerialName("zcode") ZCODE("zcode"),
    @SerialName("qwen_code") QWEN_CODE("qwen_code"),
    @SerialName("qoder") QODER("qoder"),
    @SerialName("deepseek_harness") DEEPSEEK_HARNESS("deepseek_harness"),
    @SerialName("unknown") UNKNOWN("unknown"),
}

internal object SourceSerializer : LenientEnumSerializer<Source>(
    "dev.agentmonitor.Source",
    Source.entries.toTypedArray(),
    Source.UNKNOWN,
    Source::wireName,
    aliases = mapOf(
        "codebuddy_cli" to Source.CODEBUDDY,
        "codebuddy-cli" to Source.CODEBUDDY,
        "cbc" to Source.CODEBUDDY,
        "qcode" to Source.QWEN_CODE,
        "qwen" to Source.QWEN_CODE,
        "qoder_cli" to Source.QODER,
        "qoder-cn" to Source.QODER,
        "dsh" to Source.DEEPSEEK_HARNESS,
        "deepseek" to Source.DEEPSEEK_HARNESS,
        "deepseek-harness" to Source.DEEPSEEK_HARNESS,
    ),
)

@Serializable(with = ToolErrorCodeSerializer::class)
enum class ToolErrorCode(internal val wireName: String) {
    @SerialName("timeout") TIMEOUT("timeout"),
    @SerialName("nonzero_exit") NONZERO_EXIT("nonzero_exit"),
    @SerialName("denied") DENIED("denied"),
    @SerialName("unavailable") UNAVAILABLE("unavailable"),
    @SerialName("other") OTHER("other"),
}

internal object ToolErrorCodeSerializer : LenientEnumSerializer<ToolErrorCode>(
    "dev.agentmonitor.ToolErrorCode", ToolErrorCode.entries.toTypedArray(), ToolErrorCode.OTHER, ToolErrorCode::wireName,
)

@Serializable(with = FailureReasonSerializer::class)
enum class FailureReason(internal val wireName: String) {
    @SerialName("tool_error") TOOL_ERROR("tool_error"),
    @SerialName("rate_limited") RATE_LIMITED("rate_limited"),
    @SerialName("quota_exceeded") QUOTA_EXCEEDED("quota_exceeded"),
    @SerialName("max_turns") MAX_TURNS("max_turns"),
    @SerialName("api_error") API_ERROR("api_error"),
    @SerialName("context_overflow") CONTEXT_OVERFLOW("context_overflow"),
    @SerialName("interrupted") INTERRUPTED("interrupted"),
    @SerialName("unknown") UNKNOWN("unknown"),
}

internal object FailureReasonSerializer : LenientEnumSerializer<FailureReason>(
    "dev.agentmonitor.FailureReason", FailureReason.entries.toTypedArray(), FailureReason.UNKNOWN, FailureReason::wireName,
)

internal object NullableFailureReasonSerializer : KSerializer<FailureReason?> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("dev.agentmonitor.NullableFailureReason", PrimitiveKind.STRING)

    @OptIn(ExperimentalSerializationApi::class)
    override fun serialize(encoder: Encoder, value: FailureReason?) {
        if (value == null) encoder.encodeNull() else encoder.encodeString(value.wireName)
    }

    @OptIn(ExperimentalSerializationApi::class)
    override fun deserialize(decoder: Decoder): FailureReason? {
        if (decoder is JsonDecoder) {
            val element = decoder.decodeJsonElement()
            if (element is JsonNull) return null
            val primitive = element as? JsonPrimitive ?: throw IllegalArgumentException("Expected string failure_reason")
            require(primitive.isString) { "Expected string failure_reason" }
            return FailureReason.entries.firstOrNull { it.wireName == primitive.content } ?: FailureReason.UNKNOWN
        }
        return if (decoder.decodeNotNullMark()) {
            val raw = decoder.decodeString()
            FailureReason.entries.firstOrNull { it.wireName == raw } ?: FailureReason.UNKNOWN
        } else decoder.decodeNull()
    }
}

@Serializable(with = CoverageSerializer::class)
enum class Coverage(internal val wireName: String) {
    @SerialName("supported") SUPPORTED("supported"),
    @SerialName("unsupported") UNSUPPORTED("unsupported"),
    @SerialName("unknown") UNKNOWN("unknown"),
}

internal object CoverageSerializer : LenientEnumSerializer<Coverage>(
    "dev.agentmonitor.Coverage", Coverage.entries.toTypedArray(), Coverage.UNKNOWN, Coverage::wireName,
)

@Serializable
enum class ActivityKind(val label: String, internal val wireName: String) {
    @SerialName("thinking") THINKING("思考中", "thinking"),
    @SerialName("reading") READING("阅读中", "reading"),
    @SerialName("searching") SEARCHING("检索中", "searching"),
    @SerialName("editing") EDITING("编辑中", "editing"),
    @SerialName("executing") EXECUTING("执行中", "executing"),
    @SerialName("testing") TESTING("测试中", "testing"),
    @SerialName("browsing") BROWSING("浏览中", "browsing"),
    @SerialName("delegating") DELEGATING("委派中", "delegating");

    companion object {
        private val byWire = entries.associateBy(ActivityKind::wireName)
        fun fromWireOrNull(raw: String?): ActivityKind? = raw?.let(byWire::get)
    }
}

internal object NullableActivityKindSerializer : KSerializer<ActivityKind?> {
    override val descriptor: SerialDescriptor =
        PrimitiveSerialDescriptor("dev.agentmonitor.NullableActivityKind", PrimitiveKind.STRING)

    @OptIn(ExperimentalSerializationApi::class)
    override fun serialize(encoder: Encoder, value: ActivityKind?) {
        if (value == null) encoder.encodeNull() else encoder.encodeString(value.wireName)
    }

    @OptIn(ExperimentalSerializationApi::class)
    override fun deserialize(decoder: Decoder): ActivityKind? {
        if (decoder is JsonDecoder) {
            val element = decoder.decodeJsonElement()
            if (element is JsonNull) return null
            val primitive = element as? JsonPrimitive ?: throw IllegalArgumentException("Expected string activity")
            require(primitive.isString) { "Expected string activity" }
            return ActivityKind.fromWireOrNull(primitive.content)
        }
        return if (decoder.decodeNotNullMark()) ActivityKind.fromWireOrNull(decoder.decodeString()) else decoder.decodeNull()
    }
}

@Immutable
@Serializable
data class Capabilities(
    @SerialName("approval_wait") val approvalWait: Coverage,
    @SerialName("parent_relation") val parentRelation: Coverage,
)

@Immutable
@Serializable
data class CoverageCounts(val supported: Int, val unsupported: Int, val unknown: Int)

@Immutable
@Serializable
data class CapabilitiesSummary(
    @SerialName("approval_wait") val approvalWait: CoverageCounts,
    @SerialName("parent_relation") val parentRelation: CoverageCounts,
)

@Immutable
@Serializable
data class ToolError(
    @SerialName("event_id") val eventId: String,
    @SerialName("observed_at") val observedAt: String,
    @SerialName("turn_id") val turnId: String,
    @SerialName("error_code") val errorCode: ToolErrorCode,
)

@Immutable
@Serializable
data class MonitorRun(
    val source: Source,
    @SerialName("project_id") val projectId: String,
    @SerialName("worktree_id") val worktreeId: String?,
    @SerialName("task_id") val taskId: String?,
    @SerialName("task_id_confirmed") val taskIdConfirmed: Boolean,
    @SerialName("run_id") val runId: String,
    @SerialName("parent_run_id") val parentRunId: String?,
    @SerialName("session_id") val sessionId: String,
    @SerialName("turn_id") val turnId: String,
    @SerialName("work_state") val workState: WorkState,
    val capabilities: Capabilities,
    @SerialName("last_tool_error") val lastToolError: ToolError?,
    @SerialName("state_observed_at") val stateObservedAt: String,
    @SerialName("project_name") val projectName: String? = null,
    @SerialName("task_title") val taskTitle: String? = null,
    @SerialName("run_title") val runTitle: String? = null,
    @Serializable(with = NullableActivityKindSerializer::class)
    val activity: ActivityKind? = null,
    @SerialName("activity_detail") val activityDetail: String? = null,
    @SerialName("failure_reason")
    @Serializable(with = NullableFailureReasonSerializer::class)
    val failureReason: FailureReason? = null,
    @Transient
    val failureAcknowledged: Boolean = false,
)

internal val MonitorRun.isUnreadFailed: Boolean
    get() = workState == WorkState.FAILED && !failureAcknowledged

internal val MonitorRun.isAcknowledgedFailed: Boolean
    get() = workState == WorkState.FAILED && failureAcknowledged

@Immutable
@Serializable
data class PendingItem(
    @SerialName("project_id") val projectId: String,
    @SerialName("run_id") val runId: String,
    @SerialName("session_id") val sessionId: String,
    @SerialName("turn_id") val turnId: String,
    @SerialName("request_id") val requestId: String?,
    @SerialName("work_state") val workState: WorkState,
    @SerialName("waiting_since") val waitingSince: String,
)

@Immutable
@Serializable
data class TaskGroup(
    @SerialName("task_id") val taskId: String,
    @SerialName("run_ids") val runIds: List<String>,
    @SerialName("task_title") val taskTitle: String? = null,
)

@Immutable
@Serializable
data class SessionGroup(
    @SerialName("session_id") val sessionId: String,
    @SerialName("run_ids") val runIds: List<String>,
)

@Immutable
@Serializable
data class MonitorProject(
    @SerialName("project_id") val projectId: String,
    val tasks: List<TaskGroup>,
    @SerialName("independent_sessions") val independentSessions: List<SessionGroup>,
    @SerialName("project_name") val projectName: String? = null,
)

@Immutable
@Serializable
data class MonitorSummary(
    @SerialName("pending_attention_count") val pendingAttentionCount: Int,
    @SerialName("running_count") val runningCount: Int,
    @SerialName("failed_count") val failedCount: Int,
    @SerialName("recent_ended_count") val recentEndedCount: Int,
    @SerialName("total_runs") val totalRuns: Int,
)

@Immutable
@Serializable
data class UsageBucket(
    @SerialName("bucket_id") val bucketId: String,
    @SerialName("bucket_label") val bucketLabel: String,
    @SerialName("window_kind") val windowKind: String,
    @SerialName("is_primary_bucket") val isPrimaryBucket: Boolean = false,
    @SerialName("used_pct") val usedPct: Double? = null,
    @SerialName("reset_at") val resetAt: String? = null,
)

@Immutable
@Serializable
data class UsageSourceSummary(
    val source: Source,
    @SerialName("window_5h_used_pct") val window5hUsedPct: Double? = null,
    @SerialName("window_5h_reset_at") val window5hResetAt: String? = null,
    @SerialName("window_7d_used_pct") val window7dUsedPct: Double? = null,
    @SerialName("window_7d_reset_at") val window7dResetAt: String? = null,
    @SerialName("today_total_tokens") val todayTotalTokens: Long? = null,
    @SerialName("today_input_tokens") val todayInputTokens: Long? = null,
    @SerialName("today_output_tokens") val todayOutputTokens: Long? = null,
    @SerialName("today_cached_input_tokens") val todayCachedInputTokens: Long? = null,
    @SerialName("quota_kind") val quotaKind: String? = null,
    @SerialName("quota_state") val quotaState: String? = null,
    @SerialName("source_updated_at") val sourceUpdatedAt: String? = null,
    @SerialName("plan_label") val planLabel: String? = null,
    @SerialName("cycle_used_pct") val cycleUsedPct: Double? = null,
    @SerialName("cycle_reset_at") val cycleResetAt: String? = null,
    @SerialName("cycle_window_kind") val cycleWindowKind: String? = null,
    @SerialName("credits_remaining") val creditsRemaining: Double? = null,
    @SerialName("credits_total") val creditsTotal: Double? = null,
    @SerialName("credits_unit") val creditsUnit: String? = null,
    @SerialName("today_used_credits") val todayUsedCredits: Double? = null,
    val buckets: List<UsageBucket>? = null,
)

@Immutable
@Serializable
data class UsageSummary(
    @SerialName("captured_at") val capturedAt: String,
    val sources: List<UsageSourceSummary> = emptyList(),
)

@Immutable
@Serializable
data class MonitorSnapshot(
    @SerialName("protocol_version") val protocolVersion: Int,
    @SerialName("read_only") val readOnly: Boolean,
    @SerialName("snapshot_version") val snapshotVersion: Long,
    @SerialName("generated_at") val generatedAt: String,
    @SerialName("mac_last_seen_at") val macLastSeenAt: String?,
    @SerialName("data_as_of") val dataAsOf: String?,
    @SerialName("cursor_seq") val cursorSeq: Long,
    @SerialName("link_health") val linkHealth: LinkHealth,
    val summary: MonitorSummary,
    @SerialName("pending_items") val pendingItems: List<PendingItem>,
    val projects: List<MonitorProject>,
    val runs: List<MonitorRun>,
    @SerialName("capabilities_summary") val capabilitiesSummary: CapabilitiesSummary,
    @SerialName("authority_id") val authorityId: String? = null,
    @SerialName("usage_summary") val usageSummary: UsageSummary? = null,
) {
    // Marked true only after WireProtocol completes full schema + invariant validation on this instance.
    // Data class copy() leaves this false so mutated instances are always revalidated.
    @Transient
    @Volatile
    internal var wireValidated: Boolean = false
}

@Serializable
internal enum class ConnectionPhase(val label: String, val badge: String = label) {
    UNCONFIGURED("尚未连接电脑", "未连接"),
    AWAITING_AUTHORIZATION("请选择电脑，授权手机访问局域网服务", "待授权"),
    PAIRING("正在验证电脑并配对", "配对中"),
    SYNCING("正在同步电脑状态", "同步中"),
    CONNECTED("已连接", "已连接"),
    RECONNECTING("正在重新连接", "重连中"),
    UNREACHABLE("当前无法连接", "连接中断"),
    IDENTITY_CHANGED("电脑身份已变更，请核对电脑后重新配对", "身份变更"),
    CREDENTIAL_REVOKED("此手机的配对凭据已失效，请重新配对", "需重新配对"),
    STOPPED_TIMEOUT("系统后台同步时限已到，监控已暂停", "监控已暂停"),
    LEFT_LAN_NO_REMOTE("已离开电脑所在网络；在外查看需要设置远程连接", "已离开局域网");

    val requiresPairingAction get() = this == AWAITING_AUTHORIZATION || this == IDENTITY_CHANGED || this == CREDENTIAL_REVOKED
}
