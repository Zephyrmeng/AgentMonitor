package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.LocalDate
import java.time.ZoneId

internal const val SINGLE_ROW_MAX_SLIDES = 8
internal const val SINGLE_ROW_NARROW_2X1_WIDTH_DP = 168f
internal const val SINGLE_ROW_LARGE_FONT_SCALE = 1.25f

@Immutable
internal data class SingleRowMetrics(
    val widthDp: Float, val heightDp: Float, val fontScale: Float,
    val reduceMotion: Boolean = false, val powerSave: Boolean = false,
) {
    val isNarrow2x1: Boolean get() = widthDp <= SINGLE_ROW_NARROW_2X1_WIDTH_DP
    val isLargeFont: Boolean get() = fontScale >= SINGLE_ROW_LARGE_FONT_SCALE
    val allowAutoFlip: Boolean get() = !powerSave && !reduceMotion
}

@Immutable internal data class SingleRowAlertPin(val label: String, val textColorRes: Int, val bgRes: Int)
@Immutable internal data class Mini2x1Slide(
    val badgeIconRes: Int,
    val title: String, val subtitle: String, val subtitleColorRes: Int,
    val showSubtitle: Boolean, val pageLabel: String?, val accessibilityLabel: String,
)
@Immutable internal data class Mini2x1UiState(
    val backgroundRes: Int, val slides: List<Mini2x1Slide>, val alertPin: SingleRowAlertPin?,
    val cardRoute: MonitorRoute, val shouldAutoFlip: Boolean, val displayIndexOffset: Int = 0,
)
@Immutable internal data class Strip4x1Slide(
    val badgeIconRes: Int,
    val projectName: String, val countLabel: String?, val pageLabel: String?,
    val focusState: String, val focusStateColorRes: Int, val focusTitle: String,
    val route: MonitorRoute, val accessibilityLabel: String,
    val showOnlineDot: Boolean = false,
)
@Immutable internal data class Strip4x1RightZone(
    val pillLabel: String, val pillTextColorRes: Int, val pillBgRes: Int,
    val timeLabel: String?, val isOnlineTimeDot: Boolean, val route: MonitorRoute,
    val bgRes: Int = R.drawable.widget_single_right_zone_pure_white_bg,
)
@Immutable internal data class Strip4x1UiState(
    val backgroundRes: Int, val slides: List<Strip4x1Slide>, val rightZone: Strip4x1RightZone,
    val shouldAutoFlip: Boolean, val displayIndexOffset: Int = 0,
)

internal fun singleRowRequestCode(appWidgetId: Int, slotIndex: Int, formatSalt: Int): Int =
    (((appWidgetId * 31 + formatSalt) * 31) + slotIndex) and 0x7FFFFFFF

internal fun planMini2x1(
    status: WidgetStatus, metrics: SingleRowMetrics,
    zone: ZoneId = ZoneId.systemDefault(), today: LocalDate = LocalDate.now(zone), displayIndexOffset: Int = 0,
): Mini2x1UiState {
    val bg = status.singleRowBackgroundRes
    resolveOfflineSpec(status, zone, today)?.let { spec ->
        val sub = if (metrics.isNarrow2x1) spec.miniNarrow else spec.miniWide
        return staticMini(bg, widgetSystemIconRes(false), spec.title, sub, R.color.stale, metrics.isLargeFont, spec.route)
    }
    val snapshot = requireNotNull(status.snapshot)
    val groups = buildWidgetProjectGroups(snapshot).take(SINGLE_ROW_MAX_SLIDES)
    val counts = effectiveSnapshotCounts(snapshot)
    val syncTime = resolveSyncTime(snapshot, zone, today)
    if (groups.isEmpty()) {
        val unconfirmed = isUnconfirmedEmpty(snapshot, counts)
        val title = if (unconfirmed) "状态未确认" else "无活跃对话"
        val sub = when {
            unconfirmed && syncTime != null -> "○ 在线 · $syncTime"
            unconfirmed -> if (metrics.isNarrow2x1) "○ 打开核对" else "○ 打开应用核对"
            syncTime != null -> "✓ 在线 · $syncTime"
            else -> if (metrics.isNarrow2x1) "✓ 电脑在线" else "✓ 电脑在线 · 空闲"
        }
        return staticMini(
            bg, widgetSystemIconRes(!unconfirmed), title, sub,
            if (unconfirmed) R.color.stale else R.color.text_secondary, metrics.isLargeFont,
            if (unconfirmed || status.isSample) MonitorRoute.Overview else MonitorRoute.StatusSmart,
        )
    }
    val alertPin = if (groups.size >= 2) resolveMiniAlertPin(snapshot, counts, groups) else null
    val total = groups.size
    val slides = groups.mapIndexed { index, group ->
        val sub = formatMiniGroupSubtitle(group, metrics.isNarrow2x1)
        val page = if (!metrics.isLargeFont && alertPin == null && total >= 2) "${index + 1}/$total" else null
        Mini2x1Slide(
            group.brand.iconRes,
            group.projectName, sub, miniSubtitleColor(group), !metrics.isLargeFont, page,
            "${group.brand.label}，${group.projectName}，$sub",
        )
    }
    val hasUrgent = counts.pending > 0 || counts.failed > 0 ||
        groups.any { it.attentionCount > 0 || it.failedCount > 0 } || snapshot.hasUnpairedWaitingRuns()
    val singleFailureRunId = if (!status.isSample) resolveSingleUnreadFailureRunId(snapshot) else null
    val cardRoute = when {
        singleFailureRunId != null -> MonitorRoute.RunDetail(singleFailureRunId)
        !status.isSample -> MonitorRoute.StatusSmart
        hasUrgent -> MonitorRoute.Attention
        else -> MonitorRoute.Overview
    }
    return Mini2x1UiState(
        bg, slides, alertPin, cardRoute, slides.size >= 2 && metrics.allowAutoFlip,
        normalizeSlideOffset(displayIndexOffset, slides.size),
    )
}

internal fun planStrip4x1(
    status: WidgetStatus, metrics: SingleRowMetrics,
    zone: ZoneId = ZoneId.systemDefault(), today: LocalDate = LocalDate.now(zone), displayIndexOffset: Int = 0,
): Strip4x1UiState {
    val bg = status.singleRowBackgroundRes
    val rightBg = status.singleRowRightZoneBgRes
    resolveOfflineSpec(status, zone, today)?.let { spec ->
        val pill = if (metrics.isLargeFont) spec.pillCompact else spec.pillFull
        return staticStrip(
            bg, rightBg, widgetSystemIconRes(false), spec.title, spec.focusState, R.color.stale, spec.focusTitle,
            pill, R.color.stale, R.drawable.widget_pill_stale_bg, spec.stripTime, false, spec.route,
        )
    }
    val snapshot = requireNotNull(status.snapshot)
    val groups = buildWidgetProjectGroups(snapshot).take(SINGLE_ROW_MAX_SLIDES)
    val counts = effectiveSnapshotCounts(snapshot)
    val syncTime = resolveSyncTime(snapshot, zone, today)
    if (groups.isEmpty()) {
        val unconfirmed = isUnconfirmedEmpty(snapshot, counts)
        return if (unconfirmed) staticStrip(
            bg, rightBg, widgetSystemIconRes(false), "状态未确认", "○ 数据待核对", R.color.stale, "存在未知状态对话",
            if (metrics.isLargeFont) "未确认" else "状态未确认", R.color.stale, R.drawable.widget_pill_stale_bg, syncTime, true, MonitorRoute.Overview,
        ) else staticStrip(
            bg, rightBg, widgetSystemIconRes(true), "无活跃对话", "电脑在线", R.color.text_secondary, "等待新任务",
            if (metrics.isLargeFont) "✓空闲" else "✓ 空闲", R.color.ended, R.drawable.widget_pill_ended_bg, syncTime, true, MonitorRoute.Overview,
            showOnlineDot = true,
        )
    }
    val total = groups.size
    val slides = groups.mapIndexed { index, group ->
        val (focusState, focusColor) = formatStripFocusState(group.focusState)
        Strip4x1Slide(
            group.brand.iconRes,
            group.projectName,
            if (!metrics.isLargeFont && group.totalCount > 0) "· ${group.totalCount} 对话" else null,
            if (!metrics.isLargeFont && total >= 2) "${index + 1}/$total" else null,
            focusState, focusColor, group.focusTitle, resolveStripSlideRoute(status.isSample, group),
            "${group.brand.label}，${group.projectName}，$focusState，${group.focusTitle}",
        )
    }
    return Strip4x1UiState(
        bg, slides, resolveStripActiveRightZone(snapshot, counts, syncTime, metrics.isLargeFont, rightBg),
        slides.size >= 2 && metrics.allowAutoFlip, normalizeSlideOffset(displayIndexOffset, slides.size),
    )
}

private data class OfflineSingleRowSpec(
    val title: String, val miniWide: String, val miniNarrow: String,
    val focusState: String, val focusTitle: String,
    val pillFull: String, val pillCompact: String, val stripTime: String?, val route: MonitorRoute,
)

private fun resolveOfflineSpec(status: WidgetStatus, zone: ZoneId, today: LocalDate): OfflineSingleRowSpec? {
    val offline = status.connection?.takeIf { it.phase != ConnectionPhase.CONNECTED }
    if (offline != null) {
        val banner = offlineWidgetBanner(offline)
        val time = offlineTime(offline, status.snapshot, zone, today)
        return when (offline.phase) {
            ConnectionPhase.UNCONFIGURED -> OfflineSingleRowSpec(
                "尚未连接电脑", "○ 点此扫码配对", "○ 扫码配对",
                "○ 首次使用", "扫码连接桌面端即可同步", "打开应用", "连接", null, banner.badge.route,
            )
            ConnectionPhase.STOPPED_TIMEOUT -> OfflineSingleRowSpec(
                "监控已暂停",
                if (time != null) "○ $time · 打开恢复" else "○ 点击打开恢复",
                if (time != null) "○ $time · 恢复" else "○ 点击恢复",
                "○ 同步超时", "点击打开应用恢复监听", "打开恢复", "恢复", time?.let { "止 $it" }, banner.badge.route,
            )
            else -> {
                val (wide, narrow) = when (offline.phase) {
                    ConnectionPhase.AWAITING_AUTHORIZATION -> "○ 打开应用授权" to "○ 打开授权"
                    ConnectionPhase.IDENTITY_CHANGED, ConnectionPhase.CREDENTIAL_REVOKED -> "○ 打开应用重新配对" to "○ 重新配对"
                    else -> if (time != null) "○ $time · 打开恢复" to "○ $time · 打开" else "○ 打开应用查看" to "○ 打开查看"
                }
                val tag = when {
                    offline.phase.requiresPairingAction -> "○ 需处理"
                    offline.phase in setOf(ConnectionPhase.SYNCING, ConnectionPhase.PAIRING, ConnectionPhase.RECONNECTING) -> "○ 连接中"
                    else -> "○ 离线"
                }
                OfflineSingleRowSpec(banner.health, wide, narrow, tag, offline.phase.label, "打开应用", "打开", time, banner.badge.route)
            }
        }
    }
    if (status.link == LinkHealth.ONLINE && status.snapshot != null) return null
    val time = resolveSyncTime(status.snapshot, zone, today)
    return when (status.link) {
        LinkHealth.COLLECTOR_STALE -> OfflineSingleRowSpec(
            "电脑心跳过期", if (time != null) "○ $time · 打开恢复" else "○ 打开应用恢复",
            if (time != null) "○ $time · 过期" else "○ 心跳过期",
            "○ 心跳过期", "打开应用检查桌面端", "打开恢复", "恢复", time, MonitorRoute.Overview,
        )
        LinkHealth.RELAY_DISCONNECTED -> OfflineSingleRowSpec(
            "中继已断开", if (time != null) "○ $time · 打开恢复" else "○ 打开应用恢复",
            if (time != null) "○ $time · 断开" else "○ 连接断开",
            "○ 连接断开", "保留上次状态，点击恢复", "打开恢复", "恢复", time, MonitorRoute.Overview,
        )
        LinkHealth.UNSYNCED, LinkHealth.ONLINE -> OfflineSingleRowSpec(
            "尚未同步", if (time != null) "○ $time · 等待同步" else "○ 等待首次快照",
            if (time != null) "○ $time · 同步中" else "○ 等待同步",
            "○ 同步中", "正在等待桌面端快照同步", "打开应用", "打开", time, MonitorRoute.Overview,
        )
    }
}

private fun staticMini(
    bg: Int, iconRes: Int, title: String, subtitle: String, colorRes: Int, large: Boolean, route: MonitorRoute,
) = Mini2x1UiState(
    bg, listOf(Mini2x1Slide(iconRes, title, subtitle, colorRes, !large, null, "$title，$subtitle")),
    alertPin = null, cardRoute = route, shouldAutoFlip = false, displayIndexOffset = 0,
)

private fun staticStrip(
    bg: Int, rightBg: Int, iconRes: Int, project: String, focusState: String, focusColor: Int, focusTitle: String,
    pillLabel: String, pillColor: Int, pillBg: Int, timeLabel: String?, onlineDot: Boolean, route: MonitorRoute,
    showOnlineDot: Boolean = false,
) = Strip4x1UiState(
    bg,
    listOf(Strip4x1Slide(iconRes, project, null, null, focusState, focusColor,
        focusTitle, route, "$project，$focusState，$focusTitle", showOnlineDot)),
    Strip4x1RightZone(pillLabel, pillColor, pillBg, timeLabel, onlineDot, route, rightBg),
    shouldAutoFlip = false, displayIndexOffset = 0,
)

private fun isUnconfirmedEmpty(snapshot: MonitorSnapshot, counts: EffectiveSnapshotCounts): Boolean =
    snapshot.hasUnknownOrMissingRuns() || counts.pending > 0 || counts.failed > 0 || counts.running > 0

private fun offlineTime(offline: ConnectionStatus, snapshot: MonitorSnapshot?, zone: ZoneId, today: LocalDate): String? {
    if (offline.phase == ConnectionPhase.UNCONFIGURED) return null
    val verified = offline.lastVerifiedAt?.let { DisplayMapper.displayMinutes(it.toString(), zone, today) }?.takeIf { it != "—" }
    return verified ?: resolveSyncTime(snapshot, zone, today)
}

private fun resolveSyncTime(snapshot: MonitorSnapshot?, zone: ZoneId, today: LocalDate): String? =
    snapshot?.let { widgetTimes(it, zone, today) }?.let { t -> t.data.takeIf { it != "—" } ?: t.mac.takeIf { it != "—" } }

private fun resolveMiniAlertPin(
    snapshot: MonitorSnapshot, counts: EffectiveSnapshotCounts, groups: List<WidgetProjectGroup>,
): SingleRowAlertPin? = when {
    maxOf(counts.pending, groups.sumOf { it.attentionCount }) > 0 -> SingleRowAlertPin(
        "▲${compactCount(maxOf(counts.pending, groups.sumOf { it.attentionCount }))}",
        R.color.attention, R.drawable.widget_alert_pin_attention_bg)
    snapshot.hasUnpairedWaitingRuns() -> SingleRowAlertPin("▲!", R.color.attention, R.drawable.widget_alert_pin_attention_bg)
    counts.failed > 0 -> SingleRowAlertPin("✕${compactCount(counts.failed)}", R.color.failed, R.drawable.widget_alert_pin_failed_bg)
    else -> null
}

private fun resolveStripActiveRightZone(
    snapshot: MonitorSnapshot, counts: EffectiveSnapshotCounts, syncTime: String?, large: Boolean, rightBg: Int,
): Strip4x1RightZone = when {
    counts.pending > 0 -> Strip4x1RightZone(
        if (large) "▲${compactCount(counts.pending)}" else "▲ 待处理 ${counts.pending}",
        R.color.attention, R.drawable.widget_pill_attention_bg, syncTime, true, MonitorRoute.Attention, rightBg)
    counts.failed > 0 -> Strip4x1RightZone(
        if (large) "✕${compactCount(counts.failed)}" else "✕ 失败 ${counts.failed}",
        R.color.failed, R.drawable.widget_pill_failed_bg, syncTime, true, MonitorRoute.Attention, rightBg)
    snapshot.hasUnpairedWaitingRuns() -> Strip4x1RightZone(
        if (large) "未确认" else "状态未确认", R.color.stale, R.drawable.widget_pill_stale_bg, syncTime, true, MonitorRoute.Overview, rightBg)
    counts.running > 0 -> Strip4x1RightZone(
        if (large) "●${compactCount(counts.running)}" else "● 共 ${counts.running} 运行",
        R.color.running, R.drawable.widget_pill_running_bg, syncTime, true, MonitorRoute.Overview, rightBg)
    else -> Strip4x1RightZone(
        if (large) "✓空闲" else "✓ 空闲", R.color.ended, R.drawable.widget_pill_ended_bg, syncTime, true, MonitorRoute.Overview, rightBg)
}

private fun formatMiniGroupSubtitle(group: WidgetProjectGroup, narrow: Boolean): String {
    val (a, r, f, u) = listOf(group.approvalCount, group.replyCount, group.failedCount, group.runningCount)
    val sp = if (narrow) "" else " "
    val sep = if (narrow) "·" else " · "
    if (a + r > 0) return buildList {
        when {
            a > 0 && r > 0 && f == 0 && u == 0 -> { add("▲$sp$a${sp}待批"); add("$r${sp}待答") }
            a > 0 && r > 0 -> add("▲$sp${a + r}${sp}待处理")
            a > 0 -> add("▲$sp$a${sp}待批")
            else -> add("▲$sp$r${sp}待答")
        }
        if (f > 0) add("$f${sp}失败")
        if (u > 0) add("$u${sp}运行")
    }.joinToString(sep)
    if (f > 0) return if (u == 0) "✕ $f 失败" else "✕$sp$f${sp}失败$sep$u${sp}运行"
    val running = u.coerceAtLeast(group.totalCount)
    return if (narrow) "● $running 对话运行" else "● $running 个对话运行"
}

private fun miniSubtitleColor(group: WidgetProjectGroup): Int = when {
    group.attentionCount > 0 -> R.color.attention
    group.failedCount > 0 -> R.color.failed
    else -> R.color.text_secondary
}

private fun formatStripFocusState(state: WorkState): Pair<String, Int> = when (state) {
    WorkState.APPROVAL_REQUESTED -> "▲ 待审批" to R.color.attention
    WorkState.AWAITING_REPLY -> "▲ 待答复" to R.color.attention
    WorkState.FAILED -> "✕ 失败" to R.color.failed
    WorkState.RUNNING -> "● 运行中" to R.color.running
    else -> "${DisplayMapper.workSymbol(state)} ${DisplayMapper.work(state)}" to R.color.text_secondary
}

private fun resolveStripSlideRoute(isSample: Boolean, group: WidgetProjectGroup): MonitorRoute =
    if (!isSample && SnapshotValidator.id.matches(group.focusRun.runId)) MonitorRoute.RunDetail(group.focusRun.runId)
    else if (group.focusState in setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY, WorkState.FAILED)) {
        MonitorRoute.Attention
    } else MonitorRoute.Overview

private fun compactCount(count: Int): String = if (count > 99) "99+" else count.toString()
private fun normalizeSlideOffset(offset: Int, size: Int): Int = if (size <= 1) 0 else Math.floorMod(offset, size)
