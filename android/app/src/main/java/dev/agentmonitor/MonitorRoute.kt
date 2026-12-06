package dev.agentmonitor

import android.content.Context
import android.content.Intent
import android.net.Uri

internal sealed class MonitorRoute(val action: String) {
    data object ResumeMonitoring : MonitorRoute("dev.agentmonitor.action.RESUME_MONITORING")
    data object Overview : MonitorRoute(ACTION_OPEN_OVERVIEW)
    data object Attention : MonitorRoute(ACTION_OPEN_ATTENTION)
    data object StatusSmart : MonitorRoute(ACTION_OPEN_STATUS)
    data class RunDetail(val runId: String, val sourceScope: String? = null) : MonitorRoute(ACTION_OPEN_RUN) {
        init { require(SnapshotValidator.id.matches(runId)) }
    }

    fun toIntent(context: Context, eventId: String? = null): Intent = Intent(context, if (this == ResumeMonitoring) ResumeMonitoringActivity::class.java else MainActivity::class.java).also {
        it.action = action
        // Identifier participates in PendingIntent identity, including two different run cards.
        if (this is RunDetail) {
            it.identifier = if (sourceScope != null) "$sourceScope:$runId" else runId
            it.putExtra(EXTRA_RUN_ID, runId)
            if (sourceScope != null) it.putExtra(EXTRA_SOURCE_SCOPE, sourceScope)
        }
        if (eventId != null) {
            val uriId = if (this is RunDetail && sourceScope != null) "$sourceScope:$eventId" else eventId
            it.data = Uri.parse("agentmonitor-notice://event/${Uri.encode(uriId)}")
        }
        it.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
    }

    fun consume(
        exitSample: () -> Unit,
        activeScope: String? = null,
        readLiveSnapshot: () -> MonitorSnapshot?,
    ): ResolvedMonitorRoute {
        val openLive = opensLiveData()
        val liveSnapshot = if (openLive) {
            exitSample()
            readLiveSnapshot()
        } else null
        return ResolvedMonitorRoute(openLive, destination(liveSnapshot, activeScope))
    }

    private fun opensLiveData(): Boolean = this == StatusSmart || this is RunDetail

    fun destination(liveSnapshot: MonitorSnapshot?, activeScope: String? = null): RouteDestination = when (this) {
        Overview, ResumeMonitoring -> RouteDestination(Tab.OVERVIEW)
        Attention -> RouteDestination(Tab.ATTENTION)
        StatusSmart -> {
            val summary = liveSnapshot?.summary
            val needsAttention = summary != null && (summary.pendingAttentionCount > 0 || summary.failedCount > 0)
            RouteDestination(if (needsAttention) Tab.ATTENTION else Tab.OVERVIEW)
        }
        is RunDetail -> {
            val scopeMatches = sourceScope == null || activeScope == null || sourceScope == activeScope
            RouteDestination(Tab.ATTENTION,
                runId.takeIf { id -> scopeMatches && liveSnapshot?.runs.orEmpty().any { it.runId == id } })
        }
    }

    companion object {
        const val ACTION_OPEN_OVERVIEW = "dev.agentmonitor.action.OPEN_OVERVIEW"
        const val ACTION_OPEN_ATTENTION = "dev.agentmonitor.action.OPEN_ATTENTION"
        const val ACTION_OPEN_STATUS = "dev.agentmonitor.action.OPEN_STATUS"
        const val ACTION_OPEN_RUN = "dev.agentmonitor.action.OPEN_RUN"

        private const val EXTRA_RUN_ID = "runId"
        private const val EXTRA_SOURCE_SCOPE = "sourceScope"

        fun forAlert(type: EventType, runId: String?, sourceScope: String? = null): MonitorRoute = when (type) {
            EventType.APPROVAL_REQUESTED, EventType.REPLY_REQUESTED, EventType.RUN_FAILED,
            EventType.TURN_FAILED, EventType.STOP_FAILURE ->
                if (runId != null && SnapshotValidator.id.matches(runId)) RunDetail(runId, sourceScope) else Overview
            else -> Overview
        }

        fun parse(intent: Intent?): MonitorRoute? =
            parse(intent?.action, intent?.getStringExtra(EXTRA_RUN_ID), intent?.identifier, intent?.getStringExtra(EXTRA_SOURCE_SCOPE))

        fun parse(action: String?, runId: String?, identifier: String? = null, sourceScope: String? = null): MonitorRoute? = when (action) {
            ACTION_OPEN_OVERVIEW -> Overview
            ACTION_OPEN_ATTENTION -> Attention
            ACTION_OPEN_STATUS -> StatusSmart
            ACTION_OPEN_RUN -> {
                val id = runId ?: identifier?.substringAfterLast(':')
                if (id != null && SnapshotValidator.id.matches(id)) RunDetail(id, sourceScope) else Attention
            }
            else -> null
        }
    }
}

internal data class RouteDestination(val tab: Tab, val runId: String? = null)
internal data class ResolvedMonitorRoute(val openLive: Boolean, val destination: RouteDestination)
