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
    private var statusSessionGeneration: Long? = null

    private data class WidgetRefreshSignal(
        val snapshot: MonitorSnapshot?,
        val projection: WidgetDisplayProjection,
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
        val config = monitor.config()
        if (config == null) {
            stopSelf()
            return START_NOT_STICKY
        }
        val statusSession = notices.beginStatusSession()
        statusSessionGeneration = statusSession
        try {
            ServiceCompat.startForeground(
                this, MonitorNotificationManager.STATUS_ID,
                notices.foregroundStatus(monitor.store.current.value?.snapshot, monitor.connection.value,
                    liveUpdateConfig = monitor.liveUpdateConfig.value),
                ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
            )
        } catch (_: RuntimeException) {
            notices.endStatusSession(statusSession)
            statusSessionGeneration = null
            monitor.record("系统拒绝启动前台同步服务")
            stopSelf()
            return START_NOT_STICKY
        }

        monitoring = true
        monitor.setActive(true)
        monitor.record("用户启动监控会话")
        notificationScope.launch { notices.refreshDiagnostics() }
        serviceScope.launch {
            try {
                RelayStreamClient(this@MonitorForegroundService, config, ::alert).run()
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                monitor.record("监控服务连接任务异常结束")
                stopSelf()
            }
        }
        val source = combine(monitor.store.current, monitor.connection) { received, transport ->
            received?.snapshot to transport
        }
        notificationScope.launch {
            var previous = monitor.store.current.value?.snapshot
            val promotionAccess = monitor.liveUpdateDiagnostics.map { it.canPostPromoted }.distinctUntilChanged()
            combine(source, monitor.liveUpdateSessionState, promotionAccess) { (snapshot, transport), session, _ ->
                Triple(snapshot, transport, session.config)
            }
                .collect { (snapshot, transport, liveConfig) ->
                    val observedAt = newEventTime(previous, snapshot)
                    previous = snapshot
                    val chips = buildLiveUpdateChips(snapshot, transport, liveConfig.mode)
                    var notified = false
                    ticker.update(liveConfig, chips) { chip ->
                        val result = notices.publishStatusDetailed(
                            snapshot, transport, liveConfig, chip, precomputedChips = chips,
                            sessionGeneration = statusSession,
                        )
                        notified = result.notified
                        result.active
                    }
                    if (notified) monitor.latency("持续卡已提交", observedAt)
                }
        }
        serviceScope.launch {
            var previous = monitor.store.current.value?.snapshot
            source
                .map { (snapshot, transport) ->
                    WidgetRefreshSignal(snapshot, buildWidgetProjection(snapshot, transport))
                }
                .distinctUntilChangedBy { it.projection }
                .coalesceWidgetUpdates(
                    debounceMs = 450L,
                    isUrgent = { prior, current ->
                        shouldFlushWidgetImmediately(prior?.projection, current.projection)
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
        monitor.record("dataSync 后台额度已到，监控停止")
        stopSelf()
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
            monitor.setConnection(TransportState.DISCONNECTED)
            monitor.setActive(false)
            monitor.record("监控服务结束")
            monitor.requestPersistenceFlush()
            ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
            notices.clearDiagnostics(MonitorNotificationManager.STATUS_ID)
            monitor.refreshWidgetAfterStop()
        }
        super.onDestroy()
    }
}
