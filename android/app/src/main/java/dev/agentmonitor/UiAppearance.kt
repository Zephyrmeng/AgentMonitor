package dev.agentmonitor

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.SharedPreferences
import android.database.ContentObserver
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.Settings
import android.view.WindowManager
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.core.content.ContextCompat
import java.util.function.Consumer

enum class ThemeMode(val storageKey: String, val label: String) {
    SYSTEM("system", "跟随系统"), LIGHT("light", "浅色"), DARK("dark", "深色"),
}

enum class EffectMode(val storageKey: String, val label: String) {
    AUTO("auto", "自动"), SOFT_GLASS("soft_glass", "柔光玻璃"), LOW_EFFECT("low_effect", "低效果"),
}

enum class WidgetBackdropStyle(val storageKey: String, val label: String) {
    PURE_WHITE("pure_white", "纯净实底"),
}

enum class OutcomeAlertLevel(val storageKey: String, val label: String) {
    HIGH("high", "强提醒"), SILENT("silent", "静默通知"), OFF("off", "关闭"),
}

enum class LiveUpdateTrigger(val storageKey: String, val label: String) {
    ALWAYS("always", "全程常驻"), ACTIVE_OR_ATTENTION("active", "运行或待处理时"),
    ATTENTION_ONLY("attention", "仅待处理或失败时"), OFF("off", "关闭"),
}

enum class LiveUpdateTextMode(val storageKey: String, val label: String) {
    ROTATE_SUMMARY("rotate", "多态轮播"), TOP_PRIORITY_COUNT("priority", "最高优先"),
    FOCUS_LABEL("focus", "单任务来源"),
}

enum class LiveUpdateStyleMode(val storageKey: String, val label: String) {
    COMPACT_LIST("compact_list", "紧凑明细"),
    METRIC_DASHBOARD("metric_dashboard", "数字仪表盘"),
}

enum class LiveUpdateRotateInterval(val prefValue: String, val seconds: Int, val label: String) {
    ONE_SECOND("1s", 1, "1 秒"),
    THREE_SECONDS("3s", 3, "3 秒"),
    FIVE_SECONDS("5s", 5, "5 秒");

    val intervalMs: Long get() = seconds * 1_000L

    companion object {
        fun fromPref(value: String?): LiveUpdateRotateInterval =
            entries.firstOrNull { it.prefValue == value } ?: FIVE_SECONDS
    }
}

enum class SampleScenario(val label: String, val shortLabel: String) {
    NONE("实时数据", "实时"),
    RUNNING_AND_PENDING("样张：运行与待处理", "运行+待处理"),
    RUNNING_ONLY("样张：仅运行中", "仅运行"),
    STALE_OFFLINE("样张：失联与过期", "失联/过期"),
}

@Immutable
data class SystemEffectSignals(
    val apiLevel: Int,
    val powerSaveMode: Boolean,
    val animatorDurationScale: Float,
    val crossWindowBlurEnabled: Boolean?,
)

@Immutable
data class ResolvedEffect(
    val useBackdropBlur: Boolean,
    val useLightSurfaceTint: Boolean,
    val reduceMotion: Boolean,
    val lowEffectReason: String?,
)

fun resolveEffect(mode: EffectMode, signals: SystemEffectSignals): ResolvedEffect {
    val animationsOff = signals.animatorDurationScale <= 0f
    return when {
        mode == EffectMode.LOW_EFFECT -> ResolvedEffect(false, false, true, "已开启低效果样式")
        mode == EffectMode.SOFT_GLASS -> if (signals.apiLevel >= 31) {
            ResolvedEffect(true, true, animationsOff, null)
        } else {
            ResolvedEffect(false, true, animationsOff, "Android 12 以下不支持背景柔化")
        }
        signals.powerSaveMode -> ResolvedEffect(false, false, true, "系统省电模式已开启")
        animationsOff -> ResolvedEffect(false, false, true, "系统已关闭动画效果")
        signals.apiLevel < 31 -> ResolvedEffect(false, true, false, "Android 12 以下使用静态样式")
        signals.crossWindowBlurEnabled == false -> ResolvedEffect(false, false, false, "系统当前已关闭模糊效果")
        else -> ResolvedEffect(true, true, false, null)
    }
}

internal fun shouldRefreshWidgetsOnBlurChange(lastObserved: Boolean?, current: Boolean?): Boolean =
    lastObserved != null && current != null && lastObserved != current

internal class CrossWindowBlurTracker {
    private val observations = LinkedHashMap<Any, Boolean>()
    private var lastObserved: Boolean? = null

    /** Updates active window observation and returns (currentActiveBlur, shouldRefreshWidgets). */
    fun update(owner: Any, signals: SystemEffectSignals?): Pair<Boolean?, Boolean> {
        observations.remove(owner)
        val observed = signals?.crossWindowBlurEnabled
        if (observed != null) observations[owner] = observed
        val shouldRefresh = shouldRefreshWidgetsOnBlurChange(lastObserved, observed)
        if (observed != null) lastObserved = observed
        return observations.values.lastOrNull() to shouldRefresh
    }
}

@Immutable
internal data class WidgetSystemSignals(
    val apiLevel: Int,
    val powerSaveMode: Boolean,
    val animatorDurationScale: Float,
    val crossWindowBlurEnabled: Boolean?,
)

internal enum class WidgetSurfaceStyle(val backgroundRes: Int) {
    SOFT_GLASS_STATIC(R.drawable.widget_pure_white_bg),
    LOW_EFFECT(R.drawable.widget_low_fx_bg),
}

internal fun resolveWidgetBackground(mode: EffectMode, signals: WidgetSystemSignals): WidgetSurfaceStyle =
    when {
        signals.powerSaveMode || mode == EffectMode.LOW_EFFECT -> WidgetSurfaceStyle.LOW_EFFECT
        mode == EffectMode.AUTO && (signals.animatorDurationScale <= 0f || signals.crossWindowBlurEnabled == false) ->
            WidgetSurfaceStyle.LOW_EFFECT
        else -> WidgetSurfaceStyle.SOFT_GLASS_STATIC
    }

// Some platform services or settings may be unavailable in a restricted context.
private inline fun <T> platformOr(default: T, read: () -> T): T = try {
    read()
} catch (_: RuntimeException) {
    default
}

internal fun readWidgetSystemSignals(
    context: Context,
    lastKnownCrossWindowBlur: Boolean? = null,
): WidgetSystemSignals = WidgetSystemSignals(
    apiLevel = Build.VERSION.SDK_INT,
    powerSaveMode = platformOr(false) {
        context.getSystemService(PowerManager::class.java)?.isPowerSaveMode ?: false
    },
    animatorDurationScale = platformOr(1f) {
        Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f)
    },
    crossWindowBlurEnabled = lastKnownCrossWindowBlur,
)

fun readSystemEffectSignals(context: Context): SystemEffectSignals {
    val common = readWidgetSystemSignals(context)
    val blur = if (Build.VERSION.SDK_INT >= 31 && context.isUiContext) platformOr(null) {
        context.getSystemService(WindowManager::class.java)?.isCrossWindowBlurEnabled
    } else null
    return SystemEffectSignals(common.apiLevel, common.powerSaveMode, common.animatorDurationScale, blur)
}

@Composable
internal fun rememberSystemEffectSignals(): SystemEffectSignals {
    val context = LocalContext.current
    var signals by remember(context) { mutableStateOf(readSystemEffectSignals(context)) }
    DisposableEffect(context) {
        fun refresh() { signals = readSystemEffectSignals(context) }
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) = refresh()
        }
        val filter = IntentFilter(PowerManager.ACTION_POWER_SAVE_MODE_CHANGED)
        val receiverRegistered = platformOr(false) {
            if (Build.VERSION.SDK_INT >= 33) {
                ContextCompat.registerReceiver(context, receiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
            } else {
                @Suppress("UnspecifiedRegisterReceiverFlag")
                context.registerReceiver(receiver, filter)
            }
            true
        }
        val observer = object : ContentObserver(Handler(Looper.getMainLooper())) {
            override fun onChange(selfChange: Boolean) = refresh()
        }
        val observerRegistered = platformOr(false) {
            context.contentResolver.registerContentObserver(
                Settings.Global.getUriFor(Settings.Global.ANIMATOR_DURATION_SCALE), false, observer,
            )
            true
        }
        val listener = Consumer<Boolean> { enabled -> signals = signals.copy(crossWindowBlurEnabled = enabled) }
        val windowManager = if (Build.VERSION.SDK_INT >= 31 && context.isUiContext) platformOr(null) {
            context.getSystemService(WindowManager::class.java)?.also {
                it.addCrossWindowBlurEnabledListener(listener)
            }
        } else null
        refresh()
        onDispose {
            if (Build.VERSION.SDK_INT >= 31) windowManager?.removeCrossWindowBlurEnabledListener(listener)
            if (observerRegistered) context.contentResolver.unregisterContentObserver(observer)
            if (receiverRegistered) context.unregisterReceiver(receiver)
        }
    }
    return signals
}

internal interface AppearanceKeyValueStore {
    fun read(key: String): String?
    fun write(key: String, value: String)
}

internal class AppearancePreferences(private val storage: AppearanceKeyValueStore) {
    constructor(preferences: SharedPreferences) : this(object : AppearanceKeyValueStore {
        override fun read(key: String) = preferences.getString(key, null)
        override fun write(key: String, value: String) {
            preferences.edit().putString(key, value).apply()
        }
    })

    var themeMode: ThemeMode
        get() = storage.read("theme_mode").let { key ->
            ThemeMode.entries.firstOrNull { it.storageKey == key } ?: ThemeMode.SYSTEM
        }
        set(value) = storage.write("theme_mode", value.storageKey)

    var effectMode: EffectMode
        get() = storage.read("effect_mode").let { key ->
            EffectMode.entries.firstOrNull { it.storageKey == key } ?: EffectMode.AUTO
        }
        set(value) = storage.write("effect_mode", value.storageKey)

    var widgetBackdropStyle: WidgetBackdropStyle
        get() = storage.read("widget_backdrop_style").let { key ->
            WidgetBackdropStyle.entries.firstOrNull { it.storageKey == key } ?: WidgetBackdropStyle.PURE_WHITE
        }
        set(value) = storage.write("widget_backdrop_style", value.storageKey)

    var widgetShowCounts: Boolean
        get() = storage.read("widget_show_counts")?.toBooleanStrictOrNull() ?: true
        set(value) = storage.write("widget_show_counts", value.toString())

    var turnEndedAlertLevel: OutcomeAlertLevel
        get() = storage.read("alert_turn_ended").let { key ->
            OutcomeAlertLevel.entries.firstOrNull { it.storageKey == key } ?: OutcomeAlertLevel.SILENT
        }
        set(value) = storage.write("alert_turn_ended", value.storageKey)

    var taskCompletedAlertLevel: OutcomeAlertLevel
        get() = storage.read("alert_task_completed").let { key ->
            OutcomeAlertLevel.entries.firstOrNull { it.storageKey == key } ?: OutcomeAlertLevel.SILENT
        }
        set(value) = storage.write("alert_task_completed", value.storageKey)

    var liveUpdateTrigger: LiveUpdateTrigger
        get() = storage.read("live_update_trigger").let { key ->
            LiveUpdateTrigger.entries.firstOrNull { it.storageKey == key } ?: LiveUpdateTrigger.ACTIVE_OR_ATTENTION
        }
        set(value) = storage.write("live_update_trigger", value.storageKey)

    var liveUpdateTextMode: LiveUpdateTextMode
        get() = storage.read("live_update_text_mode").let { key ->
            LiveUpdateTextMode.entries.firstOrNull { it.storageKey == key } ?: LiveUpdateTextMode.ROTATE_SUMMARY
        }
        set(value) = storage.write("live_update_text_mode", value.storageKey)

    var liveUpdateRotateInterval: LiveUpdateRotateInterval
        get() = LiveUpdateRotateInterval.fromPref(storage.read("live_update_rotate_interval"))
        set(value) = storage.write("live_update_rotate_interval", value.prefValue)

    var liveUpdateStyleMode: LiveUpdateStyleMode
        get() = storage.read("live_update_style_mode").let { key ->
            LiveUpdateStyleMode.entries.firstOrNull { it.storageKey == key } ?: LiveUpdateStyleMode.COMPACT_LIST
        }
        set(value) = storage.write("live_update_style_mode", value.storageKey)

    var quotaLowAlertEnabled: Boolean
        get() = storage.read("quota_low_alert_enabled")?.toBooleanStrictOrNull() ?: false
        set(value) = storage.write("quota_low_alert_enabled", value.toString())

    var quotaLowAlertThreshold: QuotaLowAlertThreshold
        get() = QuotaLowAlertThreshold.fromStorage(storage.read("quota_low_alert_threshold"))
        set(value) = storage.write("quota_low_alert_threshold", value.storageKey)
}
