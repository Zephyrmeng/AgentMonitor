package dev.agentmonitor

import java.io.IOException
import java.time.Instant
import org.junit.Assert.*
import org.junit.Test

class QuotaLowAlertPersistenceTest {
    private val now = Instant.parse(Raw.time)
    private val low = UsageSourceSummary(source = Source.CODEX_CLI, window5hUsedPct = 92.0,
        window5hResetAt = now.plusSeconds(300).toString(), window7dUsedPct = 90.0,
        window7dResetAt = now.plusSeconds(700).toString())

    private fun post(store: QuotaLowAlertStore, source: UsageSourceSummary?, send: (QuotaLowAlertCandidate) -> Boolean) =
        store.publishPending("p", source?.let { UsageSummary(Raw.time, listOf(it)) }, true,
            QuotaLowAlertThreshold.PCT_20, now, publish = send)

    @Test fun windowResetSkipsPendingPoolAndNotifiesValidLowSiblingOncePerCycle() {
        for (expired in listOf(low.copy(window5hResetAt = Raw.time), low.copy(window5hUsedPct = 0.0, window5hResetAt = null))) {
            val store = QuotaLowAlertStore(MemoryStringStorage())
            for (state in listOf("stale", "probe_error", "auth_expired")) {
                post(store, expired.copy(quotaState = state)) { throw AssertionError("unexpected $state alert") }
            }
            val mixed = expired.copy(quotaState = "window_reset")
            val only = post(store, mixed) { true }.single()
            assertEquals("7d", only.poolKey)
            assertEquals(10, only.remainingPct)
            assertEquals(low.window7dResetAt, only.resetAtKey)
            assertTrue(post(store, mixed) { throw AssertionError("duplicate sibling alert") }.isEmpty())
            assertEquals("7d", post(store, mixed.copy(window7dResetAt = now.plusSeconds(900).toString())) { true }.single().poolKey)
        }
    }

    @Test fun falseAndThrowingWritesPreserveBothPostsAndRetryOnLaterEvaluationsWithoutNewCandidates() {
        for (throwOnWrite in listOf(false, true)) {
            val backing = MemoryStringStorage()
            var failing = true
            var writes = 0
            val storage = object : StringStorage by backing {
                override fun write(changes: Map<String, String?>, durable: Boolean): Boolean {
                    writes++
                    if (failing && throwOnWrite) throw IOException("storage unavailable")
                    return !failing && backing.write(changes, durable)
                }
            }
            val store = QuotaLowAlertStore(storage)
            val posted = mutableListOf<String>()
            val first = post(store, low) { posted += it.poolKey; true }
            assertEquals(listOf("5h", "7d"), posted)
            assertEquals(posted, first.map { it.poolKey })
            assertEquals(2, store.snapshotRecords().size)
            assertTrue(QuotaLowAlertStore(storage).snapshotRecords().isEmpty())
            val beforeRetry = writes
            post(store, low) { throw AssertionError("duplicate while storage is down") }
            assertEquals(beforeRetry + 1, writes)
            failing = false
            post(store, null) { throw AssertionError("unexpected candidate") }
            assertEquals(beforeRetry + 2, writes)
            post(store, null) { throw AssertionError("unexpected candidate") }
            assertEquals(beforeRetry + 2, writes)
            val restarted = QuotaLowAlertStore(storage)
            assertEquals(store.snapshotRecords(), restarted.snapshotRecords())
            post(restarted, low) { throw AssertionError("duplicate after restart") }
        }
    }
}
