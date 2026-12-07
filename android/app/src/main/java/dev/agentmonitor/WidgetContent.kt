package dev.agentmonitor

import android.content.Context
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.glance.GlanceModifier
import androidx.glance.Image
import androidx.glance.ImageProvider
import androidx.glance.LocalSize
import androidx.glance.appwidget.cornerRadius
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Box
import androidx.glance.layout.Column
import androidx.glance.layout.ContentScale
import androidx.glance.layout.Row
import androidx.glance.layout.Spacer
import androidx.glance.layout.fillMaxHeight
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.height
import androidx.glance.layout.padding
import androidx.glance.layout.size
import androidx.glance.layout.width
import androidx.glance.text.FontFamily
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import androidx.glance.unit.ColorProvider
import kotlin.math.ceil

private fun widgetText(size: Float, color: Int, bold: Boolean = false) = TextStyle(
    fontSize = size.sp, color = ColorProvider(color),
    fontWeight = if (bold) FontWeight.Bold else FontWeight.Normal,
)

internal const val STANDARD_WIDGET_2ROW_HEIGHT_DP = 158f
internal const val STANDARD_WIDGET_3ROW_HEIGHT_DP = 254f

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

@Composable
internal fun MonitorWidgetContent(
    context: Context,
    format: WidgetFormat,
    forcedBackdrop: WidgetBackdropStyle? = null,
) {
    val status = widgetStatus(context, forcedBackdrop)
    val size = LocalSize.current
    val density = context.resources.displayMetrics.density
    val cardHeightDp = resolveWidgetCardHeightDp(format, size.height.value)
    val metrics = WidgetMetrics(size.width.value, cardHeightDp, status.fontScale, status.showCounts, density)
    val offline = status.connection?.takeIf { it.phase != ConnectionPhase.CONNECTED }
    val banner = offline?.let(::offlineWidgetBanner)
    val online = offline == null && status.link == LinkHealth.ONLINE
    val health = banner?.health ?: widgetHealth(status.link, status.isSample)
    val times = banner?.times ?: widgetTimes(status.snapshot)
    val badge = banner?.badge ?: resolveWidgetBadge(status.snapshot, status.link)
    val route = if (offline?.phase == ConnectionPhase.STOPPED_TIMEOUT) MonitorRoute.ResumeMonitoring else MonitorRoute.Overview
    val measure = remember(context) { widgetTextMeasurer(context) }
    val header = remember(metrics, format, health, online, times, badge, measure) {
        planWidgetHeader(metrics, format, health, online, times, badge.label, measure)
    }
    val plan = WidgetLayoutPolicy.plan(metrics, format, header)
    val tasks = remember(status.snapshot, status.link, plan, java.time.ZoneId.systemDefault()) {
        planWidgetTasks(status.snapshot, status.link, plan)
    }
    val sectionGap = GlanceModifier.height(plan.sectionGapDp.dp)
    val showOverview = plan.overviewMode != OverviewMode.NONE
    val trayBgRes = status.metricBgColorRes
    Box(GlanceModifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) {
        Column(
            GlanceModifier.fillMaxWidth().height(cardHeightDp.dp)
                .background(ImageProvider(status.backgroundRes))
                .open(context, route)
                .padding(horizontal = plan.horizontalPaddingDp.dp, vertical = plan.verticalPaddingDp.dp),
        ) {
            WidgetHeader(context, header, density, health, online, times, badge)
            if (showOverview && format == WidgetFormat.BOARD) {
                Spacer(sectionGap)
                WidgetOverview(context, status.snapshot, status.isSample, plan, size.width.value, status.fontScale, trayBgRes)
            }
            if (tasks.emptyReason != WidgetEmptyReason.SPACE_LIMITED) {
                Spacer(sectionGap)
                WidgetTasks(
                    context, status.isSample, online, offline, tasks, plan, format, metrics, measure, trayBgRes,
                )
            }
            if (showOverview && format == WidgetFormat.COMPACT) {
                Spacer(sectionGap)
                WidgetOverview(context, status.snapshot, status.isSample, plan, size.width.value, status.fontScale, trayBgRes)
            }
            Spacer(GlanceModifier.defaultWeight())
        }
    }
}

private data class WidgetMetric(
    val label: String, val count: Int?, val accent: Int, val route: MonitorRoute = MonitorRoute.Overview,
) {
    val value = count?.toString() ?: "—"
    val valueColor = if ((count ?: 0) > 0) accent else R.color.text_secondary
}

@Composable
private fun WidgetOverview(
    context: Context, snapshot: MonitorSnapshot?, isSample: Boolean, plan: WidgetLayoutPlan, widgetWidthDp: Float, fontScale: Float,
    trayBgRes: Int,
) {
    val (runningCount, failedCount, endedCount) = widgetOverviewCounts(snapshot)
    val deck = plan.overviewMode == OverviewMode.SEGMENTED_DECK
    val endedLabel = if (widgetWidthDp < 270f || fontScale > 1.15f) "结束" else "最近结束"
    val singleFailureRunId = if (!isSample) resolveSingleUnreadFailureRunId(snapshot) else null
    val failedRoute = when {
        (failedCount ?: 0) <= 0 -> MonitorRoute.Overview
        singleFailureRunId != null -> MonitorRoute.RunDetail(singleFailureRunId)
        else -> MonitorRoute.Attention
    }
    val metrics = listOf(
        WidgetMetric("运行", runningCount, R.color.running),
        WidgetMetric("失败", failedCount, R.color.failed, failedRoute),
        WidgetMetric(endedLabel, endedCount, R.color.ended),
    )
    val valueSize = if (deck) 14f else 12.5f
    val dividerHeight = if (deck) 14.dp else 12.dp
    Row(
        GlanceModifier.fillMaxWidth().height(plan.overviewHeightDp.dp)
            .background(ColorProvider(trayBgRes)).cornerRadius(plan.overviewCornerRadiusDp.dp),
        verticalAlignment = Alignment.Vertical.CenterVertically,
    ) {
        for ((index, metric) in metrics.withIndex()) {
            if (index > 0) {
                Spacer(GlanceModifier.width(1.dp).height(dividerHeight).background(ColorProvider(R.color.widget_row_divider)))
            }
            Box(GlanceModifier.defaultWeight().fillMaxHeight().open(context, metric.route), contentAlignment = Alignment.Center) {
                Row(verticalAlignment = Alignment.Vertical.CenterVertically) {
                    Text(metric.label, style = widgetText(11f, R.color.text_secondary), maxLines = 1)
                    Spacer(GlanceModifier.width(if (deck) 5.dp else 4.dp))
                    Text(
                        metric.value,
                        style = widgetText(valueSize, metric.valueColor, bold = true).copy(fontFamily = FontFamily.Monospace),
                        maxLines = 1,
                    )
                }
            }
        }
    }
}

@Composable
private fun WidgetTasks(
    context: Context, sample: Boolean, online: Boolean, offline: ConnectionStatus?,
    tasks: WidgetTaskSection, plan: WidgetLayoutPlan, format: WidgetFormat,
    metrics: WidgetMetrics, measure: MeasureWidgetText, trayBgRes: Int,
) {
    val compact = format == WidgetFormat.COMPACT
    val width = metrics.widthDp
    val timeWidthDp = widgetTimeColumnWidthDp(width, plan.horizontalPaddingDp.toFloat(), metrics.fontScale, compact)
    val timeWidth = timeWidthDp.dp
    val chromeDp = if (compact) COMPACT_ROW_CHROME_DP else BOARD_ROW_CHROME_DP
    val titleSlotPx = (metrics.innerWidthPx(format) - (chromeDp * metrics.density).toInt() - (timeWidthDp * metrics.density).toInt())
        .coerceAtLeast(0)
    val showDualLine = plan.showSecondLine || (compact && plan.rowHeightDp >= ceil(30f * metrics.fontScale).toInt())
    Column(
        GlanceModifier.fillMaxWidth()
            .background(ColorProvider(trayBgRes))
            .cornerRadius(if (compact) 12.dp else 14.dp)
            .padding(horizontal = 4.dp, vertical = plan.listVerticalInsetDp.dp),
    ) {
        tasks.emptyReason?.let { WidgetEmptyState(it, online, offline, plan.rowHeightDp, compact, width) }
        for ((index, row) in tasks.rows.withIndex()) {
            if (index > 0) {
                val adjacentUrgent = widgetUrgentRowBgColorRes(row.state) != null ||
                    widgetUrgentRowBgColorRes(tasks.rows[index - 1].state) != null
                if (adjacentUrgent) {
                    Spacer(GlanceModifier.height(plan.rowGapDp.dp))
                } else {
                    Box(
                        GlanceModifier.fillMaxWidth().height(plan.rowGapDp.dp)
                            .padding(start = if (compact) 35.dp else 44.dp, end = 8.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Spacer(GlanceModifier.fillMaxWidth().height(1.dp).background(ColorProvider(R.color.widget_row_divider)))
                    }
                }
            }
            WidgetTaskLine(context, row, sample, showDualLine, plan, compact, timeWidth, titleSlotPx, metrics.density, measure)
        }
    }
}

@Composable
private fun WidgetEmptyState(
    reason: WidgetEmptyReason, online: Boolean, offline: ConnectionStatus?,
    rowHeightDp: Int, compact: Boolean, widgetWidthDp: Float,
) {
    val label = when (reason) {
        WidgetEmptyReason.ALL_IDLE -> if (compact && widgetWidthDp < 310f) "当前空闲" else "当前无活跃对话 · 全部空闲"
        WidgetEmptyReason.OFFLINE_NO_CACHE ->
            if (offline?.phase == ConnectionPhase.STOPPED_TIMEOUT) "监控已暂停 · 点击恢复" else reason.label
        else -> reason.label
    } ?: return
    val idleOnline = online && reason == WidgetEmptyReason.ALL_IDLE
    val haloBoxSize = (if (rowHeightDp >= 30) 34 else 28).coerceAtMost(rowHeightDp)
    Row(
        GlanceModifier.fillMaxWidth().height(rowHeightDp.dp).padding(horizontal = 8.dp),
        verticalAlignment = Alignment.Vertical.CenterVertically,
        horizontalAlignment = Alignment.Horizontal.CenterHorizontally,
    ) {
        Image(
            ImageProvider(widgetSystemIconRes(idleOnline)), contentDescription = null,
            modifier = GlanceModifier.size(haloBoxSize.dp), contentScale = ContentScale.Fit,
        )
        Spacer(GlanceModifier.width(4.dp))
        Text(label, style = widgetText(if (compact) 11.5f else 12f, R.color.text_secondary), maxLines = 1)
    }
}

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
        cleanTag == null -> cleanProject.takeIf { it.isNotEmpty() }?.shortWidgetLabel(13)
        cleanProject.isEmpty() -> cleanTag.shortWidgetLabel(12)
        visualTitleKey(cleanTag) == visualTitleKey(cleanProject) -> cleanProject.shortWidgetLabel(13)
        else -> "${cleanProject.shortWidgetLabel(8)} ${cleanTag.shortWidgetLabel(8)}"
    }
}

private fun widgetInlineStateTag(state: WorkState): String? = when (state) {
    WorkState.APPROVAL_REQUESTED -> "▲待批"
    WorkState.AWAITING_REPLY -> "▲待答"
    WorkState.FAILED -> "✕失败"
    else -> null
}

internal fun shouldWeightInlineTitle(titlePx: Int, trailingPx: Int, availableSlotPx: Int): Boolean =
    trailingPx <= 0 || titlePx + trailingPx > availableSlotPx

@Composable
private fun WidgetAgentHaloIcon(brand: WidgetAgentBrand, boxSizeDp: Int) {
    Image(
        ImageProvider(brand.iconRes),
        contentDescription = brand.label,
        modifier = GlanceModifier.size(boxSizeDp.dp),
        contentScale = ContentScale.Fit,
    )
}

@Composable
private fun WidgetTaskLine(
    context: Context, row: WidgetDisplayRow, sample: Boolean, showDualLine: Boolean,
    plan: WidgetLayoutPlan, compact: Boolean, timeWidth: Dp, titleSlotPx: Int, density: Float,
    measure: MeasureWidgetText,
) {
    val color = when (row.state) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> R.color.attention
        WorkState.FAILED -> R.color.failed
        WorkState.RUNNING -> R.color.running
        WorkState.TURN_ENDED, WorkState.COMPLETED -> R.color.ended
        else -> R.color.stale
    }
    val urgentBackground = widgetUrgentRowBgColorRes(row.state)
    val route = if (!sample) row.route else when (row.state) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY, WorkState.FAILED -> MonitorRoute.Attention
        else -> MonitorRoute.Overview
    }
    // Halo WebP canvas ratio is 64/40 (1.6x): 40dp box -> 25dp visual bare glyph, 32dp -> 20dp.
    val haloBoxSize = when {
        !compact && showDualLine -> 40
        !compact || showDualLine -> 35
        else -> 32
    }.coerceAtMost(plan.rowHeightDp)
    val tightDual = compact && showDualLine && plan.rowHeightDp < 34
    val titleSize = when {
        !compact -> 12.5f
        tightDual -> 11.5f
        showDualLine -> 12f
        else -> 11.5f
    }
    val subSize = if (tightDual) 10f else 11f
    val projectText = row.projectName.ifBlank { row.secondLine }
    var rowModifier = GlanceModifier.fillMaxWidth().height(plan.rowHeightDp.dp)
    if (urgentBackground != null) {
        rowModifier = rowModifier.background(ColorProvider(urgentBackground)).cornerRadius(if (compact) 9.dp else 10.dp)
    }
    Row(
        rowModifier.open(context, route).padding(start = 1.dp, end = if (compact) 7.dp else 8.dp),
        verticalAlignment = Alignment.Vertical.CenterVertically,
    ) {
        WidgetAgentHaloIcon(row.brand, haloBoxSize)
        Spacer(GlanceModifier.width(if (compact) 2.dp else 3.dp))
        Column(GlanceModifier.defaultWeight()) {
            val titleStyle = widgetText(titleSize, R.color.text_primary, bold = true)
            if (showDualLine) {
                Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.Vertical.CenterVertically) {
                    val tagText = row.disambiguationTag?.let { " · $it" }
                    if (tagText == null) {
                        Text(row.title, GlanceModifier.defaultWeight(), style = titleStyle, maxLines = 1)
                    } else {
                        val weightTitle = shouldWeightInlineTitle(
                            measure(row.title, titleSize, true).width,
                            measure(tagText, 10f, false).width,
                            titleSlotPx,
                        )
                        Text(row.title, if (weightTitle) GlanceModifier.defaultWeight() else GlanceModifier, style = titleStyle, maxLines = 1)
                        Text(tagText, style = widgetText(10f, R.color.text_secondary), maxLines = 1)
                        if (!weightTitle) Spacer(GlanceModifier.defaultWeight())
                    }
                }
                Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.Vertical.CenterVertically) {
                    Text("${DisplayMapper.workSymbol(row.state)} ${widgetTaskLabel(row.state)}",
                        style = widgetText(subSize, color, bold = true), maxLines = 1)
                    Text(" · $projectText", GlanceModifier.defaultWeight(),
                        style = widgetText(subSize, R.color.text_secondary), maxLines = 1)
                }
            } else {
                val inlineTag = widgetInlineStateTag(row.state)
                val trailingText = singleLineTrailingLabel(row.projectName, row.disambiguationTag)?.let { " · $it" }
                Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.Vertical.CenterVertically) {
                    var availSlotPx = titleSlotPx
                    if (inlineTag != null) {
                        Text(inlineTag, style = widgetText(11f, color, bold = true), maxLines = 1)
                        Spacer(GlanceModifier.width(4.dp))
                        availSlotPx = (availSlotPx - measure(inlineTag, 11f, true).width - (4f * density).toInt()).coerceAtLeast(0)
                    }
                    if (trailingText == null) {
                        Text(row.title, GlanceModifier.defaultWeight(), style = titleStyle, maxLines = 1)
                    } else {
                        val weightTitle = shouldWeightInlineTitle(
                            measure(row.title, titleSize, true).width,
                            measure(trailingText, 10.5f, false).width,
                            availSlotPx,
                        )
                        Text(row.title, if (weightTitle) GlanceModifier.defaultWeight() else GlanceModifier, style = titleStyle, maxLines = 1)
                        Text(trailingText, style = widgetText(10.5f, R.color.text_secondary), maxLines = 1)
                        if (!weightTitle) Spacer(GlanceModifier.defaultWeight())
                    }
                }
            }
        }
        Spacer(GlanceModifier.width(6.dp))
        val timeColor = if (urgentBackground != null) color else R.color.text_secondary
        Box(GlanceModifier.width(timeWidth), contentAlignment = Alignment.CenterEnd) {
            Text(
                row.auxiliaryTime,
                style = widgetText(11f, timeColor, bold = urgentBackground != null).copy(fontFamily = FontFamily.Monospace),
                maxLines = 1,
            )
        }
    }
}
