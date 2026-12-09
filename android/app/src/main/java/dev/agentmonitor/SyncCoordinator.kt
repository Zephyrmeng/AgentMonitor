package dev.agentmonitor

import java.io.IOException
import java.time.Instant
import java.time.temporal.ChronoUnit

internal data class HistoryRequest(val afterCursor: Long?, val authorityId: String?) {
    fun parameters(): Map<String, String> = buildMap {
        if (afterCursor == null) put("tail", "true") else put("after_cursor", afterCursor.toString())
        put("limit", "100")
        if (afterCursor != null && authorityId != null) put("authority_id", authorityId)
    }
}

internal data class Subscription(val afterCursor: Long, val authorityId: String?)

internal class BaselineResetRequired : IOException()

internal fun mergeTimelineEntries(current: List<TimelineEntry>, incoming: List<TimelineEntry>): List<TimelineEntry> =
    (current + incoming).associateBy { it.cursorSeq }.values.sortedBy { it.cursorSeq }.takeLast(300)

// One connection attempt owns all calls. HTTP page reads and frame decoding may suspend,
// but mutations and cursor advancement run on the service's single coroutine dispatcher.
internal class SyncCoordinator(
    private val store: SnapshotStore,
    private val setConnection: (TransportState) -> Unit,
    private val record: (String) -> Unit,
    private val mergeTimeline: (List<TimelineEntry>) -> Unit,
    private val markFirstAlert: (String) -> Boolean,
    private val now: () -> Instant = { Instant.now().truncatedTo(ChronoUnit.MICROS) },
    private val invalidateCache: () -> Unit = {},
) {
    // Last continuously covered cursor, shared by all attempts on this baseline.
    var historyCursor: Long? = null
        private set
    var connected = false
        private set
    var resetPending = false
        private set
    // The first HTTP baseline can precede the first successful tail read by several retries.
    private var initialHandoffCursor: Long? = null
    // A tail separated from the cold HTTP baseline stays cached across socket retries.
    private var cachedTail: LongRange? = null
    private val latestHistoryCursor: Long
        get() = maxOf(historyCursor ?: 0L, cachedTail?.last ?: 0L)
    private var replayCursor: Long? = null
    private var replayEnd: Long? = null

    fun hasUncoveredHistory(): Boolean {
        val snapshotCursor = store.current.value?.snapshot?.cursorSeq ?: return false
        val covered = historyCursor ?: return true
        return snapshotCursor > covered
    }

    private fun begin() {
        connected = false
        setConnection(TransportState.UNSYNCED)
        replayCursor = null
        replayEnd = null
    }

    fun requestReset(reason: String): Nothing {
        invalidateCache()
        resetPending = true
        begin()
        record(reason)
        throw BaselineResetRequired()
    }

    // Called only after the previous socket and all its reads have been cancelled.
    private fun baseline(snapshot: MonitorSnapshot) {
        require(!connected)
        val previous = store.current.value?.snapshot
        val changed = previous != null && snapshot.authorityId != previous.authorityId
        if (!changed && !resetPending && previous != null) {
            if (snapshot.snapshotVersion < previous.snapshotVersion || snapshot.cursorSeq < previous.cursorSeq ||
                snapshot.cursorSeq < latestHistoryCursor) {
                requestReset("HTTP 基线回退，重新核实快照")
            }
            if (snapshot.snapshotVersion == previous.snapshotVersion && snapshot != previous) {
                requestReset("HTTP 等版本基线内容冲突，重新核实快照")
            }
        }
        // Confirming receipt of identical contents leaves a pending disk timeline valid.
        if (changed || resetPending || snapshot.snapshotVersion != previous?.snapshotVersion) invalidateCache()
        val result = when {
            changed -> store.replaceAuthoritySnapshot(snapshot, now())
            resetPending -> store.resetBaseline(snapshot, now())
            else -> store.installValidated(snapshot, now())
        }
        when (result) {
            MergeOutcome.RESET_ACCEPTED -> {
                historyCursor = null
                cachedTail = null
                initialHandoffCursor = null
                record(if (changed) "权威流已切换，已重建基线" else "同权威流已重建基线")
            }
            MergeOutcome.ACCEPTED -> Unit
            MergeOutcome.REJECTED_STALE_VERSION -> {
                require(snapshot == previous)
                store.confirmReceipt(snapshot, now())
            }
            else -> throw IllegalArgumentException("Invalid HTTP baseline")
        }
        if (historyCursor == null && initialHandoffCursor == null) initialHandoffCursor = snapshot.cursorSeq
        resetPending = false
    }

    // A full round can resume at the last committed page on the next refresh/retry.
    suspend fun refreshHistory(
        onPageMerged: () -> Unit = {},
        fetch: suspend (HistoryRequest) -> EventsPageResponse,
    ) {
        val authority = requireNotNull(store.current.value).snapshot.authorityId
        repeat(MAX_PAGES) {
            val request = HistoryRequest(historyCursor, authority)
            val knownCursor = requireNotNull(store.current.value).snapshot.cursorSeq
            val page = fetch(request)
            if (page.resetRequired || !page.cursorValid || page.authorityId != authority || page.cursorSeq < knownCursor) {
                requestReset("历史游标或权威流已变更，重新读取快照")
            }
            val after = request.afterCursor
            val last = requireNotNull(page.pageLastCursor)
            require(last == (page.events.lastOrNull()?.cursorSeq ?: after ?: 0L))
            require(last in 0L..page.cursorSeq && page.hasMore == (last < page.cursorSeq))
            if (after == null) {
                require(!page.hasMore && page.events.size.toLong() == minOf(page.cursorSeq, 100L))
            } else {
                require(!page.hasMore || page.events.isNotEmpty())
            }
            val cursorBeforePage = after ?: (last - page.events.size)
            requireContiguous(page.events, cursorBeforePage)
            val coveredCursor = after ?: requireNotNull(initialHandoffCursor)
            mergeTimeline(page.events)
            if (cursorBeforePage > coveredCursor) {
                cachedTail = page.events.first().cursorSeq..last
                historyCursor = coveredCursor
            } else {
                historyCursor = last
            }
            onPageMerged()
            if (!page.hasMore) return
        }
        record("历史分页达到单轮上限，下轮从当前页末继续")
    }

    suspend fun prepareSubscription(
        fetchSnapshot: suspend () -> MonitorSnapshot,
        fetchPage: suspend (HistoryRequest) -> EventsPageResponse,
    ): Subscription? {
        begin()
        val snapshot = fetchSnapshot()
        baseline(snapshot)
        if (cachedTail == null) refreshHistory(fetch = fetchPage)
        val after = requireNotNull(historyCursor)
        if (cachedTail == null && after < snapshot.cursorSeq) return null // bounded HTTP catch-up
        replayCursor = after
        return Subscription(after, snapshot.authorityId)
    }

    // Only a successfully installed live critical frame can return an alert.
    fun frame(frame: StreamFrame): MonitorEvent? {
        val current = requireNotNull(store.current.value).snapshot
        if (frame !is StreamFrame.Reset && frame.authorityId != current.authorityId) requestReset("订阅权威流已变更")
        when (frame) {
            is StreamFrame.Replay -> {
                require(!connected && !resetPending)
                val after = requireNotNull(replayCursor)
                if (frame.cursorSeq < maxOf(current.cursorSeq, latestHistoryCursor)) requestReset("交接库尾回退")
                require(replayEnd == null || replayEnd == frame.cursorSeq)
                require(frame.cursorSeq >= after && (frame.events.isNotEmpty() || after == frame.cursorSeq))
                requireContiguous(frame.events, after)
                mergeTimeline(frame.events)
                val last = frame.events.lastOrNull()?.cursorSeq ?: after
                replayCursor = last
                replayEnd = frame.cursorSeq
                val tail = cachedTail
                historyCursor = if (tail != null && last >= tail.first - 1) maxOf(last, tail.last) else last
            }
            is StreamFrame.Initial -> {
                require(!connected && !resetPending)
                // The initial snapshot is authoritative for the handoff, unlike a late live frame.
                if (frame.snapshot.snapshotVersion < current.snapshotVersion ||
                    frame.cursorSeq < maxOf(current.cursorSeq, latestHistoryCursor)) {
                    requestReset("交接快照回退，重新核实基线")
                }
                if (frame.snapshot.snapshotVersion == current.snapshotVersion && frame.snapshot != current) {
                    requestReset("交接快照等版本内容冲突，重新核实基线")
                }
                if (replayEnd != null && replayEnd != frame.cursorSeq) {
                    requestReset("交接快照与回放库尾不一致，重新核实基线")
                }
                require(frame.cursorSeq == replayCursor && replayEnd == frame.cursorSeq && historyCursor == frame.cursorSeq)
                if (frame.snapshot.snapshotVersion > current.snapshotVersion) {
                    invalidateCache()
                    require(store.installValidated(frame.snapshot, now()) == MergeOutcome.ACCEPTED) { "Invalid handoff snapshot" }
                } else {
                    store.confirmReceipt(frame.snapshot, now())
                }
                cachedTail = null
                initialHandoffCursor = null
                connected = true
                setConnection(TransportState.CONNECTED)
            }
            is StreamFrame.Update -> installLive(frame.snapshot)
            is StreamFrame.Critical -> {
                if (installLive(frame.snapshot) && frame.event.eventType.critical &&
                    !frame.event.isReplay && markFirstAlert(frame.event.eventId)
                ) return frame.event
            }
            is StreamFrame.Reset -> requestReset("中继要求重置订阅（${frame.reason.name}）")
        }
        return null
    }

    private fun installLive(snapshot: MonitorSnapshot): Boolean {
        require(connected && !resetPending)
        if (snapshot.snapshotVersion > requireNotNull(store.current.value).snapshot.snapshotVersion) invalidateCache()
        return when (store.installValidated(snapshot, now())) {
            MergeOutcome.ACCEPTED -> true
            MergeOutcome.REJECTED_STALE_VERSION -> false
            MergeOutcome.REJECTED_AUTHORITY_MISMATCH -> requestReset("实时快照权威流已变更")
            else -> throw IllegalArgumentException("Invalid live snapshot")
        }
    }

    private fun requireContiguous(entries: List<TimelineEntry>, after: Long) {
        var cursor = after
        for (entry in entries) {
            require(entry.cursorSeq == cursor + 1)
            cursor = entry.cursorSeq
        }
    }

    private companion object {
        const val MAX_PAGES = 16
    }
}
