package dev.agentmonitor

import android.content.Context
import android.graphics.Paint
import android.graphics.Typeface
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import android.util.TypedValue
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import kotlin.math.ceil

internal data class WidgetTimes(
    val data: String, val mac: String, val sameMinute: Boolean = false, val verified: Boolean = false,
) {
    fun dataLabel(short: Boolean) = (if (short) "数 " else "数据 ") + data
    fun macLabel(short: Boolean) = (if (short) "心 " else "心跳 ") + mac
    fun isSingleLabel(online: Boolean = false): Boolean =
        verified || sameMinute || (online && (mac != "—" || data != "—"))
    fun together(short: Boolean, online: Boolean = false): String = when {
        verified -> if (data == "—") "尚未同步" else "最后更新 $data"
        sameMinute -> "同步 $data"
        online -> (mac.takeIf { it != "—" } ?: data.takeIf { it != "—" })?.let { "同步 $it" }
            ?: "${dataLabel(short)} · ${macLabel(short)}"
        else -> "${dataLabel(short)} · ${macLabel(short)}"
    }
    val description get() = if (verified) together(false) else "数据截至${data}，电脑最后心跳${mac}"
}

internal fun widgetTimes(
    snapshot: MonitorSnapshot?,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
): WidgetTimes {
    val data = DisplayMapper.displayMinutes(snapshot?.dataAsOf, zone, today)
    val mac = DisplayMapper.displayMinutes(snapshot?.macLastSeenAt, zone, today)
    val sameMinute = data != "—" && data == mac &&
        DisplayMapper.instant(snapshot?.dataAsOf)?.atZone(zone)?.toLocalDate() ==
        DisplayMapper.instant(snapshot?.macLastSeenAt)?.atZone(zone)?.toLocalDate()
    return WidgetTimes(data, mac, sameMinute)
}

private val DEFAULT_WIDGET_HOST_LABELS = setOf(
    "电脑", "我的电脑", "默认电脑", "默认远程", "远程中继", "局域网电脑",
    "default-remote", "localhost", "127.0.0.1",
)

internal fun resolveWidgetHostShortName(
    displayName: String?,
    endpoint: String? = null,
    profileCount: Int = 1,
    isSample: Boolean = false,
): String? {
    if (isSample || displayName.isNullOrBlank()) return null
    val trimmed = displayName.trim()
        .removeSuffix(".local")
        .removeSuffix(".lan")
        .trim()
    if (trimmed.isEmpty() || trimmed.lowercase(Locale.ROOT) in DEFAULT_WIDGET_HOST_LABELS) return null
    val endpointSummary = endpoint?.let(::summarizeProfileEndpoint)
    if (profileCount <= 1 && endpointSummary != null && trimmed.equals(endpointSummary, ignoreCase = true)) {
        return null
    }
    val withoutParen = trimmed.substringBefore(" (").substringBefore("（").trim().ifEmpty { trimmed }
    return if (withoutParen.length <= 10) withoutParen else "${withoutParen.take(9)}…"
}

internal fun widgetHealth(link: LinkHealth, sample: Boolean, hostShortName: String? = null): String {
    val host = hostShortName?.trim()?.takeIf { it.isNotEmpty() }
    val label = if (host == null) {
        when (link) {
            LinkHealth.ONLINE -> "电脑在线"
            LinkHealth.RELAY_DISCONNECTED -> "○ 中继断开"
            LinkHealth.COLLECTOR_STALE -> "○ 心跳过期"
            LinkHealth.UNSYNCED -> "○ 同步中"
        }
    } else {
        when (link) {
            LinkHealth.ONLINE -> "$host · 在线"
            LinkHealth.RELAY_DISCONNECTED -> "○ $host · 断开"
            LinkHealth.COLLECTOR_STALE -> "○ $host · 过期"
            LinkHealth.UNSYNCED -> "○ $host · 同步中"
        }
    }
    return if (sample) "$label · 样张" else label
}

internal data class TextExtent(val width: Int, val height: Int)
internal typealias MeasureWidgetText = (String, Float, Boolean) -> TextExtent

internal fun widgetTextMeasurer(context: Context): MeasureWidgetText {
    val metrics = context.resources.displayMetrics
    val paint = TextPaint(Paint.ANTI_ALIAS_FLAG)
    return { text, sp, bold ->
        paint.typeface = if (bold) Typeface.DEFAULT_BOLD else Typeface.DEFAULT
        paint.textSize = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_SP, sp, metrics)
        val width = ceil(Layout.getDesiredWidth(text, paint)).toInt() + 1
        val layout = StaticLayout.Builder.obtain(text, 0, text.length, paint, width)
            .setIncludePad(true).setUseLineSpacingFromFallbacks(true).build()
        TextExtent(width, layout.height)
    }
}

internal data class WidgetHeaderPlan(
    val short: Boolean, val splitTimes: Boolean, val badgeBelow: Boolean,
    val labelSp: Float, val timeSp: Float, val lineHeightsPx: List<Int>,
) {
    val heightPx = lineHeightsPx.sum()
}

internal fun planWidgetHeader(
    metrics: WidgetMetrics, format: WidgetFormat, health: String, online: Boolean,
    times: WidgetTimes, badge: String, measure: MeasureWidgetText,
): WidgetHeaderPlan {
    val width = metrics.innerWidthPx(format)
    val height = metrics.innerHeightPx(format)
    val gap = metrics.px(4)
    fun candidate(short: Boolean, scale: Float): WidgetHeaderPlan? {
        val labelSp = (if (short) 11 else 12) * scale
        val timeSp = 10.5f * scale
        val link = measure(health, labelSp, true)
        val left = link.width + if (online) metrics.px(7) + metrics.px(5) else 0
        val pill = measure(badge, labelSp, true)
        val pillWidth = pill.width + 2 * metrics.px(8)
        val pillHeight = pill.height + 2 * metrics.px(2)
        val clock = measure(times.together(short, online), timeSp, false)
        val split = !times.isSingleLabel(online) && left + gap + clock.width > width
        val below = split || left + clock.width + pillWidth + 2 * gap > width
        if (!short && below) return null
        val data = if (split) measure(times.dataLabel(true), timeSp, false) else clock
        val mac = if (split) measure(times.macLabel(true), timeSp, false) else null
        if (left + gap + data.width > width || pillWidth > width || (mac?.width ?: 0) > width) return null
        val heights = buildList {
            val first = maxOf(link.height, if (online) metrics.px(7) else 0, data.height)
            add(if (below) first else maxOf(first, pillHeight))
            if (mac != null && mac.width + gap + pillWidth > width) add(mac.height)
            if (below) add(maxOf(pillHeight, if (size == 1) mac?.height ?: 0 else 0))
        }
        return WidgetHeaderPlan(short, split, below, labelSp, timeSp, heights).takeIf { it.heightPx <= height }
    }
    if (format == WidgetFormat.BOARD) candidate(false, 1f)?.let { return it }
    // Keep the requested font size through wrapping. Shrink only if an individual line cannot fit.
    for (step in 20 downTo 1) candidate(true, step / 20f)?.let { return it }
    // Hosts can report transient zero/tiny sizes while resizing.
    return WidgetHeaderPlan(true, true, true, .55f, .5f, listOf(0, 0, 0))
}
