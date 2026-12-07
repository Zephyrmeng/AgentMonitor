package dev.agentmonitor

import android.app.Application
import android.content.Context
import android.content.res.Configuration

class MonitorApplication : Application() {
    internal lateinit var monitor: MonitorRuntime
        private set

    override fun onCreate() {
        super.onCreate()
        monitor = MonitorRuntime(this)
        val systemDark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES
        val initialDark = when (monitor.appearance.effectiveThemeMode.value) {
            ThemeMode.SYSTEM -> systemDark
            ThemeMode.LIGHT -> false
            ThemeMode.DARK -> true
        }
        monitor.runDeferredStartupIo(delayMs = 0L) { AgentHaloBitmapCache.prewarm(this, initialDark) }
        monitor.runDeferredStartupIo(delayMs = 1_500L) { LegacyWidgetRetirement.reconcile(this) }
    }
}

internal val Context.monitor: MonitorRuntime
    get() = (applicationContext as MonitorApplication).monitor
