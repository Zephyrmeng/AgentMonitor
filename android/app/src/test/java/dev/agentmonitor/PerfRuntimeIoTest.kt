package dev.agentmonitor

import android.content.SharedPreferences
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.consumeAsFlow
import kotlinx.coroutines.flow.distinctUntilChangedBy
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class PerfRuntimeIoTest {
    private val sampleMixed = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
    private val sampleRunning = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
    private val receipt = Instant.parse("2026-12-05T10:00:00Z")

    @Test
    fun wireValidatedFlagResetsOnCopyAndPublicInstallStillValidates() {
        val decoded = WireProtocol.snapshot(Raw.snapshot(5, 2))
        assertTrue(decoded.wireValidated)

        val mutatedInvalid = decoded.copy(runs = emptyList())
        assertFalse(mutatedInvalid.wireValidated)

        val store = SnapshotStore()
        assertEquals(MergeOutcome.REJECTED_INVALID, store.install(mutatedInvalid, receipt))
        assertEquals(MergeOutcome.REJECTED_INVALID, store.installValidated(mutatedInvalid, receipt))
        assertEquals(MergeOutcome.ACCEPTED, store.installValidated(decoded, receipt))
    }

    @Test
    fun restoreCachePersistFalseSkipsWritebackWhileDefaultPreservesCallback() {
        var persisted = 0
        val silentStore = SnapshotStore { _, _, _ -> persisted++ }
        assertEquals(MergeOutcome.ACCEPTED, silentStore.restoreCache(Raw.snapshot(4, 1), receipt.toString(), persist = false))
        assertEquals(0, persisted)
        assertEquals(4L, silentStore.current.value?.snapshot?.snapshotVersion)

        val defaultStore = SnapshotStore { _, _, _ -> persisted++ }
        assertEquals(MergeOutcome.ACCEPTED, defaultStore.restoreCache(Raw.snapshot(4, 1), receipt.toString()))
        assertEquals(1, persisted)
    }

    @Test
    fun snapshotStoreCallbackRunsOutsideLockAndSeesCommittedSnapshot() {
        lateinit var store: SnapshotStore
        var observedVersion = -1L
        store = SnapshotStore { local, _, _ ->
            observedVersion = store.current.value?.snapshot?.snapshotVersion ?: -2L
            assertEquals(local.snapshot.snapshotVersion, observedVersion)
            // Re-entering the store from the callback must not deadlock.
            assertEquals(MergeOutcome.REJECTED_STALE_VERSION, store.install(local.snapshot, receipt))
        }
        val first = WireProtocol.snapshot(Raw.snapshot(7, 3))
        assertEquals(MergeOutcome.ACCEPTED, store.installValidated(first, receipt))
        assertEquals(7L, observedVersion)
    }

    @Test
    fun snapshotPersisterCoalescesBurstsFlushesImmediatelyOnResetAndDropsClearedWrites() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            val writes = CopyOnWriteArrayList<Pair<Long, Boolean>>()
            val firstWriteLatch = CountDownLatch(1)
            val persister = SnapshotPersister(scope, debounceMs = 150L, ioDispatcher = Dispatchers.IO) { local, clear, isCurrent ->
                if (isCurrent()) {
                    writes.add(local.snapshot.snapshotVersion to clear)
                    firstWriteLatch.countDown()
                }
            }

            // Burst 15 rapid updates inside one debounce window -> coalesced to a single latest write.
            for (v in 1L..15L) {
                val snap = WireProtocol.snapshot(Raw.snapshot(v.toInt(), v.toInt()))
                persister.enqueue(ReceivedSnapshot(snap, receipt.plusSeconds(v)), clearAlerts = false, immediate = false)
            }
            assertTrue(firstWriteLatch.await(3, TimeUnit.SECONDS))
            delay(80L)
            assertEquals(listOf(15L to false), writes.toList())

            // RESET_ACCEPTED (immediate = true) bypasses debounce immediately and preserves clearAlerts.
            val resetLatch = CountDownLatch(1)
            val resetWrites = CopyOnWriteArrayList<Pair<Long, Boolean>>()
            val resetPersister = SnapshotPersister(scope, debounceMs = 2_000L, ioDispatcher = Dispatchers.IO) { local, clear, isCurrent ->
                if (isCurrent()) {
                    resetWrites.add(local.snapshot.snapshotVersion to clear)
                    resetLatch.countDown()
                }
            }
            val normal = WireProtocol.snapshot(Raw.snapshot(16, 16))
            val reset = WireProtocol.snapshot(Raw.snapshot(1, 0, authority = "B"))
            resetPersister.enqueue(ReceivedSnapshot(normal, receipt), clearAlerts = false, immediate = false)
            delay(20L)
            val startNanos = System.nanoTime()
            resetPersister.enqueue(ReceivedSnapshot(reset, receipt), clearAlerts = true, immediate = true)
            assertTrue(resetLatch.await(1, TimeUnit.SECONDS))
            val elapsedMs = (System.nanoTime() - startNanos) / 1_000_000L
            assertTrue("Expected immediate flush, took ${elapsedMs}ms", elapsedMs < 500L)
            assertEquals(listOf(1L to true), resetWrites.toList())

            // clearPending drops pending snapshot before debounce expires.
            val stale = WireProtocol.snapshot(Raw.snapshot(2, 1, authority = "B"))
            resetPersister.enqueue(ReceivedSnapshot(stale, receipt), clearAlerts = false, immediate = false)
            resetPersister.clearPending()
            resetPersister.flushNow()
            assertEquals(1, resetWrites.size)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun diagnosticsUpdatesMemoryImmediatelyAndCoalescesDiskWrites() = runBlocking {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
        try {
            val prefs = InMemorySharedPreferences()
            val diagnostics = Diagnostics(prefs, scope = scope, debounceMs = 150L, ioDispatcher = Dispatchers.IO)
            repeat(15) { idx -> diagnostics.record("事件 #$idx") }

            // Memory StateFlow reflects all 15 entries immediately in newest-first order.
            assertEquals(15, diagnostics.records.value.size)
            assertTrue(diagnostics.records.value.first().endsWith("事件 #14"))
            assertTrue(diagnostics.records.value.last().endsWith("事件 #0"))
            // Disk write has not fired 15 separate times.
            assertTrue(prefs.applyCount.get() <= 1)

            // Wait for coalesced write window.
            withTimeout(2_000L) {
                while (prefs.applyCount.get() == 0) delay(20L)
            }
            delay(60L)
            assertEquals(1, prefs.applyCount.get())
            val savedLines = prefs.getString("diagnostics", "").orEmpty().lines()
            assertEquals(15, savedLines.size)
            assertTrue(savedLines.first().endsWith("事件 #14"))

            // Explicit flush writes right away without waiting for debounce.
            diagnostics.record("停止前最后一条")
            diagnostics.flushNow()
            assertEquals(2, prefs.applyCount.get())
            assertTrue(prefs.getString("diagnostics", "").orEmpty().lines().first().endsWith("停止前最后一条"))
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun statusNotificationDeduplicatorSkipsIdenticalRenderSignaturesAndReactsToChanges() {
        val dedup = StatusNotificationDeduplicator()
        val zone = ZoneId.of("Asia/Shanghai")
        val today = LocalDate.of(2026, 12, 5)
        val base = sampleRunning.copy(
            snapshotVersion = 10,
            dataAsOf = "2026-12-05T02:10:05Z",
            macLastSeenAt = "2026-12-05T02:10:08Z",
        )
        // Only snapshotVersion, sub-minute seconds, and activityDetail changed -> notification content is identical.
        val cosmetic = base.copy(
            snapshotVersion = 11,
            dataAsOf = "2026-12-05T02:10:45Z",
            macLastSeenAt = "2026-12-05T02:10:50Z",
            runs = base.runs.mapIndexed { idx, run ->
                if (idx == 0) run.copy(activity = ActivityKind.READING, activityDetail = "读取 SnapshotStore.kt") else run
            },
        )
        val content1 = buildStatusNotificationContent(base, TransportState.CONNECTED, false, zone, today)
        val content2 = buildStatusNotificationContent(cosmetic, TransportState.CONNECTED, false, zone, today)
        assertEquals(content1, content2)

        val sig1 = StatusRenderSignature(content1, chipText = "运行 2", requestPromotion = true, ongoing = true, canPostPromoted = true)
        val sig2 = StatusRenderSignature(content2, chipText = "运行 2", requestPromotion = true, ongoing = true, canPostPromoted = true)
        assertFalse(dedup.isUnchanged(MonitorNotificationManager.STATUS_ID, sig1))
        dedup.recordPosted(MonitorNotificationManager.STATUS_ID, sig1)
        assertTrue(dedup.isUnchanged(MonitorNotificationManager.STATUS_ID, sig2))

        // Chip rotation, promotion flag, permission change, or invalidation forces re-publish.
        assertFalse(dedup.isUnchanged(MonitorNotificationManager.STATUS_ID, sig1.copy(chipText = "待批 1")))
        assertFalse(dedup.isUnchanged(MonitorNotificationManager.STATUS_ID, sig1.copy(requestPromotion = false, chipText = null)))
        assertFalse(dedup.isUnchanged(MonitorNotificationManager.STATUS_ID, sig1.copy(canPostPromoted = false)))
        dedup.invalidate(MonitorNotificationManager.STATUS_ID)
        assertFalse(dedup.isUnchanged(MonitorNotificationManager.STATUS_ID, sig1))
    }

    @Test
    fun cachedTickerPowerAvoidsRepeatedSystemReadsWhileListeningAndUpdatesOnCallbacks() {
        var interactiveState = true
        var powerSaveState = false
        var animatorDisabledState = false
        var lowEffectState = false
        val interactiveReads = AtomicInteger(0)
        val powerSaveReads = AtomicInteger(0)
        val animatorReads = AtomicInteger(0)

        lateinit var fireInteractive: (Boolean) -> Unit
        lateinit var firePowerSave: (Boolean) -> Unit
        lateinit var fireAnimator: () -> Unit
        lateinit var fireEffect: () -> Unit
        var unsubscribed = false

        val power = CachedTickerPower(
            readInteractive = { interactiveReads.incrementAndGet(); interactiveState },
            readPowerSave = { powerSaveReads.incrementAndGet(); powerSaveState },
            readAnimatorDisabled = { animatorReads.incrementAndGet(); animatorDisabledState },
            isLowEffect = { lowEffectState },
            subscribe = { onInt, onSave, onAnim, onEff ->
                fireInteractive = onInt
                firePowerSave = onSave
                fireAnimator = onAnim
                fireEffect = onEff
                { unsubscribed = true }
            },
        )

        var changes = 0
        val cancel = power.listen { changes++ }
        assertEquals(1, interactiveReads.get())
        assertEquals(1, powerSaveReads.get())
        assertEquals(1, animatorReads.get())

        repeat(50) {
            assertTrue(power.interactive)
            assertFalse(power.powerSave)
            assertFalse(power.reduceMotion)
        }
        // Zero additional system IPC reads during hot renders.
        assertEquals(1, interactiveReads.get())
        assertEquals(1, powerSaveReads.get())
        assertEquals(1, animatorReads.get())

        fireInteractive(false)
        assertFalse(power.interactive)
        assertEquals(1, changes)

        firePowerSave(true)
        assertTrue(power.powerSave)
        assertEquals(2, changes)

        animatorDisabledState = true
        fireAnimator()
        assertTrue(power.reduceMotion)
        assertEquals(2, animatorReads.get())
        assertEquals(3, changes)

        animatorDisabledState = false
        fireAnimator()
        assertFalse(power.reduceMotion)
        lowEffectState = true
        fireEffect()
        assertTrue(power.reduceMotion)
        assertEquals(5, changes)

        cancel()
        assertTrue(unsubscribed)
        // After unsubscribing, reads fall back to live getters.
        interactiveState = true
        assertTrue(power.interactive)
        assertEquals(2, interactiveReads.get())
    }

    @Test
    fun widgetProjectionDeduplicatesNonVisibleUpdatesAndUrgentChangesBypassDebounce() = runBlocking {
        val zone = ZoneId.of("Asia/Shanghai")
        val today = LocalDate.of(2026, 12, 5)
        val base = sampleRunning.copy(
            snapshotVersion = 1,
            dataAsOf = "2026-12-05T02:10:05Z",
            macLastSeenAt = "2026-12-05T02:10:05Z",
        )
        val nonVisibleChange = base.copy(
            snapshotVersion = 2,
            dataAsOf = "2026-12-05T02:10:42Z",
            macLastSeenAt = "2026-12-05T02:10:48Z",
            runs = base.runs.mapIndexed { idx, run ->
                if (idx == 0) run.copy(activity = ActivityKind.EDITING, activityDetail = "修改 WireProtocol.kt") else run
            },
        )
        val projBase = buildWidgetProjection(base, TransportState.CONNECTED, zone, today)
        val projCosmetic = buildWidgetProjection(nonVisibleChange, TransportState.CONNECTED, zone, today)
        assertEquals(projBase, projCosmetic)

        val projDisconnected = buildWidgetProjection(base, TransportState.DISCONNECTED, zone, today)
        assertNotEquals(projBase, projDisconnected)
        assertTrue(shouldFlushWidgetImmediately(projBase, projDisconnected))

        val projPending = buildWidgetProjection(sampleMixed, TransportState.CONNECTED, zone, today)
        assertTrue(shouldFlushWidgetImmediately(projBase, projPending))

        val projOrdinaryNextMinute = buildWidgetProjection(
            base.copy(dataAsOf = "2026-12-05T02:11:05Z", macLastSeenAt = "2026-12-05T02:11:05Z"),
            TransportState.CONNECTED, zone, today,
        )
        assertFalse(shouldFlushWidgetImmediately(projBase, projOrdinaryNextMinute))

        // Verify coalesceWidgetUpdates: ordinary burst coalesces while urgent state bypasses debounce immediately.
        val input = Channel<WidgetDisplayProjection>(Channel.UNLIMITED)
        val emitted = CopyOnWriteArrayList<Pair<Long, WidgetDisplayProjection>>()
        val collector = launch {
            input.consumeAsFlow()
                .distinctUntilChangedBy { it }
                .coalesceWidgetUpdates(debounceMs = 180L, isUrgent = ::shouldFlushWidgetImmediately)
                .collect { emitted.add(System.nanoTime() to it) }
        }
        // First projection flushes immediately.
        input.send(projBase)
        withTimeout(1_000L) { while (emitted.size < 1) delay(10L) }

        // Duplicate projection is dropped.
        input.send(projCosmetic)
        // Ordinary minute change waits for debounce window.
        val ordinarySentAt = System.nanoTime()
        input.send(projOrdinaryNextMinute)
        delay(50L)
        assertEquals(1, emitted.size)

        // Urgent pending arrival bypasses the remaining debounce window immediately.
        val urgentSentAt = System.nanoTime()
        input.send(projPending)
        withTimeout(1_000L) { while (emitted.size < 2) delay(10L) }
        val urgentDelayMs = (emitted[1].first - urgentSentAt) / 1_000_000L
        assertEquals(projPending, emitted[1].second)
        assertTrue("Urgent update should flush immediately, took ${urgentDelayMs}ms (ordinary elapsed=${(emitted[1].first - ordinarySentAt) / 1_000_000L}ms)",
            urgentDelayMs < 120L)

        input.close()
        collector.join()
    }

    @Test
    fun syncCoordinatorReportsUncoveredHistoryOnlyWhenSnapshotCursorExceedsHistoryCursor() = runBlocking {
        val store = SnapshotStore()
        val sync = SyncCoordinator(store, {}, {}, {}, { true })
        assertFalse(sync.hasUncoveredHistory())

        sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(1, 5)) }) {
            WireProtocol.page(Raw.page(1..5, 5))
        }
        sync.frame(WireProtocol.frame(Raw.replay(IntRange.EMPTY, 5)))
        sync.frame(WireProtocol.frame(Raw.frame("snapshot", 2, 5)))
        assertFalse(sync.hasUncoveredHistory())

        // Snapshot version advances without advancing cursor_seq (e.g. heartbeat / health change) -> no uncovered history.
        sync.frame(WireProtocol.frame(Raw.frame("snapshot_update", 3, 5)))
        assertFalse(sync.hasUncoveredHistory())

        // Cursor advances -> uncovered history becomes true until history page catches up.
        sync.frame(WireProtocol.frame(Raw.frame("snapshot_update", 4, 6)))
        assertTrue(sync.hasUncoveredHistory())

        sync.refreshHistory { WireProtocol.page(Raw.page(6..6, 6)) }
        assertFalse(sync.hasUncoveredHistory())
    }

    @Test
    fun displayMapperFormatterCacheAndPairingLabelWhitespaceNormalizationPreserveBehavior() {
        val instant = Instant.parse("2026-12-05T04:00:00Z")
        val shanghai = ZoneId.of("Asia/Shanghai")
        val utc = ZoneId.of("UTC")
        assertTrue(DisplayMapper.time(instant, shanghai).startsWith("2026-12-05 12:00:00"))
        assertTrue(DisplayMapper.time(instant, utc).startsWith("2026-12-05 04:00:00"))
        assertEquals("12-05 12:00:00", DisplayMapper.compactTime("2026-12-05T04:00:00Z", shanghai))
        assertEquals("12-05 04:00:00", DisplayMapper.compactTime("2026-12-05T04:00:00Z", utc))
        // Repeated default-zone formatting stays stable across calls.
        val firstDefault = DisplayMapper.time(instant)
        val secondDefault = DisplayMapper.time(instant)
        assertEquals(firstDefault, secondDefault)

        val parsed = PairingUriParser.parse(
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=viewer_token_12345&label=%EF%BB%BFMac%20%20%20Studio%20%20Pro",
            allowDebugLoopback = false,
        )
        assertTrue(parsed is PairingParseResult.Success)
        assertEquals("Mac Studio Pro", (parsed as PairingParseResult.Success).draft.label)
    }

    @Test
    fun statusSessionGuardBlocksStaleAndPostTeardownPublishes() {
        val guard = StatusSessionGuard()
        val first = guard.begin()
        var publishCalls = 0
        var endCallbacks = 0

        assertEquals("ok", guard.runIfActive(first, "skipped") { publishCalls++; "ok" })
        assertEquals(1, publishCalls)
        assertTrue(guard.end(first) { endCallbacks++ })
        assertEquals(1, endCallbacks)
        // Ended session cannot publish again or trigger teardown twice.
        assertEquals("skipped", guard.runIfActive(first, "skipped") { publishCalls++; "ok" })
        assertFalse(guard.end(first) { endCallbacks++ })
        assertEquals(1, publishCalls)

        val second = guard.begin()
        // Stale generation never interferes with the new active session.
        assertEquals("skipped", guard.runIfActive(first, "skipped") { publishCalls++; "ok" })
        assertFalse(guard.end(first) { endCallbacks++ })
        assertEquals("ok", guard.runIfActive(second, "skipped") { publishCalls++; "ok" })
        assertEquals("ok", guard.runIfActive(null, "skipped") { publishCalls++; "ok" })
        assertEquals(3, publishCalls)
        assertEquals(1, endCallbacks)
    }

    private class InMemorySharedPreferences : SharedPreferences {
        private val data = mutableMapOf<String, Any?>()
        val applyCount = AtomicInteger(0)

        @Synchronized
        override fun getAll(): MutableMap<String, *> = HashMap(data)

        @Synchronized
        override fun getString(key: String?, defValue: String?): String? =
            (data[key] as? String) ?: defValue

        @Synchronized
        override fun getStringSet(key: String?, defValues: MutableSet<String>?): MutableSet<String>? {
            @Suppress("UNCHECKED_CAST")
            val found = data[key] as? Set<String>
            return found?.toMutableSet() ?: defValues
        }

        @Synchronized override fun getInt(key: String?, defValue: Int): Int = (data[key] as? Int) ?: defValue
        @Synchronized override fun getLong(key: String?, defValue: Long): Long = (data[key] as? Long) ?: defValue
        @Synchronized override fun getFloat(key: String?, defValue: Float): Float = (data[key] as? Float) ?: defValue
        @Synchronized override fun getBoolean(key: String?, defValue: Boolean): Boolean = (data[key] as? Boolean) ?: defValue
        @Synchronized override fun contains(key: String?): Boolean = data.containsKey(key)
        override fun registerOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit
        override fun unregisterOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) = Unit

        override fun edit(): SharedPreferences.Editor = object : SharedPreferences.Editor {
            private val pending = mutableMapOf<String, Any?>()
            private val removals = mutableSetOf<String>()
            private var clearAll = false

            override fun putString(key: String?, value: String?): SharedPreferences.Editor = apply {
                if (key != null) pending[key] = value
            }
            override fun putStringSet(key: String?, values: MutableSet<String>?): SharedPreferences.Editor = apply {
                if (key != null) pending[key] = values?.toSet()
            }
            override fun putInt(key: String?, value: Int): SharedPreferences.Editor = apply {
                if (key != null) pending[key] = value
            }
            override fun putLong(key: String?, value: Long): SharedPreferences.Editor = apply {
                if (key != null) pending[key] = value
            }
            override fun putFloat(key: String?, value: Float): SharedPreferences.Editor = apply {
                if (key != null) pending[key] = value
            }
            override fun putBoolean(key: String?, value: Boolean): SharedPreferences.Editor = apply {
                if (key != null) pending[key] = value
            }
            override fun remove(key: String?): SharedPreferences.Editor = apply {
                if (key != null) removals.add(key)
            }
            override fun clear(): SharedPreferences.Editor = apply { clearAll = true }

            override fun commit(): Boolean {
                apply()
                return true
            }

            override fun apply() {
                synchronized(this@InMemorySharedPreferences) {
                    if (clearAll) data.clear()
                    removals.forEach(data::remove)
                    data.putAll(pending)
                }
                applyCount.incrementAndGet()
            }
        }
    }
}
