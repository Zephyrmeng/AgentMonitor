package dev.agentmonitor

import android.content.SharedPreferences
import androidx.compose.runtime.Immutable
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.decodeFromString
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

internal const val MAX_FAILURE_ACKS_PER_SCOPE = 256
internal const val FAILURE_ACKS_PREF_KEY = "failure_acks_v1"
private const val SAMPLE_SCOPE_PREFIX = "sample:"

@Immutable
@Serializable
internal data class FailureAckRecord(
    val runId: String,
    val turnId: String,
    val stateObservedAt: String,
    val ackedAtEpochMs: Long,
)

@Immutable
internal data class FailureAckState(
    val byScope: Map<String, Map<String, FailureAckRecord>> = emptyMap(),
) {
    fun acksFor(scope: String?): Map<String, FailureAckRecord> =
        if (scope == null) emptyMap() else byScope[scope].orEmpty()
}

internal interface FailureAckPersistence {
    fun read(): String?
    fun write(value: String)
}

internal fun sharedPrefsFailureAckPersistence(preferences: SharedPreferences): FailureAckPersistence =
    object : FailureAckPersistence {
        override fun read(): String? = preferences.getString(FAILURE_ACKS_PREF_KEY, null)
        override fun write(value: String) {
            preferences.edit().putString(FAILURE_ACKS_PREF_KEY, value).apply()
        }
    }

internal fun failureAckScope(
    authorityId: String?,
    activeProfileId: String?,
    scenario: SampleScenario = SampleScenario.NONE,
): String? = when {
    scenario != SampleScenario.NONE -> "$SAMPLE_SCOPE_PREFIX${scenario.name}"
    !authorityId.isNullOrBlank() -> "auth:$authorityId"
    !activeProfileId.isNullOrBlank() -> "profile:$activeProfileId"
    else -> null
}

internal fun isFailureAcknowledged(
    run: MonitorRun,
    acks: Map<String, FailureAckRecord>,
): Boolean {
    if (run.workState != WorkState.FAILED) return false
    val ack = acks[run.runId] ?: return false
    if (ack.turnId != run.turnId) return false
    val runAt = DisplayMapper.instant(run.stateObservedAt)
    val ackAt = DisplayMapper.instant(ack.stateObservedAt)
    return if (runAt != null && ackAt != null) !runAt.isAfter(ackAt) else run.stateObservedAt == ack.stateObservedAt
}

/**
 * Pure read-only client projection: suppresses user-acknowledged failures from active alert surfaces
 * without mutating the authoritative cached snapshot or faking a green TURN_ENDED state, while
 * decrementing summary.failedCount by the exact acknowledged count so AttentionQueue.unresolvedCount stays accurate.
 */
internal fun applyFailureAcksToSnapshot(
    snapshot: MonitorSnapshot,
    acks: Map<String, FailureAckRecord>,
): MonitorSnapshot {
    if (acks.isEmpty() || snapshot.runs.isEmpty()) return snapshot
    var acknowledgedCount = 0
    val projectedRuns = snapshot.runs.map { run ->
        if (isFailureAcknowledged(run, acks)) {
            acknowledgedCount++
            run.copy(failureAcknowledged = true)
        } else {
            run
        }
    }
    if (acknowledgedCount == 0) return snapshot
    return snapshot.copy(
        summary = snapshot.summary.copy(
            failedCount = (snapshot.summary.failedCount - acknowledgedCount).coerceAtLeast(0),
        ),
        runs = projectedRuns,
    )
}

/**
 * Decision 3A helper: returns the sole unread failed runId when there are zero pending items,
 * zero unpaired waiting runs, and exactly one visible & accounted unread failure.
 */
internal fun resolveSingleUnreadFailureRunId(snapshot: MonitorSnapshot?): String? {
    if (snapshot == null) return null
    val counts = effectiveSnapshotCounts(snapshot)
    if (counts.pending > 0 || snapshot.hasUnpairedWaitingRuns() || counts.failed != 1) return null
    val failedRuns = snapshot.runs.filter { it.isUnreadFailed }
    if (failedRuns.size != 1) return null
    return failedRuns.first().runId.takeIf { SnapshotValidator.id.matches(it) }
}

internal class FailureAckStore(
    private val persistence: FailureAckPersistence? = null,
    private val persistAsync: ((() -> Unit) -> Unit)? = null,
    private val maxPerScope: Int = MAX_FAILURE_ACKS_PER_SCOPE,
    private val clockMs: () -> Long = System::currentTimeMillis,
) {
    private val lock = Any()
    private val json = Json { ignoreUnknownKeys = true }
    private val mutableState = MutableStateFlow(loadInitialState())
    val state: StateFlow<FailureAckState> = mutableState.asStateFlow()

    private fun loadInitialState(): FailureAckState {
        val raw = runCatching { persistence?.read() }.getOrNull()?.takeIf { it.isNotBlank() }
            ?: return FailureAckState()
        val parsed = runCatching {
            json.decodeFromString<Map<String, List<FailureAckRecord>>>(raw)
        }.getOrNull() ?: return FailureAckState()
        val cleaned = buildMap {
            for ((scope, records) in parsed) {
                if (scope.isBlank() || scope.startsWith(SAMPLE_SCOPE_PREFIX)) continue
                val valid = records.filter {
                    it.runId.isNotBlank() && it.turnId.isNotBlank() && it.stateObservedAt.isNotBlank()
                }
                val map = trimScope(valid.associateBy { it.runId })
                if (map.isNotEmpty()) put(scope, map)
            }
        }
        return FailureAckState(cleaned)
    }

    private fun trimScope(entries: Map<String, FailureAckRecord>): Map<String, FailureAckRecord> {
        if (entries.size <= maxPerScope) return LinkedHashMap(entries)
        val retained = entries.values
            .sortedWith(compareByDescending<FailureAckRecord> { it.ackedAtEpochMs }.thenBy { it.runId })
            .take(maxPerScope)
        return LinkedHashMap<String, FailureAckRecord>(retained.size).apply {
            for (record in retained) put(record.runId, record)
        }
    }

    private fun schedulePersistLocked(byScope: Map<String, Map<String, FailureAckRecord>>) {
        val target = persistence ?: return
        val durable = buildMap<String, List<FailureAckRecord>> {
            for ((scope, records) in byScope) {
                if (!scope.startsWith(SAMPLE_SCOPE_PREFIX) && records.isNotEmpty()) {
                    put(scope, records.values.toList())
                }
            }
        }
        val task = {
            try {
                target.write(json.encodeToString(durable))
            } catch (_: RuntimeException) {
                // Best-effort client preference persistence; memory state stays authoritative.
            }
        }
        val dispatcher = persistAsync
        if (dispatcher != null) dispatcher(task) else task()
    }

    fun acksFor(scope: String?): Map<String, FailureAckRecord> = mutableState.value.acksFor(scope)

    fun acknowledge(scope: String?, run: MonitorRun, nowMs: Long = clockMs()): Boolean =
        acknowledgeAll(scope, listOf(run), nowMs).isNotEmpty()

    fun acknowledgeAll(
        scope: String?,
        runs: Collection<MonitorRun>,
        nowMs: Long = clockMs(),
    ): List<String> {
        if (scope.isNullOrBlank() || runs.isEmpty()) return emptyList()
        synchronized(lock) {
            val currentScopes = mutableState.value.byScope
            val existing = currentScopes[scope].orEmpty()
            val updated = LinkedHashMap(existing)
            val newlyAcked = mutableListOf<String>()
            var offset = 0L
            for (run in runs) {
                if (run.workState != WorkState.FAILED) continue
                if (isFailureAcknowledged(run, updated)) continue
                updated[run.runId] = FailureAckRecord(
                    runId = run.runId,
                    turnId = run.turnId,
                    stateObservedAt = run.stateObservedAt,
                    ackedAtEpochMs = nowMs + offset,
                )
                offset++
                newlyAcked += run.runId
            }
            if (newlyAcked.isEmpty()) return emptyList()
            val nextByScope = LinkedHashMap(currentScopes).apply {
                put(scope, trimScope(updated))
            }
            mutableState.value = FailureAckState(nextByScope)
            if (!scope.startsWith(SAMPLE_SCOPE_PREFIX)) {
                schedulePersistLocked(nextByScope)
            }
            return newlyAcked
        }
    }

    fun clearSampleScopes() {
        synchronized(lock) {
            val current = mutableState.value.byScope
            if (current.keys.none { it.startsWith(SAMPLE_SCOPE_PREFIX) }) return
            val remaining = current.filterKeys { !it.startsWith(SAMPLE_SCOPE_PREFIX) }
            mutableState.value = FailureAckState(remaining)
        }
    }
}

internal fun MonitorRuntime.ackScopeFor(
    snapshot: MonitorSnapshot?,
    scenario: SampleScenario = SampleScenario.NONE,
): String? = failureAckScope(snapshot?.authorityId, profiles.value.activeProfileId, scenario)

internal fun MonitorRuntime.applyFailureAcks(
    snapshot: MonitorSnapshot,
    acks: FailureAckState = failureAcks.value,
    scenario: SampleScenario = SampleScenario.NONE,
): MonitorSnapshot = applyFailureAcksToSnapshot(snapshot, acks.acksFor(ackScopeFor(snapshot, scenario)))

internal fun MonitorRuntime.effectiveLiveSnapshot(
    acks: FailureAckState = failureAcks.value,
): MonitorSnapshot? = store.current.value?.snapshot?.let { applyFailureAcks(it, acks, SampleScenario.NONE) }

internal fun MonitorRuntime.acknowledgeFailure(
    run: MonitorRun,
    snapshot: MonitorSnapshot? = store.current.value?.snapshot,
    scenario: SampleScenario = SampleScenario.NONE,
): Boolean {
    if (run.workState != WorkState.FAILED) return false
    val scope = ackScopeFor(snapshot, scenario) ?: return false
    if (!failureAckStore.acknowledge(scope, run)) return false
    onFailuresAcknowledged(listOf(run.runId), scenario)
    return true
}

internal fun MonitorRuntime.acknowledgeFailureById(
    runId: String,
    snapshot: MonitorSnapshot?,
    scenario: SampleScenario = SampleScenario.NONE,
): Boolean {
    val run = snapshot?.runs?.firstOrNull { it.runId == runId } ?: return false
    return acknowledgeFailure(run, snapshot, scenario)
}

internal fun MonitorRuntime.acknowledgeAllFailures(
    runs: Collection<MonitorRun>,
    snapshot: MonitorSnapshot? = store.current.value?.snapshot,
    scenario: SampleScenario = SampleScenario.NONE,
): List<String> {
    val scope = ackScopeFor(snapshot, scenario) ?: return emptyList()
    val acked = failureAckStore.acknowledgeAll(scope, runs)
    if (acked.isNotEmpty()) onFailuresAcknowledged(acked, scenario)
    return acked
}
