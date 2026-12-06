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
import androidx.compose.runtime.Immutable
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

@Immutable
internal data class LiveUpdateDiagnostics(
    val apiSupported: Boolean,
    val canPostPromoted: Boolean,
    val hasPromotableCharacteristics: Boolean = false,
    val requestedPromotion: Boolean = false,
    val activePromotedFlag: Boolean = false,
    val chipText: String? = null,
    val chips: List<String> = emptyList(),
)

internal const val ALERT_CHANNEL = "monitor_critical"
internal const val OUTCOME_SILENT_CHANNEL = "monitor_outcomes_silent"
internal const val STATUS_CHANNEL_NAME = "持续状态与实时胶囊"

internal fun migratedStatusChannelImportance(legacyImportance: Int?): Int =
    if (legacyImportance == NotificationManager.IMPORTANCE_NONE) NotificationManager.IMPORTANCE_NONE
    else NotificationManager.IMPORTANCE_DEFAULT

internal fun alertChannel(
    type: EventType, turnEndedLevel: OutcomeAlertLevel, taskCompletedLevel: OutcomeAlertLevel,
): String? {
    val level = when (type) {
        EventType.TURN_ENDED -> turnEndedLevel
        EventType.RUN_COMPLETED -> taskCompletedLevel
        else -> if (type.critical) OutcomeAlertLevel.HIGH else OutcomeAlertLevel.OFF
    }
    return when (level) {
        OutcomeAlertLevel.HIGH -> ALERT_CHANNEL
        OutcomeAlertLevel.SILENT -> OUTCOME_SILENT_CHANNEL
        OutcomeAlertLevel.OFF -> null
    }
}

internal fun criticalAlertText(event: MonitorEvent, snapshot: MonitorSnapshot?): String {
    val tag = snapshot?.let { SnapshotTitles(it.runs, it.projects).compactTags[event.payload.runId] }
    val title = eventRunTitle(event, snapshot)
    val instance = if (tag == null) title else "$tag · $title"
    return "实例 $instance · ${DisplayMapper.time(event.observedAt)}"
}

internal class MonitorNotificationManager(private val context: Context) {
    private val system = requireNotNull(context.getSystemService(NotificationManager::class.java))
    private val notifications = NotificationManagerCompat.from(context)
    private val channelLock = Any()
    private val stateLock = Any()
    @Volatile
    private var channelsReady = false
    private val deduplicator = StatusNotificationDeduplicator()
    private val statusSessionGuard = StatusSessionGuard()

    private fun openRoute(route: MonitorRoute, requestCode: Int, eventId: String? = null): PendingIntent =
        PendingIntent.getActivity(context, requestCode, route.toIntent(context, eventId),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)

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
        // Extras alone do not distinguish PendingIntents across different sample publications.
        intent.identifier = "sample-dismiss-$generation"
        return PendingIntent.getBroadcast(context, SAMPLE_STATUS_ID, intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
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

    fun foregroundStatus(
        snapshot: MonitorSnapshot?,
        transport: TransportState,
        liveUpdateConfig: LiveUpdateConfig,
        connectionStatus: ConnectionStatus? = null,
    ): Notification {
        ensureChannels()
        if (!statusChannelDisabled()) {
            val prepared = prepareStatus(snapshot, transport, liveUpdateConfig = liveUpdateConfig,
                connectionStatus = connectionStatus)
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

        // Android can raise a new blocked channel to LOW when it hosts a foreground service.
        if (system.getNotificationChannel(FOREGROUND_NOTICE_CHANNEL) == null) {
            system.createNotificationChannel(
                NotificationChannel(FOREGROUND_NOTICE_CHANNEL, "监控服务提示", NotificationManager.IMPORTANCE_LOW)
                    .apply {
                        setSound(null, null)
                        setShowBadge(false)
                    },
            )
        }
        return NotificationCompat.Builder(context, FOREGROUND_NOTICE_CHANNEL)
            .setSmallIcon(R.drawable.ic_agent_monitor)
            .setContentTitle("监控服务运行中")
            .setContentIntent(openStatus)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setOngoing(true)
            .setShowWhen(false)
            .build()
    }

    private data class PreparedStatus(
        val content: StatusNotificationContent,
        val chips: List<String>,
        val selectedChip: String,
        val requestPromotion: Boolean,
        val ongoing: Boolean,
        val isSamplePreview: Boolean,
        val sampleGeneration: Long,
        val signature: StatusRenderSignature,
    )

    private data class BuiltStatus(
        val notification: Notification,
        val hasPromotableCharacteristics: Boolean,
    )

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
    ): PreparedStatus {
        val content = buildStatusNotificationContent(snapshot, transport, isSamplePreview, connectionStatus = connectionStatus)
        val chips = precomputedChips ?: buildLiveUpdateChips(snapshot, transport, liveUpdateConfig.mode)
        val selected = chipText ?: chips.first()
        val request = Build.VERSION.SDK_INT >= 36 && ongoing &&
            (connectionStatus == null || connectionStatus.phase == ConnectionPhase.CONNECTED) &&
            shouldPromoteLiveUpdate(liveUpdateConfig.trigger, snapshot)
        val signature = StatusRenderSignature(
            content = content,
            chipText = selected.takeIf { request },
            requestPromotion = request,
            ongoing = ongoing,
            isSamplePreview = isSamplePreview,
            sampleGeneration = if (isSamplePreview) sampleGeneration else 0L,
            canPostPromoted = diagnostics.value.canPostPromoted,
        )
        return PreparedStatus(content, chips, selected, request, ongoing, isSamplePreview, sampleGeneration, signature)
    }

    private fun buildStatusNotification(prepared: PreparedStatus): BuiltStatus {
        val builder = NotificationCompat.Builder(context, STATUS_CHANNEL)
            .setSmallIcon(R.drawable.ic_agent_monitor)
            .setColor(prepared.content.tone.accentColor)
            .setSubText(prepared.content.subText)
            .setContentTitle(prepared.content.title)
            .setContentText(prepared.content.focusLine.styledText())
            .setStyle(NotificationCompat.BigTextStyle().setBigContentTitle(prepared.content.title)
                .bigText(prepared.content.styledText()))
            .setContentIntent(if (prepared.isSamplePreview) openSample else openStatus)
            .setOnlyAlertOnce(true)
            .setSilent(true)
            .setOngoing(prepared.ongoing)
            .setShowWhen(false)
            .setVisibility(Notification.VISIBILITY_PUBLIC)
        if (prepared.ongoing) {
            builder.setDeleteIntent(
                if (prepared.isSamplePreview) dismissSampleStatus(prepared.sampleGeneration) else dismissStatus,
            )
        }
        val silentStatus = builder.build()
        val notification = if (prepared.requestPromotion) {
            // The platform builder exposes the Live Updates setters on the supported API levels.
            val promoted = Notification.Builder.recoverBuilder(context, silentStatus)
            requestLiveUpdatePromotion(
                Build.VERSION.SDK_INT, { Build.VERSION.SDK_INT_FULL }, prepared.selectedChip,
                putExtra = { key, value -> promoted.addExtras(Bundle().apply { putBoolean(key, value) }) },
                setRequest = { promoted.setRequestPromotedOngoing(it) },
                setShortText = { promoted.setShortCriticalText(it) },
            )
            promoted.build()
        } else silentStatus
        val promotable = Build.VERSION.SDK_INT >= 36 && notification.hasPromotableCharacteristics()
        return BuiltStatus(notification, promotable)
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
    ): Boolean = publishStatusDetailed(snapshot, transport, liveUpdateConfig, chipText, precomputedChips).active

    internal fun publishStatusDetailed(
        snapshot: MonitorSnapshot?,
        transport: TransportState,
        liveUpdateConfig: LiveUpdateConfig = LiveUpdateConfig(),
        chipText: String? = null,
        precomputedChips: List<String>? = null,
        sessionGeneration: Long? = null,
        connectionStatus: ConnectionStatus? = null,
    ): StatusPublishResult = statusSessionGuard.runIfActive(
        sessionGeneration,
        inactiveValue = StatusPublishResult(active = false, notified = false),
    ) {
        publishStatusCard(
            STATUS_ID,
            prepareStatus(
                snapshot, transport,
                liveUpdateConfig = liveUpdateConfig,
                chipText = chipText,
                precomputedChips = precomputedChips,
                connectionStatus = connectionStatus,
            ),
        )
    }

    fun publishSampleStatus(
        snapshot: MonitorSnapshot, transport: TransportState, ongoing: Boolean = false,
        liveUpdateConfig: LiveUpdateConfig = LiveUpdateConfig(), chipText: String? = null,
        generation: Long = 0L, precomputedChips: List<String>? = null,
    ): Boolean = publishStatusCard(
        SAMPLE_STATUS_ID,
        prepareStatus(
            snapshot, transport,
            isSamplePreview = true,
            ongoing = ongoing,
            liveUpdateConfig = liveUpdateConfig,
            chipText = chipText,
            sampleGeneration = generation,
            precomputedChips = precomputedChips,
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
            if (posted) {
                deduplicator.recordPosted(id, prepared.signature.copy(canPostPromoted = canPost))
            } else {
                deduplicator.invalidate(id)
            }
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
        val notification = NotificationCompat.Builder(context, channel)
            .setSmallIcon(R.drawable.ic_agent_monitor)
            .setContentTitle(event.eventType.label)
            .setContentText(text)
            .setStyle(NotificationCompat.BigTextStyle().bigText(text))
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setContentIntent(openRoute(MonitorRoute.forAlert(event.eventType, event.payload.runId, sourceScope), ALERT_ID, tag))
            .setAutoCancel(true)
            .build()
        return publish(ALERT_ID, notification, tag)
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
        const val STATUS_ID = 100
        private const val ALERT_ID = 101
        private const val SAMPLE_STATUS_ID = 102
        private const val PAUSED_STATUS_ID = 103
        private const val LEGACY_STATUS_CHANNEL = "monitor_status"
        private const val STATUS_CHANNEL = "monitor_status_live"
        private const val FOREGROUND_NOTICE_CHANNEL = "monitor_foreground_notice"
    }
}
