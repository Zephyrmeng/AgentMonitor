package dev.agentmonitor

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.content.Context
import android.content.res.Configuration
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.view.View
import android.widget.RemoteViews
import kotlin.math.ceil
import kotlin.math.roundToInt

private const val MINI_FORMAT_SALT = 1
private const val STRIP_FORMAT_SALT = 2
internal const val DEFAULT_MINI_2X1_WIDTH_DP = 170f
internal const val DEFAULT_STRIP_4X1_WIDTH_DP = 352f
internal const val DEFAULT_SINGLE_ROW_HEIGHT_DP = 63f

internal fun mini2x1RootLayoutRes(shouldAutoFlip: Boolean): Int =
    if (shouldAutoFlip) R.layout.widget_mini_2x1 else R.layout.widget_mini_2x1_static

internal fun strip4x1RootLayoutRes(shouldAutoFlip: Boolean): Int =
    if (shouldAutoFlip) R.layout.widget_strip_4x1 else R.layout.widget_strip_4x1_static

internal fun <T> selectSlidesForRender(
    slides: List<T>,
    shouldAutoFlip: Boolean,
    displayIndexOffset: Int,
): List<Pair<Int, T>> {
    if (slides.isEmpty()) return emptyList()
    if (shouldAutoFlip) return slides.mapIndexed { index, slide -> index to slide }
    val selected = Math.floorMod(displayIndexOffset, slides.size)
    return listOf(selected to slides[selected])
}

internal fun alertPinReserveEndDp(pin: SingleRowAlertPin?, fontScale: Float): Int {
    if (pin == null) return 0
    val baseDp = when {
        pin.label.length >= 4 -> 36f
        pin.label.length == 3 -> 30f
        else -> 24f
    }
    val scale = fontScale.coerceAtLeast(1f)
    val fixedChromeDp = 8f
    val textWidthDp = (baseDp - fixedChromeDp).coerceAtLeast(12f)
    return ceil(fixedChromeDp + textWidthDp * scale).toInt()
}

internal fun readSingleRowMetrics(
    context: Context,
    options: Bundle?,
    fontScale: Float,
    defaultWidthDp: Float,
    defaultHeightDp: Float = DEFAULT_SINGLE_ROW_HEIGHT_DP,
): SingleRowMetrics {
    val portrait = context.resources.configuration.orientation != Configuration.ORIENTATION_LANDSCAPE
    val widthKey = if (portrait) AppWidgetManager.OPTION_APPWIDGET_MIN_WIDTH else AppWidgetManager.OPTION_APPWIDGET_MAX_WIDTH
    val heightKey = if (portrait) AppWidgetManager.OPTION_APPWIDGET_MAX_HEIGHT else AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT
    val rawWidth = options?.getInt(widthKey, 0)?.takeIf { it > 0 }
        ?: options?.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_WIDTH, 0)
        ?: 0
    val rawHeight = options?.getInt(heightKey, 0)?.takeIf { it > 0 }
        ?: options?.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT, 0)
        ?: 0
    val powerSave = try {
        context.getSystemService(PowerManager::class.java)?.isPowerSaveMode ?: false
    } catch (_: RuntimeException) {
        false
    }
    val animatorScale = try {
        Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f)
    } catch (_: RuntimeException) {
        1f
    }
    return SingleRowMetrics(
        widthDp = if (rawWidth > 0) rawWidth.toFloat() else defaultWidthDp,
        heightDp = if (rawHeight > 0) rawHeight.toFloat() else defaultHeightDp,
        fontScale = fontScale,
        reduceMotion = animatorScale == 0f || animatorScale < 0f,
        powerSave = powerSave,
    )
}

internal fun renderMini2x1(context: Context, appWidgetId: Int, state: Mini2x1UiState): RemoteViews {
    val root = RemoteViews(context.packageName, mini2x1RootLayoutRes(state.shouldAutoFlip))
    root.setInt(R.id.widget_mini_root, "setBackgroundResource", state.backgroundRes)
    val cardIntent = buildSingleRowPendingIntent(
        context,
        state.cardRoute,
        singleRowRequestCode(appWidgetId, slotIndex = 0, formatSalt = MINI_FORMAT_SALT),
    )
    root.setOnClickPendingIntent(R.id.widget_mini_root, cardIntent)

    val pin = state.alertPin
    if (pin != null) {
        root.setViewVisibility(R.id.widget_mini_alert_pin, View.VISIBLE)
        root.setTextViewText(R.id.widget_mini_alert_pin, pin.label)
        root.setColor(R.id.widget_mini_alert_pin, "setTextColor", pin.textColorRes)
        root.setInt(R.id.widget_mini_alert_pin, "setBackgroundResource", pin.bgRes)
    } else {
        root.setViewVisibility(R.id.widget_mini_alert_pin, View.GONE)
    }

    val reserveEndDp = alertPinReserveEndDp(pin, context.resources.configuration.fontScale)
    val reserveEndPx = (reserveEndDp * context.resources.displayMetrics.density).roundToInt()

    root.removeAllViews(R.id.widget_mini_flipper)
    val visibleSlides = selectSlidesForRender(state.slides, state.shouldAutoFlip, state.displayIndexOffset)
    for ((slotIndex, slide) in visibleSlides) {
        val slideRv = RemoteViews(context.packageName, R.layout.widget_mini_2x1_slide)
        slideRv.setImageViewResource(R.id.slide_badge_icon, slide.badgeIconRes)
        slideRv.setTextViewText(R.id.slide_title, slide.title)
        slideRv.setViewPadding(R.id.slide_title, 0, 0, reserveEndPx, 0)
        if (slide.pageLabel != null) {
            slideRv.setViewVisibility(R.id.slide_page, View.VISIBLE)
            slideRv.setTextViewText(R.id.slide_page, slide.pageLabel)
        } else {
            slideRv.setViewVisibility(R.id.slide_page, View.GONE)
        }
        if (slide.showSubtitle) {
            slideRv.setViewVisibility(R.id.slide_subtitle, View.VISIBLE)
            slideRv.setTextViewText(R.id.slide_subtitle, slide.subtitle)
            slideRv.setColor(R.id.slide_subtitle, "setTextColor", slide.subtitleColorRes)
        } else {
            slideRv.setViewVisibility(R.id.slide_subtitle, View.GONE)
        }
        slideRv.setContentDescription(R.id.slide_root, slide.accessibilityLabel)
        slideRv.setOnClickPendingIntent(
            R.id.slide_root,
            buildSingleRowPendingIntent(
                context,
                state.cardRoute,
                singleRowRequestCode(appWidgetId, slotIndex = slotIndex + 1, formatSalt = MINI_FORMAT_SALT),
            ),
        )
        root.addView(R.id.widget_mini_flipper, slideRv)
    }
    if (state.shouldAutoFlip && state.displayIndexOffset > 0) {
        root.setDisplayedChild(R.id.widget_mini_flipper, state.displayIndexOffset)
    }
    visibleSlides.firstOrNull()?.second?.let {
        root.setContentDescription(R.id.widget_mini_root, it.accessibilityLabel)
    }
    return root
}

internal fun renderStrip4x1(context: Context, appWidgetId: Int, state: Strip4x1UiState): RemoteViews {
    val root = RemoteViews(context.packageName, strip4x1RootLayoutRes(state.shouldAutoFlip))
    root.setInt(R.id.widget_strip_root, "setBackgroundResource", state.backgroundRes)

    root.removeAllViews(R.id.widget_strip_flipper)
    val visibleSlides = selectSlidesForRender(state.slides, state.shouldAutoFlip, state.displayIndexOffset)
    for ((slotIndex, slide) in visibleSlides) {
        val slideRv = RemoteViews(context.packageName, R.layout.widget_strip_4x1_slide)
        slideRv.setImageViewResource(R.id.slide_badge_icon, slide.badgeIconRes)
        slideRv.setTextViewText(R.id.slide_project, slide.projectName)
        if (slide.countLabel != null) {
            slideRv.setViewVisibility(R.id.slide_count, View.VISIBLE)
            slideRv.setTextViewText(R.id.slide_count, slide.countLabel)
        } else {
            slideRv.setViewVisibility(R.id.slide_count, View.GONE)
        }
        if (slide.pageLabel != null) {
            slideRv.setViewVisibility(R.id.slide_page, View.VISIBLE)
            slideRv.setTextViewText(R.id.slide_page, slide.pageLabel)
        } else {
            slideRv.setViewVisibility(R.id.slide_page, View.GONE)
        }
        slideRv.setViewVisibility(R.id.slide_sub_row, View.VISIBLE)
        slideRv.setViewVisibility(R.id.slide_online_dot, if (slide.showOnlineDot) View.VISIBLE else View.GONE)
        slideRv.setTextViewText(R.id.slide_state, slide.focusState)
        slideRv.setColor(R.id.slide_state, "setTextColor", slide.focusStateColorRes)
        if (slide.focusTitle.isNotBlank()) {
            slideRv.setViewVisibility(R.id.slide_focus_title, View.VISIBLE)
            val detail = if (slide.focusTitle.startsWith("· ")) slide.focusTitle else "· ${slide.focusTitle}"
            slideRv.setTextViewText(R.id.slide_focus_title, detail)
        } else {
            slideRv.setViewVisibility(R.id.slide_focus_title, View.GONE)
        }
        slideRv.setContentDescription(R.id.slide_root, slide.accessibilityLabel)
        slideRv.setOnClickPendingIntent(
            R.id.slide_root,
            buildSingleRowPendingIntent(
                context,
                slide.route,
                singleRowRequestCode(appWidgetId, slotIndex = slotIndex + 1, formatSalt = STRIP_FORMAT_SALT),
            ),
        )
        root.addView(R.id.widget_strip_flipper, slideRv)
    }
    if (state.shouldAutoFlip && state.displayIndexOffset > 0) {
        root.setDisplayedChild(R.id.widget_strip_flipper, state.displayIndexOffset)
    }

    val right = state.rightZone
    root.setInt(R.id.widget_strip_divider, "setBackgroundResource", R.drawable.widget_divider_solid)
    root.setInt(R.id.widget_strip_right_zone, "setBackgroundResource", right.bgRes)
    root.setTextViewText(R.id.widget_strip_pill, right.pillLabel)
    root.setColor(R.id.widget_strip_pill, "setTextColor", right.pillTextColorRes)
    root.setInt(R.id.widget_strip_pill, "setBackgroundResource", right.pillBgRes)
    if (right.timeLabel != null) {
        root.setViewVisibility(R.id.widget_strip_time_row, View.VISIBLE)
        root.setImageViewResource(
            R.id.widget_strip_time_dot,
            if (right.isOnlineTimeDot) R.drawable.widget_time_dot_online else R.drawable.widget_time_dot_offline,
        )
        root.setTextViewText(R.id.widget_strip_time, right.timeLabel)
    } else {
        root.setViewVisibility(R.id.widget_strip_time_row, View.GONE)
    }
    val rightDesc = listOfNotNull(right.pillLabel, right.timeLabel).joinToString("，")
    root.setContentDescription(R.id.widget_strip_right_zone, rightDesc)
    root.setOnClickPendingIntent(
        R.id.widget_strip_right_zone,
        buildSingleRowPendingIntent(
            context,
            right.route,
            singleRowRequestCode(appWidgetId, slotIndex = 0, formatSalt = STRIP_FORMAT_SALT),
        ),
    )
    return root
}

private fun buildSingleRowPendingIntent(context: Context, route: MonitorRoute, requestCode: Int): PendingIntent =
    PendingIntent.getActivity(
        context,
        requestCode,
        route.toIntent(context),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )
