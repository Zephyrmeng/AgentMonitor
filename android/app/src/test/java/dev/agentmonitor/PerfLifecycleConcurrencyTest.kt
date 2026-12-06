package dev.agentmonitor

import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PerfLifecycleConcurrencyTest {

    @Test
    fun liveUpdateTickerDisposePermanentlyBlocksUpdatesListenersAndTicks() {
        var listenCount = 0
        var unlistenCount = 0
        var lastPowerChange: (() -> Unit)? = null
        val power = object : TickerPower {
            override val interactive = true
            override val powerSave = false
            override val reduceMotion = false
            override fun listen(onChange: () -> Unit): () -> Unit {
                listenCount++
                lastPowerChange = onChange
                return { unlistenCount++ }
            }
        }
        val scheduledTicks = mutableListOf<() -> Unit>()
        var timerCancelled = 0
        val diagnostics = LiveUpdateDiagnostics(
            apiSupported = true,
            canPostPromoted = true,
            hasPromotableCharacteristics = true,
            requestedPromotion = true,
        )
        val ticker = LiveUpdateTicker(power, { diagnostics }) { _, tick ->
            scheduledTicks += tick
            { timerCancelled++ }
        }
        val config = LiveUpdateConfig(
            trigger = LiveUpdateTrigger.ALWAYS,
            mode = LiveUpdateTextMode.ROTATE_SUMMARY,
            rotateInterval = LiveUpdateRotateInterval.FIVE_SECONDS,
        )
        val chips = listOf("2 待审批", "1 运行中")
        val published = mutableListOf<String>()

        assertTrue(ticker.update(config, chips) { published += it; true })
        assertEquals(1, published.size)
        assertEquals(1, listenCount)
        assertEquals(0, unlistenCount)

        // Recoverable close() tears down listeners and timer, and allows a later update() to resume.
        ticker.close()
        assertEquals(1, unlistenCount)
        assertEquals(1, timerCancelled)

        assertTrue(ticker.update(config, chips) { published += it; true })
        assertEquals(2, published.size)
        assertEquals(2, listenCount)
        val capturedTick = scheduledTicks.last()
        val capturedPowerChange = requireNotNull(lastPowerChange)

        // Permanent dispose() unsubscribes and blocks all subsequent update/tick/power callbacks.
        ticker.dispose()
        assertEquals(2, unlistenCount)
        assertEquals(2, timerCancelled)

        assertFalse(ticker.update(config, chips) { published += it; true })
        capturedTick()
        capturedPowerChange()
        assertEquals(2, published.size)
        assertEquals(2, listenCount)
    }

    @Test
    fun statusSessionGuardSerializesInFlightPublishAgainstTeardown() {
        val guard = StatusSessionGuard()
        val session = guard.begin()
        val publishEntered = CountDownLatch(1)
        val allowPublishFinish = CountDownLatch(1)
        val teardownFinished = CountDownLatch(1)
        val notificationVisible = AtomicBoolean(false)
        val teardownRan = AtomicBoolean(false)

        val publisher = Thread {
            guard.runIfActive(session, false) {
                publishEntered.countDown()
                assertTrue(allowPublishFinish.await(3, TimeUnit.SECONDS))
                notificationVisible.set(true)
                true
            }
        }
        val destroyer = Thread {
            assertTrue(publishEntered.await(3, TimeUnit.SECONDS))
            guard.end(session) {
                notificationVisible.set(false)
                teardownRan.set(true)
            }
            teardownFinished.countDown()
        }

        publisher.start()
        destroyer.start()
        assertTrue(publishEntered.await(3, TimeUnit.SECONDS))
        // While publish holds the guard lock, teardown must wait rather than racing ahead.
        assertFalse(teardownFinished.await(60, TimeUnit.MILLISECONDS))
        allowPublishFinish.countDown()

        publisher.join(3_000L)
        destroyer.join(3_000L)
        assertTrue(teardownRan.get())
        assertFalse(notificationVisible.get())
        // Any late publish after teardown is rejected and leaves notification cleared.
        assertFalse(guard.runIfActive(session, false) {
            notificationVisible.set(true)
            true
        })
        assertFalse(notificationVisible.get())
    }

    @Test
    fun asyncGenerationGuardedCancelPreventsAbBaDeadlockAndStaleCancellation() {
        val runtimeLock = Any()
        val sampleExecutor = Executors.newSingleThreadExecutor()
        val callerExecutor = Executors.newSingleThreadExecutor()
        val powerCallback = AtomicReference<(() -> Unit)?>(null)
        val power = object : TickerPower {
            override val interactive = true
            override val powerSave = false
            override val reduceMotion = false
            override fun listen(onChange: () -> Unit): () -> Unit {
                powerCallback.set(onChange)
                return { powerCallback.set(null) }
            }
        }
        val diagnostics = LiveUpdateDiagnostics(
            apiSupported = true,
            canPostPromoted = true,
            hasPromotableCharacteristics = true,
            requestedPromotion = true,
        )
        val ticker = LiveUpdateTicker(power, { diagnostics }) { _, tick ->
            val cancelled = AtomicBoolean(false)
            sampleExecutor.execute { if (!cancelled.get()) tick() }
            val cancel: () -> Unit = { cancelled.set(true) }
            cancel
        }
        val config = LiveUpdateConfig(
            trigger = LiveUpdateTrigger.ALWAYS,
            mode = LiveUpdateTextMode.ROTATE_SUMMARY,
            rotateInterval = LiveUpdateRotateInterval.FIVE_SECONDS,
        )
        val chips = listOf("2 待审批", "1 运行中")
        var currentGeneration = 0L
        var ongoing = false
        val staleSkips = AtomicInteger(0)

        fun cancelLocked() {
            synchronized(runtimeLock) {
                ongoing = false
                ticker.close()
            }
        }

        fun cancelIfCurrent(generation: Long) {
            synchronized(runtimeLock) {
                if (ongoing && currentGeneration == generation) {
                    cancelLocked()
                } else {
                    staleSkips.incrementAndGet()
                }
            }
        }

        fun sendSampleLocked(subsequentFail: Boolean): Long = synchronized(runtimeLock) {
            val generation = ++currentGeneration
            ongoing = true
            val initial = AtomicBoolean(true)
            val postedNow = ticker.update(config, chips) {
                val isInitial = initial.getAndSet(false)
                val posted = isInitial || !subsequentFail
                if (!posted && !isInitial) {
                    sampleExecutor.execute { cancelIfCurrent(generation) }
                }
                posted
            }
            if (!postedNow) cancelLocked()
            generation
        }

        try {
            val completed = CountDownLatch(1)
            val worker = callerExecutor.submit {
                repeat(120) { iteration ->
                    sendSampleLocked(subsequentFail = true)
                    // Trigger power callback concurrently on sampleExecutor while caller churns send/cancel.
                    powerCallback.get()?.let { cb -> sampleExecutor.execute(cb) }
                    if (iteration % 3 == 0) cancelLocked()
                }
                // Final generation stays healthy; any queued stale cancellation from earlier generations must not clear it.
                val finalGen = sendSampleLocked(subsequentFail = false)
                val drained = CountDownLatch(1)
                sampleExecutor.execute { drained.countDown() }
                assertTrue(drained.await(3, TimeUnit.SECONDS))
                synchronized(runtimeLock) {
                    assertEquals(finalGen, currentGeneration)
                    assertTrue(ongoing)
                }
                completed.countDown()
            }
            assertTrue("Concurrent sample ticker cancellation deadlocked", completed.await(5, TimeUnit.SECONDS))
            worker.get(1, TimeUnit.SECONDS)
            assertTrue(staleSkips.get() >= 0)
        } finally {
            ticker.dispose()
            sampleExecutor.shutdownNow()
            callerExecutor.shutdownNow()
        }
    }
}
