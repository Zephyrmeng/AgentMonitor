package dev.agentmonitor

import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.pm.PackageManager
import android.os.Bundle

/**
 * Pure retirement decision helper: only disable a legacy comparison provider when no active home
 * screen instance references it and it is not already disabled.
 */
internal fun shouldDisableLegacyWidgetProvider(activeWidgetIds: IntArray, currentEnabledState: Int): Boolean =
    activeWidgetIds.isEmpty() && currentEnabledState != PackageManager.COMPONENT_ENABLED_STATE_DISABLED

/**
 * Lossless dual-guard retirement for legacy v13 `*WhiteWidget*` comparison providers:
 * 1. XML declares `android:widgetFeatures="hide_from_picker"` so modern launchers hide them immediately.
 * 2. Runtime reconciliation disables any unused provider once `getAppWidgetIds()` is empty while
 *    keeping active home screen instances alive and refreshing seamlessly.
 */
internal object LegacyWidgetRetirement {
    private val legacyProviders: List<Class<*>> = listOf(
        AgentStatusWhiteWidgetReceiver::class.java,
        AgentCompactWhiteWidgetReceiver::class.java,
        AgentMiniWhiteWidgetProvider::class.java,
        AgentStripWhiteWidgetProvider::class.java,
    )

    fun reconcile(context: Context) {
        for (providerClass in legacyProviders) {
            disableIfUnused(context, providerClass)
        }
    }

    fun disableIfUnused(context: Context, providerClass: Class<*>) {
        try {
            val appContext = context.applicationContext ?: context
            val manager = AppWidgetManager.getInstance(appContext) ?: return
            val component = ComponentName(appContext, providerClass)
            val activeIds = manager.getAppWidgetIds(component)
            val pm = appContext.packageManager
            val currentState = pm.getComponentEnabledSetting(component)
            if (shouldDisableLegacyWidgetProvider(activeIds, currentState)) {
                pm.setComponentEnabledSetting(
                    component,
                    PackageManager.COMPONENT_ENABLED_STATE_DISABLED,
                    PackageManager.DONT_KILL_APP,
                )
            }
        } catch (_: RuntimeException) {
            // Restricted or test contexts may lack AppWidgetManager / PackageManager state.
        }
    }
}

class AgentStatusWhiteWidgetReceiver : AppWidgetProvider() {
    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        WidgetBoardUpdater.updateWidgets(
            context, appWidgetManager, appWidgetIds, WidgetFormat.BOARD, WidgetBackdropStyle.PURE_WHITE, force = true,
        )
    }

    override fun onAppWidgetOptionsChanged(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetId: Int,
        newOptions: Bundle,
    ) {
        val status = readWidgetStatus(context, WidgetBackdropStyle.PURE_WHITE)
        WidgetBoardUpdater.updateSingle(context, appWidgetManager, appWidgetId, status, newOptions, WidgetFormat.BOARD, force = true)
    }

    override fun onDeleted(context: Context, appWidgetIds: IntArray) {
        super.onDeleted(context, appWidgetIds)
        WidgetRenderCache.evict(appWidgetIds)
    }

    override fun onDisabled(context: Context) {
        super.onDisabled(context)
        LegacyWidgetRetirement.disableIfUnused(context, AgentStatusWhiteWidgetReceiver::class.java)
    }

    companion object {
        internal fun refreshAll(context: Context): Boolean =
            WidgetBoardUpdater.refreshFor(
                context, AgentStatusWhiteWidgetReceiver::class.java, WidgetFormat.BOARD, WidgetBackdropStyle.PURE_WHITE,
            )
    }
}

class AgentCompactWhiteWidgetReceiver : AppWidgetProvider() {
    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        WidgetBoardUpdater.updateWidgets(
            context, appWidgetManager, appWidgetIds, WidgetFormat.COMPACT, WidgetBackdropStyle.PURE_WHITE, force = true,
        )
    }

    override fun onAppWidgetOptionsChanged(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetId: Int,
        newOptions: Bundle,
    ) {
        val status = readWidgetStatus(context, WidgetBackdropStyle.PURE_WHITE)
        WidgetBoardUpdater.updateSingle(context, appWidgetManager, appWidgetId, status, newOptions, WidgetFormat.COMPACT, force = true)
    }

    override fun onDeleted(context: Context, appWidgetIds: IntArray) {
        super.onDeleted(context, appWidgetIds)
        WidgetRenderCache.evict(appWidgetIds)
    }

    override fun onDisabled(context: Context) {
        super.onDisabled(context)
        LegacyWidgetRetirement.disableIfUnused(context, AgentCompactWhiteWidgetReceiver::class.java)
    }

    companion object {
        internal fun refreshAll(context: Context): Boolean =
            WidgetBoardUpdater.refreshFor(
                context, AgentCompactWhiteWidgetReceiver::class.java, WidgetFormat.COMPACT, WidgetBackdropStyle.PURE_WHITE,
            )
    }
}

class AgentMiniWhiteWidgetProvider : AppWidgetProvider() {
    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        if (appWidgetIds.isEmpty()) return
        AgentMiniWidgetProvider.updateWidgets(context, appWidgetManager, appWidgetIds, WidgetBackdropStyle.PURE_WHITE, force = true)
    }

    override fun onAppWidgetOptionsChanged(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetId: Int,
        newOptions: Bundle,
    ) {
        val status = readWidgetStatus(context, WidgetBackdropStyle.PURE_WHITE)
        AgentMiniWidgetProvider.updateSingle(context, appWidgetManager, appWidgetId, status, newOptions, force = true)
    }

    override fun onDeleted(context: Context, appWidgetIds: IntArray) {
        super.onDeleted(context, appWidgetIds)
        WidgetRenderCache.evict(appWidgetIds)
    }

    override fun onDisabled(context: Context) {
        super.onDisabled(context)
        LegacyWidgetRetirement.disableIfUnused(context, AgentMiniWhiteWidgetProvider::class.java)
    }

    companion object {
        internal fun refreshAll(context: Context): Boolean =
            AgentMiniWidgetProvider.refreshFor(context, AgentMiniWhiteWidgetProvider::class.java, WidgetBackdropStyle.PURE_WHITE)
    }
}

class AgentStripWhiteWidgetProvider : AppWidgetProvider() {
    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        if (appWidgetIds.isEmpty()) return
        AgentStripWidgetProvider.updateWidgets(context, appWidgetManager, appWidgetIds, WidgetBackdropStyle.PURE_WHITE, force = true)
    }

    override fun onAppWidgetOptionsChanged(
        context: Context,
        appWidgetManager: AppWidgetManager,
        appWidgetId: Int,
        newOptions: Bundle,
    ) {
        val status = readWidgetStatus(context, WidgetBackdropStyle.PURE_WHITE)
        AgentStripWidgetProvider.updateSingle(context, appWidgetManager, appWidgetId, status, newOptions, force = true)
    }

    override fun onDeleted(context: Context, appWidgetIds: IntArray) {
        super.onDeleted(context, appWidgetIds)
        WidgetRenderCache.evict(appWidgetIds)
    }

    override fun onDisabled(context: Context) {
        super.onDisabled(context)
        LegacyWidgetRetirement.disableIfUnused(context, AgentStripWhiteWidgetProvider::class.java)
    }

    companion object {
        internal fun refreshAll(context: Context): Boolean =
            AgentStripWidgetProvider.refreshFor(context, AgentStripWhiteWidgetProvider::class.java, WidgetBackdropStyle.PURE_WHITE)
    }
}
