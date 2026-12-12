package dev.agentmonitor

import java.util.UUID
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

internal enum class ControlJournalStatus {
    CLAIMED,
    APPLIED,
    REJECTED,
    EXPIRED,
    ALREADY_RESOLVED,
    UNKNOWN;

    val isTerminal: Boolean
        get() = this == APPLIED || this == REJECTED || this == EXPIRED || this == ALREADY_RESOLVED
}

internal data class ControlJournalEntry(
    val commandId: String,
    val actionId: String,
    val expectedCreatedAt: String,
    val kind: ControlKind,
    val status: ControlJournalStatus,
    val updatedAtEpochMs: Long,
    val detail: String? = null,
)

internal sealed interface ControlClaimResult {
    data class Claimed(val entry: ControlJournalEntry) : ControlClaimResult
    data class InFlight(val entry: ControlJournalEntry) : ControlClaimResult
    data class AlreadySettled(val entry: ControlJournalEntry) : ControlClaimResult
    data class NeedsReconcile(val entry: ControlJournalEntry) : ControlClaimResult
}

internal class ControlJournalStore(
    private val storage: StringStorage? = null,
    private val idGenerator: () -> String = { "cmd-${UUID.randomUUID()}" },
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private val records = LinkedHashMap<String, ControlJournalEntry>()
    private var loaded = false

    @Synchronized
    fun claim(actionId: String, expectedCreatedAt: String, kind: ControlKind): ControlClaimResult {
        ensureLoaded()
        val key = pinKey(actionId, expectedCreatedAt)
        val existing = records[key]
        if (existing != null) {
            when (existing.status) {
                ControlJournalStatus.CLAIMED -> return ControlClaimResult.InFlight(existing)
                ControlJournalStatus.APPLIED,
                ControlJournalStatus.REJECTED,
                ControlJournalStatus.EXPIRED,
                ControlJournalStatus.ALREADY_RESOLVED -> return ControlClaimResult.AlreadySettled(existing)
                ControlJournalStatus.UNKNOWN -> return ControlClaimResult.NeedsReconcile(existing)
            }
        }
        val entry = ControlJournalEntry(
            commandId = idGenerator(),
            actionId = actionId,
            expectedCreatedAt = expectedCreatedAt,
            kind = kind,
            status = ControlJournalStatus.CLAIMED,
            updatedAtEpochMs = clock(),
        )
        records[key] = entry
        trimLocked()
        persistLocked()
        return ControlClaimResult.Claimed(entry)
    }

    @Synchronized
    fun recordOutcome(
        actionId: String,
        expectedCreatedAt: String,
        status: ControlJournalStatus,
        detail: String? = null,
        expectedCommandId: String? = null,
    ): ControlJournalEntry? {
        ensureLoaded()
        val key = pinKey(actionId, expectedCreatedAt)
        val existing = records[key] ?: return null
        if (expectedCommandId != null && existing.commandId != expectedCommandId) return null
        if (existing.status.isTerminal && status == ControlJournalStatus.UNKNOWN) return null
        val updated = existing.copy(status = status, updatedAtEpochMs = clock(), detail = detail ?: existing.detail)
        records.remove(key)
        records[key] = updated
        trimLocked()
        persistLocked()
        return updated
    }

    @Synchronized
    fun releaseUnissuedClaim(actionId: String, expectedCreatedAt: String, commandId: String) {
        ensureLoaded()
        val key = pinKey(actionId, expectedCreatedAt)
        val existing = records[key] ?: return
        if (existing.status != ControlJournalStatus.CLAIMED || existing.commandId != commandId) return
        records.remove(key)
        persistLocked()
    }

    @Synchronized
    fun releaseUnreceivedUnknown(actionId: String, expectedCreatedAt: String, commandId: String): Boolean {
        ensureLoaded()
        val key = pinKey(actionId, expectedCreatedAt)
        val existing = records[key] ?: return false
        if (existing.status != ControlJournalStatus.UNKNOWN || existing.commandId != commandId) return false
        records.remove(key)
        persistLocked()
        return true
    }

    @Synchronized
    fun entryFor(actionId: String, expectedCreatedAt: String): ControlJournalEntry? {
        ensureLoaded()
        return records[pinKey(actionId, expectedCreatedAt)]
    }

    @Synchronized
    fun entries(): List<ControlJournalEntry> {
        ensureLoaded()
        return records.values.toList()
    }

    private fun pinKey(actionId: String, expectedCreatedAt: String): String =
        actionId + '\u0000' + expectedCreatedAt

    private fun trimLocked() {
        while (records.size > MAX_ENTRIES) {
            records.remove(records.keys.first())
        }
    }

    private fun ensureLoaded() {
        if (loaded) return
        loaded = true
        val raw = storage?.read(STORE_KEY) ?: return
        val array = try {
            Json.parseToJsonElement(raw) as? JsonArray
        } catch (_: Exception) {
            null
        } ?: return
        var recovered = false
        for (element in array) {
            val obj = element as? JsonObject ?: continue
            val actionId = obj.string("action_id") ?: continue
            val expected = obj.string("expected_created_at") ?: continue
            val commandId = obj.string("command_id") ?: continue
            val kind = ControlKind.fromWire(obj.string("kind")) ?: continue
            val rawStatus = parseStatus(obj.string("status")) ?: continue
            val status = if (rawStatus == ControlJournalStatus.CLAIMED) {
                recovered = true
                ControlJournalStatus.UNKNOWN
            } else {
                rawStatus
            }
            val updatedAt = (obj["updated_at"] as? JsonPrimitive)?.content?.toLongOrNull() ?: clock()
            val detail = if (rawStatus == ControlJournalStatus.CLAIMED) {
                obj.string("detail") ?: "interrupted_before_response"
            } else {
                obj.string("detail")
            }
            records[pinKey(actionId, expected)] = ControlJournalEntry(
                commandId = commandId,
                actionId = actionId,
                expectedCreatedAt = expected,
                kind = kind,
                status = status,
                updatedAtEpochMs = updatedAt,
                detail = detail,
            )
        }
        trimLocked()
        if (recovered) {
            persistLocked()
        }
    }

    private fun parseStatus(raw: String?): ControlJournalStatus? =
        raw?.let { value -> ControlJournalStatus.values().firstOrNull { it.name == value } }

    private fun persistLocked() {
        val target = storage ?: return
        val array = JsonArray(
            records.values.map { entry ->
                buildJsonObject {
                    put("command_id", entry.commandId)
                    put("action_id", entry.actionId)
                    put("expected_created_at", entry.expectedCreatedAt)
                    put("kind", entry.kind.wireName)
                    put("status", entry.status.name)
                    put("updated_at", entry.updatedAtEpochMs)
                    entry.detail?.let { put("detail", it) }
                }
            },
        )
        target.write(mapOf(STORE_KEY to array.toString()))
    }

    private fun JsonObject.string(key: String): String? =
        (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content

    private companion object {
        const val STORE_KEY = "control_journal_entries"
        const val MAX_ENTRIES = 128
    }
}
