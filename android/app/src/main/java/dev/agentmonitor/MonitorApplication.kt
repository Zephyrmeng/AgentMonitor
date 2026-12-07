package dev.agentmonitor

import android.app.Application
import android.content.Context

class MonitorApplication : Application() {
    internal lateinit var monitor: MonitorRuntime
        private set

    override fun onCreate() {
        super.onCreate()
        monitor = MonitorRuntime(this)
        LegacyWidgetRetirement.reconcile(this)
    }
}

internal val Context.monitor: MonitorRuntime
    get() = (applicationContext as MonitorApplication).monitor
