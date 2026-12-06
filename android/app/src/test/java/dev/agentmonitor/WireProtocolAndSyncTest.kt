package dev.agentmonitor

import java.io.EOFException
import java.io.IOException
import java.time.Instant
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class WireProtocolAndSyncTest {
    private var timeline = emptyList<TimelineEntry>()
    private val seen = mutableSetOf<String>()
    private val states = mutableListOf<TransportState>()
    private val logs = mutableListOf<String>()
    private val alerts = mutableListOf<String>()
    private var tick = 0L
    private val store = SnapshotStore { _, outcome, changedAuthority ->
        if (outcome == MergeOutcome.RESET_ACCEPTED) timeline = emptyList()
        if (changedAuthority) seen.clear()
    }
    private val sync = SyncCoordinator(store, { states.add(it) }, { logs.add(it) }, { rows ->
        timeline = mergeTimelineEntries(timeline, rows)
    }, seen::add, { Instant.EPOCH.plusSeconds(++tick) })

    private fun accept(raw: String) {
        sync.frame(WireProtocol.frame(raw))?.let { alerts.add(it.eventId) }
    }

    private fun finishEmptyReplay(version: Int, cursor: Int) {
        accept(Raw.replay(IntRange.EMPTY, cursor))
        accept(Raw.frame("snapshot", version, cursor))
    }

    private suspend fun prepare(version: Int, cursor: Int, authority: String = "A"): Subscription? =
        sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(version, cursor, authority)) }) { request ->
            val first = request.afterCursor?.toInt()?.plus(1) ?: maxOf(1, cursor - 99)
            WireProtocol.page(Raw.page(first..cursor, cursor, cursor, authority = authority))
        }

    @Test fun liveHistoryResumesAfterEofAndPropagatesCancellation() = runBlocking {
        prepare(1, 1)
        finishEmptyReplay(2, 1)
        sync.refreshLiveHistory({ throw EOFException() }, logs::add)
        assertEquals("增量时间线补齐暂失败，等待下次刷新", logs.last())
        assertTrue(sync.connected)
        accept(Raw.frame("critical_update", 3, 2))
        sync.refreshLiveHistory({ WireProtocol.page(Raw.page(2..2, 2)) }, logs::add)
        assertEquals(2L, sync.historyCursor)
        assertEquals(listOf("critical"), alerts)
        val cancel = CancellationException("stopped")
        assertSame(cancel, assertThrows(CancellationException::class.java) {
            runBlocking { sync.refreshLiveHistory({ throw cancel }, logs::add) }
        })
    }

    @Test
    fun malformedReferencesInRawStreamFramesPreserveInstalledSnapshotAndReceipt() = runBlocking {
        prepare(1, 1)
        finishEmptyReplay(2, 1)
        val original = requireNotNull(store.current.value)
        val update = Raw.frame("critical_update", 3, 2)
        for (bad in listOf(
            update.replace(Raw.session, Raw.session.replace("[\"r\"]", "[\"r\",\"r\"]")),
            update.replace(Raw.pending, Raw.pending.replace("\"run_id\":\"r\"", "\"run_id\":\"missing\"")),
        )) {
            assertThrows(IllegalArgumentException::class.java) { accept(bad) }
            assertSame(original, store.current.value)
            assertEquals(original.receivedAt, store.current.value?.receivedAt)
        }
        assertTrue(alerts.isEmpty() && seen.isEmpty())
    }

    @Test
    fun ungroupedRunInInitialSnapshotPreservesInstalledSnapshotAndReceipt() = runBlocking {
        prepare(4, 1)
        accept(Raw.replay(IntRange.EMPTY, 1))
        val original = requireNotNull(store.current.value)
        val invalid = Raw.frame("snapshot", 5, 1).replace(Raw.session, Raw.ungroupedSession)
        assertThrows(IllegalArgumentException::class.java) { accept(invalid) }
        assertSame(original, store.current.value)
        assertEquals(original.receivedAt, store.current.value?.receivedAt)
        assertFalse(sync.connected)
        assertTrue(alerts.isEmpty())
    }

    @Test
    fun coldTailThenIncrementalPagesCommitOnlyEachSuccessfulPage() = runBlocking {
        val calls = mutableListOf<String>()
        val subscription = sync.prepareSubscription({
            calls.add("snapshot")
            WireProtocol.snapshot(Raw.snapshot(8, 5000))
        }) {
            calls.add(it.parameters().entries.joinToString("&") { (k, v) -> "$k=$v" })
            WireProtocol.page(Raw.page(4901..5000, 5000))
        }
        assertEquals(listOf("snapshot", "tail=true&limit=100"), calls)
        assertEquals(Subscription(5000, "A"), subscription)
        assertEquals(100, timeline.size)
        val cursors = mutableListOf<Long?>()
        sync.refreshHistory { request ->
            cursors.add(sync.historyCursor)
            assertEquals("A", request.parameters()["authority_id"])
            assertEquals(sync.historyCursor.toString(), request.parameters()["after_cursor"])
            if (request.afterCursor == 5000L) WireProtocol.page(Raw.page(5001..5100, 5102, more = true))
            else WireProtocol.page(Raw.page(5101..5102, 5102))
        }
        assertEquals(listOf(5000L, 5100L), cursors)
        assertEquals(5102L, sync.historyCursor)
        assertThrows(IllegalArgumentException::class.java) {
            runBlocking { sync.refreshHistory { WireProtocol.page(Raw.page(5103..5104, 5104, last = 5103)) } }
        }
        assertThrows(IOException::class.java) {
            runBlocking { sync.refreshHistory { throw IOException("offline") } }
        }
        assertEquals(5102L, sync.historyCursor)
        assertEquals(5102L, timeline.last().cursorSeq)
    }

    @Test
    fun handoffReplaysAllChunksSilentlyBeforeInitialThenDeduplicatesLiveAlerts() = runBlocking {
        // HTTP returned cursor 1. History already observed event 2 before the WS opened.
        val subscription = sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(2, 1)) }) {
            WireProtocol.page(Raw.page(1..2, 2))
        }
        assertEquals(Subscription(2, "A"), subscription)
        accept(Raw.replay(3..101, 103))
        assertEquals(101L, sync.historyCursor)
        accept(Raw.replay(102..103, 103))
        assertEquals(103L, sync.historyCursor)
        assertEquals((1L..103L).toList(), timeline.map { it.cursorSeq })
        assertFalse(sync.connected)
        assertTrue(alerts.isEmpty() && seen.isEmpty())
        accept(Raw.frame("snapshot", 3, 103))
        assertEquals(TransportState.CONNECTED, states.last())
        accept(Raw.frame("critical_update", 4, 104))
        accept(Raw.frame("critical_update", 5, 105))
        val installed = store.current.value
        accept(Raw.frame("snapshot_update", 4, 104))
        assertSame(installed, store.current.value)
        assertEquals(listOf("critical"), alerts)
    }

    @Test
    fun failedFirstTailReadKeepsOriginalBaselineUntilReplayAndInitialSnapshot() = runBlocking {
        assertThrows(IOException::class.java) {
            runBlocking {
                sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(1, 10)) }) {
                    assertEquals("true", it.parameters()["tail"])
                    assertEquals(10L, store.current.value?.snapshot?.cursorSeq)
                    throw IOException("first tail read offline")
                }
            }
        }
        assertNull(sync.historyCursor)
        assertTrue(timeline.isEmpty())
        val retry = sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(2, 130)) }) {
            assertEquals("true", it.parameters()["tail"])
            assertEquals(130L, store.current.value?.snapshot?.cursorSeq)
            WireProtocol.page(Raw.page(31..130, 130))
        }
        assertEquals(Subscription(10, "A"), retry)
        assertEquals(10L, sync.historyCursor)
        assertEquals((31L..130L).toList(), timeline.map { it.cursorSeq })
        accept(Raw.replay(11..30, 130))
        assertEquals((11L..130L).toList(), timeline.map { it.cursorSeq })
        accept(Raw.replay(31..130, 130))
        assertFalse(sync.connected)
        assertFalse(TransportState.CONNECTED in states)
        accept(Raw.frame("snapshot", 2, 130))
        assertTrue(sync.connected)
        assertEquals(TransportState.CONNECTED, states.last())
        assertEquals((11L..130L).toList(), timeline.map { it.cursorSeq })
        assertTrue(alerts.isEmpty() && seen.isEmpty())
    }

    @Test
    fun coldTailGapResumesAfterDisconnectBeforeFirstFrame() = runBlocking {
        verifyInterruptedTailHandoff(10)
    }

    @Test
    fun coldTailGapResumesAfterDisconnectDuringReplay() = runBlocking {
        verifyInterruptedTailHandoff(20)
    }

    private suspend fun verifyInterruptedTailHandoff(lastBeforeDisconnect: Int) {
        val first = sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(1, 10)) }) {
            assertNull(it.afterCursor)
            WireProtocol.page(Raw.page(31..130, 130))
        }
        assertEquals(Subscription(10, "A"), first)
        assertEquals((31L..130L).toList(), timeline.map { it.cursorSeq })
        if (lastBeforeDisconnect > 10) accept(Raw.replay(11..lastBeforeDisconnect, 130))
        assertEquals(lastBeforeDisconnect.toLong(), sync.historyCursor)

        // RelayStreamClient reuses its coordinator but opens a new socket after reading HTTP again.
        val retry = sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(2, 130)) }) {
            error("The detached tail is already cached")
        }
        assertEquals(Subscription(lastBeforeDisconnect.toLong(), "A"), retry)
        assertThrows(IllegalArgumentException::class.java) { accept(Raw.frame("snapshot", 3, 130)) }
        accept(Raw.replay((lastBeforeDisconnect + 1)..30, 130))
        assertEquals(130L, sync.historyCursor) // The gap now joins the cached tail.
        assertThrows(IllegalArgumentException::class.java) { accept(Raw.frame("snapshot", 3, 130)) }
        accept(Raw.replay(31..130, 130))
        assertFalse(sync.connected)
        assertFalse(TransportState.CONNECTED in states)
        accept(Raw.frame("snapshot", 3, 130))
        assertEquals(TransportState.CONNECTED, states.last())
        assertEquals((11L..130L).toList(), timeline.map { it.cursorSeq })
        assertTrue(alerts.isEmpty() && seen.isEmpty())
    }

    @Test
    fun contiguousColdTailSubscribesAtItsEndWithoutReplayingOverlap() = runBlocking {
        val subscription = sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(1, 10)) }) {
            WireProtocol.page(Raw.page(1..25, 25))
        }
        assertEquals(Subscription(25, "A"), subscription)
        finishEmptyReplay(2, 25)
        assertTrue(sync.connected)
        assertEquals((1L..25L).toList(), timeline.map { it.cursorSeq })
        assertTrue(alerts.isEmpty())
    }

    @Test
    fun truncatedReplayAndRollbackBetweenTailAndSocketCannotFinishHandoff() = runBlocking {
        prepare(4, 1)
        assertThrows(IllegalArgumentException::class.java) { accept(Raw.frame("snapshot", 5, 1)) }
        accept(Raw.replay(2..2, 4))
        assertThrows(IllegalArgumentException::class.java) { accept(Raw.frame("snapshot", 5, 4)) }
        assertThrows(IllegalArgumentException::class.java) { accept(Raw.replay(4..4, 4)) }
        assertEquals(2L, sync.historyCursor)
        assertFalse(sync.connected)
        sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(6, 2)) }) {
            WireProtocol.page(Raw.page(3..6, 6))
        }
        assertThrows(BaselineResetRequired::class.java) { accept(Raw.replay(3..4, 4)) }
        assertEquals(TransportState.UNSYNCED, states.last())
    }

    @Test
    fun boundedCatchupResumesAtLastCommittedRowAndMergeFailureKeepsCursor() = runBlocking {
        prepare(1, 0)
        var requests = 0
        val subscription = sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(2, 19)) }) {
            requests++
            val next = requireNotNull(it.afterCursor).toInt() + 1
            WireProtocol.page(Raw.page(next..next, 19, more = true))
        }
        assertNull(subscription)
        assertEquals(16, requests)
        assertEquals(16L, sync.historyCursor)
        assertEquals(Subscription(19, "A"), prepare(3, 19))
        val failedMerge = SyncCoordinator(store, {}, {}, { throw IOException("failed merge") }, { true })
        assertThrows(IOException::class.java) {
            runBlocking {
                failedMerge.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(4, 19)) }) {
                    WireProtocol.page(Raw.page(1..19, 19))
                }
            }
        }
        assertNull(failedMerge.historyCursor)
    }

    @Test
    fun sameAuthorityRestartAndBothRollbackAxesRebuildBeforeConnecting() = runBlocking {
        prepare(9, 2)
        finishEmptyReplay(10, 2)
        accept(Raw.frame("critical_update", 11, 3))
        prepare(12, 3)
        assertEquals(12L, store.current.value?.snapshot?.snapshotVersion)
        assertEquals(3, timeline.size)
        finishEmptyReplay(13, 3)
        for ((version, cursor) in listOf(1 to 3, 20 to 1)) {
            val original = store.current.value
            assertThrows(BaselineResetRequired::class.java) {
                runBlocking { prepare(version, cursor) }
            }
            assertEquals(TransportState.UNSYNCED, states.last())
            assertFalse(sync.connected)
            sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(version, cursor)) }) {
                assertNull(it.afterCursor)
                assertTrue(timeline.isEmpty())
                WireProtocol.page(Raw.page(1..cursor, cursor))
            }
            assertNotEquals(original?.receivedAt, store.current.value?.receivedAt)
            finishEmptyReplay(version + 1, cursor)
            assertTrue(sync.connected)
        }
        accept(Raw.frame("critical_update", 22, 2))
        assertEquals(listOf("critical"), alerts)
    }

    @Test
    fun conflictingEqualHttpBaselineForcesRebuildEvenWhenConfirmationHasHigherVersion() = runBlocking {
        prepare(9, 2)
        finishEmptyReplay(10, 2)
        val original = requireNotNull(store.current.value)
        val conflict = Raw.snapshot(10, 2).replace("\"running\"", "\"idle\"")
        accept(Raw.frame("snapshot_update", 10, 2).replace("\"running\"", "\"idle\""))
        assertSame(original, store.current.value)
        assertTrue(sync.connected)

        assertThrows(BaselineResetRequired::class.java) {
            runBlocking {
                sync.prepareSubscription({ WireProtocol.snapshot(conflict) }) { error("Unexpected history read") }
            }
        }
        assertFalse(sync.connected)
        assertEquals(TransportState.UNSYNCED, states.last())
        assertSame(original, store.current.value)
        assertEquals(2, timeline.size)

        val confirmed = WireProtocol.snapshot(conflict.replace("\"snapshot_version\":10", "\"snapshot_version\":11"))
        val subscription = sync.prepareSubscription({ confirmed }) {
            assertNull(it.afterCursor)
            assertNull(sync.historyCursor)
            assertTrue(timeline.isEmpty())
            assertEquals(confirmed, store.current.value?.snapshot)
            assertNotEquals(original.receivedAt, store.current.value?.receivedAt)
            WireProtocol.page(Raw.page(1..2, 2).replace("evt-", "rebuilt-"))
        }
        assertEquals(Subscription(2, "A"), subscription)
        assertFalse(sync.connected)
        accept(Raw.replay(IntRange.EMPTY, 2))
        accept(Raw.frame("snapshot", 12, 2).replace("\"running\"", "\"idle\""))
        assertTrue(sync.connected)
        assertEquals(listOf("rebuilt-1", "rebuilt-2"), timeline.map { it.event.eventId })
        assertTrue(alerts.isEmpty())
    }

    @Test
    fun initialSnapshotBeyondFixedReplayEndRequestsReset() = runBlocking {
        prepare(5, 10)
        val original = requireNotNull(store.current.value)
        accept(Raw.replay(11..12, 12))
        assertThrows(BaselineResetRequired::class.java) { accept(Raw.frame("snapshot", 6, 13)) }
        assertTrue(sync.resetPending)
        assertEquals(TransportState.UNSYNCED, states.last())
        assertSame(original, store.current.value)
    }

    @Test
    fun conflictingEqualInitialSnapshotForcesRebuildAtHigherHttpVersion() = runBlocking {
        assertEquals(Subscription(10, "A"), prepare(5, 10))
        val original = requireNotNull(store.current.value)
        val oldTimeline = timeline
        accept(Raw.replay(IntRange.EMPTY, 10))
        val conflict = Raw.frame("snapshot", 5, 10).replace("\"running\"", "\"idle\"")
        assertThrows(BaselineResetRequired::class.java) { accept(conflict) }
        assertTrue(sync.resetPending)
        assertFalse(sync.connected)
        assertEquals(TransportState.UNSYNCED, states.last())
        assertSame(original, store.current.value)
        assertEquals(10, oldTimeline.size)
        assertEquals(oldTimeline, timeline)

        val confirmed = WireProtocol.snapshot(Raw.snapshot(6, 10))
        val retry = sync.prepareSubscription({ confirmed }) {
            assertNull(it.afterCursor)
            assertNull(sync.historyCursor)
            assertTrue(timeline.isEmpty())
            assertEquals(confirmed, store.current.value?.snapshot)
            assertNotEquals(original.receivedAt, store.current.value?.receivedAt)
            WireProtocol.page(Raw.page(1..10, 10).replace("evt-", "rebuilt-"))
        }
        assertEquals(Subscription(10, "A"), retry)
        assertFalse(sync.resetPending)
        assertFalse(TransportState.CONNECTED in states)
        finishEmptyReplay(6, 10)
        assertTrue(sync.connected)
        assertEquals((1..10).map { "rebuilt-$it" }, timeline.map { it.event.eventId })
        assertTrue(alerts.isEmpty() && seen.isEmpty())
    }

    @Test
    fun resetFrameDiscardsOldSubscriptionAndFreshAuthorityOwnsAlertIds() = runBlocking {
        prepare(9, 1)
        finishEmptyReplay(10, 1)
        accept(Raw.frame("critical_update", 11, 2))
        assertThrows(BaselineResetRequired::class.java) {
            accept(Raw.frame("cursor_reset_required", 1, 0, "B", reason = "authority_mismatch"))
        }
        assertFalse(sync.connected)
        assertEquals(TransportState.UNSYNCED, states.last())
        assertEquals("A", store.current.value?.snapshot?.authorityId)
        assertThrows(IllegalArgumentException::class.java) { accept(Raw.frame("snapshot", 12, 1)) }
        assertEquals(Subscription(0, "B"), prepare(2, 0, "B"))
        assertTrue(timeline.isEmpty() && seen.isEmpty())
        assertEquals(0L, sync.historyCursor)
        accept(Raw.replay(IntRange.EMPTY, 0, "B"))
        accept(Raw.frame("snapshot", 3, 0, "B"))
        accept(Raw.frame("critical_update", 4, 1, "B"))
        assertEquals(listOf("critical", "critical"), alerts)
    }

    @Test
    fun pageOrSocketResetForcesNewBaselineEvenWhenNextVersionIncreases() = runBlocking {
        prepare(4, 1)
        finishEmptyReplay(5, 1)
        for (signal in listOf("reset_required", "invalid_cursor", "other_authority", "cursor_ahead")) {
            assertThrows(BaselineResetRequired::class.java) {
                if (signal == "cursor_ahead") accept(Raw.frame("cursor_reset_required", 3, 0))
                else runBlocking {
                    sync.refreshLiveHistory({
                        val page = when (signal) {
                            "other_authority" -> Raw.page(IntRange.EMPTY, 1, 1, authority = "B")
                            "invalid_cursor" -> Raw.page(IntRange.EMPTY, 1, 1).replace("\"cursor_valid\":true", "\"cursor_valid\":false")
                            else -> Raw.page(IntRange.EMPTY, 0, reset = true)
                        }
                        WireProtocol.page(page)
                    }, logs::add)
                }
            }
            assertEquals(TransportState.UNSYNCED, states.last())
            assertEquals(1L, sync.historyCursor)
            val nextVersion = store.current.value!!.snapshot.snapshotVersion.toInt() + 1
            sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(nextVersion, 1)) }) {
                assertNull(it.afterCursor)
                assertTrue(timeline.isEmpty())
                WireProtocol.page(Raw.page(1..1, 1))
            }
            finishEmptyReplay(nextVersion + 1, 1)
        }
        assertTrue(logs.isNotEmpty())
    }
}
