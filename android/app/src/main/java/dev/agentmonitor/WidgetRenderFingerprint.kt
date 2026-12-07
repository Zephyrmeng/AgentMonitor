package dev.agentmonitor

import android.content.Context
import android.content.res.Configuration
import java.util.concurrent.ConcurrentHashMap

internal data class WidgetFingerprintKey(
    val appWidgetId: Int,
    val format: WidgetFormat,
)

internal data class WidgetEnvironmentStamp(
    val nightModeBits: Int,
    val fontScaleBits: Int,
    val densityBits: Int,
) {
    companion object {
        fun from(context: Context, fontScale: Float = context.resources.configuration.fontScale): WidgetEnvironmentStamp {
            val nightBits = context.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK
            return WidgetEnvironmentStamp(
                nightModeBits = nightBits,
                fontScaleBits = fontScale.toRawBits(),
                densityBits = context.resources.displayMetrics.density.toRawBits(),
            )
        }
    }
}

internal data class StampedWidgetFingerprint<T>(
    val state: T,
    val env: WidgetEnvironmentStamp,
    val hostShortName: String? = null,
)

/**
 * Per-(appWidgetId, format) in-memory render fingerprint store.
 *
 * Launcher callbacks (`onUpdate` / `onAppWidgetOptionsChanged`) pass `force = true` so newly
 * bound or resized `AppWidgetHostView` instances always receive a fresh `RemoteViews` tree.
 * Background telemetry ticks pass `force = false`; identical rendered states short-circuit with
 * zero `RemoteViews` allocations and zero `AppWidgetManager` Binder IPC calls.
 */
internal class WidgetRenderFingerprintStore {
    private val lastRendered = ConcurrentHashMap<WidgetFingerprintKey, Any>()

    fun shouldSkip(appWidgetId: Int, format: WidgetFormat, fingerprint: Any, force: Boolean): Boolean {
        if (force) return false
        return lastRendered[WidgetFingerprintKey(appWidgetId, format)] == fingerprint
    }

    fun record(appWidgetId: Int, format: WidgetFormat, fingerprint: Any) {
        lastRendered[WidgetFingerprintKey(appWidgetId, format)] = fingerprint
    }

    fun evict(appWidgetIds: IntArray) {
        if (appWidgetIds.isEmpty()) return
        for (id in appWidgetIds) {
            for (format in WidgetFormat.entries) {
                lastRendered.remove(WidgetFingerprintKey(id, format))
            }
        }
    }

    fun size(): Int = lastRendered.size

    fun clear() {
        lastRendered.clear()
    }
}

internal val WidgetRenderCache = WidgetRenderFingerprintStore()
