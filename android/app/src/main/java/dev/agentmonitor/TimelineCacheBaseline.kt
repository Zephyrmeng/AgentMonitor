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
        readPending = true
        TimelineCacheTicket(profileId, authority(), generation)
    }

    suspend fun restore(
        ticket: TimelineCacheTicket,
        read: suspend (String) -> List<TimelineEntry>,
        apply: (List<TimelineEntry>) -> Unit,
    ) {
        val cached = read(ticket.profileId)
        synchronized(stateLock) {
            if (generation == ticket.generation &&
                activeProfile() == ticket.profileId && authority() == ticket.authorityId
            ) {
                readPending = false
                apply(cached)
            }
        }
    }
}
