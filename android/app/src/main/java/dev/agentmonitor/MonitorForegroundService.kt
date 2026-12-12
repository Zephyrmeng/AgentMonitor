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
import kotlinx.coroutines.flow.MutableStateFlow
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
    @Volatile private var monitoring = false
    private var observationJob: Job? = null
    private var timedOut = false
    private var statusSessionGeneration: Long? = null
    private val controlRefreshSeq = MutableStateFlow(0L)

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
        if (intent?.action == ControlNotificationActions.ACTION_NOTIFICATION_CONTROL) {
            val controlAction = parseNotificationControlIntent(intent)
            if (controlAction == null) {
                monitor.control.emitFeedback("快捷审批通知已失效，请进入应用核对", isError = true)
                if (!monitoring) stopSelf(startId)
                return START_NOT_STICKY
            }
            serviceScope.launch(Dispatchers.IO) {
                try {
                    handleNotificationControlAction(controlAction)
                } finally {
                    if (!monitoring) stopSelf(startId)
                }
            }
            return START_NOT_STICKY
        }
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
            val quickApproval = combine(
                monitor.control.state, monitor.control.quickApprovalEnabled,
                monitor.directRoutes.activeRoute, monitor.control.activeDirectEndpoint, monitor.profiles,
            ) { state, enabled, route, endpoint, profiles ->
                Triple(state, enabled, directProfileId(profiles.activeProfileId, route, endpoint))
            }
            combine(source, monitor.liveUpdateSessionState, promotionAccess, quickApproval, controlRefreshSeq) {
                data, session, _, approval, _ ->
                val (state, enabled, profileId) = approval
                val spec = selectQuickApprovalAction(state, profileId, enabled, data.snapshot)
                Triple(data, session.config, spec)
            }
                .collect { (data, liveConfig, spec) ->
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
                            tapRouteOverride = tapRoute, quickApprovalSpec = spec,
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

    private suspend fun handleNotificationControlAction(action: NotificationControlIntentData) {
        // Keep GET, POST and reconciliation bound to the same pinned desktop client.
        val endpoint = monitor.control.activeDirectEndpoint.value
        if (endpoint == null || currentDirectProfileId(endpoint) != action.profileId) {
            monitor.control.emitFeedback("直连配置已变更，请进入应用核对", isError = true)
            return
        }
        val client = ControlClient.fromDirectEndpoint(endpoint)
        try {
            ControlNotificationActionHandler(
                isQuickApprovalEnabled = { monitor.control.quickApprovalEnabled.value },
                isLiveDirectOnline = {
                    monitoring && monitor.connection.value == TransportState.CONNECTED &&
                        monitor.control.activeDirectEndpoint.value === endpoint
                },
                currentProfileId = { currentDirectProfileId(monitor.control.activeDirectEndpoint.value) },
                isDeviceLocked = { isDeviceKeyguardLocked(this) },
                journal = monitor.control.journal,
                fetchLatestState = client::fetchState,
                submitCommand = client::submitCommand,
                queryCommand = client::queryCommand,
                onStateSynced = { monitor.control.onControlStateSynced(endpoint, it) },
                onFeedback = { message, isError ->
                    monitor.control.emitFeedback(message, isError)
                    monitor.record("通知快捷控制：$message")
                },
                onRefreshNotifications = {
                    notices.invalidateStatusCache()
                    controlRefreshSeq.value += 1L
                },
            ).execute(action.actionId, action.expectedCreatedAt, action.kind, action.profileId)
        } finally {
            client.close()
        }
    }

    private fun directProfileId(selectedId: String?, route: ActiveDirectRoute?, endpoint: DirectControlEndpoint?): String? =
        selectedId?.takeIf { it == route?.profileId && it == endpoint?.profileId }

    private fun currentDirectProfileId(endpoint: DirectControlEndpoint?): String? =
        directProfileId(monitor.profiles.value.activeProfileId, monitor.directRoutes.activeRoute.value, endpoint)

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
