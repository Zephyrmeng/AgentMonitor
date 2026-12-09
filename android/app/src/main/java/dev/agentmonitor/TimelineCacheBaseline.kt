package dev.agentmonitor

internal data class TimelineCacheTicket(val profileId: String, val authorityId: String?, val generation: Long)

// The runtime lock also serializes profile switches and live timeline merges.
internal class TimelineCacheBaseline(
    private val stateLock: Any,
    private val activeProfile: () -> String?,
    private val authority: () -> String?,
) {
    private var generation = 0L
    var readPending = false
        private set

    fun invalidate() {
        synchronized(stateLock) {
            generation++
            readPending = false
        }
    }

    fun capture(profileId: String) = synchronized(stateLock) {
        generation++
        readPending = true
        TimelineCacheTicket(profileId, authority(), generation)
    }

    suspend fun restore(
        ticket: TimelineCacheTicket,
        read: suspend (String) -> List<TimelineEntry>,
        apply: (List<TimelineEntry>) -> Unit,
    ) {
        var cached: List<TimelineEntry>? = null
        try {
            cached = read(ticket.profileId)
        } finally {
            synchronized(stateLock) {
                if (generation == ticket.generation) {
                    readPending = false
                    if (cached != null && activeProfile() == ticket.profileId && authority() == ticket.authorityId) {
                        apply(cached)
                    }
                }
            }
        }
    }
}
