package dev.agentmonitor

import android.app.Application
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.SharedPreferences
import android.os.Build
import android.os.Process
import androidx.glance.appwidget.GlanceAppWidgetManager
import java.time.Duration
import java.time.Instant
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

internal data class RelayConfig(val origin: HttpUrl, val viewerToken: String) {
    companion object {
        fun parse(url: String, token: String): RelayConfig? {
            val origin = url.trim().toHttpUrlOrNull() ?: return null
            val debugLoopback = BuildConfig.DEBUG && origin.scheme == "http" &&
                origin.host == "127.0.0.1"
            val isCollectorWriteToken = token.startsWith("amc_", ignoreCase = true) ||
                token.startsWith("amc1-", ignoreCase = true)
            if ((!origin.isHttps && !debugLoopback) || origin.encodedPath != "/" ||
                origin.query != null || origin.fragment != null || origin.username.isNotEmpty() ||
                origin.password.isNotEmpty() || token.isEmpty() || isCollectorWriteToken ||
                token.any { it.code !in 33..126 }
            ) return null
            return RelayConfig(origin, token)
        }
    }
}

class MonitorApplication : Application() {
    internal lateinit var monitor: MonitorRuntime
        private set

    override fun onCreate() {
        super.onCreate()
        monitor = MonitorRuntime(this)
    }
}

internal val Context.monitor: MonitorRuntime
    get() = (applicationContext as MonitorApplication).monitor

internal fun shouldHandleSampleDismiss(receivedGeneration: Long, currentGeneration: Long): Boolean =
    receivedGeneration == currentGeneration

@OptIn(ExperimentalCoroutinesApi::class)
internal class MonitorRuntime(private val app: Application) {
    private val preferences = app.getSharedPreferences("monitor", Context.MODE_PRIVATE)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val sampleScope = CoroutineScope(SupervisorJob() + Dispatchers.IO.limitedParallelism(1))
    private val prefsWriteLock = Any()
    private val alertIdsLock = Any()
    val notices by lazy { MonitorNotificationManager(app) }
    private val widgetRefresh = Mutex()
    @Volatile
    private var sampleTickerInitialized = false
    private val sampleTicker by lazy {
        sampleTickerInitialized = true
        LiveUpdateTicker(app, sampleScope, notices, appearance.effectiveEffectMode)
    }
    @Volatile
    private var sampleDismissReceiver: BroadcastReceiver? = null
    @Volatile
    private var sampleGeneration = 0L
    private val ongoingSample get() = sampleDismissReceiver != null

    private fun observeSampleDismissal() {
        if (ongoingSample) return
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                if (intent.action == MonitorNotificationManager.ACTION_DISMISS_SAMPLE_STATUS) {
                    cancelSampleStatusOnDismiss(
                        this,
                        intent.getLongExtra(MonitorNotificationManager.EXTRA_SAMPLE_GENERATION, -1L),
                    )
                }
            }
        }
        app.registerReceiver(receiver, IntentFilter(MonitorNotificationManager.ACTION_DISMISS_SAMPLE_STATUS),
            Context.RECEIVER_NOT_EXPORTED)
        sampleDismissReceiver = receiver
    }

    @Synchronized
    private fun cancelSampleStatusOnDismiss(receiver: BroadcastReceiver, receivedGeneration: Long) {
        if (receiver === sampleDismissReceiver && shouldHandleSampleDismiss(receivedGeneration, sampleGeneration)) {
            cancelSampleStatus()
        }
    }

    private fun stopSampleTicker() {
        if (sampleTickerInitialized) sampleTicker.close()
        sampleDismissReceiver?.let(app::unregisterReceiver)
        sampleDismissReceiver = null
    }

    val liveUpdateDiagnostics get() = notices.liveUpdateDiagnostics
    val appearance: AppearanceController = AppearanceController(
        AppearancePreferences(preferences),
        refreshWidget = { scope.launch { refreshWidget() } },
        cancelSampleStatus = ::cancelSampleStatus,
        refreshStatusNotification = ::onLiveUpdatePreferencesChanged,
    )
    private fun currentLiveConfig() = LiveUpdateConfig(
        trigger = appearance.liveUpdateTrigger.value,
        mode = appearance.liveUpdateTextMode.value,
        rotateInterval = appearance.liveUpdateRotateInterval.value,
    )
    private val session = LiveUpdateSession(currentLiveConfig())
    val liveUpdateConfig = session.config
    val liveUpdateSessionState = session.sessionState

    fun dismissLiveUpdate() = session.dismiss()

    private fun onLiveUpdatePreferencesChanged(triggerSelected: Boolean) {
        session.applyPreferences(currentLiveConfig(), resetDismissal = triggerSelected)
        // Controller setters hold the appearance lock. Post platform work off the lock.
        sampleScope.launch { refreshOngoingSample() }
    }

    private val blurObservations = mutableMapOf<Any, Boolean>()
    private val blurValue = MutableStateFlow<Boolean?>(null)
    val lastKnownCrossWindowBlur = blurValue.asStateFlow()
    // Glance can reuse an active composition even if no snapshot or preference changed.
    private val widgetRefreshCount = MutableStateFlow(0L)
    val widgetRefreshVersion = widgetRefreshCount.asStateFlow()
    private val diagnostics = Diagnostics(preferences, scope)
    val log = diagnostics.records
    private val connectionValue = MutableStateFlow(TransportState.DISCONNECTED)
    val connection = connectionValue.asStateFlow()
    private val reconnectValue = MutableStateFlow(0)
    val reconnects = reconnectValue.asStateFlow()
    private val timelineValue = MutableStateFlow<List<TimelineEntry>>(emptyList())
    val timeline = timelineValue.asStateFlow()
    @Volatile
    private var cachedConfig: RelayConfig? = RelayConfig.parse(
        preferences.getString("relay_origin", "").orEmpty(),
        preferences.getString("viewer_token", "").orEmpty(),
    )
    private val alertIds = HashSet<String>(preferences.getStringSet("alert_ids", emptySet()).orEmpty())
    private val snapshotPersister: SnapshotPersister = SnapshotPersister(scope, debounceMs = 350L) {
            local, clearAlerts, isCurrent ->
        val encoded = WireProtocol.encodeSnapshot(local.snapshot)
        synchronized(prefsWriteLock) {
            if (!isCurrent()) return@synchronized
            val editor = preferences.edit()
                .putString("snapshot", encoded)
                .putString("received_at", local.receivedAt.toString())
            if (clearAlerts) {
                synchronized(alertIdsLock) {
                    if (alertIds.isEmpty()) editor.remove("alert_ids")
                    else editor.putStringSet("alert_ids", HashSet(alertIds))
                }
            }
            editor.apply()
        }
    }

    val store = SnapshotStore(::persistSnapshot)

    init {
        record("进程启动 PID ${Process.myPid()}")
        readCache()
        scope.launch(Dispatchers.IO) {
            notices.ensureChannels()
            cancelStaleSampleStatus()
            notices.refreshDiagnostics()
        }
    }

    @Synchronized
    private fun cancelStaleSampleStatus() {
        // A system notification can outlive the process that held the sample.
        if (sampleGeneration == 0L) notices.cancelSampleStatus()
    }

    fun config(): RelayConfig? = cachedConfig

    @Synchronized
    fun configure(value: RelayConfig): Boolean {
        if (appearance.active.value) return false
        if (value == config()) return true
        synchronized(prefsWriteLock) {
            snapshotPersister.clearPending()
            synchronized(alertIdsLock) { alertIds.clear() }
            preferences.edit()
                .putString("relay_origin", value.origin.toString())
                .putString("viewer_token", value.viewerToken)
                .remove("snapshot").remove("received_at").remove("alert_ids").apply()
            cachedConfig = value
        }
        store.reset()
        timelineValue.value = emptyList()
        scope.launch { refreshWidget() }
        return true
    }

    @Synchronized
    fun setActive(active: Boolean) {
        appearance.setActive(active)
        if (!active) session.applyPreferences(currentLiveConfig(), resetDismissal = true)
    }

    @Synchronized
    fun setSampleScenario(scenario: SampleScenario) = appearance.setSampleScenario(scenario)

    @Synchronized
    fun sendSampleStatusNotification(ongoing: Boolean = false): Boolean {
        val sample = appearance.sampleBundle.value ?: return false
        val generation = ++sampleGeneration
        val config = liveUpdateConfig.value
        val snapshot = sample.received.snapshot
        val chips = buildLiveUpdateChips(snapshot, sample.transport, config.mode)
        if (!ongoing) {
            stopSampleTicker()
            return notices.publishSampleStatus(
                snapshot, sample.transport, liveUpdateConfig = config, generation = generation, precomputedChips = chips,
            )
        }
        observeSampleDismissal()
        val initialCall = AtomicBoolean(true)
        val postedNow = sampleTicker.update(config, chips) { chip ->
            val isInitial = initialCall.getAndSet(false)
            // A user-dismissed sample must stay dismissed on later ticks or power broadcasts.
            val mayPost = isInitial || notices.samplePosted()
            val posted = mayPost && notices.publishSampleStatus(
                snapshot, sample.transport, true, config, chip, generation, precomputedChips = chips,
            )
            // Never acquire MonitorRuntime lock synchronously inside sampleTicker's lock.
            if (!posted && !isInitial) sampleScope.launch { cancelSampleStatusIfCurrent(generation) }
            posted
        }
        if (!postedNow) cancelSampleStatus()
        return postedNow
    }

    @Synchronized
    private fun ongoingSampleGeneration(): Long? = if (ongoingSample) sampleGeneration else null

    @Synchronized
    private fun cancelSampleStatusIfCurrent(generation: Long) {
        if (ongoingSample && sampleGeneration == generation) cancelSampleStatus()
    }

    private fun refreshOngoingSample() {
        val generation = ongoingSampleGeneration() ?: return
        val posted = notices.samplePosted()
        synchronized(this) {
            if (!ongoingSample || sampleGeneration != generation) return
            if (posted) sendSampleStatusNotification(ongoing = true) else cancelSampleStatus()
        }
    }

    fun refreshLiveUpdateDiagnostics() {
        sampleScope.launch {
            val wasAllowed = liveUpdateDiagnostics.value.canPostPromoted
            notices.refreshDiagnostics()
            if (wasAllowed != liveUpdateDiagnostics.value.canPostPromoted) refreshOngoingSample()
        }
    }

    @Synchronized
    fun cancelSampleStatus() {
        stopSampleTicker()
        notices.cancelSampleStatus()
    }

    fun alert(event: MonitorEvent): Boolean = notices.alert(event,
        appearance.turnEndedAlertLevel.value, appearance.taskCompletedAlertLevel.value, store.current.value?.snapshot)

    // An Activity may be recreated or another window may still have a valid observation.
    @Synchronized
    fun updateActivitySignals(owner: Any, signals: SystemEffectSignals?) {
        val previous = blurValue.value
        blurObservations.remove(owner)
        signals?.crossWindowBlurEnabled?.let { blurObservations[owner] = it }
        blurValue.value = blurObservations.values.lastOrNull()
        if (previous != blurValue.value) scope.launch { refreshWidget() }
    }

    @Synchronized
    fun setConnection(state: TransportState) {
        if (connectionValue.value != state) {
            connectionValue.value = state
            record(state.label)
        }
    }

    @Synchronized
    fun addReconnect() {
        reconnectValue.value += 1
        record("重连 #${reconnectValue.value}")
    }

    private fun persistSnapshot(local: ReceivedSnapshot, outcome: MergeOutcome, changedAuthority: Boolean) {
        val immediate = when (outcome) {
            MergeOutcome.ACCEPTED -> false
            MergeOutcome.RESET_ACCEPTED -> {
                timelineValue.value = emptyList()
                if (changedAuthority) synchronized(alertIdsLock) { alertIds.clear() }
                true
            }
            else -> error("Only accepted snapshots can be persisted")
        }
        snapshotPersister.enqueue(local, outcome == MergeOutcome.RESET_ACCEPTED && changedAuthority, immediate)
    }

    fun requestPersistenceFlush() {
        snapshotPersister.requestFlush()
        diagnostics.requestFlush()
    }

    @Synchronized
    fun mergeTimeline(entries: List<TimelineEntry>) {
        if (entries.isEmpty()) return
        timelineValue.value = mergeTimelineEntries(timelineValue.value, entries)
    }

    fun markFirstAlert(eventId: String): Boolean {
        val snapshot = synchronized(alertIdsLock) {
            if (!alertIds.add(eventId)) return false
            HashSet(alertIds)
        }
        synchronized(prefsWriteLock) {
            preferences.edit().putStringSet("alert_ids", snapshot).apply()
        }
        return true
    }

    fun record(message: String) = diagnostics.record(message)

    fun latency(surface: String, observedAt: String?) {
        val source = DisplayMapper.instant(observedAt) ?: return
        val delay = Duration.between(source, Instant.now())
        if (delay.isNegative) {
            record("$surface · 设备与源时钟有偏差")
        } else {
            record("$surface · ${delay.toMillis()} ms")
        }
    }

    suspend fun refreshWidget(): Boolean = withContext(Dispatchers.Default) {
        widgetRefresh.withLock {
            val widgets = listOf(AgentStatusGlanceWidget(), AgentCompactGlanceWidget())
            val updated = refreshInstalledWidgets(
                widgets,
                ids = { GlanceAppWidgetManager(app).getGlanceIds(it.javaClass) },
                update = { widget, id -> widget.update(app, id) },
                onFailure = { record("Widget ${it.javaClass.simpleName} 更新请求失败") },
            )
            if (updated) widgetRefreshCount.value++
            updated
        }
    }

    fun refreshWidgetAfterStop() {
        scope.launch { refreshWidget() }
    }

    private fun readCache() {
        if (!preferences.contains("snapshot") && !preferences.contains("received_at")) return
        val outcome = try {
            store.restoreCache(
                preferences.getString("snapshot", null),
                preferences.getString("received_at", null),
                persist = false,
            )
        } catch (_: ClassCastException) {
            MergeOutcome.REJECTED_INVALID
        }
        if (outcome != MergeOutcome.ACCEPTED) {
            synchronized(prefsWriteLock) {
                synchronized(alertIdsLock) { alertIds.clear() }
                preferences.edit().remove("snapshot").remove("received_at").remove("alert_ids").apply()
            }
            record("已丢弃损坏的本地快照缓存")
        }
    }
}

internal class Diagnostics(
    private val preferences: SharedPreferences,
    scope: CoroutineScope? = null,
    debounceMs: Long = 1_000L,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) {
    private val stateLock = Any()
    private val writeLock = Any()
    private val value = MutableStateFlow(
        preferences.getString("diagnostics", "").orEmpty().lineSequence().filter(String::isNotBlank)
            .take(120).toList(),
    )
    val records = value.asStateFlow()
    private var dirty = false
    private val runner = scope?.let { CoalescedIoRunner(it, debounceMs, ioDispatcher, ::drainOnce) }

    fun record(message: String) {
        val stamp = DisplayMapper.time(Instant.now())
        val line = "$stamp  $message"
        val updated = synchronized(stateLock) {
            val current = value.value
            val next = ArrayList<String>(minOf(120, current.size + 1))
            next.add(line)
            val limit = minOf(current.size, 119)
            for (i in 0 until limit) next.add(current[i])
            value.value = next
            dirty = true
            next
        }
        val ioRunner = runner
        if (ioRunner != null) {
            ioRunner.schedule()
        } else {
            synchronized(writeLock) {
                preferences.edit().putString("diagnostics", updated.joinToString("\n")).apply()
                synchronized(stateLock) { dirty = false }
            }
        }
    }

    fun requestFlush() {
        val ioRunner = runner ?: return
        if (synchronized(stateLock) { dirty }) ioRunner.schedule(immediate = true)
    }

    fun flushNow() {
        runner?.flushNow() ?: drainOnce()
    }

    private fun drainOnce(): Boolean = synchronized(writeLock) {
        val lines = synchronized(stateLock) {
            if (!dirty) return@synchronized null
            dirty = false
            value.value
        } ?: return false
        preferences.edit().putString("diagnostics", lines.joinToString("\n")).apply()
        synchronized(stateLock) { dirty }
    }
}

internal object DeviceInfo {
    val apiLevel = Build.VERSION.SDK_INT
    val display = Build.DISPLAY
    val hyperOs: String? by lazy {
        // Some builds block this read through Android's non-SDK API restrictions.
        try {
            Class.forName("android.os.SystemProperties")
                .getMethod("get", String::class.java)
                .invoke(null, "ro.miui.ui.version.name")
                ?.toString()?.takeIf(String::isNotBlank)
        } catch (_: ReflectiveOperationException) {
            null
        } catch (_: SecurityException) {
            null
        }
    }
}
