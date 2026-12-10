package dev.agentmonitor

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import androidx.core.app.NotificationCompat
import dev.agentmonitor.MonitorNotificationManager.Companion.EXTRA_ALERT_SOURCE_SCOPE
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

internal fun buildPausedStatusNotification(
    context: Context,
    channelId: String,
    status: ConnectionStatus,
    action: PendingIntent,
): Notification {
    val resume = status.phase == ConnectionPhase.STOPPED_TIMEOUT
    val content = disconnectedStatusContent(status)
    return NotificationCompat.Builder(context, channelId)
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
        .build()
}

internal fun buildQuotaLowAlertNotification(
    context: Context,
    channelId: String,
    title: String,
    body: String,
    contentIntent: PendingIntent,
): Notification = NotificationCompat.Builder(context, channelId)
    .setSmallIcon(R.drawable.ic_agent_monitor)
    .setContentTitle(title)
    .setContentText(body)
    .setStyle(NotificationCompat.BigTextStyle().bigText(body))
    .setVisibility(Notification.VISIBILITY_PUBLIC)
    .setContentIntent(contentIntent)
    .setAutoCancel(true)
    .build()

internal fun buildForegroundNoticeNotification(
    context: Context,
    channelId: String,
    contentIntent: PendingIntent,
): Notification = NotificationCompat.Builder(context, channelId)
    .setSmallIcon(R.drawable.ic_agent_monitor)
    .setContentTitle("监控服务运行中")
    .setContentIntent(contentIntent)
    .setOnlyAlertOnce(true)
    .setSilent(true)
    .setOngoing(true)
    .setShowWhen(false)
    .build()

internal fun formatAlertNotificationTag(sourceScope: String?, eventId: String): String =
    if (sourceScope != null) "s${sourceScope.length}:$sourceScope:$eventId" else eventId

internal fun parseScopedAlertTag(tag: String?): String? {
    if (tag == null || !tag.startsWith('s')) return null
    val lengthEnd = tag.indexOf(':', startIndex = 1)
    if (lengthEnd <= 1) return null
    val lengthText = tag.substring(1, lengthEnd)
    if (lengthText.any { it !in '0'..'9' }) return null
    val scopeLength = lengthText.toIntOrNull() ?: return null
    val scopeStart = lengthEnd + 1
    if (scopeLength >= tag.length - scopeStart) return null
    val scopeEnd = scopeStart + scopeLength
    if (tag[scopeEnd] != ':') return null
    return tag.substring(scopeStart, scopeEnd)
}

internal fun matchesAlertNotificationScope(extraScope: String?, tag: String?, targetScope: String?): Boolean =
    (extraScope ?: parseScopedAlertTag(tag)) == targetScope

internal fun isFailureAlertNotification(eventType: String?): Boolean =
    eventType == null || eventType in failureAlertWireNames

internal fun CoroutineScope.launchAcknowledgedAlertCancellation(
    notices: MonitorNotificationManager,
    runIds: List<String>,
    sourceScope: String,
    failureOnly: Boolean,
    dispatcher: CoroutineDispatcher = Dispatchers.IO,
) = launch(dispatcher) {
    if (failureOnly) notices.cancelAllFailureAlerts(runIds, sourceScope)
    else notices.cancelRunAlert(runIds.single(), sourceScope)
}

internal fun cancelActiveAlertNotifications(
    system: NotificationManager,
    alertId: Int,
    sourceScope: String?,
    cancel: (String?, Int) -> Unit,
    predicate: (Notification) -> Boolean,
) {
    try {
        system.activeNotifications.forEach { entry ->
            if (entry.id == alertId &&
                matchesAlertNotificationScope(
                    entry.notification.extras?.getString(EXTRA_ALERT_SOURCE_SCOPE), entry.tag, sourceScope,
                ) && predicate(entry.notification)
            ) cancel(entry.tag, alertId)
        }
    } catch (_: RuntimeException) {
        // Notification listeners may race with cancellation; stale entries are harmless.
    }
}

internal fun deleteLegacyStatusChannelIfUnused(system: NotificationManager, legacyChannelId: String) {
    try {
        if (system.getNotificationChannel(legacyChannelId) == null) return
        val inUse = system.activeNotifications.any {
            val notification = it.notification
            notification.channelId == legacyChannelId &&
                (notification.flags and Notification.FLAG_FOREGROUND_SERVICE) != 0
        }
        if (!inUse) system.deleteNotificationChannel(legacyChannelId)
    } catch (_: SecurityException) {
        // Android can still find a foreground service using the channel after the check.
    }
}
