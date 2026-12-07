package dev.agentmonitor

import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.Context
import android.os.Bundle

class AgentCompactWidgetReceiver : AppWidgetProvider() {
    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        WidgetBoardUpdater.updateWidgets(context, appWidgetManager, appWidgetIds, WidgetFormat.COMPACT, force = true)
    }

    override fun onAppWidgetOptionsChanged(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetId: Int,
        newOptions: Bundle,
    ) {
        WidgetBoardUpdater.updateSingle(
            context, appWidgetManager, appWidgetId, readWidgetStatus(context), newOptions, WidgetFormat.COMPACT, force = true,
        )
    }

    override fun onDeleted(context: Context, appWidgetIds: IntArray) {
        super.onDeleted(context, appWidgetIds)
        WidgetRenderCache.evict(appWidgetIds)
    }

    companion object {
        internal fun refreshAll(context: Context): Boolean =
            WidgetBoardUpdater.refreshFor(context, AgentCompactWidgetReceiver::class.java, WidgetFormat.COMPACT)
    }
}
