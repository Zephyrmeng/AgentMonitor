package dev.agentmonitor

import android.content.Context
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.glance.GlanceModifier
import androidx.glance.ImageProvider
import androidx.glance.LocalSize
import androidx.glance.action.clickable
import androidx.glance.appwidget.action.actionStartActivity
import androidx.glance.appwidget.cornerRadius
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Box
import androidx.glance.layout.Column
import androidx.glance.layout.Row
import androidx.glance.layout.Spacer
import androidx.glance.layout.fillMaxHeight
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.height
import androidx.glance.layout.padding
import androidx.glance.layout.width
import androidx.glance.text.FontFamily
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import androidx.glance.unit.ColorProvider
import java.time.Duration

internal fun resolveWidgetBackdropRes(style: WidgetBackdropStyle, surface: WidgetSurfaceStyle): Int =
    if (surface == WidgetSurfaceStyle.SOFT_GLASS_STATIC && style == WidgetBackdropStyle.CLEAR) {
        R.drawable.widget_clear_bg
    } else surface.backgroundRes

internal data class WidgetTaskRow(val run: MonitorRun, val state: WorkState = run.workState)

internal fun selectWidgetRows(snapshot: MonitorSnapshot?, maxRows: Int): List<WidgetTaskRow> {
    if (snapshot == null || maxRows <= 0) return emptyList()

    val runs = snapshot.runs.associateBy { it.runId }
    val generated = DisplayMapper.instant(snapshot.generatedAt)
    val recentStart = generated?.minus(Duration.ofHours(24))
    val rows = sequence {
        for (pending in DisplayMapper.pending(snapshot.pendingItems)) {
            runs[pending.runId]?.let { yield(WidgetTaskRow(it, pending.workState)) }
        }
        for (state in listOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY,
            WorkState.FAILED, WorkState.RUNNING)) {
            yieldAll(snapshot.runs.asSequence().filter { it.workState == state }.map { WidgetTaskRow(it) })
        }
        if (generated != null && recentStart != null) {
            val ended = setOf(WorkState.TURN_ENDED, WorkState.COMPLETED, WorkState.CANCELLED)
            yieldAll(snapshot.runs.asSequence()
                .filter { it.workState in ended }
                .mapNotNull { run -> DisplayMapper.instant(run.stateObservedAt)?.let { it to run } }
                .filter { (observed, _) -> observed in recentStart..generated }
                .sortedByDescending { (observed, _) -> observed }
                .map { (_, run) -> WidgetTaskRow(run) })
        }
    }
    return rows.distinctBy { it.run.runId }.take(maxRows).toList()
}

internal enum class WidgetFormat { BOARD, COMPACT }

private fun widgetText(size: Int, color: Int, bold: Boolean = false) = TextStyle(
    fontSize = size.sp,
    color = ColorProvider(color),
    fontWeight = if (bold) FontWeight.Bold else FontWeight.Normal,
)

private data class WidgetStatus(
    val snapshot: MonitorSnapshot?,
    val link: LinkHealth,
    val isSample: Boolean,
    val backgroundRes: Int,
    val showCounts: Boolean,
    val fontScale: Float,
    val connection: ConnectionStatus?,
)

@Composable
private fun widgetStatus(context: Context): WidgetStatus {
    val monitor = context.monitor
    val sample by monitor.appearance.sampleBundle.collectAsState()
    val current by monitor.store.current.collectAsState()
    val transport by monitor.connection.collectAsState()
    val phase by monitor.phase.collectAsState()
    val mode by monitor.appearance.effectiveEffectMode.collectAsState()
    val style by monitor.appearance.widgetBackdropStyle.collectAsState()
    val showCounts by monitor.appearance.widgetShowCounts.collectAsState()
    val version by monitor.widgetRefreshVersion.collectAsState()
    val signals = remember(context, version) {
        readWidgetSystemSignals(context, lastKnownCrossWindowBlur = monitor.lastKnownCrossWindowBlur.value)
    }
    val display = sample.display(current, transport)
    val snapshot = display.received?.snapshot
    return WidgetStatus(
        snapshot, DisplayMapper.link(display.transport, snapshot), sample != null,
        resolveWidgetBackdropRes(style, resolveWidgetBackground(mode, signals)),
        showCounts, context.resources.configuration.fontScale,
        if (sample == null) ConnectionStatus(phase, current?.receivedAt) else null,
    )
}

@Composable
internal fun MonitorWidgetContent(context: Context, format: WidgetFormat) {
    val status = widgetStatus(context)
    val size = LocalSize.current
    val density = context.resources.displayMetrics.density
    val metrics = WidgetMetrics(size.width.value, size.height.value, status.fontScale, status.showCounts, density)
    val offline = status.connection?.takeIf { it.phase != ConnectionPhase.CONNECTED }
    val banner = offline?.let(::offlineWidgetBanner)
    val online = offline == null && status.link == LinkHealth.ONLINE
    val health = banner?.health ?: widgetHealth(status.link, status.isSample)
    val times = banner?.times ?: widgetTimes(status.snapshot)
    val badge = banner?.badge ?: resolveWidgetBadge(status.snapshot, status.link)
    val route = if (offline?.phase == ConnectionPhase.STOPPED_TIMEOUT) MonitorRoute.ResumeMonitoring else MonitorRoute.Overview
    val header = remember(metrics, format, health, times, badge, context) {
        planWidgetHeader(metrics, format, health, online, times, badge.label, widgetTextMeasurer(context))
    }
    val plan = WidgetLayoutPolicy.plan(metrics, format, header)
    val tasks = remember(status.snapshot, status.link, plan, java.time.ZoneId.systemDefault()) {
        planWidgetTasks(status.snapshot, status.link, plan)
    }
    val sectionGap = GlanceModifier.height(plan.sectionGapDp.dp)
    val showOverview = plan.overviewMode != OverviewMode.NONE
    Column(
        GlanceModifier.fillMaxSize().background(ImageProvider(status.backgroundRes))
            .open(context, route)
            .padding(horizontal = plan.horizontalPaddingDp.dp, vertical = plan.verticalPaddingDp.dp),
    ) {
        WidgetHeader(context, header, density, health, online, times, badge)
        if (showOverview && format == WidgetFormat.BOARD) {
            Spacer(sectionGap)
            WidgetOverview(context, status.snapshot, plan)
        }
        if (tasks.emptyReason != WidgetEmptyReason.SPACE_LIMITED) {
            Spacer(sectionGap)
            WidgetTasks(context, status.isSample, tasks, plan, format, status.fontScale)
        }
        if (showOverview && format == WidgetFormat.COMPACT) {
            Spacer(sectionGap)
            WidgetOverview(context, status.snapshot, plan)
        }
        Spacer(GlanceModifier.defaultWeight())
    }
}

internal data class OfflineWidgetBanner(val health: String, val times: WidgetTimes, val badge: WidgetBadge)

internal fun offlineWidgetBanner(status: ConnectionStatus): OfflineWidgetBanner {
    val resume = status.phase == ConnectionPhase.STOPPED_TIMEOUT
    val label = when {
        resume && status.stale -> "已过期 · 恢复"
        resume -> "恢复监控"
        status.stale -> "数据已过期"
        else -> "打开应用"
    }
    return OfflineWidgetBanner(
        status.phase.badge,
        WidgetTimes(DisplayMapper.displayMinutes(status.lastVerifiedAt?.toString()), "—", sameMinute = true, verified = true),
        WidgetBadge(label, R.color.stale, if (resume) MonitorRoute.ResumeMonitoring else MonitorRoute.Overview),
    )
}

internal fun GlanceModifier.open(context: Context, route: MonitorRoute): GlanceModifier =
    clickable(actionStartActivity(route.toIntent(context)))

private data class WidgetMetric(
    val label: String,
    val count: Int?,
    val accent: Int,
    val route: MonitorRoute = MonitorRoute.Overview,
) {
    private val active = (count ?: 0) > 0
    val value = count?.toString() ?: "—"
    val valueColor = if (active) accent else R.color.text_secondary
}

internal fun widgetOverviewCounts(snapshot: MonitorSnapshot?): Triple<Int?, Int?, Int?> {
    val counts = snapshot?.let(::effectiveSnapshotCounts)
    return Triple(counts?.running, counts?.failed, snapshot?.summary?.recentEndedCount)
}

@Composable
private fun WidgetOverview(context: Context, snapshot: MonitorSnapshot?, plan: WidgetLayoutPlan) {
    val (runningCount, failedCount, endedCount) = widgetOverviewCounts(snapshot)
    val deck = plan.overviewMode == OverviewMode.SEGMENTED_DECK
    val metrics = listOf(
        WidgetMetric("运行", runningCount, R.color.running),
        WidgetMetric(
            "失败", failedCount, R.color.failed,
            if ((failedCount ?: 0) > 0) MonitorRoute.Attention else MonitorRoute.Overview,
        ),
        WidgetMetric(if (deck) "最近结束" else "结束", endedCount, R.color.ended),
    )
    val valueSize = if (deck) 15 else 13
    val labelSize = 11
    val dividerHeight = if (deck) 16.dp else 12.dp
    Row(
        GlanceModifier.fillMaxWidth().height(plan.overviewHeightDp.dp)
            .background(ColorProvider(R.color.widget_metric_bg))
            .cornerRadius(plan.overviewCornerRadiusDp.dp),
        verticalAlignment = Alignment.Vertical.CenterVertically,
    ) {
        for ((index, metric) in metrics.withIndex()) {
            if (index > 0) {
                Spacer(
                    GlanceModifier.width(1.dp).height(dividerHeight)
                        .background(ColorProvider(R.color.widget_row_divider)),
                )
            }
            Box(
                GlanceModifier.defaultWeight().fillMaxHeight().open(context, metric.route),
                contentAlignment = Alignment.Center,
            ) {
                Row(verticalAlignment = Alignment.Vertical.CenterVertically) {
                    Text(metric.label, style = widgetText(labelSize, R.color.text_secondary), maxLines = 1)
                    Spacer(GlanceModifier.width(if (deck) 5.dp else 4.dp))
                    Text(
                        metric.value,
                        style = widgetText(valueSize, metric.valueColor, bold = true)
                            .copy(fontFamily = FontFamily.Monospace),
                        maxLines = 1,
                    )
                }
            }
        }
    }
}

@Composable
private fun WidgetTasks(
    context: Context,
    sample: Boolean,
    tasks: WidgetTaskSection,
    plan: WidgetLayoutPlan,
    format: WidgetFormat,
    fontScale: Float,
) {
    val compact = format == WidgetFormat.COMPACT
    val width = LocalSize.current.width.value
    val padding = plan.horizontalPaddingDp.toFloat()
    val timeWidth = widgetTimeColumnWidthDp(width, padding, fontScale, compact).dp
    Column(
        GlanceModifier.fillMaxWidth()
            .background(ColorProvider(R.color.widget_metric_bg))
            .cornerRadius(14.dp)
            .padding(vertical = plan.listVerticalInsetDp.dp),
    ) {
        tasks.emptyReason?.label?.let { label ->
            Box(
                GlanceModifier.fillMaxWidth().height(plan.rowHeightDp.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(label, style = widgetText(if (compact) 11 else 12, R.color.text_secondary), maxLines = 1)
            }
        }
        for ((index, row) in tasks.rows.withIndex()) {
            if (index > 0) {
                Box(
                    GlanceModifier.fillMaxWidth().height(plan.rowGapDp.dp)
                        .padding(start = 18.dp, end = 10.dp),
                ) {
                    Spacer(
                        GlanceModifier.fillMaxWidth().height(1.dp)
                            .background(ColorProvider(R.color.widget_row_divider)),
                    )
                }
            }
            val secondLine = row.secondLine.takeIf { plan.showSecondLine }
            WidgetTaskLine(context, row, sample, secondLine, plan, compact, timeWidth)
        }
    }
}

private fun widgetTaskLabel(state: WorkState): String = when (state) {
    WorkState.AWAITING_REPLY -> "待答复"
    WorkState.TURN_ENDED -> "本轮结束"
    WorkState.COMPLETED -> "任务完成"
    else -> DisplayMapper.work(state)
}

private fun widgetUrgentPrefix(state: WorkState): String? = when (state) {
    WorkState.APPROVAL_REQUESTED -> "[待批]"
    WorkState.AWAITING_REPLY -> "[待答]"
    WorkState.FAILED -> "[失败]"
    else -> null
}

@Composable
private fun WidgetTaskLine(
    context: Context,
    row: WidgetDisplayRow,
    sample: Boolean,
    secondLine: String?,
    plan: WidgetLayoutPlan,
    compact: Boolean,
    timeWidth: Dp,
) {
    val color = when (row.state) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> R.color.attention
        WorkState.FAILED -> R.color.failed
        WorkState.RUNNING -> R.color.running
        WorkState.TURN_ENDED, WorkState.COMPLETED -> R.color.ended
        else -> R.color.stale
    }
    val urgentBackground = when (row.state) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> R.color.attention_soft
        WorkState.FAILED -> R.color.failed_soft
        else -> null
    }
    val route = if (!sample) row.route else when (row.state) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY, WorkState.FAILED -> MonitorRoute.Attention
        else -> MonitorRoute.Overview
    }
    val markerColor = when (row.state) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> R.color.widget_attention_marker
        WorkState.FAILED -> R.color.widget_failed_marker
        WorkState.RUNNING -> R.color.widget_running_marker
        else -> color
    }
    val railHeight = (plan.rowHeightDp - if (compact) 12 else 14).coerceAtLeast(12).dp
    var rowModifier = GlanceModifier.fillMaxWidth().height(plan.rowHeightDp.dp)
    if (urgentBackground != null) {
        rowModifier = rowModifier.background(ColorProvider(urgentBackground)).cornerRadius(10.dp)
    }
    Row(
        rowModifier.open(context, route).padding(start = 8.dp, end = 10.dp),
        verticalAlignment = Alignment.Vertical.CenterVertically,
    ) {
        Spacer(
            GlanceModifier.width(3.dp).height(railHeight)
                .background(ColorProvider(markerColor)).cornerRadius(2.dp),
        )
        Spacer(GlanceModifier.width(if (compact) 7.dp else 8.dp))
        if (compact) {
            Text(
                DisplayMapper.workSymbol(row.state),
                style = widgetText(11, color, bold = true),
                maxLines = 1,
            )
            Spacer(GlanceModifier.width(5.dp))
        }
        Column(GlanceModifier.defaultWeight()) {
            val titleStyle = widgetText(if (compact) 12 else 13, R.color.text_primary, bold = true)
            val prefix = if (compact) widgetUrgentPrefix(row.state) else null
            Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.Vertical.CenterVertically) {
                if (prefix != null) {
                    Text(prefix, style = widgetText(12, color, bold = true), maxLines = 1)
                    Spacer(GlanceModifier.width(4.dp))
                }
                if (row.disambiguationTag == null) {
                    Text(row.title, GlanceModifier.defaultWeight(), style = titleStyle, maxLines = 1)
                } else {
                    Text(row.title, GlanceModifier.defaultWeight(), style = titleStyle, maxLines = 1)
                    Text(
                        " · ${row.disambiguationTag}",
                        style = widgetText(10, R.color.text_secondary),
                        maxLines = 1,
                    )
                }
            }
            if (secondLine != null) {
                Row(GlanceModifier.fillMaxWidth(), verticalAlignment = Alignment.Vertical.CenterVertically) {
                    Text(
                        "${DisplayMapper.workSymbol(row.state)} ${widgetTaskLabel(row.state)}",
                        style = widgetText(11, color, bold = true),
                        maxLines = 1,
                    )
                    Text(
                        " · $secondLine",
                        GlanceModifier.defaultWeight(),
                        style = widgetText(11, R.color.text_secondary),
                        maxLines = 1,
                    )
                }
            }
        }
        Spacer(GlanceModifier.width(6.dp))
        val timeColor = if (urgentBackground != null) color else R.color.text_secondary
        Box(GlanceModifier.width(timeWidth), contentAlignment = Alignment.CenterEnd) {
            Text(
                row.auxiliaryTime,
                style = widgetText(11, timeColor, bold = urgentBackground != null)
                    .copy(fontFamily = FontFamily.Monospace),
                maxLines = 1,
            )
        }
    }
}
