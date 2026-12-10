package dev.agentmonitor

import java.net.SocketTimeoutException
import java.time.Instant
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test

class TimelineCacheBaselineTest {
    private val rows = MutableStateFlow(emptyList<TimelineEntry>())
    private val timeline get() = rows.value
    private var persist: () -> Unit = {}
    private val store: SnapshotStore = SnapshotStore { _, outcome, _ ->
        if (!baseline.deferWriteIfReading()) {
            if (outcome == MergeOutcome.RESET_ACCEPTED) rows.value = emptyList()
            persist()
        }
    }
    private var profile = "p"
    private val baseline = TimelineCacheBaseline(Any(), { profile }, { store.current.value?.snapshot?.authorityId }, rows) {
        persist()
    }
    private val receipt = Instant.parse(Raw.time).plusSeconds(1)
    private val sync = SyncCoordinator(store, {}, {}, baseline::mergeNetwork,
        { true }, now = { receipt }, invalidateCache = baseline::invalidate)
    private val oldRows = WireProtocol.page(Raw.page(1..9, 9)).events

    private suspend fun prepare(version: Int, cursor: Int, authority: String = "A") =
        sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(version, cursor, authority)) }) {
            WireProtocol.page(Raw.page(1..cursor, cursor, authority = authority))
        }

    // UNDISPATCHED start reaches the suspended disk read before the mutation runs.
    private fun finishDelayedReadAfter(change: suspend () -> Unit) = runBlocking {
        val ticket = baseline.capture(profile)
        val release = CompletableDeferred<Unit>()
        val reader = launch(start = CoroutineStart.UNDISPATCHED) {
            baseline.restore(ticket) { release.await(); oldRows }
        }
        change()
        release.complete(Unit)
        reader.join()
    }

    @Test fun sameAuthorityRollbackDropsPendingReadEvenWhenAuthorityAndProfileStillMatch() {
        store.restoreCache(Raw.snapshot(9, 9), Raw.time, persist = false)
        finishDelayedReadAfter {
            try {
                prepare(2, 2)
                error("expected baseline rollback")
            } catch (_: BaselineResetRequired) {
                assertTrue(sync.resetPending)
            }
            prepare(2, 2)
        }
        assertEquals("A", store.current.value?.snapshot?.authorityId)
        assertEquals(2L, store.current.value?.snapshot?.snapshotVersion)
        assertEquals(listOf(1L, 2L), timeline.map { it.cursorSeq })
    }

    @Test fun liveUpdateAndProfileRoundTripInvalidateAlreadyStartedReads() {
        runBlocking {
            prepare(1, 1)
            sync.frame(WireProtocol.frame(Raw.replay(IntRange.EMPTY, 1)))
            sync.frame(WireProtocol.frame(Raw.frame("snapshot", 1, 1)))
        }
        finishDelayedReadAfter { sync.frame(WireProtocol.frame(Raw.frame("critical_update", 2, 2))) }
        assertEquals(2L, store.current.value?.snapshot?.snapshotVersion)
        assertEquals(listOf(1L), timeline.map { it.cursorSeq })
        finishDelayedReadAfter {
            profile = "other"
            baseline.invalidate()
            profile = "p"
            baseline.invalidate()
        }
        assertEquals(listOf(1L), timeline.map { it.cursorSeq })
    }

    @Test fun identicalReceiptAndTimedOutHistoryLeaveThePendingDiskTimelineIntact() {
        store.restoreCache(Raw.snapshot(9, 9), Raw.time, persist = false)
        finishDelayedReadAfter {
            try {
                sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(9, 9)) }) {
                    throw SocketTimeoutException("page")
                }
                error("expected history timeout")
            } catch (_: SocketTimeoutException) {
                assertEquals(receipt, store.current.value?.receivedAt)
                assertTrue(baseline.readPending)
                assertTrue(timeline.isEmpty())
            }
        }
        assertFalse(baseline.readPending)
        assertEquals(oldRows, timeline)
    }

    @Test fun unchangedBaselineRestoresRowsAndAuthorityChangeDropsOldRows() {
        store.restoreCache(Raw.snapshot(9, 9), Raw.time, persist = false)
        finishDelayedReadAfter {}
        assertEquals(oldRows, timeline)
        finishDelayedReadAfter { prepare(1, 1, authority = "B") }
        assertEquals("B", store.current.value?.snapshot?.authorityId)
        assertEquals(listOf(1L), timeline.map { it.cursorSeq })
    }

    @Test fun sameSnapshotTailArrivingFirstPreservesDiskPrefixAndPersistsNetworkOverlap() = runBlocking {
        val storage = MemoryStringStorage()
        val vault = SecureCredentialStore(MemoryStringStorage(), AesGcmCredentialCipher { SecretKeySpec(ByteArray(32), "AES") })
        val profiles = ConnectionProfileStore(storage, vault)
        assertTrue(profiles.saveAndActivate(ConnectionProfile(profile, ConnectionMode.REMOTE, "Test", "https://relay.test"), "viewer"))
        val raw = Raw.snapshot(9, 250)
        store.restoreCache(raw, Raw.time, persist = false)
        val tail = WireProtocol.page(Raw.page(151..250, 250))
        val disk = (1..250).map { cursor ->
            oldRows.first().copy(cursorSeq = cursor.toLong(), event = oldRows.first().event.copy(eventId = "disk-$cursor"))
        }
        profiles.writeCache(profile, store.current.value!!, disk)
        var writes = 0
        persist = {
            assertFalse(baseline.readPending)
            writes++
            profiles.writeCache(profile, store.current.value!!, timeline)
        }
        val ticket = baseline.capture(profile)
        val release = CompletableDeferred<Unit>()
        val reader = launch(start = CoroutineStart.UNDISPATCHED) {
            baseline.restore(ticket) { id -> release.await(); profiles.readTimelineCache(id) }
        }
        sync.prepareSubscription({ WireProtocol.snapshot(raw) }) { tail }
        assertTrue(baseline.readPending)
        assertEquals(tail.events, timeline)
        assertEquals(0, writes)
        assertEquals(disk, profiles.readTimelineCache(profile))
        release.complete(Unit)
        reader.join()
        val expected = disk.take(150) + tail.events
        assertEquals(expected, timeline)
        assertEquals(1, writes)
        assertEquals(expected, ConnectionProfileStore(storage, vault).readTimelineCache(profile))
    }

    @Test fun cancellingSuspendedReaderReleasesPendingFlag() = runBlocking {
        val ticket = baseline.capture(profile)
        val reader = launch(start = CoroutineStart.UNDISPATCHED) { baseline.restore(ticket) { awaitCancellation() } }
        assertTrue(reader.isActive)
        assertTrue(baseline.readPending)
        reader.cancelAndJoin()
        assertTrue(reader.isCancelled)
        assertFalse(baseline.readPending)
        assertTrue(timeline.isEmpty())
    }

    @Test fun readFailureCancellationAndMismatchClearReadPending() = runBlocking {
        store.restoreCache(Raw.snapshot(9, 9), Raw.time, persist = false)

        val failTicket = baseline.capture(profile)
        assertTrue(baseline.readPending)
        try {
            baseline.restore(failTicket) { throw IllegalStateException("disk read failed") }
            error("expected failure")
        } catch (_: IllegalStateException) {
            // Expected.
        }
        assertFalse(baseline.readPending)
        assertTrue(timeline.isEmpty())

        val mismatchTicket = baseline.capture(profile)
        profile = "other"
        baseline.restore(mismatchTicket) { oldRows }
        assertFalse(baseline.readPending)
        assertTrue(timeline.isEmpty())

        profile = "p"
        val first = baseline.capture(profile)
        val second = baseline.capture(profile)
        assertTrue(second.generation > first.generation)
        baseline.restore(first) { oldRows }
        assertTrue(baseline.readPending)
        assertTrue(timeline.isEmpty())
        baseline.restore(second) { oldRows }
        assertFalse(baseline.readPending)
        assertEquals(oldRows, timeline)
    }
}
