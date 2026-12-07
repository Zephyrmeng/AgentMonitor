package dev.agentmonitor

import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.ServiceCompat
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.distinctUntilChangedBy
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

@OptIn(ExperimentalCoroutinesApi::class)
class MonitorForegroundService : Service() {
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val notificationDispatcher = Dispatchers.IO.limitedParallelism(1)
    private val notificationScope = CoroutineScope(SupervisorJob() + notificationDispatcher)
    private val notices get() = monitor.notices
    private lateinit var ticker: LiveUpdateTicker
    private var monitoring = false
    private var observationJob: Job? = null
    private var timedOut = false
    private var statusSessionGeneration: Long? = null

    private data class WidgetRefreshSignal(
        val snapshot: MonitorSnapshot?,
        val projection: WidgetDisplayProjection,
        val status: ConnectionStatus,
    )

    private data class StatusSource(
        val snapshot: MonitorSnapshot?,
        val transport: TransportState,
        val status: ConnectionStatus,
    )

    private val sessionReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            if (!monitoring) return
            when (intent.action) {
                MonitorNotificationManager.ACTION_DISMISS_STATUS -> {
                    notices.invalidateStatusCache()
                    notificationScope.launch { ticker.close() }
                    monitor.dismissLiveUpdate()
                }
                PowerManager.ACTION_POWER_SAVE_MODE_CHANGED -> serviceScope.launch { monitor.refreshWidget() }
            }
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        ticker = LiveUpdateTicker(this, notificationScope, notices, monitor.appearance.effectiveEffectMode)
        registerReceiver(sessionReceiver, IntentFilter().apply {
            addAction(MonitorNotificationManager.ACTION_DISMISS_STATUS)
            addAction(PowerManager.ACTION_POWER_SAVE_MODE_CHANGED)
        }, Context.RECEIVER_NOT_EXPORTED)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (monitoring) return START_NOT_STICKY
        val target = monitor.monitoringTarget()
        if (target == null) {
            stopSelf()
            return START_NOT_STICKY
        }
        val statusSession = notices.beginStatusSession()
        statusSessionGeneration = statusSession
        try {
            val initialSnapshot = monitor.effectiveLiveSnapshot()
            val initialTapRoute = resolveSingleUnreadFailureRunId(initialSnapshot)?.let {
                MonitorRoute.RunDetail(it, monitor.activeAlertScope())
            }
            ServiceCompat.startForeground(
                this, MonitorNotificationManager.STATUS_ID,
                notices.foregroundStatus(initialSnapshot, monitor.connection.value,
                    liveUpdateConfig = monitor.liveUpdateConfig.value,
                    connectionStatus = monitor.status().copy(phase = ConnectionPhase.SYNCING),
                    tapRouteOverride = initialTapRoute),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
            )
        } catch (_: RuntimeException) {
            notices.endStatusSession(statusSession)
            statusSessionGeneration = null
            monitor.setActive(false)
            monitor.record("系统拒绝启动前台同步服务")
            stopSelf()
            return START_NOT_STICKY
        }

        monitoring = true
        monitor.setActive(true)
        monitor.record("用户启动监控会话")
        notificationScope.launch { notices.refreshDiagnostics() }
        observationJob = serviceScope.launch {
            try {
                RelayStreamClient(this@MonitorForegroundService, target.first, target.second, ::alert).run()
                stopSelf()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                monitor.record("监控服务连接任务异常结束")
                stopSelf()
            }
        }
        val source = combine(monitor.store.current, monitor.connection, monitor.phase, monitor.failureAcks) {
            received, transport, phase, acks ->
            val effective = received?.snapshot?.let { monitor.applyFailureAcks(it, acks) }
            StatusSource(effective, transport, ConnectionStatus(phase, received?.receivedAt))
        }
        notificationScope.launch {
            var previous = monitor.effectiveLiveSnapshot()
            val promotionAccess = monitor.liveUpdateDiagnostics.map { it.canPostPromoted }.distinctUntilChanged()
            combine(source, monitor.liveUpdateSessionState, promotionAccess) { data, session, _ ->
                data to session.config
            }
                .collect { (data, liveConfig) ->
                    val (snapshot, transport, status) = data
                    val observedAt = newEventTime(previous, snapshot)
                    previous = snapshot
                    val chips = buildLiveUpdateChips(snapshot, transport, liveConfig.mode)
                    val tapRoute = resolveSingleUnreadFailureRunId(snapshot)?.let {
                        MonitorRoute.RunDetail(it, monitor.activeAlertScope())
                    }
                    var notified = false
                    ticker.update(liveConfig, chips) { chip ->
                        val result = notices.publishStatusDetailed(
                            snapshot, transport, liveConfig, chip, precomputedChips = chips,
                            sessionGeneration = statusSession, connectionStatus = status,
                            tapRouteOverride = tapRoute,
                        )
                        notified = result.notified
                        result.active
                    }
                    if (notified) monitor.latency("持续卡已提交", observedAt)
                    if (transport == TransportState.CONNECTED && status.phase == ConnectionPhase.CONNECTED) {
                        monitor.evaluateAndNotifyQuotaLowAlerts(snapshot)
                    }
                }
        }
        serviceScope.launch {
            var previous = monitor.effectiveLiveSnapshot()
            combine(source, monitor.profiles) { (snapshot, transport, status), profilesState ->
                val activeProfile = profilesState.active
                val hostShort = resolveWidgetHostShortName(
                    displayName = activeProfile?.displayName,
                    endpoint = activeProfile?.endpoint,
                    profileCount = profilesState.profiles.size,
                    isSample = false,
                )
                WidgetRefreshSignal(
                    snapshot = snapshot,
                    projection = buildWidgetProjection(snapshot, transport, hostShortName = hostShort),
                    status = status,
                )
            }
                .distinctUntilChangedBy { Triple(it.projection, it.status.phase, it.status.lastUpdateLabel()) }
                .coalesceWidgetUpdates(
                    debounceMs = 450L,
                    isUrgent = { prior, current ->
                        prior == null ||
                            prior.status.phase != current.status.phase ||
                            prior.projection.failedCount != current.projection.failedCount ||
                            shouldFlushWidgetImmediately(prior.projection, current.projection)
                    },
                )
                .collect { (snapshot, _) ->
                    val observedAt = newEventTime(previous, snapshot)
                    previous = snapshot
                    if (monitor.refreshWidget()) monitor.latency("Widget 更新已请求", observedAt)
                }
        }
        return START_NOT_STICKY
    }

    private fun newEventTime(prior: MonitorSnapshot?, snapshot: MonitorSnapshot?): String? =
        snapshot?.takeIf {
            (prior == null || it.authorityId == prior.authorityId) && it.cursorSeq > (prior?.cursorSeq ?: 0L)
        }?.dataAsOf

    private fun alert(event: MonitorEvent) {
        if (monitor.alert(event)) monitor.latency("关键提醒已提交", event.observedAt)
    }

    // Android 15+ signals the 6-hour cumulative background dataSync limit.
    override fun onTimeout(startId: Int, fgsType: Int) {
        timedOut = true
        stopSelf()
        observationJob?.cancel()
        monitor.beginServiceStop(timeout = true)
    }

    override fun onDestroy() {
        unregisterReceiver(sessionReceiver)
        val sessionGeneration = statusSessionGeneration
        statusSessionGeneration = null
        if (sessionGeneration != null) notices.endStatusSession(sessionGeneration)
        ticker.dispose()
        notificationScope.cancel()
        serviceScope.cancel()
        if (monitoring) {
            monitoring = false
            monitor.beginServiceStop(timeout = timedOut)
            ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
            notices.clearDiagnostics(MonitorNotificationManager.STATUS_ID)
            monitor.completeServiceStop(observationJob)
        }
        super.onDestroy()
    }
}
