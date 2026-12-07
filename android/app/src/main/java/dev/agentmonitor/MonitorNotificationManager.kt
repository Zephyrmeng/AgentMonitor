package dev.agentmonitor

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

internal class MonitorNotificationManager(private val context: Context) {
    private val system = requireNotNull(context.getSystemService(NotificationManager::class.java))
    private val notifications = NotificationManagerCompat.from(context)
    private val channelLock = Any()
    private val stateLock = Any()
    @Volatile
    private var channelsReady = false
    private val deduplicator = StatusNotificationDeduplicator()
    private val statusSessionGuard = StatusSessionGuard()
    private val iconFactory = LiveUpdateIconFactory()
    private val alertTracker = RunAlertTracker()

    private fun openRoute(route: MonitorRoute, requestCode: Int, eventId: String? = null): PendingIntent =
        PendingIntent.getActivity(
            context, requestCode, route.toIntent(context, eventId),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )

    private val openStatus by lazy(LazyThreadSafetyMode.PUBLICATION) { openRoute(MonitorRoute.StatusSmart, STATUS_ID) }
    private val openSample by lazy(LazyThreadSafetyMode.PUBLICATION) { openRoute(MonitorRoute.Overview, SAMPLE_STATUS_ID) }
    private val dismissStatus by lazy(LazyThreadSafetyMode.PUBLICATION) {
        PendingIntent.getBroadcast(
            context, STATUS_ID, Intent(ACTION_DISMISS_STATUS).setPackage(context.packageName), PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private fun dismissSampleStatus(generation: Long): PendingIntent {
        val intent = Intent(ACTION_DISMISS_SAMPLE_STATUS).setPackage(context.packageName)
            .putExtra(EXTRA_SAMPLE_GENERATION, generation)
        intent.identifier = "sample-dismiss-$generation"
        return PendingIntent.getBroadcast(
            context, SAMPLE_STATUS_ID, intent, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
    }

    private var diagnosticId: Int? = null
    private val diagnostics = MutableStateFlow(
        LiveUpdateDiagnostics(apiSupported = Build.VERSION.SDK_INT >= 36, canPostPromoted = false),
    )
    val liveUpdateDiagnostics = diagnostics.asStateFlow()

    fun ensureChannels() {
        if (channelsReady) return
        synchronized(channelLock) {
            if (channelsReady) return
            if (system.getNotificationChannel(STATUS_CHANNEL) == null) {
                val legacyImportance = system.getNotificationChannel(LEGACY_STATUS_CHANNEL)?.importance
                system.createNotificationChannel(
                    NotificationChannel(
                        STATUS_CHANNEL, STATUS_CHANNEL_NAME, migratedStatusChannelImportance(legacyImportance),
                    ).apply {
                        setSound(null, null)
                        enableVibration(false)
                        enableLights(false)
                        setShowBadge(false)
                        lockscreenVisibility = Notification.VISIBILITY_PUBLIC
                    },
                )
            }
            system.createNotificationChannel(
                NotificationChannel(ALERT_CHANNEL, "关键提醒", NotificationManager.IMPORTANCE_HIGH),
            )
            system.createNotificationChannel(
                NotificationChannel(OUTCOME_SILENT_CHANNEL, "静默完成", NotificationManager.IMPORTANCE_LOW)
                    .apply { setSound(null, null) },
            )
            deleteLegacyStatusChannelIfUnused()
            channelsReady = true
        }
    }

    private fun deleteLegacyStatusChannelIfUnused() {
        try {
            if (system.getNotificationChannel(LEGACY_STATUS_CHANNEL) == null) return
            val inUse = system.activeNotifications.any {
                val notification = it.notification
                notification.channelId == LEGACY_STATUS_CHANNEL &&
                    (notification.flags and Notification.FLAG_FOREGROUND_SERVICE) != 0
            }
            if (!inUse) system.deleteNotificationChannel(LEGACY_STATUS_CHANNEL)
        } catch (_: SecurityException) {
            // Android can still find a foreground service using the channel after the check.
        }
    }

    private fun queryCanPostPromoted(): Boolean =
        Build.VERSION.SDK_INT >= 36 && system.canPostPromotedNotifications()

    private fun queryActivePromotedFlag(id: Int?): Boolean =
        id != null && Build.VERSION.SDK_INT >= 36 && system.activeNotifications.any {
            it.id == id && it.tag == null && (it.notification.flags and Notification.FLAG_PROMOTED_ONGOING) != 0
        }

    fun promotionSettingsIntent(): Intent? = if (Build.VERSION.SDK_INT >= 36) {
        Intent(Settings.ACTION_APP_NOTIFICATION_PROMOTION_SETTINGS)
            .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
    } else null

    private fun resolveTapIntent(prepared: PreparedStatus): PendingIntent {
        val override = prepared.tapRouteOverride
        if (override != null) {
            val reqCode = if (prepared.isSamplePreview) SAMPLE_TAP_OVERRIDE_ID else STATUS_TAP_OVERRIDE_ID
            return openRoute(override, reqCode)
        }
        return if (prepared.isSamplePreview) openSample else openStatus
    }

    fun foregroundStatus(
        snapshot: MonitorSnapshot?,
        transport: TransportState,
        liveUpdateConfig: LiveUpdateConfig,
        connectionStatus: ConnectionStatus? = null,
        tapRouteOverride: MonitorRoute? = null,
    ): Notification {
        ensureChannels()
        if (!statusChannelDisabled()) {
            val prepared = prepareStatus(
                snapshot, transport, liveUpdateConfig = liveUpdateConfig,
                connectionStatus = connectionStatus, tapRouteOverride = tapRouteOverride,
            )
            val built = buildStatusNotification(prepared)
            val canPost = queryCanPostPromoted()
            synchronized(stateLock) {
                val previouslyObserved = STATUS_ID == diagnosticId && diagnostics.value.activePromotedFlag
                diagnosticId = STATUS_ID
                diagnostics.value = LiveUpdateDiagnostics(
                    apiSupported = Build.VERSION.SDK_INT >= 36,
                    canPostPromoted = canPost,
                    hasPromotableCharacteristics = built.hasPromotableCharacteristics,
                    requestedPromotion = prepared.requestPromotion,
                    activePromotedFlag = previouslyObserved,
                    chipText = prepared.selectedChip.takeIf { prepared.requestPromotion },
                    chips = prepared.chips,
                )
            }
            return built.notification
        }

        if (system.getNotificationChannel(FOREGROUND_NOTICE_CHANNEL) == null) {
            system.createNotificationChannel(
                NotificationChannel(FOREGROUND_NOTICE_CHANNEL, "监控服务提示", NotificationManager.IMPORTANCE_LOW)
                    .apply { setSound(null, null); setShowBadge(false) },
            )
        }
        return NotificationCompat.Builder(context, FOREGROUND_NOTICE_CHANNEL)
            .setSmallIcon(R.drawable.ic_agent_monitor)
            .setContentTitle("监控服务运行中")
            .setContentIntent(tapRouteOverride?.let { openRoute(it, STATUS_TAP_OVERRIDE_ID) } ?: openStatus)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setOngoing(true)
            .setShowWhen(false)
            .build()
    }

    private fun prepareStatus(
        snapshot: MonitorSnapshot?,
        transport: TransportState,
        isSamplePreview: Boolean = false,
        ongoing: Boolean = !isSamplePreview,
        liveUpdateConfig: LiveUpdateConfig = LiveUpdateConfig(),
        chipText: String? = null,
        sampleGeneration: Long = 0L,
        precomputedChips: List<String>? = null,
        connectionStatus: ConnectionStatus? = null,
        tapRouteOverride: MonitorRoute? = null,
    ): PreparedStatus {
        val styleMode = liveUpdateConfig.styleMode
        val content = buildStatusNotificationContent(snapshot, transport, isSamplePreview, connectionStatus = connectionStatus)
        val island = buildSuperIslandContent(snapshot, transport, isSamplePreview, connectionStatus = connectionStatus)
        val chips = precomputedChips ?: buildLiveUpdateChips(snapshot, transport, liveUpdateConfig.mode)
        val selected = chipText ?: chips.first()
        val connected = connectionStatus == null || connectionStatus.phase == ConnectionPhase.CONNECTED
        val online = connected && DisplayMapper.link(transport, snapshot) == LinkHealth.ONLINE
        val request = Build.VERSION.SDK_INT >= 36 && ongoing && connected &&
            shouldPromoteLiveUpdate(liveUpdateConfig.trigger, snapshot)
        val signature = StatusRenderSignature(
            content = content,
            chipText = selected.takeIf { request },
            requestPromotion = request,
            ongoing = ongoing,
            isSamplePreview = isSamplePreview,
            sampleGeneration = if (isSamplePreview) sampleGeneration else 0L,
            canPostPromoted = diagnostics.value.canPostPromoted,
            islandContent = island,
            styleMode = styleMode,
            tapRouteOverride = tapRouteOverride,
        )
        return PreparedStatus(
            content, island, chips, selected, request, ongoing, isSamplePreview,
            sampleGeneration, styleMode, tapRouteOverride, online, signature,
        )
    }

    private fun buildStatusNotification(prepared: PreparedStatus): BuiltStatus {
        val deleteIntent = if (prepared.ongoing) {
            if (prepared.isSamplePreview) dismissSampleStatus(prepared.sampleGeneration) else dismissStatus
        } else null
        return buildPlatformStatusNotification(
            context, STATUS_CHANNEL, prepared, iconFactory, resolveTapIntent(prepared), deleteIntent,
        )
    }

    fun refreshDiagnostics() {
        val canPost = queryCanPostPromoted()
        val activeId = synchronized(stateLock) { diagnosticId }
        val activeNotifications = if (activeId != null && Build.VERSION.SDK_INT >= 36) system.activeNotifications else null
        val activeEntry = activeNotifications?.firstOrNull { it.id == activeId && it.tag == null }
        val activePromoted = activeEntry != null &&
            (activeEntry.notification.flags and Notification.FLAG_PROMOTED_ONGOING) != 0
        val blocked = statusChannelDisabled() || !notifications.areNotificationsEnabled()
        synchronized(stateLock) {
            val current = diagnostics.value
            if (current.canPostPromoted != canPost || blocked || (activeNotifications != null && activeEntry == null)) {
                deduplicator.invalidateAll()
            }
            diagnostics.value = current.copy(
                apiSupported = Build.VERSION.SDK_INT >= 36,
                canPostPromoted = canPost,
                activePromotedFlag = activeId == diagnosticId && activePromoted,
            )
        }
    }

    fun beginStatusSession(): Long = statusSessionGuard.begin()

    fun endStatusSession(generation: Long) {
        statusSessionGuard.end(generation) {
            notifications.cancel(STATUS_ID)
            clearDiagnostics(STATUS_ID)
        }
    }

    fun invalidateStatusCache() {
        deduplicator.invalidate(STATUS_ID)
    }

    fun clearDiagnostics(id: Int) {
        synchronized(stateLock) {
            deduplicator.invalidate(id)
            if (diagnosticId != id) return
            diagnosticId = null
            diagnostics.value = LiveUpdateDiagnostics(
                apiSupported = Build.VERSION.SDK_INT >= 36,
                canPostPromoted = diagnostics.value.canPostPromoted,
            )
        }
    }

    fun samplePosted() = system.activeNotifications.any { it.id == SAMPLE_STATUS_ID && it.tag == null }

    fun publishStatus(
        snapshot: MonitorSnapshot?,
        transport: TransportState,
        liveUpdateConfig: LiveUpdateConfig = LiveUpdateConfig(),
        chipText: String? = null,
        precomputedChips: List<String>? = null,
        tapRouteOverride: MonitorRoute? = null,
    ): Boolean = publishStatusDetailed(
        snapshot, transport, liveUpdateConfig, chipText, precomputedChips, tapRouteOverride = tapRouteOverride,
    ).active

    internal fun publishStatusDetailed(
        snapshot: MonitorSnapshot?,
        transport: TransportState,
        liveUpdateConfig: LiveUpdateConfig = LiveUpdateConfig(),
        chipText: String? = null,
        precomputedChips: List<String>? = null,
        sessionGeneration: Long? = null,
        connectionStatus: ConnectionStatus? = null,
        tapRouteOverride: MonitorRoute? = null,
    ): StatusPublishResult = statusSessionGuard.runIfActive(
        sessionGeneration,
        inactiveValue = StatusPublishResult(active = false, notified = false),
    ) {
        publishStatusCard(
            STATUS_ID,
            prepareStatus(
                snapshot, transport, liveUpdateConfig = liveUpdateConfig, chipText = chipText,
                precomputedChips = precomputedChips, connectionStatus = connectionStatus, tapRouteOverride = tapRouteOverride,
            ),
        )
    }

    fun publishSampleStatus(
        snapshot: MonitorSnapshot,
        transport: TransportState,
        ongoing: Boolean = false,
        liveUpdateConfig: LiveUpdateConfig = LiveUpdateConfig(),
        chipText: String? = null,
        generation: Long = 0L,
        precomputedChips: List<String>? = null,
        tapRouteOverride: MonitorRoute? = null,
    ): Boolean = publishStatusCard(
        SAMPLE_STATUS_ID,
        prepareStatus(
            snapshot, transport, isSamplePreview = true, ongoing = ongoing, liveUpdateConfig = liveUpdateConfig,
            chipText = chipText, sampleGeneration = generation, precomputedChips = precomputedChips,
            tapRouteOverride = tapRouteOverride,
        ),
    ).active

    private fun statusChannelDisabled(): Boolean =
        system.getNotificationChannel(STATUS_CHANNEL)?.importance == NotificationManager.IMPORTANCE_NONE

    private fun publishStatusCard(id: Int, prepared: PreparedStatus): StatusPublishResult {
        ensureChannels()
        if (deduplicator.isUnchanged(id, prepared.signature)) {
            synchronized(stateLock) {
                if (diagnosticId == id && diagnostics.value.chips != prepared.chips) {
                    diagnostics.value = diagnostics.value.copy(chips = prepared.chips)
                }
            }
            return StatusPublishResult(active = true, notified = false)
        }
        if (statusChannelDisabled()) {
            deduplicator.invalidate(id)
            refreshDiagnostics()
            return StatusPublishResult(active = false, notified = false)
        }
        val built = buildStatusNotification(prepared)
        val posted = publish(id, built.notification)
        val canPost = queryCanPostPromoted()
        val activePromoted = queryActivePromotedFlag(id)
        synchronized(stateLock) {
            if (posted) deduplicator.recordPosted(id, prepared.signature.copy(canPostPromoted = canPost))
            else deduplicator.invalidate(id)
            diagnosticId = id
            diagnostics.value = LiveUpdateDiagnostics(
                apiSupported = Build.VERSION.SDK_INT >= 36,
                canPostPromoted = canPost,
                hasPromotableCharacteristics = built.hasPromotableCharacteristics,
                requestedPromotion = prepared.requestPromotion,
                activePromotedFlag = activePromoted,
                chipText = prepared.selectedChip.takeIf { prepared.requestPromotion },
                chips = prepared.chips,
            )
        }
        return StatusPublishResult(active = posted, notified = posted)
    }

    fun publishPausedStatus(status: ConnectionStatus) {
        ensureChannels()
        val resume = status.phase == ConnectionPhase.STOPPED_TIMEOUT
        val action = openRoute(if (resume) MonitorRoute.ResumeMonitoring else MonitorRoute.Overview, PAUSED_STATUS_ID)
        val content = disconnectedStatusContent(status)
        publish(PAUSED_STATUS_ID, NotificationCompat.Builder(context, STATUS_CHANNEL)
            .setSmallIcon(R.drawable.ic_agent_monitor)
            .setContentTitle(content.title)
            .setContentText(content.secondaryLine?.text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(content.styledText()))
            .setSubText(content.subText)
            .setContentIntent(action)
            .addAction(0, if (resume) "恢复监控" else "查看连接", action)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setShowWhen(false)
            .setSilent(true)
            .build())
    }

    fun cancelPausedStatus() = notifications.cancel(PAUSED_STATUS_ID)

    fun cancelSampleStatus() {
        notifications.cancel(SAMPLE_STATUS_ID)
        clearDiagnostics(SAMPLE_STATUS_ID)
    }

    fun cancelRunAlert(runId: String) {
        if (runId.isBlank()) return
        alertTracker.removeRun(runId).forEach { tag -> notifications.cancel(tag, ALERT_ID) }
        try {
            system.activeNotifications.forEach { entry ->
                if (entry.id == ALERT_ID && entry.notification.extras?.getString(EXTRA_ALERT_RUN_ID) == runId) {
                    notifications.cancel(entry.tag, ALERT_ID)
                }
            }
        } catch (_: RuntimeException) {
        }
    }

    fun cancelAllFailureAlerts(runIds: Collection<String>) {
        val targets = runIds.filterTo(hashSetOf()) { it.isNotBlank() }
        if (targets.isEmpty()) return
        alertTracker.removeFailureAlerts(targets).forEach { tag -> notifications.cancel(tag, ALERT_ID) }
        try {
            system.activeNotifications.forEach { entry ->
                val extras = entry.notification.extras
                val runId = extras?.getString(EXTRA_ALERT_RUN_ID)
                val wireType = extras?.getString(EXTRA_ALERT_EVENT_TYPE)
                if (entry.id == ALERT_ID && runId in targets && (wireType == null || wireType in failureAlertWireNames)) {
                    notifications.cancel(entry.tag, ALERT_ID)
                }
            }
        } catch (_: RuntimeException) {
        }
    }

    fun alert(
        event: MonitorEvent,
        turnEndedLevel: OutcomeAlertLevel = OutcomeAlertLevel.SILENT,
        taskCompletedLevel: OutcomeAlertLevel = OutcomeAlertLevel.SILENT,
        snapshot: MonitorSnapshot? = null,
        sourceScope: String? = null,
    ): Boolean {
        if (event.isReplay) return false
        ensureChannels()
        val channel = alertChannel(event.eventType, turnEndedLevel, taskCompletedLevel) ?: return false
        if (system.getNotificationChannel(channel)?.importance == NotificationManager.IMPORTANCE_NONE) return false
        val text = criticalAlertText(event, snapshot)
        val tag = if (sourceScope != null) "$sourceScope:${event.eventId}" else event.eventId
        val extras = Bundle().apply {
            event.payload.runId?.let { putString(EXTRA_ALERT_RUN_ID, it) }
            putString(EXTRA_ALERT_EVENT_TYPE, event.eventType.wireName)
        }
        val notification = NotificationCompat.Builder(context, channel)
            .setSmallIcon(R.drawable.ic_agent_monitor)
            .setContentTitle(event.eventType.label)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .addExtras(extras)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setContentIntent(openRoute(MonitorRoute.forAlert(event.eventType, event.payload.runId, sourceScope), ALERT_ID, tag))
            .setAutoCancel(true)
            .build()
        val posted = publish(ALERT_ID, notification, tag)
        if (posted) alertTracker.record(event.payload.runId, tag, event.eventType)
        return posted
    }

    internal fun publishQuotaLowAlert(tag: String, title: String, body: String): Boolean {
        ensureChannels()
        if (system.getNotificationChannel(OUTCOME_SILENT_CHANNEL)?.importance == NotificationManager.IMPORTANCE_NONE) return false
        val notification = NotificationCompat.Builder(context, OUTCOME_SILENT_CHANNEL)
            .setSmallIcon(R.drawable.ic_agent_monitor)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(NotificationCompat.BigTextStyle().bigText(body))
            .setVisibility(Notification.VISIBILITY_PUBLIC)
            .setContentIntent(openRoute(MonitorRoute.Overview, QUOTA_LOW_ALERT_ID, tag))
            .setAutoCancel(true)
            .build()
        return publish(QUOTA_LOW_ALERT_ID, notification, tag)
    }

    private fun publish(id: Int, notification: Notification, tag: String? = null): Boolean {
        if (!notifications.areNotificationsEnabled()) return false
        return try {
            notifications.notify(tag, id, notification)
            true
        } catch (_: SecurityException) {
            false
        }
    }

    companion object {
        const val ACTION_DISMISS_SAMPLE_STATUS = "dev.agentmonitor.action.DISMISS_SAMPLE_STATUS"
        const val EXTRA_SAMPLE_GENERATION = "sample_generation"
        const val ACTION_DISMISS_STATUS = "dev.agentmonitor.action.DISMISS_STATUS"
        internal const val EXTRA_ALERT_RUN_ID = "dev.agentmonitor.extra.ALERT_RUN_ID"
        internal const val EXTRA_ALERT_EVENT_TYPE = "dev.agentmonitor.extra.ALERT_EVENT_TYPE"
        const val STATUS_ID = 100
        private const val ALERT_ID = 101
        private const val SAMPLE_STATUS_ID = 102
        private const val PAUSED_STATUS_ID = 103
        private const val STATUS_TAP_OVERRIDE_ID = 104
        private const val SAMPLE_TAP_OVERRIDE_ID = 105
        private const val QUOTA_LOW_ALERT_ID = 106
        private const val LEGACY_STATUS_CHANNEL = "monitor_status"
        private const val STATUS_CHANNEL = "monitor_status_live"
        private const val FOREGROUND_NOTICE_CHANNEL = "monitor_foreground_notice"
    }
}
