package dev.agentmonitor

import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.os.Bundle

class AgentStripWidgetProvider : AppWidgetProvider() {
    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        if (appWidgetIds.isEmpty()) return
        updateWidgets(context, appWidgetManager, appWidgetIds, force = true)
    }

    override fun onAppWidgetOptionsChanged(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetId: Int,
        newOptions: Bundle,
    ) {
        updateSingle(context, appWidgetManager, appWidgetId, readWidgetStatus(context), newOptions, force = true)
    }

    override fun onDeleted(context: Context, appWidgetIds: IntArray) {
        super.onDeleted(context, appWidgetIds)
        WidgetRenderCache.evict(appWidgetIds)
    }

    companion object {
        internal fun refreshAll(context: Context): Boolean =
            refreshFor(context, AgentStripWidgetProvider::class.java, forcedBackdrop = null)

        internal fun refreshFor(
            context: Context,
            providerClass: Class<out AppWidgetProvider>,
            forcedBackdrop: WidgetBackdropStyle?,
        ): Boolean {
            val manager = AppWidgetManager.getInstance(context) ?: return false
            val ids = manager.getAppWidgetIds(ComponentName(context, providerClass))
            if (ids.isEmpty()) return false
            return updateWidgets(context, manager, ids, forcedBackdrop, force = false)
        }

        internal fun updateWidgets(
            context: Context,
            manager: AppWidgetManager,
            ids: IntArray,
            forcedBackdrop: WidgetBackdropStyle? = null,
            force: Boolean = true,
        ): Boolean {
            val status = readWidgetStatus(context, forcedBackdrop)
            var updated = false
            for (id in ids) {
                val options = manager.getAppWidgetOptions(id)
                if (updateSingle(context, manager, id, status, options, force)) updated = true
            }
            return updated
        }

        internal fun updateSingle(
            context: Context,
            manager: AppWidgetManager,
            appWidgetId: Int,
            status: WidgetStatus,
            options: Bundle?,
            force: Boolean = true,
            cache: WidgetRenderFingerprintStore = WidgetRenderCache,
        ): Boolean {
            val metrics = readSingleRowMetrics(context, options, status.fontScale, DEFAULT_STRIP_4X1_WIDTH_DP)
            val state = planStrip4x1(status, metrics)
            val fingerprint = StampedWidgetFingerprint(state, WidgetEnvironmentStamp.from(context, status.fontScale), status.hostShortName)
            if (cache.shouldSkip(appWidgetId, WidgetFormat.STRIP_4X1, fingerprint, force)) return false
            manager.updateAppWidget(appWidgetId, renderStrip4x1(context, appWidgetId, state))
            cache.record(appWidgetId, WidgetFormat.STRIP_4X1, fingerprint)
            return true
        }
    }
}
