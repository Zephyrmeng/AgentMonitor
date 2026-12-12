package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.LocalDate
import java.time.ZoneId

@Immutable
internal sealed interface AttentionRow {
    val currentKey: String
    val renderKey: String
    // IDs exclude '|'. Older saved anchors contain just the original key.
    val anchorKey: String get() = if (renderKey == currentKey) currentKey else "$renderKey|$currentKey"

    @Immutable
    data class Header(val state: WorkState, val title: String) : AttentionRow {
        override val currentKey = "section/${state.name}"
        override val renderKey = currentKey
    }

    @Immutable
    data class Entry(val entry: AttentionListEntry, override val renderKey: String = entry.key) : AttentionRow {
        override val currentKey = entry.key
    }
}

private val sections = listOf(
    AttentionRow.Header(WorkState.APPROVAL_REQUESTED, "待审批"),
    AttentionRow.Header(WorkState.AWAITING_REPLY, "待答复"),
    AttentionRow.Header(WorkState.FAILED, "明确失败"),
)

internal fun WorkState.attentionTitle() = sections.first { it.state == this }.title

internal fun buildAttentionRows(
    entries: List<AttentionListEntry>, readingOrder: Map<String, Int>? = null,
): List<AttentionRow> = buildList {
    if (readingOrder == null) {
        val groups = entries.groupBy { it.state }
        for (header in sections) {
            val group = groups[header.state] ?: continue
            add(header)
            group.forEach { add(AttentionRow.Entry(it)) }
        }
        return@buildList
    }

    val slots = readAttentionSlots(readingOrder)
    val matches = reconcileAttentionSlots(slots, entries)
    val emitted = mutableSetOf<AttentionRow.Header>()
    for ((index, slot) in slots.withIndex()) {
        val entry = matches[index] ?: continue
        if (emitted.add(slot.header)) add(slot.header)
        add(AttentionRow.Entry(entry, slot.renderKey))
    }
}

internal fun attentionSectionCounts(rows: List<AttentionRow>): Map<WorkState, Int> = buildMap {
    var active: WorkState? = null
    for (row in rows) {
        when (row) {
            is AttentionRow.Header -> {
                active = row.state
                put(row.state, getOrDefault(row.state, 0))
            }
            is AttentionRow.Entry -> active?.let { put(it, getOrDefault(it, 0) + 1) }
        }
    }
}

internal fun attentionUrgentTimeLabel(
    entry: AttentionListEntry,
    dataAsOf: String?,
    today: LocalDate? = null,
    zoneId: ZoneId = ZoneId.systemDefault(),
    referenceAt: String? = dataAsOf,
): String {
    val pending = entry.pending?.item
    val effectiveRef = referenceAt ?: dataAsOf
    val base = if (pending != null) {
        waitedDurationLabel(pending.waitingSince, effectiveRef)
            ?: "等待自 ${compactObservedTime(pending.waitingSince, today, zoneId)}"
    } else {
        compactObservedTime(entry.run.stateObservedAt, today, zoneId)
    }
    val hint = DisplayMapper.staleSilenceHint(entry.state, pending?.waitingSince ?: entry.run.stateObservedAt, effectiveRef)
    return if (hint != null) "$base · $hint" else base
}

internal fun attentionErrorBoxText(
    run: MonitorRun,
    today: LocalDate? = null,
    zoneId: ZoneId = ZoneId.systemDefault(),
): String? {
    val error = run.lastToolError
    val explicitReason = run.failureReason?.takeIf { run.workState == WorkState.FAILED }
    if (explicitReason != null &&
        !isSameTurnToolErrorNewer(run, error) &&
        (explicitReason != FailureReason.TOOL_ERROR || error?.turnId != run.turnId)
    ) {
        val time = compactObservedTime(run.stateObservedAt, today, zoneId)
        return "失败 · ${DisplayMapper.failureReason(explicitReason)} · $time"
    }
    if (error != null) {
        val time = compactObservedTime(error.observedAt, today, zoneId)
        return if (run.workState == WorkState.FAILED && error.turnId == run.turnId) {
            "失败 · ${DisplayMapper.error(error.errorCode)} · $time"
        } else {
            error.observationLine(run.turnId, today, zoneId)
        }
    }
    val reason = explicitReason ?: return null
    val time = compactObservedTime(run.stateObservedAt, today, zoneId)
    return "失败 · ${DisplayMapper.failureReason(reason)} · $time"
}

internal fun attentionDisambiguationTag(run: MonitorRun, titles: SnapshotTitles): String? {
    val raw = titles.tags[run.runId] ?: return null
    val shown = buildSet {
        add(visualTitleKey(titles.projectFor(run)))
        add(visualTitleKey(DisplayMapper.source(run.source)))
        run.worktreeId?.let { add(visualTitleKey(DisplayMapper.alias(it))) }
    }
    val remaining = raw.split(" · ").filter { part ->
        val key = visualTitleKey(part)
        key.isNotEmpty() && key !in shown
    }
    return remaining.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

internal fun attentionEmptySubtitle(snapshot: MonitorSnapshot): String =
    "${overviewCounts(snapshot).runningCount} 项任务运行中 · ${snapshot.linkHealth.overviewLabel()}"

private data class AttentionSlot(val header: AttentionRow.Header, val renderKey: String, val currentKey: String)

private fun readAttentionSlots(readingOrder: Map<String, Int>): List<AttentionSlot> = buildList {
    var header: AttentionRow.Header? = null
    for ((savedKey, _) in readingOrder.entries.sortedBy { it.value }) {
        val savedHeader = sections.firstOrNull { it.renderKey == savedKey }
        if (savedHeader != null) {
            header = savedHeader
        } else {
            val renderKey = savedKey.substringBefore('|')
            // Older versions saved only entries. Recover the section from their original identity.
            val section = header ?: if (renderKey.startsWith("failed/")) sections.last()
                else sections.first { it.state.name == renderKey.substringAfterLast('/') }
            add(AttentionSlot(section, renderKey, savedKey.substringAfter('|')))
        }
    }
}

private fun reconcileAttentionSlots(
    slots: List<AttentionSlot>, entries: List<AttentionListEntry>,
): List<AttentionListEntry?> {
    val unclaimed = entries.associateByTo(linkedMapOf()) { it.key }
    val matches = slots.map { unclaimed.remove(it.currentKey) }.toMutableList()

    // Finish each pass across *all* unfilled slots before offering any weaker match.
    fun matchRemaining(oldGroup: (String) -> String?, freshGroup: (AttentionListEntry) -> String?) {
        val candidates = mutableMapOf<String, ArrayDeque<AttentionListEntry>>()
        for (entry in unclaimed.values) {
            val group = freshGroup(entry) ?: continue
            candidates.getOrPut(group) { ArrayDeque() }.addLast(entry)
        }
        for ((i, slot) in slots.withIndex()) {
            if (matches[i] != null) continue
            val group = oldGroup(slot.currentKey) ?: continue
            val entry = candidates[group]?.removeFirstOrNull() ?: continue
            matches[i] = entry
            unclaimed.remove(entry.key)
        }
    }

    fun request(key: String) = key.takeIf { it.startsWith("pending/") }?.substringBeforeLast('/')
    matchRemaining(::request) { request(it.key) }
    matchRemaining({ old ->
        val runId = old.substringAfter('/').substringBefore('/')
        if (old.startsWith("failed/")) "pending/$runId" else "failed/$runId"
    }) { entry -> if (entry.pending == null) entry.key else "pending/${entry.run.runId}" }

    return matches
}
