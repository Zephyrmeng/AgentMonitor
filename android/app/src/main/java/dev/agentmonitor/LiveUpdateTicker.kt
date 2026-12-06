package dev.agentmonitor

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.database.ContentObserver
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

internal interface TickerPower {
    val interactive: Boolean
    val powerSave: Boolean
    val reduceMotion: Boolean get() = false
    fun listen(onChange: () -> Unit): () -> Unit
}

internal class CachedTickerPower(
    private val readInteractive: () -> Boolean,
    private val readPowerSave: () -> Boolean,
    private val readAnimatorDisabled: () -> Boolean,
    private val isLowEffect: () -> Boolean,
    private val subscribe: (
        onInteractive: (Boolean) -> Unit,
        onPowerSave: (Boolean) -> Unit,
        onAnimatorChanged: () -> Unit,
        onEffectChanged: () -> Unit,
    ) -> (() -> Unit),
) : TickerPower {
    @Volatile
    private var listening = false
    @Volatile
    private var cachedInteractive = false
    @Volatile
    private var cachedPowerSave = false
    @Volatile
    private var cachedAnimatorDisabled = false

    override val interactive: Boolean
        get() = if (listening) cachedInteractive else readInteractive().also { cachedInteractive = it }

    override val powerSave: Boolean
        get() = if (listening) cachedPowerSave else readPowerSave().also { cachedPowerSave = it }

    override val reduceMotion: Boolean
        get() {
            if (isLowEffect()) return true
            return if (listening) cachedAnimatorDisabled
            else readAnimatorDisabled().also { cachedAnimatorDisabled = it }
        }

    override fun listen(onChange: () -> Unit): () -> Unit {
        val unsubscribe = subscribe(
            { next ->
                cachedInteractive = next
                onChange()
            },
            { next ->
                cachedPowerSave = next
                onChange()
            },
            {
                cachedAnimatorDisabled = readAnimatorDisabled()
                onChange()
            },
            {
                onChange()
            },
        )
        // Refresh after registration so events arriving between read and subscribe are never lost.
        cachedInteractive = readInteractive()
        cachedPowerSave = readPowerSave()
        cachedAnimatorDisabled = readAnimatorDisabled()
        listening = true
        return {
            listening = false
            unsubscribe()
        }
    }
}

private class AndroidTickerPower(
    private val context: Context,
    private val scope: CoroutineScope,
    private val effectMode: StateFlow<EffectMode>,
) : TickerPower {
    private val power = requireNotNull(context.getSystemService(PowerManager::class.java))
    private val delegate = CachedTickerPower(
        readInteractive = { power.isInteractive },
        readPowerSave = { power.isPowerSaveMode },
        readAnimatorDisabled = {
            Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) <= 0f
        },
        isLowEffect = { effectMode.value == EffectMode.LOW_EFFECT },
        subscribe = { onInteractive, onPowerSave, onAnimatorChanged, onEffectChanged ->
            val receiver = object : BroadcastReceiver() {
                override fun onReceive(context: Context, intent: Intent) {
                    when (intent.action) {
                        Intent.ACTION_SCREEN_ON -> scope.launch { onInteractive(true) }
                        Intent.ACTION_SCREEN_OFF -> scope.launch { onInteractive(false) }
                        PowerManager.ACTION_POWER_SAVE_MODE_CHANGED -> {
                            val saving = power.isPowerSaveMode
                            scope.launch { onPowerSave(saving) }
                        }
                    }
                }
            }
            context.registerReceiver(receiver, IntentFilter().apply {
                addAction(Intent.ACTION_SCREEN_ON)
                addAction(Intent.ACTION_SCREEN_OFF)
                addAction(PowerManager.ACTION_POWER_SAVE_MODE_CHANGED)
            }, Context.RECEIVER_NOT_EXPORTED)
            val observer = object : ContentObserver(Handler(Looper.getMainLooper())) {
                override fun onChange(selfChange: Boolean) {
                    scope.launch { onAnimatorChanged() }
                }
            }
            context.contentResolver.registerContentObserver(
                Settings.Global.getUriFor(Settings.Global.ANIMATOR_DURATION_SCALE), false, observer,
            )
            val preferences = scope.launch(start = CoroutineStart.UNDISPATCHED) {
                effectMode.map { it == EffectMode.LOW_EFFECT }.distinctUntilChanged().drop(1)
                    .collect { onEffectChanged() }
            }
            val unregister: () -> Unit = {
                preferences.cancel()
                context.contentResolver.unregisterContentObserver(observer)
                context.unregisterReceiver(receiver)
            }
            unregister
        },
    )

    override val interactive: Boolean get() = delegate.interactive
    override val powerSave: Boolean get() = delegate.powerSave
    override val reduceMotion: Boolean get() = delegate.reduceMotion
    override fun listen(onChange: () -> Unit): () -> Unit = delegate.listen(onChange)
}

/** Single-owner ticker guarded by reentrant synchronization for safe cross-thread close(). */
internal class LiveUpdateTicker(
    private val power: TickerPower,
    private val diagnostics: () -> LiveUpdateDiagnostics,
    private val schedule: (Long, () -> Unit) -> (() -> Unit),
) {
    constructor(
        context: Context, scope: CoroutineScope, notices: MonitorNotificationManager, effectMode: StateFlow<EffectMode>,
    ) : this(
        AndroidTickerPower(context, scope, effectMode), { notices.liveUpdateDiagnostics.value }, { millis, tick ->
            val job = scope.launch {
                kotlinx.coroutines.delay(millis)
                tick()
            }
            val cancel: () -> Unit = { job.cancel() }
            cancel
        },
    )

    private var config = LiveUpdateConfig()
    private var chips = emptyList<String>()
    private var categories = emptyList<String>()
    private var post: ((String) -> Boolean)? = null
    private var cancelTimer: (() -> Unit)? = null
    private var unsubscribe: (() -> Unit)? = null
    private var index = 0
    private var disposed = false

    @Synchronized
    fun update(
        nextConfig: LiveUpdateConfig, nextChips: List<String>, publish: (String) -> Boolean,
    ): Boolean {
        if (disposed) return false
        val nextCategories = liveUpdateChipCategories(nextChips)
        if (categories != nextCategories || config != nextConfig) stopTimer()
        config = nextConfig
        chips = nextChips
        categories = nextCategories
        post = publish
        return render()
    }

    @Synchronized
    private fun render(): Boolean {
        if (disposed) return false
        val publish = post ?: return false
        val interactive = power.interactive
        val powerSave = power.powerSave
        val reduceMotion = power.reduceMotion
        if (index != 0 && !diagnostics().canPostPromoted) stopTimer()
        val posted = publish(selectChipText(chips, index, interactive && !reduceMotion, powerSave))
        val eligible = diagnostics().run { posted && requestedPromotion && canPostPromoted && hasPromotableCharacteristics }
        val rotatable = shouldRunRotationTicker(config.trigger, config.mode, chips, eligible, true, false)
        if (rotatable && unsubscribe == null) {
            unsubscribe = power.listen { render() }
        } else if (!rotatable) {
            unsubscribe?.invoke()
            unsubscribe = null
        }
        if (!shouldRunRotationTicker(config.trigger, config.mode, chips, eligible, interactive, powerSave, reduceMotion)) {
            if (cancelTimer != null || index != 0) stopTimer()
        } else if (cancelTimer == null) {
            cancelTimer = schedule(config.rotateInterval.intervalMs) {
                onTimerTick()
            }
        }
        return posted
    }

    @Synchronized
    private fun onTimerTick() {
        cancelTimer = null
        if (disposed || post == null || chips.isEmpty()) return
        index = (index + 1) % chips.size
        render()
    }

    private fun stopTimer() {
        cancelTimer?.invoke()
        cancelTimer = null
        index = 0
    }

    @Synchronized
    fun close() {
        stopTimer()
        unsubscribe?.invoke()
        unsubscribe = null
        post = null
    }

    /** Permanently terminates this ticker so in-flight background callers cannot re-register listeners. */
    @Synchronized
    fun dispose() {
        disposed = true
        close()
    }
}
