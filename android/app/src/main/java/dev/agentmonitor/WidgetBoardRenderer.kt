package dev.agentmonitor

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.res.Configuration
import android.graphics.Typeface
import android.os.Bundle
import android.text.SpannableString
import android.text.Spanned
import android.text.style.StyleSpan
import android.util.TypedValue
import android.view.View
import android.view.ViewGroup
import android.widget.RemoteViews

private const val COMPACT_FORMAT_SALT = 3
private const val BOARD_FORMAT_SALT = 4

internal fun readBoardHostDimensionsDp(
    context: Context,
    options: Bundle?,
    format: WidgetFormat,
): Pair<Float, Float> {
    val defaultHeight = if (format == WidgetFormat.BOARD) STANDARD_WIDGET_3ROW_HEIGHT_DP else STANDARD_WIDGET_2ROW_HEIGHT_DP
    val portrait = context.resources.configuration.orientation != Configuration.ORIENTATION_LANDSCAPE
    val widthKey = if (portrait) AppWidgetManager.OPTION_APPWIDGET_MIN_WIDTH else AppWidgetManager.OPTION_APPWIDGET_MAX_WIDTH
    val heightKey = if (portrait) AppWidgetManager.OPTION_APPWIDGET_MAX_HEIGHT else AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT
    val rawWidth = options?.getInt(widthKey, 0)?.takeIf { it > 0 }
        ?: options?.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_WIDTH, 0) ?: 0
    val rawHeight = options?.getInt(heightKey, 0)?.takeIf { it > 0 }
        ?: options?.getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_HEIGHT, 0) ?: 0
    val widthDp = if (rawWidth > 0) rawWidth.toFloat() else DEFAULT_BOARD_WIDGET_WIDTH_DP
    val heightDp = if (rawHeight > 0) rawHeight.toFloat() else defaultHeight
    return widthDp to heightDp
}

private data class TaskRowSlotIds(
    val divId: Int,
    val divLineId: Int,
    val rowId: Int,
    val iconId: Int,
    val prefixId: Int,
    val titleId: Int,
    val trailingId: Int,
    val subRowId: Int,
    val stateId: Int,
    val projectId: Int,
    val timeId: Int,
)

private val BOARD_ROW_SLOTS = listOf(
    TaskRowSlotIds(0, 0, R.id.widget_task_row_0, R.id.widget_task_icon_0, R.id.widget_task_prefix_0,
        R.id.widget_task_title_0, R.id.widget_task_trailing_0, R.id.widget_task_sub_row_0,
        R.id.widget_task_state_0, R.id.widget_task_project_0, R.id.widget_task_time_0),
    TaskRowSlotIds(R.id.widget_task_div_1, R.id.widget_task_div_line_1, R.id.widget_task_row_1, R.id.widget_task_icon_1,
        R.id.widget_task_prefix_1, R.id.widget_task_title_1, R.id.widget_task_trailing_1, R.id.widget_task_sub_row_1,
        R.id.widget_task_state_1, R.id.widget_task_project_1, R.id.widget_task_time_1),
    TaskRowSlotIds(R.id.widget_task_div_2, R.id.widget_task_div_line_2, R.id.widget_task_row_2, R.id.widget_task_icon_2,
        R.id.widget_task_prefix_2, R.id.widget_task_title_2, R.id.widget_task_trailing_2, R.id.widget_task_sub_row_2,
        R.id.widget_task_state_2, R.id.widget_task_project_2, R.id.widget_task_time_2),
    TaskRowSlotIds(R.id.widget_task_div_3, R.id.widget_task_div_line_3, R.id.widget_task_row_3, R.id.widget_task_icon_3,
        R.id.widget_task_prefix_3, R.id.widget_task_title_3, R.id.widget_task_trailing_3, R.id.widget_task_sub_row_3,
        R.id.widget_task_state_3, R.id.widget_task_project_3, R.id.widget_task_time_3),
)

private fun boardPendingIntent(context: Context, appWidgetId: Int, formatSalt: Int, slotId: Int, route: MonitorRoute): PendingIntent {
    val requestCode = ((appWidgetId * 31 + formatSalt) * 31 + slotId) and 0x7FFFFFFF
    return PendingIntent.getActivity(
        context,
        requestCode,
        route.toIntent(context),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )
}

internal fun renderBoardWidget(context: Context, appWidgetId: Int, state: BoardWidgetUiState): RemoteViews {
    val isBoard = state.format == WidgetFormat.BOARD
    val formatSalt = if (isBoard) BOARD_FORMAT_SALT else COMPACT_FORMAT_SALT
    val layoutRes = if (isBoard) R.layout.widget_board_4x3 else R.layout.widget_compact_4x2
    val rv = RemoteViews(context.packageName, layoutRes)

    rv.setInt(R.id.widget_board_card, "setBackgroundResource", state.backgroundRes)
    rv.setViewLayoutHeight(R.id.widget_board_card, state.cardHeightDp, TypedValue.COMPLEX_UNIT_DIP)
    rv.setViewPadding(
        R.id.widget_board_card,
        state.horizontalPaddingPx, state.verticalPaddingPx, state.horizontalPaddingPx, state.verticalPaddingPx,
    )
    rv.setOnClickPendingIntent(R.id.widget_board_card, boardPendingIntent(context, appWidgetId, formatSalt, 0, state.cardRoute))

    val headerLineIds = intArrayOf(R.id.widget_header_line_0, R.id.widget_header_line_1, R.id.widget_header_line_2)
    val headerBadgeIds = intArrayOf(R.id.widget_header_badge_0, R.id.widget_header_badge_1, R.id.widget_header_badge_2)
    for (idx in 0..2) {
        val line = state.headerLines.getOrNull(idx)
        if (line == null) {
            rv.setViewVisibility(headerLineIds[idx], View.GONE)
            continue
        }
        rv.setViewVisibility(headerLineIds[idx], View.VISIBLE)
        val hVal = if (line.heightPx > 0) line.heightPx.toFloat() else ViewGroup.LayoutParams.WRAP_CONTENT.toFloat()
        rv.setViewLayoutHeight(headerLineIds[idx], hVal, TypedValue.COMPLEX_UNIT_PX)
        if (idx == 0) {
            rv.setViewVisibility(R.id.widget_header_dot, if (line.showOnlineDot) View.VISIBLE else View.GONE)
            rv.setTextViewText(R.id.widget_header_health, line.healthText.orEmpty())
            rv.setTextViewTextSize(R.id.widget_header_health, TypedValue.COMPLEX_UNIT_SP, line.labelSp)
            rv.setColor(R.id.widget_header_health, "setTextColor", R.color.text_primary)
        }
        if (idx == 0 || idx == 1) {
            val timeId = if (idx == 0) R.id.widget_header_time_0 else R.id.widget_header_time_1
            rv.setTextViewText(timeId, line.timeText.orEmpty())
            rv.setTextViewTextSize(timeId, TypedValue.COMPLEX_UNIT_SP, line.timeSp)
            rv.setColor(timeId, "setTextColor", R.color.text_secondary)
            rv.setContentDescription(timeId, line.timeDescription)
        }
        val badge = line.badge
        val badgeId = headerBadgeIds[idx]
        if (badge != null) {
            rv.setViewVisibility(badgeId, View.VISIBLE)
            rv.setTextViewText(badgeId, badge.label)
            rv.setTextViewTextSize(badgeId, TypedValue.COMPLEX_UNIT_SP, line.labelSp)
            rv.setColor(badgeId, "setTextColor", badge.textColorRes)
            rv.setInt(badgeId, "setBackgroundResource", badge.bgRes)
            rv.setOnClickPendingIntent(badgeId, boardPendingIntent(context, appWidgetId, formatSalt, 1, badge.route))
        } else {
            rv.setViewVisibility(badgeId, View.GONE)
        }
    }

    val ov = state.overview
    if (ov == null) {
        rv.setViewVisibility(R.id.widget_overview_bar, View.GONE)
    } else {
        rv.setViewVisibility(R.id.widget_overview_bar, View.VISIBLE)
        rv.setInt(R.id.widget_overview_bar, "setBackgroundResource", state.trayBgRes)
        rv.setViewLayoutHeight(R.id.widget_overview_bar, ov.heightDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
        rv.setViewLayoutMargin(R.id.widget_overview_bar, RemoteViews.MARGIN_TOP, state.sectionGapDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
        rv.setViewLayoutHeight(R.id.widget_metric_div_1, ov.dividerHeightDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
        rv.setViewLayoutHeight(R.id.widget_metric_div_2, ov.dividerHeightDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
        val cellIds = intArrayOf(R.id.widget_metric_0, R.id.widget_metric_1, R.id.widget_metric_2)
        val labelIds = intArrayOf(R.id.widget_metric_0_label, R.id.widget_metric_1_label, R.id.widget_metric_2_label)
        val valIds = intArrayOf(R.id.widget_metric_0_value, R.id.widget_metric_1_value, R.id.widget_metric_2_value)
        for (i in 0..2) {
            val cell = ov.cells[i]
            rv.setTextViewText(labelIds[i], cell.label)
            rv.setColor(labelIds[i], "setTextColor", R.color.text_secondary)
            rv.setTextViewText(valIds[i], cell.value)
            rv.setTextViewTextSize(valIds[i], TypedValue.COMPLEX_UNIT_SP, ov.valueSp)
            rv.setColor(valIds[i], "setTextColor", cell.valueColorRes)
            rv.setOnClickPendingIntent(cellIds[i], boardPendingIntent(context, appWidgetId, formatSalt, 2 + i, cell.route))
        }
    }

    if (!state.tasksVisible) {
        rv.setViewVisibility(R.id.widget_tasks_tray, View.GONE)
        return rv
    }
    rv.setViewVisibility(R.id.widget_tasks_tray, View.VISIBLE)
    rv.setInt(R.id.widget_tasks_tray, "setBackgroundResource", state.trayBgRes)
    rv.setViewLayoutMargin(R.id.widget_tasks_tray, RemoteViews.MARGIN_TOP, state.sectionGapDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
    rv.setViewPadding(
        R.id.widget_tasks_tray,
        state.listHorizontalPaddingPx, state.listVerticalInsetPx, state.listHorizontalPaddingPx, state.listVerticalInsetPx,
    )

    val empty = state.emptyState
    if (empty != null) {
        rv.setViewVisibility(R.id.widget_empty_row, View.VISIBLE)
        rv.setViewLayoutHeight(R.id.widget_empty_row, empty.rowHeightDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
        rv.setImageViewResource(R.id.widget_empty_icon, empty.iconRes)
        rv.setViewLayoutWidth(R.id.widget_empty_icon, empty.iconSizeDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
        rv.setViewLayoutHeight(R.id.widget_empty_icon, empty.iconSizeDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
        rv.setTextViewText(R.id.widget_empty_text, empty.label)
        rv.setTextViewTextSize(R.id.widget_empty_text, TypedValue.COMPLEX_UNIT_SP, empty.textSp)
        rv.setColor(R.id.widget_empty_text, "setTextColor", R.color.text_secondary)
    } else {
        rv.setViewVisibility(R.id.widget_empty_row, View.GONE)
    }

    val maxSlots = if (isBoard) 4 else 3
    for (i in 0 until maxSlots) {
        val slot = BOARD_ROW_SLOTS[i]
        val row = state.rows.getOrNull(i)
        if (row == null) {
            if (slot.divId != 0) rv.setViewVisibility(slot.divId, View.GONE)
            rv.setViewVisibility(slot.rowId, View.GONE)
            continue
        }
        if (slot.divId != 0) {
            rv.setViewVisibility(slot.divId, if (row.showTopDivider) View.VISIBLE else View.GONE)
            rv.setViewLayoutHeight(slot.divId, row.rowGapDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
            rv.setViewVisibility(slot.divLineId, if (row.showTopDividerLine) View.VISIBLE else View.GONE)
        }
        rv.setViewVisibility(slot.rowId, View.VISIBLE)
        rv.setViewLayoutHeight(slot.rowId, row.rowHeightDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
        rv.setInt(slot.rowId, "setBackgroundResource", row.rowBgRes)
        rv.setOnClickPendingIntent(slot.rowId, boardPendingIntent(context, appWidgetId, formatSalt, 10 + i, row.route))

        rv.setImageViewResource(slot.iconId, row.iconRes)
        rv.setContentDescription(slot.iconId, row.iconLabel)
        rv.setViewLayoutWidth(slot.iconId, row.iconSizeDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)
        rv.setViewLayoutHeight(slot.iconId, row.iconSizeDp.toFloat(), TypedValue.COMPLEX_UNIT_DIP)

        if (row.inlinePrefix != null) {
            rv.setViewVisibility(slot.prefixId, View.VISIBLE)
            rv.setTextViewText(slot.prefixId, row.inlinePrefix)
            rv.setColor(slot.prefixId, "setTextColor", row.inlinePrefixColorRes)
        } else {
            rv.setViewVisibility(slot.prefixId, View.GONE)
        }

        rv.setTextViewText(slot.titleId, row.title)
        rv.setTextViewTextSize(slot.titleId, TypedValue.COMPLEX_UNIT_SP, row.titleSp)
        rv.setColor(slot.titleId, "setTextColor", R.color.text_primary)
        rv.setViewLayoutWidth(slot.titleId, row.titleLayoutWidthPx.toFloat(), TypedValue.COMPLEX_UNIT_PX)

        if (row.trailingText != null) {
            rv.setViewVisibility(slot.trailingId, View.VISIBLE)
            rv.setTextViewText(slot.trailingId, row.trailingText)
            rv.setTextViewTextSize(slot.trailingId, TypedValue.COMPLEX_UNIT_SP, row.trailingSp)
            rv.setColor(slot.trailingId, "setTextColor", R.color.text_secondary)
        } else {
            rv.setViewVisibility(slot.trailingId, View.GONE)
        }

        if (row.showSecondLine) {
            rv.setViewVisibility(slot.subRowId, View.VISIBLE)
            rv.setTextViewText(slot.stateId, row.stateText)
            rv.setTextViewTextSize(slot.stateId, TypedValue.COMPLEX_UNIT_SP, row.subSp)
            rv.setColor(slot.stateId, "setTextColor", row.stateColorRes)
            rv.setTextViewText(slot.projectId, row.projectText)
            rv.setTextViewTextSize(slot.projectId, TypedValue.COMPLEX_UNIT_SP, row.subSp)
            rv.setColor(slot.projectId, "setTextColor", R.color.text_secondary)
        } else {
            rv.setViewVisibility(slot.subRowId, View.GONE)
        }

        val styledTime: CharSequence = if (row.timeBold) {
            SpannableString(row.timeText).apply {
                setSpan(StyleSpan(Typeface.BOLD), 0, length, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE)
            }
        } else {
            row.timeText
        }
        rv.setTextViewText(slot.timeId, styledTime)
        rv.setColor(slot.timeId, "setTextColor", row.timeColorRes)
        rv.setViewLayoutWidth(slot.timeId, row.timeWidthDp, TypedValue.COMPLEX_UNIT_DIP)
    }
    return rv
}

internal object WidgetBoardUpdater {
    fun refreshFor(
        context: Context,
        providerClass: Class<out AppWidgetProvider>,
        format: WidgetFormat,
        forcedBackdrop: WidgetBackdropStyle? = null,
    ): Boolean {
        val manager = AppWidgetManager.getInstance(context) ?: return false
        val ids = manager.getAppWidgetIds(ComponentName(context, providerClass))
        if (ids.isEmpty()) return false
        return updateWidgets(context, manager, ids, format, forcedBackdrop, force = false)
    }

    fun updateWidgets(
        context: Context,
        manager: AppWidgetManager,
        ids: IntArray,
        format: WidgetFormat,
        forcedBackdrop: WidgetBackdropStyle? = null,
        force: Boolean = true,
    ): Boolean {
        if (ids.isEmpty()) return false
        val status = readWidgetStatus(context, forcedBackdrop)
        val measure = widgetTextMeasurer(context)
        val density = context.resources.displayMetrics.density
        val env = WidgetEnvironmentStamp.from(context, status.fontScale)
        var updated = false
        for (id in ids) {
            val options = manager.getAppWidgetOptions(id)
            if (updateSingle(context, manager, id, status, options, format, force, density, measure, env)) {
                updated = true
            }
        }
        return updated
    }

    fun updateSingle(
        context: Context,
        manager: AppWidgetManager,
        appWidgetId: Int,
        status: WidgetStatus,
        options: Bundle?,
        format: WidgetFormat,
        force: Boolean = true,
        density: Float = context.resources.displayMetrics.density,
        measure: MeasureWidgetText = widgetTextMeasurer(context),
        env: WidgetEnvironmentStamp = WidgetEnvironmentStamp.from(context, status.fontScale),
        cache: WidgetRenderFingerprintStore = WidgetRenderCache,
    ): Boolean {
        val (hostW, hostH) = readBoardHostDimensionsDp(context, options, format)
        val state = planBoardWidget(status, format, hostW, hostH, density, measure)
        val fingerprint = StampedWidgetFingerprint(state, env)
        if (cache.shouldSkip(appWidgetId, format, fingerprint, force)) return false
        manager.updateAppWidget(appWidgetId, renderBoardWidget(context, appWidgetId, state))
        cache.record(appWidgetId, format, fingerprint)
        return true
    }
}
