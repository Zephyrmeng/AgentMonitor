package dev.agentmonitor

import android.app.Notification
import android.app.NotificationManager
import android.os.Build
import androidx.annotation.RequiresApi
import androidx.compose.runtime.Immutable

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

internal val failureAlertEvents = setOf(
    EventType.RUN_FAILED,
    EventType.TURN_FAILED,
    EventType.STOP_FAILURE,
)

internal val failureAlertWireNames: Set<String> = failureAlertEvents.mapTo(linkedSetOf()) { it.wireName }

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

/** Android 16.0 accepts the promotion extra but does not expose the builder setter. */
internal inline fun requestLiveUpdatePromotion(
    sdkInt: Int, sdkIntFull: () -> Int, shortText: String,
    putExtra: (String, Boolean) -> Unit, setRequest: (Boolean) -> Unit, setShortText: (String) -> Unit,
) {
    if (sdkInt < 36) return
    if (sdkIntFull() >= Build.VERSION_CODES_FULL.BAKLAVA_1) {
        setRequest(true)
    } else {
        putExtra("android.requestPromotedOngoing", true)
    }
    setShortText(shortText)
}

internal fun shouldUseMetricDashboardStyle(
    sdkInt: Int,
    requestPromotion: Boolean,
    styleMode: LiveUpdateStyleMode,
    metric: IslandMetricSpec?,
): Boolean = sdkInt >= 37 && requestPromotion && styleMode == LiveUpdateStyleMode.METRIC_DASHBOARD && metric != null

@RequiresApi(37)
internal object Api37MetricStyleCompat {
    fun apply(builder: Notification.Builder, spec: IslandMetricSpec) {
        val primary = Notification.Metric(
            Notification.Metric.FixedInt(spec.primaryCount, spec.primaryUnit),
            spec.primaryLabel,
        )
        val secondaryValue = when {
            spec.stopwatchSince != null -> Notification.Metric.TimeDifference.forStopwatch(
                spec.stopwatchSince,
                Notification.Metric.TimeDifference.FORMAT_CHRONOMETER,
            )
            !spec.secondaryStaticText.isNullOrBlank() -> Notification.Metric.FixedText(spec.secondaryStaticText)
            else -> null
        }
        val style = Notification.MetricStyle().addMetric(primary)
        if (secondaryValue != null) {
            style.addMetric(Notification.Metric(secondaryValue, spec.secondaryLabel))
        }
        builder.setStyle(style)
    }
}

/** Tracks active alert tags by run and source so acknowledgements clear the matching banners. */
internal class RunAlertTracker(private val maxTags: Int = 512) {
    private data class AlertEntry(
        val runId: String, val tag: String, val eventType: EventType, val sourceScope: String?,
    )

    private val entriesByTag = LinkedHashMap<String, AlertEntry>()

    @Synchronized
    fun record(runId: String?, tag: String, eventType: EventType, sourceScope: String? = null) {
        val cleanRunId = runId?.takeIf { it.isNotBlank() } ?: return
        entriesByTag.remove(tag)
        entriesByTag[tag] = AlertEntry(cleanRunId, tag, eventType, sourceScope)
        while (entriesByTag.size > maxTags) {
            val eldestKey = entriesByTag.entries.firstOrNull()?.key ?: break
            entriesByTag.remove(eldestKey)
        }
    }

    @Synchronized
    fun removeRun(runId: String, sourceScope: String? = null): Set<String> {
        if (runId.isBlank()) return emptySet()
        val matched = entriesByTag.values
            .filter { it.runId == runId && it.sourceScope == sourceScope }
            .mapTo(linkedSetOf()) { it.tag }
        matched.forEach(entriesByTag::remove)
        return matched
    }

    @Synchronized
    fun removeFailureAlerts(runIds: Collection<String>, sourceScope: String? = null): Set<String> {
        val targetRuns = runIds.filterTo(hashSetOf()) { it.isNotBlank() }
        if (targetRuns.isEmpty()) return emptySet()
        val matched = entriesByTag.values
            .filter { it.runId in targetRuns && it.sourceScope == sourceScope && it.eventType in failureAlertEvents }
            .mapTo(linkedSetOf()) { it.tag }
        matched.forEach(entriesByTag::remove)
        return matched
    }
}
