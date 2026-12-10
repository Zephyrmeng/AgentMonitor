package dev.agentmonitor

import kotlinx.coroutines.flow.MutableStateFlow

internal data class TimelineCacheTicket(val profileId: String, val authorityId: String?, val generation: Long)

// The runtime lock also serializes profile switches and live timeline merges.
internal class TimelineCacheBaseline(
    private val stateLock: Any,
    private val activeProfile: () -> String?,
    private val authority: () -> String?,
    private val timeline: MutableStateFlow<List<TimelineEntry>>,
    private val persist: () -> Unit,
) {
    private var generation = 0L
    var readPending = false
        private set

    private var writeDeferred = false

    fun deferWriteIfReading(): Boolean = synchronized(stateLock) {
        if (readPending) writeDeferred = true
        readPending
    }

    fun mergeNetwork(entries: List<TimelineEntry>) {
        if (entries.isEmpty()) return
        synchronized(stateLock) {
            timeline.value = mergeTimelineEntries(timeline.value, entries)
            if (!deferWriteIfReading()) persist()
        }
    }

    fun invalidate() {
        synchronized(stateLock) {
            generation++
            readPending = false
        }
    }

    fun capture(profileId: String) = synchronized(stateLock) {
        generation++
        writeDeferred = false
        readPending = true
        TimelineCacheTicket(profileId, authority(), generation)
    }

    suspend fun restore(
        ticket: TimelineCacheTicket,
        read: suspend (String) -> List<TimelineEntry>,
    ) {
        var cached: List<TimelineEntry>? = null
        try {
            cached = read(ticket.profileId)
        } finally {
            synchronized(stateLock) {
                if (generation == ticket.generation) {
                    val validRows = cached?.takeIf { activeProfile() == ticket.profileId && authority() == ticket.authorityId }
                    if (validRows != null) timeline.value = mergeTimelineEntries(validRows, timeline.value)
                    readPending = false
                    if (validRows != null && writeDeferred) persist()
                    writeDeferred = false
                }
            }
        }
    }
}
