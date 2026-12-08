package dev.agentmonitor

import android.app.Application
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

/**
 * Sample-status notification shell for [MonitorRuntime]. Owns the live-update ticker, the
 * dismissal broadcast receiver and the sample generation counter, so MonitorRuntime keeps only
 * the public entry points and hands a fully projected sample snapshot to [publish].
 */
internal class MonitorSampleStatusHost(
    private val app: Application,
    private val scope: CoroutineScope,
    private val notices: MonitorNotificationManager,
    private val effectMode: () -> StateFlow<EffectMode>,
    private val onCancelIfCurrent: (Long) -> Unit,
    private val onDismiss: (BroadcastReceiver, Long) -> Unit,
) {
    @Volatile private var tickerInitialized = false
    private val ticker by lazy {
        tickerInitialized = true
        LiveUpdateTicker(app, scope, notices, effectMode())
    }
    @Volatile private var receiver: BroadcastReceiver? = null
    @Volatile var generation = 0L
        private set

    val ongoing: Boolean get() = receiver != null

    fun cancelStale() { if (generation == 0L) notices.cancelSampleStatus() }

    fun generationIfOngoing(): Long? = if (ongoing) generation else null

    fun isInstalledReceiver(candidate: BroadcastReceiver): Boolean = candidate === receiver

    fun publish(
        snapshot: MonitorSnapshot,
        transport: TransportState,
        config: LiveUpdateConfig,
        chips: List<String>,
        ongoing: Boolean,
    ): Boolean {
        val current = ++generation
        if (!ongoing) {
            stopTicker()
            return notices.publishSampleStatus(
                snapshot, transport, liveUpdateConfig = config, generation = current, precomputedChips = chips,
            )
        }
        observeDismissal()
        val initialCall = AtomicBoolean(true)
        val postedNow = ticker.update(config, chips) { chip ->
            val isInitial = initialCall.getAndSet(false)
            // A user-dismissed sample must stay dismissed on later ticks or power broadcasts.
            val mayPost = isInitial || notices.samplePosted()
            val posted = mayPost && notices.publishSampleStatus(
                snapshot, transport, true, config, chip, current, precomputedChips = chips,
            )
            // Never acquire the MonitorRuntime lock synchronously inside the ticker's lock.
            if (!posted && !isInitial) scope.launch { onCancelIfCurrent(current) }
            posted
        }
        if (!postedNow) cancel()
        return postedNow
    }

    fun cancel() {
        stopTicker()
        notices.cancelSampleStatus()
    }

    private fun observeDismissal() {
        if (ongoing) return
        val created = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                if (intent.action == MonitorNotificationManager.ACTION_DISMISS_SAMPLE_STATUS) {
                    onDismiss(this, intent.getLongExtra(MonitorNotificationManager.EXTRA_SAMPLE_GENERATION, -1L))
                }
            }
        }
        app.registerReceiver(
            created, IntentFilter(MonitorNotificationManager.ACTION_DISMISS_SAMPLE_STATUS), Context.RECEIVER_NOT_EXPORTED,
        )
        receiver = created
    }

    private fun stopTicker() {
        if (tickerInitialized) ticker.close()
        receiver?.let(app::unregisterReceiver)
        receiver = null
    }
}
