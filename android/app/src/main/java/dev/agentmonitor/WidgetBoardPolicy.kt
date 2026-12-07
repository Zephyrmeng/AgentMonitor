package dev.agentmonitor

import android.view.ViewGroup
import java.time.LocalDate
import java.time.ZoneId
import kotlin.math.ceil

internal const val STANDARD_WIDGET_2ROW_HEIGHT_DP = 158f
internal const val STANDARD_WIDGET_3ROW_HEIGHT_DP = 254f
internal const val DEFAULT_BOARD_WIDGET_WIDTH_DP = 336f

internal fun resolveWidgetCardHeightDp(format: WidgetFormat, hostHeightDp: Float): Float = when (format) {
    WidgetFormat.COMPACT -> when {
        hostHeightDp in (STANDARD_WIDGET_2ROW_HEIGHT_DP + 1f)..205f -> STANDARD_WIDGET_2ROW_HEIGHT_DP
        hostHeightDp in (STANDARD_WIDGET_3ROW_HEIGHT_DP + 1f)..300f -> STANDARD_WIDGET_3ROW_HEIGHT_DP
        else -> hostHeightDp
    }
    WidgetFormat.BOARD -> when {
        hostHeightDp in (STANDARD_WIDGET_3ROW_HEIGHT_DP + 1f)..300f -> STANDARD_WIDGET_3ROW_HEIGHT_DP
        hostHeightDp in (STANDARD_WIDGET_2ROW_HEIGHT_DP + 1f)..205f -> STANDARD_WIDGET_2ROW_HEIGHT_DP
        else -> hostHeightDp
    }
    else -> hostHeightDp
}

internal fun shouldWeightInlineTitle(titlePx: Int, trailingPx: Int, availableSlotPx: Int): Boolean =
    trailingPx <= 0 || titlePx + trailingPx > availableSlotPx

internal data class BoardBadgeState(
    val label: String,
    val textColorRes: Int,
    val bgRes: Int,
    val route: MonitorRoute,
)

internal data class BoardHeaderLineState(
    val heightPx: Int,
    val showOnlineDot: Boolean,
    val healthText: String?,
    val labelSp: Float,
    val timeText: String?,
    val timeDescription: String?,
    val timeSp: Float,
    val badge: BoardBadgeState?,
)

internal data class BoardMetricCellState(
    val label: String,
    val value: String,
    val valueColorRes: Int,
    val route: MonitorRoute,
)

internal data class BoardOverviewState(
    val heightDp: Int,
    val isDeck: Boolean,
    val valueSp: Float,
    val dividerHeightDp: Int,
    val cells: List<BoardMetricCellState>,
)

internal data class BoardEmptyState(
    val rowHeightDp: Int,
    val iconRes: Int,
    val iconSizeDp: Int,
    val label: String,
    val textSp: Float,
)

internal data class BoardTaskRowState(
    val rowHeightDp: Int,
    val rowGapDp: Int,
    val showTopDivider: Boolean,
    val showTopDividerLine: Boolean,
    val rowBgRes: Int,
    val route: MonitorRoute,
    val iconRes: Int,
    val iconLabel: String,
    val iconSizeDp: Int,
    val inlinePrefix: String?,
    val inlinePrefixColorRes: Int,
    val title: String,
    val titleSp: Float,
    val titleLayoutWidthPx: Int,
    val trailingText: String?,
    val trailingSp: Float,
    val showSecondLine: Boolean,
    val stateText: String,
    val stateColorRes: Int,
    val projectText: String,
    val subSp: Float,
    val timeText: String,
    val timeColorRes: Int,
    val timeBold: Boolean,
    val timeWidthDp: Float,
)

internal data class BoardWidgetUiState(
    val format: WidgetFormat,
    val cardHeightDp: Float,
    val horizontalPaddingPx: Int,
    val verticalPaddingPx: Int,
    val sectionGapDp: Int,
    val backgroundRes: Int,
    val trayBgRes: Int,
    val cardRoute: MonitorRoute,
    val headerLines: List<BoardHeaderLineState>,
    val overview: BoardOverviewState?,
    val tasksVisible: Boolean,
    val listHorizontalPaddingPx: Int,
    val listVerticalInsetPx: Int,
    val emptyState: BoardEmptyState?,
    val rows: List<BoardTaskRowState>,
)

private fun widgetTaskLabel(state: WorkState): String = when (state) {
    WorkState.AWAITING_REPLY -> "待答复"
    WorkState.TURN_ENDED -> "本轮结束"
    WorkState.COMPLETED -> "任务完成"
    else -> DisplayMapper.work(state)
}

private fun String.shortWidgetLabel(maxUnits: Int): String {
    var units = 0
    var index = 0
    while (index < length) {
        val cp = codePointAt(index)
        val width = if (cp > 0xFF) 2 else 1
        if (units + width > maxUnits) {
            return if (index == 0) substring(0, Character.charCount(cp)) + "…" else substring(0, index) + "…"
        }
        units += width
        index += Character.charCount(cp)
    }
    return this
}

private fun singleLineTrailingLabel(projectName: String, disambiguationTag: String?): String? {
    val cleanProject = projectName.trim()
    val cleanTag = disambiguationTag?.trim()?.takeIf { it.isNotEmpty() }
    return when {
        cleanTag == null -> cleanProject.takeIf { it.isNotEmpty() }?.shortWidgetLabel(10)
        cleanProject.isEmpty() -> cleanTag.shortWidgetLabel(10)
        visualTitleKey(cleanTag) == visualTitleKey(cleanProject) -> cleanProject.shortWidgetLabel(10)
        else -> "${cleanProject.shortWidgetLabel(7)} ${cleanTag.shortWidgetLabel(6)}"
    }
}

private fun widgetInlineStateTag(state: WorkState): String? = when (state) {
    WorkState.APPROVAL_REQUESTED -> "▲待批"
    WorkState.AWAITING_REPLY -> "▲待答"
    WorkState.FAILED -> "✕失败"
    else -> null
}

private fun widgetPillBgRes(textColorRes: Int): Int = when (textColorRes) {
    R.color.attention -> R.drawable.widget_pill_attention_bg
    R.color.failed -> R.drawable.widget_pill_failed_bg
    R.color.running -> R.drawable.widget_pill_running_bg
    R.color.ended -> R.drawable.widget_pill_ended_bg
    else -> R.drawable.widget_pill_stale_bg
}

private fun widgetUrgentRowDrawableRes(state: WorkState, failureAcknowledged: Boolean = false): Int = when {
    state == WorkState.APPROVAL_REQUESTED || state == WorkState.AWAITING_REPLY -> R.drawable.widget_row_urgent_attention_bg
    state == WorkState.FAILED && !failureAcknowledged -> R.drawable.widget_row_urgent_failed_bg
    else -> 0
}

private fun widgetTrayDrawableRes(surface: WidgetSurfaceStyle): Int =
    if (surface == WidgetSurfaceStyle.LOW_EFFECT) R.drawable.widget_tray_low_fx_bg else R.drawable.widget_tray_bg

internal fun planBoardWidget(
    status: WidgetStatus,
    format: WidgetFormat,
    hostWidthDp: Float,
    hostHeightDp: Float,
    density: Float,
    measure: MeasureWidgetText,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
): BoardWidgetUiState {
    val compact = format == WidgetFormat.COMPACT
    val cardHeightDp = resolveWidgetCardHeightDp(format, hostHeightDp)
    val metrics = WidgetMetrics(hostWidthDp, cardHeightDp, status.fontScale, status.showCounts, density)
    val offline = status.connection?.takeIf { it.phase != ConnectionPhase.CONNECTED }
    val banner = offline?.let { offlineWidgetBanner(it, status.hostShortName) }
    val online = offline == null && status.link == LinkHealth.ONLINE
    val health = banner?.health ?: widgetHealth(status.link, status.isSample, status.hostShortName)
    val times = banner?.times ?: widgetTimes(status.snapshot, zone, today)
    val badge = banner?.badge ?: resolveWidgetBadge(status.snapshot, status.link)
    val cardRoute = if (offline?.phase == ConnectionPhase.STOPPED_TIMEOUT) MonitorRoute.ResumeMonitoring else MonitorRoute.Overview
    val header = planWidgetHeader(metrics, format, health, online, times, badge.label, measure)
    val plan = WidgetLayoutPolicy.plan(metrics, format, header)
    val tasks = planWidgetTasks(status.snapshot, status.link, plan, zone)
    val badgeState = BoardBadgeState(badge.label, badge.colorRes, widgetPillBgRes(badge.colorRes), badge.route)

    val lineCount = header.lineHeightsPx.size.coerceIn(1, 3)
    val headerLines = (0 until lineCount).map { idx ->
        val timeText = when {
            idx == 0 && !header.splitTimes -> times.together(header.short, online)
            idx == 0 -> times.dataLabel(true)
            idx == 1 && header.splitTimes -> times.macLabel(true)
            else -> null
        }
        val timeDesc = when {
            timeText == null -> null
            !header.splitTimes -> times.description
            idx == 0 -> "数据截至${times.data}"
            else -> "电脑最后心跳${times.mac}"
        }
        BoardHeaderLineState(
            heightPx = header.lineHeightsPx[idx],
            showOnlineDot = idx == 0 && online,
            healthText = if (idx == 0) health else null,
            labelSp = header.labelSp,
            timeText = timeText,
            timeDescription = timeDesc,
            timeSp = header.timeSp,
            badge = if (idx == lineCount - 1) badgeState else null,
        )
    }

    val overview = if (plan.overviewMode == OverviewMode.NONE) {
        null
    } else {
        val (runningCount, failedCount, endedCount) = widgetOverviewCounts(status.snapshot)
        val deck = plan.overviewMode == OverviewMode.SEGMENTED_DECK
        val endedLabel = if (hostWidthDp < 270f || status.fontScale > 1.15f) "结束" else "最近结束"
        val singleFailureRunId = if (!status.isSample) resolveSingleUnreadFailureRunId(status.snapshot) else null
        val failedRoute = when {
            (failedCount ?: 0) <= 0 -> MonitorRoute.Overview
            singleFailureRunId != null -> MonitorRoute.RunDetail(singleFailureRunId)
            else -> MonitorRoute.Attention
        }
        fun metricCell(label: String, count: Int?, accent: Int, route: MonitorRoute = MonitorRoute.Overview) =
            BoardMetricCellState(label, count?.toString() ?: "—", if ((count ?: 0) > 0) accent else R.color.text_secondary, route)
        BoardOverviewState(
            heightDp = plan.overviewHeightDp,
            isDeck = deck,
            valueSp = if (deck) 14f else 12.5f,
            dividerHeightDp = if (deck) 14 else 12,
            cells = listOf(
                metricCell("运行", runningCount, R.color.running),
                metricCell("失败", failedCount, R.color.failed, failedRoute),
                metricCell(endedLabel, endedCount, R.color.ended),
            ),
        )
    }

    val tasksVisible = tasks.emptyReason != WidgetEmptyReason.SPACE_LIMITED
    val emptyState = if (!tasksVisible) {
        null
    } else {
        tasks.emptyReason?.let { reason ->
            val label = when (reason) {
                WidgetEmptyReason.ALL_IDLE -> if (compact && hostWidthDp < 310f) "当前空闲" else "当前无活跃对话 · 全部空闲"
                WidgetEmptyReason.OFFLINE_NO_CACHE ->
                    if (offline?.phase == ConnectionPhase.STOPPED_TIMEOUT) "监控已暂停 · 点击恢复" else reason.label
                else -> reason.label
            }
            label?.let {
                val idleOnline = online && reason == WidgetEmptyReason.ALL_IDLE
                val iconSize = (if (plan.rowHeightDp >= 30) 34 else 28).coerceAtMost(plan.rowHeightDp)
                BoardEmptyState(plan.rowHeightDp, widgetSystemIconRes(idleOnline), iconSize, it, if (compact) 11.5f else 12f)
            }
        }
    }

    val maxSlots = if (compact) 3 else 4
    val timeWidthDp = widgetTimeColumnWidthDp(hostWidthDp, plan.horizontalPaddingDp.toFloat(), metrics.fontScale, compact)
    val chromeDp = if (compact) COMPACT_ROW_CHROME_DP else BOARD_ROW_CHROME_DP
    val titleSlotPx = (metrics.innerWidthPx(format) - (chromeDp * density).toInt() - (timeWidthDp * density).toInt()).coerceAtLeast(0)
    val showDualLine = plan.showSecondLine || (compact && plan.rowHeightDp >= ceil(30f * metrics.fontScale).toInt())

    val rows = if (!tasksVisible) {
        emptyList()
    } else {
        tasks.rows.take(maxSlots).mapIndexed { index, row ->
            val ackedFailed = row.state == WorkState.FAILED && row.failureAcknowledged
            val stateColor = when {
                row.state == WorkState.APPROVAL_REQUESTED || row.state == WorkState.AWAITING_REPLY -> R.color.attention
                ackedFailed -> R.color.text_secondary
                row.state == WorkState.FAILED -> R.color.failed
                row.state == WorkState.RUNNING -> R.color.running
                row.state == WorkState.TURN_ENDED || row.state == WorkState.COMPLETED -> R.color.ended
                else -> R.color.stale
            }
            val rowBgRes = widgetUrgentRowDrawableRes(row.state, row.failureAcknowledged)
            val prevRow = if (index > 0) tasks.rows[index - 1] else null
            val prevUrgent = prevRow != null && widgetUrgentRowDrawableRes(prevRow.state, prevRow.failureAcknowledged) != 0
            val adjacentUrgent = rowBgRes != 0 || prevUrgent
            val route = if (!status.isSample) row.route else when {
                row.state == WorkState.APPROVAL_REQUESTED || row.state == WorkState.AWAITING_REPLY -> MonitorRoute.Attention
                row.state == WorkState.FAILED && !row.failureAcknowledged -> MonitorRoute.Attention
                else -> MonitorRoute.Overview
            }
            val haloBoxSize = when {
                !compact && showDualLine -> 40
                !compact || showDualLine -> 35
                else -> 32
            }.coerceAtMost(plan.rowHeightDp)
            val tightDual = compact && showDualLine && plan.rowHeightDp < 34
            val titleSp = when {
                !compact -> 12.5f
                tightDual -> 11.5f
                showDualLine -> 12f
                else -> 11.5f
            }
            val subSp = if (tightDual) 10f else 11f
            val projectText = row.projectName.ifBlank { row.secondLine }

            val prefixTag = if (showDualLine) null else widgetInlineStateTag(row.state)
            val availPx = if (prefixTag == null) {
                titleSlotPx
            } else {
                (titleSlotPx - measure(prefixTag, 11f, true).width - (4f * density).toInt()).coerceAtLeast(0)
            }
            val trailingText = if (showDualLine) {
                row.disambiguationTag?.let { " · $it" }
            } else {
                singleLineTrailingLabel(row.projectName, row.disambiguationTag)?.let { " · $it" }
            }
            val trailingSp = if (showDualLine) 10f else 10.5f
            val trailingPx = trailingText?.let { measure(it, trailingSp, false).width } ?: 0
            val titlePx = measure(row.title, titleSp, true).width
            val weightTitle = shouldWeightInlineTitle(titlePx, trailingPx, availPx)
            val titleWidthPx = when {
                trailingText == null -> ViewGroup.LayoutParams.MATCH_PARENT
                weightTitle -> (availPx - trailingPx).coerceAtLeast(1)
                else -> ViewGroup.LayoutParams.WRAP_CONTENT
            }

            BoardTaskRowState(
                rowHeightDp = plan.rowHeightDp,
                rowGapDp = plan.rowGapDp,
                showTopDivider = index > 0,
                showTopDividerLine = index > 0 && !adjacentUrgent,
                rowBgRes = rowBgRes,
                route = route,
                iconRes = row.brand.iconRes,
                iconLabel = row.brand.label,
                iconSizeDp = haloBoxSize,
                inlinePrefix = prefixTag,
                inlinePrefixColorRes = stateColor,
                title = row.title,
                titleSp = titleSp,
                titleLayoutWidthPx = titleWidthPx,
                trailingText = trailingText,
                trailingSp = trailingSp,
                showSecondLine = showDualLine,
                stateText = "${DisplayMapper.workSymbol(row.state)} ${widgetTaskLabel(row.state)}",
                stateColorRes = stateColor,
                projectText = " · $projectText",
                subSp = subSp,
                timeText = row.auxiliaryTime,
                timeColorRes = if (rowBgRes != 0) stateColor else R.color.text_secondary,
                timeBold = rowBgRes != 0,
                timeWidthDp = timeWidthDp,
            )
        }
    }

    return BoardWidgetUiState(
        format = format,
        cardHeightDp = cardHeightDp,
        horizontalPaddingPx = metrics.px(plan.horizontalPaddingDp),
        verticalPaddingPx = metrics.px(plan.verticalPaddingDp),
        sectionGapDp = plan.sectionGapDp,
        backgroundRes = status.backgroundRes,
        trayBgRes = widgetTrayDrawableRes(status.surfaceStyle),
        cardRoute = cardRoute,
        headerLines = headerLines,
        overview = overview,
        tasksVisible = tasksVisible,
        listHorizontalPaddingPx = metrics.px(4),
        listVerticalInsetPx = metrics.px(plan.listVerticalInsetDp),
        emptyState = emptyState,
        rows = rows,
    )
}
