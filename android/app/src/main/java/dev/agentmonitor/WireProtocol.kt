package dev.agentmonitor

import kotlinx.serialization.DeserializationStrategy
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

internal class InitialEnvelopeMismatch : IllegalArgumentException("Initial snapshot disagrees with its envelope")

internal object WireProtocol {
    // V1 wire decoding accepts forward-compatible extension keys and unknown enum strings on
    // live network paths while keeping strict primitive type, nullability, and invariant checks.
    internal val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
    }

    private val integer = Regex("-?(0|[1-9][0-9]*)")
    private val decimal = Regex("-?(0|[1-9][0-9]*)(\\.[0-9]+)?([eE][+-]?[0-9]+)?")

    private val numbers = setOf(
        "protocol_version", "snapshot_version", "cursor_seq", "page_last_cursor", "seq",
        "pending_attention_count", "running_count", "failed_count", "recent_ended_count",
        "total_runs", "supported", "unsupported", "unknown", "quarantined_count",
        "today_total_tokens", "today_input_tokens", "today_output_tokens", "today_cached_input_tokens",
    )
    private val decimals = setOf(
        "window_5h_used_pct", "window_7d_used_pct", "cycle_used_pct",
        "credits_remaining", "credits_total", "today_used_credits", "used_pct",
    )
    private val booleans = setOf(
        "read_only", "task_id_confirmed", "is_replay", "should_alert", "has_more",
        "cursor_valid", "reset_required", "is_primary_bucket",
    )
    private val nullable = setOf(
        "mac_last_seen_at", "data_as_of", "worktree_id", "task_id", "parent_run_id",
        "request_id", "last_tool_error", "page_last_cursor", "project_name", "task_title", "run_title",
        "authority_id", "server_broadcast_at", "wait_state", "error_code", "failure_reason",
        "activity", "activity_detail", "usage_summary",
        "window_5h_used_pct", "window_5h_reset_at", "window_7d_used_pct", "window_7d_reset_at",
        "today_total_tokens", "today_input_tokens", "today_output_tokens", "today_cached_input_tokens",
        "quota_kind", "quota_state", "source_updated_at", "plan_label",
        "cycle_used_pct", "cycle_reset_at", "cycle_window_kind",
        "credits_remaining", "credits_total", "credits_unit", "today_used_credits",
        "buckets", "used_pct", "reset_at",
    )
    private val snapshotTopKeys = setOf(
        "protocol_version", "read_only", "snapshot_version", "generated_at", "mac_last_seen_at",
        "data_as_of", "cursor_seq", "link_health", "summary", "pending_items", "projects",
        "runs", "capabilities_summary", "authority_id", "usage_summary",
    )
    private val allKnownKeys = numbers + decimals + booleans + nullable + snapshotTopKeys + setOf(
        "type", "reason", "status", "server_received_at", "snapshot", "alert_event",
        "events", "received_at", "event", "approval_wait", "parent_relation",
        "project_id", "tasks", "independent_sessions", "session_id", "run_ids",
        "source", "run_id", "turn_id", "work_state", "capabilities", "state_observed_at",
        "waiting_since", "event_id", "producer_id", "producer_epoch", "observed_at",
        "event_type", "payload", "captured_at", "sources",
        "bucket_id", "bucket_label", "window_kind",
    )

    private fun checkDepth(element: JsonElement, depth: Int) {
        require(depth <= 24)
        when (element) {
            is JsonObject -> element.values.forEach { checkDepth(it, depth + 1) }
            is JsonArray -> element.forEach { checkDepth(it, depth + 1) }
            else -> Unit
        }
    }

    private fun checkTypes(element: JsonElement, key: String = "", depth: Int = 0) {
        require(depth <= 20)
        when (element) {
            is JsonObject -> element.forEach { (name, value) ->
                if (name in allKnownKeys) checkTypes(value, name, depth + 1)
                else checkDepth(value, depth + 1)
            }
            is JsonArray -> element.forEach { checkTypes(it, key, depth + 1) }
            JsonNull -> require(key in nullable)
            is JsonPrimitive -> when (key) {
                in numbers -> require(!element.isString && integer.matches(element.content))
                in decimals -> require(
                    !element.isString && decimal.matches(element.content) &&
                        element.content.toDoubleOrNull()?.isFinite() == true,
                )
                in booleans -> require(!element.isString && (element.content == "true" || element.content == "false"))
                else -> require(element.isString)
            }
        }
    }

    private fun validateSafeText(value: String?, maxCodePoints: Int) {
        if (value == null) return
        require(value.codePointCount(0, value.length) in 1..maxCodePoints)
        fun edgeSpace(cp: Int) = Character.isWhitespace(cp) || Character.isSpaceChar(cp) || cp == 0xFEFF
        require(!edgeSpace(value.codePointAt(0)) && !edgeSpace(value.codePointBefore(value.length)))
        require(value.codePoints().noneMatch { cp ->
            Character.isISOControl(cp) || cp == 0x2028 || cp == 0x2029 || cp in 0xD800..0xDFFF
        })
    }

    private fun validateUsageSummary(usage: UsageSummary?) {
        if (usage == null) return
        SnapshotValidator.time(usage.capturedAt)
        require(usage.sources.size <= 16)
        for (source in usage.sources) {
            source.window5hUsedPct?.let { require(it.isFinite() && it in 0.0..100.0) }
            source.window5hResetAt?.let(SnapshotValidator::time)
            source.window7dUsedPct?.let { require(it.isFinite() && it in 0.0..100.0) }
            source.window7dResetAt?.let(SnapshotValidator::time)
            source.todayTotalTokens?.let { require(it >= 0L) }
            source.todayInputTokens?.let { require(it >= 0L) }
            source.todayOutputTokens?.let { require(it >= 0L) }
            source.todayCachedInputTokens?.let { require(it >= 0L) }
            validateSafeText(source.quotaKind, 64)
            validateSafeText(source.quotaState, 64)
            source.sourceUpdatedAt?.let(SnapshotValidator::time)
            validateSafeText(source.planLabel, 64)
            source.cycleUsedPct?.let { require(it.isFinite() && it in 0.0..100.0) }
            source.cycleResetAt?.let(SnapshotValidator::time)
            validateSafeText(source.cycleWindowKind, 64)
            source.creditsRemaining?.let { require(it.isFinite() && it >= 0.0) }
            source.creditsTotal?.let { require(it.isFinite() && it >= 0.0) }
            validateSafeText(source.creditsUnit, 64)
            source.todayUsedCredits?.let { require(it.isFinite() && it >= 0.0) }
            source.buckets?.let { buckets ->
                require(buckets.size <= 6)
                for (bucket in buckets) {
                    SnapshotValidator.ids(bucket.bucketId)
                    validateSafeText(bucket.bucketLabel, 64)
                    validateSafeText(bucket.windowKind, 64)
                    bucket.usedPct?.let { require(it.isFinite() && it in 0.0..100.0) }
                    bucket.resetAt?.let(SnapshotValidator::time)
                }
            }
        }
    }

    private fun validateSnapshotTelemetry(snapshot: MonitorSnapshot) {
        SnapshotValidator.validate(snapshot)
        for (run in snapshot.runs) validateSafeText(run.activityDetail, 80)
        validateUsageSummary(snapshot.usageSummary)
        snapshot.wireValidated = true
    }

    private fun validateEventTelemetry(event: MonitorEvent) {
        SnapshotValidator.validate(event)
        when (val payload = event.payload) {
            is HeartbeatPayload -> validateUsageSummary(payload.usageSummary)
            is RunPayload -> validateSafeText(payload.activityDetail, 80)
        }
    }

    private fun <T> decode(serializer: DeserializationStrategy<T>, text: String): Pair<JsonElement, T> {
        val tree = json.parseToJsonElement(text)
        checkTypes(tree)
        return tree to json.decodeFromJsonElement(serializer, tree)
    }

    fun snapshot(text: String, lenient: Boolean = false): MonitorSnapshot {
        val (tree, model) = decode(MonitorSnapshot.serializer(), text)
        if (!lenient) {
            val obj = tree as? JsonObject ?: throw IllegalArgumentException("Expected snapshot object")
            require(snapshotTopKeys.containsAll(obj.keys))
            val link = obj["link_health"] as? JsonPrimitive ?: throw IllegalArgumentException("Missing link_health")
            require(link.isString && link.content in LinkHealth.knownWireNames)
        }
        validateSnapshotTelemetry(model)
        return model
    }

    fun encodeSnapshot(snapshot: MonitorSnapshot): String = json.encodeToString(MonitorSnapshot.serializer(), snapshot)

    fun health(text: String) = decode(HealthResponse.serializer(), text).second.also {
        SnapshotValidator.ids(it.authorityId)
        require(it.status == "ok" && it.readOnly && it.snapshotVersion >= 1 && it.cursorSeq >= 0)
        require(it.quarantinedCount >= 0L)
        it.macLastSeenAt?.let(SnapshotValidator::time)
    }

    fun page(text: String) = decode(EventsPageResponse.serializer(), text).second.also {
        SnapshotValidator.ids(it.authorityId)
        require(it.cursorSeq >= 0)
        validateHistory(it.events, it.cursorSeq)
    }

    private fun validateHistory(entries: List<TimelineEntry>, end: Long) {
        require(entries.size <= 100)
        val ids = mutableSetOf<String>()
        var previous = 0L
        for (row in entries) {
            require(row.cursorSeq > previous && row.cursorSeq <= end && ids.add(row.event.eventId))
            require(row.isReplay && !row.shouldAlert)
            SnapshotValidator.time(row.receivedAt)
            validateEventTelemetry(row.event)
            previous = row.cursorSeq
        }
    }

    fun frame(text: String) = decode(StreamFrame.serializer(), text).second.also { frame ->
        SnapshotValidator.ids(frame.authorityId)
        require(frame.cursorSeq >= 0)
        val snapshot = when (frame) {
            is StreamFrame.Initial -> {
                frame.serverBroadcastAt?.let(SnapshotValidator::time)
                frame.snapshot
            }
            is StreamFrame.Update -> {
                SnapshotValidator.time(frame.serverBroadcastAt)
                frame.snapshot
            }
            is StreamFrame.Critical -> {
                SnapshotValidator.time(frame.serverBroadcastAt)
                SnapshotValidator.time(frame.serverReceivedAt)
                validateEventTelemetry(frame.event)
                frame.snapshot
            }
            is StreamFrame.Reset -> frame.snapshot
            is StreamFrame.Replay -> {
                require(!frame.shouldAlert)
                validateHistory(frame.events, frame.cursorSeq)
                null
            }
        }
        if (snapshot != null) {
            validateSnapshotTelemetry(snapshot)
            if (snapshot.authorityId != frame.authorityId || snapshot.cursorSeq != frame.cursorSeq) {
                if (frame is StreamFrame.Initial) throw InitialEnvelopeMismatch()
                throw IllegalArgumentException("Snapshot disagrees with its envelope")
            }
        }
    }

    /** Cheap discriminator that lets the transport divert control-state frames before V1 decode. */
    fun isControlStateFrame(text: String): Boolean = ControlWireProtocol.isControlStateFrame(text)
}
