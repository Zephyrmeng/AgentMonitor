package dev.agentmonitor

import androidx.compose.runtime.Immutable

@Immutable
internal data class PendingListChange(val insertedCount: Int, val reordered: Boolean)

internal fun isReadingAnchored(scrolled: Boolean, releasing: Boolean, holdingEmptyReplacement: Boolean) =
    !releasing && (scrolled || holdingEmptyReplacement)

@Immutable
internal data class ReadingContext(
    val authority: String?,
    val scenario: SampleScenario,
    val filter: RunFilter = RunFilter.ALL,
    val collapsedProjects: Set<String> = emptySet(),
    val releaseGeneration: Int = 0,
) {
    fun saveKey(): String = listOf(
        authority.orEmpty(), scenario.name, filter.name, collapsedProjects.sorted().joinToString(","),
    ).joinToString("|")
}

@Immutable
internal data class ReadingList<T>(
    val context: ReadingContext,
    val items: List<T>,
    val pending: PendingListChange? = null,
) {
    // Removing the last displayed row can make LazyColumn remeasure at the top.
    fun holdsEmptyReplacementFor(context: ReadingContext): Boolean =
        items.isEmpty() && pending != null && this.context.saveKey() == context.saveKey()

    fun update(
        latest: List<T>,
        context: ReadingContext,
        anchored: Boolean,
        key: (T) -> String,
        retainOrder: ((Map<String, Int>) -> List<T>)? = null,
        countInsertion: (T) -> Boolean = { true },
        anchorKey: (T) -> String = key,
    ): ReadingList<T> {
        if (!anchored || this.context != context || (items.isEmpty() && pending == null)) {
            return ReadingList(context, latest)
        }
        return anchoredReadingList(items.map(anchorKey), latest, context, key, retainOrder, countInsertion, anchorKey)
    }
}

internal fun <T> restoreReadingList(
    savedKeys: List<String>?,
    savedContextKey: String?,
    latest: List<T>,
    context: ReadingContext,
    anchored: Boolean,
    key: (T) -> String,
    retainOrder: ((Map<String, Int>) -> List<T>)? = null,
    countInsertion: (T) -> Boolean = { true },
    anchorKey: (T) -> String = key,
): ReadingList<T> {
    if (!anchored || savedKeys == null || savedContextKey != context.saveKey()) {
        return ReadingList(context, latest)
    }
    return anchoredReadingList(savedKeys, latest, context, key, retainOrder, countInsertion, anchorKey)
}

private fun <T> anchoredReadingList(
    savedKeys: List<String>, latest: List<T>, context: ReadingContext, key: (T) -> String,
    retainOrder: ((Map<String, Int>) -> List<T>)?, countInsertion: (T) -> Boolean, anchorKey: (T) -> String,
): ReadingList<T> {
    val fresh = latest.associateBy(key)
    if (savedKeys == fresh.keys.toList()) return ReadingList(context, latest)
    val presented = if (retainOrder == null) savedKeys.mapNotNull(fresh::get)
        else retainOrder(savedKeys.withIndex().associate { it.value to it.index })
    val shown = presented.map(key)
    val retainedSlot = presented.any { anchorKey(it) != key(it) }
    if (!retainedSlot && shown == fresh.keys.toList()) return ReadingList(context, latest)
    val shownSet = shown.toHashSet()
    val inserted = latest.count { key(it) !in shownSet && countInsertion(it) }
    val reordered = retainedSlot || shown.any { it !in fresh } ||
        shown.filter(fresh::containsKey) != fresh.keys.filter(shownSet::contains)
    return ReadingList(context, presented, PendingListChange(inserted, reordered))
}

@Immutable
internal data class AttentionListEntry(val run: MonitorRun, val pending: PendingAttention? = null) {
    val key = pending?.entryKey ?: run.failureEntryKey()
    val state = pending?.item?.workState ?: WorkState.FAILED
}

internal fun AttentionQueue.listEntries() =
    approvals.map { AttentionListEntry(it.run, it) } + replies.map { AttentionListEntry(it.run, it) } +
        failures.map { AttentionListEntry(it) }

internal const val HIGHLIGHT_IN_MS = 150L
internal const val HIGHLIGHT_DURATION_MS = 600L

@Immutable
internal data class RunHighlight(val state: WorkState, val startedAtMs: Long) {
    // Monotonic time envelope shared by every card for this run. Lazy re-entry never restarts it.
    fun intensity(nowMs: Long): Float {
        val elapsed = (nowMs - startedAtMs).coerceIn(0, HIGHLIGHT_DURATION_MS)
        val t = if (elapsed <= HIGHLIGHT_IN_MS) elapsed.toFloat() / HIGHLIGHT_IN_MS
            else (HIGHLIGHT_DURATION_MS - elapsed).toFloat() / (HIGHLIGHT_DURATION_MS - HIGHLIGHT_IN_MS)
        return t * t * (3f - 2f * t)
    }
}

private val urgentStates = setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY, WorkState.FAILED)

@Immutable
internal data class RunHighlightTracker(
    private val previous: Map<String, WorkState>? = null,
    val highlights: Map<String, RunHighlight> = emptyMap(),
) {
    fun observe(runs: List<MonitorRun>, nowMs: Long) = observe(
        runs.associate { it.runId to if (it.isAcknowledgedFailed) WorkState.TURN_ENDED else it.workState },
        nowMs,
    )

    fun observeAttention(entries: List<AttentionListEntry>, nowMs: Long) =
        observe(entries.associate { it.key to it.state }, nowMs)

    private fun observe(states: Map<String, WorkState>, nowMs: Long): RunHighlightTracker {
        if (previous == null) return RunHighlightTracker(states)
        val active = buildMap {
            for ((id, state) in states) {
                val before = previous[id]
                val pulse = highlights[id]?.takeIf { nowMs - it.startedAtMs < HIGHLIGHT_DURATION_MS }
                val startsHighlight = when (state) {
                    in urgentStates -> before !in urgentStates
                    WorkState.RUNNING -> before == null
                    WorkState.COMPLETED, WorkState.TURN_ENDED -> before == WorkState.RUNNING
                    else -> false
                }
                when {
                    before == state -> if (pulse != null) put(id, pulse)
                    startsHighlight -> put(id, RunHighlight(state, nowMs))
                    state in urgentStates && pulse != null -> put(id, pulse.copy(state = state))
                }
            }
        }
        return RunHighlightTracker(states, active)
    }
}
