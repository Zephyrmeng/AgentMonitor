package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.Instant
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

@Immutable
data class ReceivedSnapshot(val snapshot: MonitorSnapshot, val receivedAt: Instant)

enum class MergeOutcome {
    ACCEPTED, RESET_ACCEPTED, REJECTED_STALE_VERSION, REJECTED_AUTHORITY_MISMATCH, REJECTED_INVALID,
}

class SnapshotStore(
    private val onInstalled: (ReceivedSnapshot, MergeOutcome, Boolean) -> Unit = { _, _, _ -> },
) {
    private val lock = Any()
    private val value = MutableStateFlow<ReceivedSnapshot?>(null)
    val current = value.asStateFlow()

    private data class CommitResult(
        val outcome: MergeOutcome,
        val installed: ReceivedSnapshot? = null,
        val changedAuthority: Boolean = false,
    )

    internal fun restoreCache(raw: String?, receivedAt: String?, persist: Boolean = true): MergeOutcome {
        val time = SnapshotValidator.instant(receivedAt) ?: return MergeOutcome.REJECTED_INVALID
        return try {
            installValidated(WireProtocol.snapshot(requireNotNull(raw)), time, persist = persist)
        } catch (_: IllegalArgumentException) {
            MergeOutcome.REJECTED_INVALID
        }
    }

    fun install(incoming: MonitorSnapshot, receivedAt: Instant): MergeOutcome =
        commit(incoming, receivedAt, trustWireValidated = false, persist = true) { previous ->
            if (previous != null) {
                if (incoming.authorityId != previous.snapshot.authorityId) return@commit MergeOutcome.REJECTED_AUTHORITY_MISMATCH
                if (incoming.snapshotVersion <= previous.snapshot.snapshotVersion) return@commit MergeOutcome.REJECTED_STALE_VERSION
                if (incoming.cursorSeq < previous.snapshot.cursorSeq) return@commit MergeOutcome.REJECTED_INVALID
            }
            MergeOutcome.ACCEPTED
        }

    // Internal fast path for snapshots already fully validated by WireProtocol.
    internal fun installValidated(
        incoming: MonitorSnapshot,
        receivedAt: Instant,
        persist: Boolean = true,
    ): MergeOutcome = commit(incoming, receivedAt, trustWireValidated = true, persist = persist) { previous ->
        if (previous != null) {
            if (incoming.authorityId != previous.snapshot.authorityId) return@commit MergeOutcome.REJECTED_AUTHORITY_MISMATCH
            if (incoming.snapshotVersion <= previous.snapshot.snapshotVersion) return@commit MergeOutcome.REJECTED_STALE_VERSION
            if (incoming.cursorSeq < previous.snapshot.cursorSeq) return@commit MergeOutcome.REJECTED_INVALID
        }
        MergeOutcome.ACCEPTED
    }

    internal fun confirmReceipt(snapshot: MonitorSnapshot, receivedAt: Instant) {
        val local = synchronized(lock) {
            val current = value.value ?: return
            if (current.snapshot != snapshot || receivedAt <= current.receivedAt) return
            ReceivedSnapshot(current.snapshot, receivedAt).also { value.value = it }
        }
        onInstalled(local, MergeOutcome.ACCEPTED, false)
    }

    // Only the freshly fetched HTTP baseline may cross an authority or rollback boundary.
    internal fun replaceAuthoritySnapshot(incoming: MonitorSnapshot, receivedAt: Instant): MergeOutcome =
        commit(incoming, receivedAt, trustWireValidated = true, persist = true) { previous ->
            if (incoming.authorityId == previous?.snapshot?.authorityId) {
                if (previous != null) {
                    if (incoming.snapshotVersion <= previous.snapshot.snapshotVersion) {
                        return@commit MergeOutcome.REJECTED_STALE_VERSION
                    }
                    if (incoming.cursorSeq < previous.snapshot.cursorSeq) return@commit MergeOutcome.REJECTED_INVALID
                }
                MergeOutcome.ACCEPTED
            } else {
                MergeOutcome.RESET_ACCEPTED
            }
        }

    internal fun resetBaseline(incoming: MonitorSnapshot, receivedAt: Instant): MergeOutcome =
        commit(incoming, receivedAt, trustWireValidated = true, persist = true) { previous ->
            if (incoming.authorityId != previous?.snapshot?.authorityId) MergeOutcome.REJECTED_AUTHORITY_MISMATCH
            else MergeOutcome.RESET_ACCEPTED
        }

    private inline fun commit(
        incoming: MonitorSnapshot,
        receivedAt: Instant,
        trustWireValidated: Boolean,
        persist: Boolean,
        decide: (ReceivedSnapshot?) -> MergeOutcome,
    ): MergeOutcome {
        val alreadyValidated = trustWireValidated && incoming.wireValidated
        if (!alreadyValidated && !valid(incoming)) return MergeOutcome.REJECTED_INVALID
        val result = synchronized(lock) {
            val previous = value.value
            val outcome = decide(previous)
            if (outcome != MergeOutcome.ACCEPTED && outcome != MergeOutcome.RESET_ACCEPTED) {
                CommitResult(outcome)
            } else {
                val next = ReceivedSnapshot(incoming, receivedAt)
                val changedAuthority = previous?.let { it.snapshot.authorityId != incoming.authorityId } ?: false
                value.value = next
                CommitResult(outcome, next, changedAuthority)
            }
        }
        val installed = result.installed
        if (installed != null && persist) {
            onInstalled(installed, result.outcome, result.changedAuthority)
        }
        return result.outcome
    }

    private fun valid(snapshot: MonitorSnapshot): Boolean = try {
        SnapshotValidator.validate(snapshot)
        true
    } catch (_: IllegalArgumentException) {
        false
    }

    internal fun reset() {
        synchronized(lock) {
            value.value = null
        }
    }
}

internal class CoalescedIoRunner(
    scope: CoroutineScope,
    private val debounceMs: Long,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val drain: () -> Boolean,
) {
    private val lock = Any()
    private val signals = Channel<Unit>(Channel.CONFLATED)
    private var immediateRequested = false

    init {
        scope.launch(ioDispatcher) {
            for (unit in signals) {
                while (true) {
                    val immediate = synchronized(lock) {
                        val value = immediateRequested
                        immediateRequested = false
                        value
                    }
                    if (!immediate && debounceMs > 0L) {
                        val deadline = System.nanoTime() + debounceMs * 1_000_000L
                        while (true) {
                            val remainingMs = (deadline - System.nanoTime()) / 1_000_000L
                            if (remainingMs <= 0L) break
                            val woken = withTimeoutOrNull(remainingMs) { signals.receive() }
                            if (woken == null) break
                            val wokeImmediate = synchronized(lock) {
                                val value = immediateRequested
                                if (value) immediateRequested = false
                                value
                            }
                            if (wokeImmediate) break
                        }
                    }
                    if (!drain()) break
                }
            }
        }
    }

    fun schedule(immediate: Boolean = false) {
        if (immediate) synchronized(lock) { immediateRequested = true }
        signals.trySend(Unit)
    }

    fun flushNow() {
        while (drain()) {}
    }
}

internal class SnapshotPersister(
    scope: CoroutineScope,
    debounceMs: Long = 350L,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
    private val write: (ReceivedSnapshot, Boolean, () -> Boolean) -> Unit,
) {
    private val stateLock = Any()
    private val writeLock = Any()
    private var pending: ReceivedSnapshot? = null
    private var pendingClearAlerts = false
    private var generation = 0L
    private val runner = CoalescedIoRunner(scope, debounceMs, ioDispatcher, ::drainOnce)

    fun enqueue(local: ReceivedSnapshot, clearAlerts: Boolean, immediate: Boolean) {
        synchronized(stateLock) {
            pending = local
            pendingClearAlerts = pendingClearAlerts || clearAlerts
        }
        runner.schedule(immediate = immediate)
    }

    fun requestFlush() {
        val hasPending = synchronized(stateLock) { pending != null }
        if (hasPending) runner.schedule(immediate = true)
    }

    fun flushNow() = runner.flushNow()

    fun clearPending(): Long = synchronized(stateLock) {
        pending = null
        pendingClearAlerts = false
        ++generation
    }

    private fun drainOnce(): Boolean = synchronized(writeLock) {
        val batch = synchronized(stateLock) {
            val local = pending ?: return@synchronized null
            val clear = pendingClearAlerts
            val gen = generation
            pending = null
            pendingClearAlerts = false
            Triple(local, clear, gen)
        } ?: return false
        val gen = batch.third
        write(batch.first, batch.second) { synchronized(stateLock) { gen == generation } }
        synchronized(stateLock) { pending != null }
    }
}
