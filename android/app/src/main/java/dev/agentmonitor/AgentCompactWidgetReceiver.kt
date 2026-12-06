package dev.agentmonitor

import androidx.glance.appwidget.GlanceAppWidgetReceiver

class AgentCompactWidgetReceiver : GlanceAppWidgetReceiver() {
    override val glanceAppWidget = AgentCompactGlanceWidget()
}
