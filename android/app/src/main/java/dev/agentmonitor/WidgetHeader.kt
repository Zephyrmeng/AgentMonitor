package dev.agentmonitor

import android.content.Context
import android.graphics.Paint
import android.graphics.Typeface
import android.text.Layout
import android.text.StaticLayout
import android.text.TextPaint
import android.util.TypedValue
import androidx.compose.runtime.Composable
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.glance.GlanceModifier
import androidx.glance.appwidget.cornerRadius
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Box
import androidx.glance.layout.Row
import androidx.glance.layout.Spacer
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.height
import androidx.glance.layout.padding
import androidx.glance.layout.width
import androidx.glance.semantics.contentDescription
import androidx.glance.semantics.semantics
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import androidx.glance.unit.ColorProvider
import java.time.LocalDate
import java.time.ZoneId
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

internal fun widgetHealth(link: LinkHealth, sample: Boolean): String {
    val label = when (link) {
        LinkHealth.ONLINE -> "电脑在线"
        LinkHealth.RELAY_DISCONNECTED -> "○ 中继断开"
        LinkHealth.COLLECTOR_STALE -> "○ 心跳过期"
        LinkHealth.UNSYNCED -> "○ 同步中"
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

@Composable
internal fun WidgetHeader(context: Context, plan: WidgetHeaderPlan, density: Float, health: String,
                          online: Boolean, times: WidgetTimes, badge: WidgetBadge) {
    val labelStyle = TextStyle(fontSize = plan.labelSp.sp, color = ColorProvider(R.color.text_primary),
        fontWeight = FontWeight.Bold)
    val timeStyle = TextStyle(fontSize = plan.timeSp.sp, color = ColorProvider(R.color.text_secondary))
    val background = when (badge.colorRes) {
        R.color.attention -> R.color.attention_soft
        R.color.failed -> R.color.failed_soft
        R.color.running -> R.color.running_soft
        R.color.ended -> R.color.ended_soft
        else -> R.color.stale_soft
    }
    for ((index, height) in plan.lineHeightsPx.withIndex()) {
        Row(GlanceModifier.fillMaxWidth().height((height / density).dp),
            verticalAlignment = Alignment.Vertical.CenterVertically) {
            if (index == 0) {
                if (online) {
                    Spacer(GlanceModifier.width(7.dp).height(7.dp)
                        .background(ColorProvider(R.color.widget_running_marker)).cornerRadius(4.dp))
                    Spacer(GlanceModifier.width(5.dp))
                }
                Text(health, style = labelStyle)
                Spacer(GlanceModifier.width(4.dp))
            }
            val time = when {
                index == 0 && !plan.splitTimes -> times.together(plan.short, online)
                index == 0 -> times.dataLabel(true)
                index == 1 && plan.splitTimes -> times.macLabel(true)
                else -> null
            }
            Box(GlanceModifier.defaultWeight(), contentAlignment = Alignment.CenterStart) {
                if (time != null) {
                    val description = when {
                        !plan.splitTimes -> times.description
                        index == 0 -> "数据截至${times.data}"
                        else -> "电脑最后心跳${times.mac}"
                    }
                    Text(time, GlanceModifier.semantics { contentDescription = description }, style = timeStyle)
                }
            }
            if (index == plan.lineHeightsPx.lastIndex) {
                if (time != null) Spacer(GlanceModifier.width(4.dp))
                Text(badge.label, GlanceModifier.background(ColorProvider(background)).cornerRadius(12.dp)
                    .open(context, badge.route).padding(horizontal = 8.dp, vertical = 2.dp),
                    style = labelStyle.copy(color = ColorProvider(badge.colorRes)))
            }
        }
    }
}
