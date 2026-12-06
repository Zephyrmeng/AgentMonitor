package dev.agentmonitor

import androidx.glance.appwidget.GlanceAppWidgetReceiver

class AgentStatusWidgetReceiver : GlanceAppWidgetReceiver() {
    override val glanceAppWidget = AgentStatusGlanceWidget()
}
