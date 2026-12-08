package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.LocalDateTime
import java.time.ZoneOffset
import java.time.format.DateTimeParseException
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

internal const val FEATURE_CONTROL_V2 = "control_v2"
internal const val LAN_NEGOTIATED_FEATURES = "display_titles,live_telemetry,control_v2"

internal enum class ControlScope(val wireName: String) {
    READ_ONLY("read_only"),
    ANSWER_ONLY("answer_only"),
    CONTROL("control");

    fun allows(kind: ControlKind): Boolean = when (this) {
        CONTROL -> true
        ANSWER_ONLY -> kind == ControlKind.REPLY
        READ_ONLY -> false
    }

    companion object {
        fun fromWire(raw: String?): ControlScope? = values().firstOrNull { it.wireName == raw }
    }
}

internal enum class ControlKind(val wireName: String, val label: String) {
    APPROVE("approve", "批准"),
    DENY("deny", "拒绝"),
    REPLY("reply", "回复"),
    CANCEL("cancel", "中止");

    companion object {
        fun fromWire(raw: String?): ControlKind? = values().firstOrNull { it.wireName == raw }
    }
}

internal enum class ControlActionKind(val wireName: String) {
    APPROVAL("approval"),
    QUESTION("question");

    companion object {
        fun fromWire(raw: String?): ControlActionKind? = values().firstOrNull { it.wireName == raw }
    }
}

internal enum class ControlRiskLevel(val wireName: String, val label: String) {
    LOW("low", "低风险"),
    MEDIUM("medium", "中风险"),
    HIGH("high", "高风险");

    companion object {
        fun fromWire(raw: String?): ControlRiskLevel? = values().firstOrNull { it.wireName == raw }
    }
}

internal enum class ControlCommandStatus(val wireName: String) {
    RESERVED("reserved"),
    DISPATCHING("dispatching"),
    APPLIED("applied"),
    REJECTED("rejected"),
    EXPIRED("expired"),
    ALREADY_RESOLVED("already_resolved"),
    UNKNOWN("unknown");

    val isTerminal: Boolean
        get() = this == APPLIED || this == REJECTED || this == EXPIRED || this == ALREADY_RESOLVED

    companion object {
        fun fromWire(raw: String?): ControlCommandStatus? = values().firstOrNull { it.wireName == raw }
    }
}

internal enum class ControlDeliveryState(val wireName: String) {
    CONFIRMED("confirmed"),
    NONE("none"),
    UNKNOWN("unknown");

    companion object {
        fun fromWire(raw: String?): ControlDeliveryState? = values().firstOrNull { it.wireName == raw }
    }
}

@Immutable
internal data class PendingControlAction(
    val actionId: String,
    val runId: String,
    val source: String,
    val actionKind: ControlActionKind,
    val title: String,
    val createdAt: String,
    val expiresAt: String,
    val requestId: String? = null,
    val toolName: String? = null,
    val summary: String? = null,
    val detail: String? = null,
    val options: List<String> = emptyList(),
    val allowedKinds: List<ControlKind> = emptyList(),
    val riskLevel: ControlRiskLevel? = null,
    val projectName: String? = null,
    val canFallbackLocal: Boolean = true,
)

@Immutable
internal data class ControlState(
    val controlEnabled: Boolean = false,
    val deviceScope: ControlScope = ControlScope.READ_ONLY,
    val onlineControllableClients: Int = 0,
    val inResumeGrace: Boolean = false,
    val pendingActions: List<PendingControlAction> = emptyList(),
) {
    fun isActionControllable(action: PendingControlAction, isDirectLan: Boolean): Boolean =
        isDirectLan && controlEnabled && deviceScope != ControlScope.READ_ONLY &&
            action.allowedKinds.any { deviceScope.allows(it) }

    fun visibleActions(isDirectLan: Boolean): List<PendingControlAction> =
        if (!isDirectLan || !controlEnabled || deviceScope == ControlScope.READ_ONLY) emptyList()
        else pendingActions.filter { isActionControllable(it, isDirectLan) }
}

internal data class ControlCommandRequest(
    val commandId: String,
    val actionId: String,
    val kind: ControlKind,
    val expectedCreatedAt: String,
    val answerText: String? = null,
    val reason: String? = null,
    val clientSentAt: String? = null,
) {
    fun toWireJson(): String {
        require(ControlWireProtocol.isId(commandId) && ControlWireProtocol.isId(actionId)) { "Invalid command id" }
        require(ControlWireProtocol.isUtc(expectedCreatedAt)) { "Invalid expected_created_at" }
        val body = buildJsonObject {
            put("command_id", commandId)
            put("action_id", actionId)
            put("kind", kind.wireName)
            put("expected_created_at", expectedCreatedAt)
            if (kind == ControlKind.REPLY) {
                val answer = answerText ?: throw IllegalArgumentException("Invalid answer_text")
                require(answer.isNotBlank() && answer.length <= 4096 && '\u0000' !in answer) {
                    "Invalid answer_text"
                }
                put("answer_text", answer)
            } else {
                require(answerText == null) { "answer_text is only allowed for reply commands" }
            }
            reason?.let {
                require(it.length <= 512 && '\u0000' !in it) { "Invalid reason" }
                put("reason", it)
            }
            clientSentAt?.let {
                require(ControlWireProtocol.isUtc(it)) { "Invalid client_sent_at" }
                put("client_sent_at", it)
            }
        }
        return body.toString()
    }
}

internal data class ControlCommandRecord(
    val commandId: String,
    val actionId: String,
    val kind: ControlKind?,
    val status: ControlCommandStatus,
    val delivered: ControlDeliveryState,
    val reason: String? = null,
    val expectedCreatedAt: String? = null,
    val phoneId: String? = null,
)

internal data class ControlErrorPayload(
    val error: String?,
    val message: String?,
    val command: ControlCommandRecord? = null,
)

internal sealed interface ControlSubmitResult {
    data class Applied(val commandId: String, val record: ControlCommandRecord? = null) : ControlSubmitResult
    data class AlreadyResolved(
        val commandId: String,
        val reason: String? = null,
        val record: ControlCommandRecord? = null,
    ) : ControlSubmitResult

    data class Expired(
        val commandId: String,
        val reason: String? = null,
        val record: ControlCommandRecord? = null,
    ) : ControlSubmitResult

    data class Rejected(
        val commandId: String,
        val errorCode: String,
        val message: String,
        val record: ControlCommandRecord? = null,
    ) : ControlSubmitResult

    data class Forbidden(val errorCode: String, val message: String, val controlDisabled: Boolean) :
        ControlSubmitResult

    data class Uncertain(
        val commandId: String,
        val message: String,
        val record: ControlCommandRecord? = null,
    ) : ControlSubmitResult

    data class DuplicateInFlight(val commandId: String) : ControlSubmitResult
    data class NotAllowed(val message: String) : ControlSubmitResult
}

internal object ControlWireProtocol {
    private val json = Json { ignoreUnknownKeys = true }
    private val idPattern = Regex("[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
    private val utcPattern = Regex("""[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z""")

    fun isId(raw: String): Boolean = idPattern.matches(raw)

    fun isUtc(raw: String): Boolean {
        if (!utcPattern.matches(raw) || raw.startsWith("0000")) return false
        return try {
            LocalDateTime.parse(raw.dropLast(1)).toInstant(ZoneOffset.UTC)
            true
        } catch (_: DateTimeParseException) {
            false
        }
    }

    fun isControlStateFrame(rawText: String): Boolean = try {
        parseObject(rawText)?.str("type") == "control_state"
    } catch (_: Exception) {
        false
    }

    fun parseControlStateFrame(rawText: String): ControlState {
        val obj = parseObject(rawText) ?: throw IllegalArgumentException("Invalid control state frame")
        require(obj.str("type") == "control_state") { "Frame is not control_state" }
        return parseStateObject(obj)
    }

    fun parseControlStateResponse(rawText: String): ControlState {
        val obj = parseObject(rawText) ?: throw IllegalArgumentException("Invalid control state response")
        return parseStateObject(obj)
    }

    fun parseCommandRecord(rawText: String): ControlCommandRecord {
        val obj = parseObject(rawText) ?: throw IllegalArgumentException("Invalid command record")
        return parseRecord(obj)
    }

    fun parseErrorPayload(rawText: String): ControlErrorPayload {
        val obj = parseObject(rawText) ?: return ControlErrorPayload(null, null)
        val command = (obj["command"] as? JsonObject)?.let { runCatching { parseRecord(it) }.getOrNull() }
        return ControlErrorPayload(obj.str("error"), obj.str("message"), command)
    }

    private fun parseObject(rawText: String): JsonObject? = try {
        json.parseToJsonElement(rawText) as? JsonObject
    } catch (_: Exception) {
        null
    }

    private fun parseStateObject(obj: JsonObject): ControlState = ControlState(
        controlEnabled = obj.bool("control_enabled") ?: false,
        deviceScope = ControlScope.fromWire(obj.str("device_scope")) ?: ControlScope.READ_ONLY,
        onlineControllableClients = obj.int("online_controllable_clients") ?: 0,
        inResumeGrace = obj.bool("in_resume_grace") ?: false,
        pendingActions = (obj["pending_actions"] as? JsonArray)
            ?.mapNotNull { element -> (element as? JsonObject)?.let { parseAction(it) } }.orEmpty(),
    )

    private fun parseAction(obj: JsonObject): PendingControlAction {
        val actionKind = ControlActionKind.fromWire(obj.str("action_kind"))
            ?: throw IllegalArgumentException("Invalid action_kind")
        val createdAt = obj.required("created_at")
        val expiresAt = obj.required("expires_at")
        require(isUtc(createdAt) && isUtc(expiresAt)) { "Invalid action timestamps" }
        val options = (obj["options"] as? JsonArray)
            ?.mapNotNull { (it as? JsonPrimitive)?.takeIf { p -> p.isString }?.content }.orEmpty()
        val allowedElement = obj["allowed_kinds"]
        val allowed = if (allowedElement is JsonArray) {
            allowedElement.mapNotNull { ControlKind.fromWire((it as? JsonPrimitive)?.content) }
        } else {
            defaultAllowedKinds(actionKind)
        }
        return PendingControlAction(
            actionId = obj.required("action_id"),
            runId = obj.required("run_id"),
            source = obj.required("source"),
            actionKind = actionKind,
            title = obj.required("title"),
            createdAt = createdAt,
            expiresAt = expiresAt,
            requestId = obj.str("request_id"),
            toolName = obj.str("tool_name"),
            summary = obj.str("summary"),
            detail = obj.str("detail"),
            options = options,
            allowedKinds = allowed,
            riskLevel = ControlRiskLevel.fromWire(obj.str("risk_level")),
            projectName = obj.str("project_name"),
            canFallbackLocal = obj.bool("can_fallback_local") ?: true,
        )
    }

    private fun defaultAllowedKinds(kind: ControlActionKind): List<ControlKind> = when (kind) {
        ControlActionKind.APPROVAL -> listOf(ControlKind.APPROVE, ControlKind.DENY, ControlKind.CANCEL)
        ControlActionKind.QUESTION -> listOf(ControlKind.REPLY, ControlKind.CANCEL)
    }

    private fun parseRecord(obj: JsonObject): ControlCommandRecord = ControlCommandRecord(
        commandId = obj.required("command_id"),
        actionId = obj.required("action_id"),
        kind = ControlKind.fromWire(obj.str("kind")),
        status = ControlCommandStatus.fromWire(obj.str("status")) ?: ControlCommandStatus.UNKNOWN,
        delivered = ControlDeliveryState.fromWire(obj.str("delivered")) ?: ControlDeliveryState.UNKNOWN,
        reason = obj.str("reason")?.takeIf { it.isNotEmpty() },
        expectedCreatedAt = obj.str("expected_created_at")?.takeIf { it.isNotEmpty() },
        phoneId = obj.str("phone_id")?.takeIf { it.isNotEmpty() },
    )

    private fun JsonObject.str(key: String): String? =
        (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content

    private fun JsonObject.int(key: String): Int? =
        (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.content?.toIntOrNull()

    private fun JsonObject.bool(key: String): Boolean? =
        (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.content?.toBooleanStrictOrNull()

    private fun JsonObject.required(key: String): String =
        str(key) ?: throw IllegalArgumentException("Missing $key")
}
