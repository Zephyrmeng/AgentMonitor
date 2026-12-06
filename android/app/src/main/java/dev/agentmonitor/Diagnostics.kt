package dev.agentmonitor

import android.content.SharedPreferences
import android.os.Build
import java.time.Instant
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

internal class Diagnostics(
    private val preferences: SharedPreferences,
    scope: CoroutineScope? = null,
    debounceMs: Long = 1_000L,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO,
) {
    private val stateLock = Any()
    private val writeLock = Any()
    private val value = MutableStateFlow(
        preferences.getString("diagnostics", "").orEmpty().lineSequence().filter(String::isNotBlank)
            .take(120).toList(),
    )
    val records = value.asStateFlow()
    private var dirty = false
    private val runner = scope?.let { CoalescedIoRunner(it, debounceMs, ioDispatcher, ::drainOnce) }

    fun record(message: String) {
        val stamp = DisplayMapper.time(Instant.now())
        val line = "$stamp  $message"
        val updated = synchronized(stateLock) {
            val current = value.value
            val next = ArrayList<String>(minOf(120, current.size + 1))
            next.add(line)
            val limit = minOf(current.size, 119)
            for (i in 0 until limit) next.add(current[i])
            value.value = next
            dirty = true
            next
        }
        val ioRunner = runner
        if (ioRunner != null) {
            ioRunner.schedule()
        } else {
            synchronized(writeLock) {
                preferences.edit().putString("diagnostics", updated.joinToString("\n")).apply()
                synchronized(stateLock) { dirty = false }
            }
        }
    }

    fun requestFlush() {
        val ioRunner = runner ?: return
        if (synchronized(stateLock) { dirty }) ioRunner.schedule(immediate = true)
    }

    fun flushNow() {
        runner?.flushNow() ?: drainOnce()
    }

    private fun drainOnce(): Boolean = synchronized(writeLock) {
        val lines = synchronized(stateLock) {
            if (!dirty) return@synchronized null
            dirty = false
            value.value
        } ?: return false
        preferences.edit().putString("diagnostics", lines.joinToString("\n")).apply()
        synchronized(stateLock) { dirty }
    }
}

internal object DeviceInfo {
    val apiLevel = Build.VERSION.SDK_INT
    val display = Build.DISPLAY
    val hyperOs: String? by lazy {
        // Some builds block this read through Android's non-SDK API restrictions.
        try {
            Class.forName("android.os.SystemProperties")
                .getMethod("get", String::class.java)
                .invoke(null, "ro.miui.ui.version.name")
                ?.toString()?.takeIf(String::isNotBlank)
        } catch (_: ReflectiveOperationException) {
            null
        } catch (_: SecurityException) {
            null
        }
    }
}
