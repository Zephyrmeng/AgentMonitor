package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.roundToInt
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.channels.ChannelResult
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.flow.conflate
import kotlinx.coroutines.launch
import kotlinx.coroutines.selects.onTimeout
import kotlinx.coroutines.selects.select

@Immutable
internal data class WidgetMetrics(
    val widthDp: Float,
    val heightDp: Float,
    val fontScale: Float,
    val showCounts: Boolean,
    val density: Float,
) {
    fun px(dp: Int) = (dp * density).roundToInt()
    fun horizontal(format: WidgetFormat) = if (format == WidgetFormat.BOARD) 15 else 14
    fun vertical(format: WidgetFormat) = if (format == WidgetFormat.BOARD) 11 else 9
    fun innerWidthPx(format: WidgetFormat) = floor(widthDp * density).toInt() - 2 * px(horizontal(format))
    fun innerHeightPx(format: WidgetFormat) = floor(heightDp * density).toInt() - 2 * px(vertical(format))
}

internal enum class OverviewMode { NONE, SEGMENTED_DECK, INLINE_SUMMARY }

@Immutable
internal data class WidgetLayoutPlan(
    val horizontalPaddingDp: Int, val verticalPaddingDp: Int, val sectionGapDp: Int,
    val overviewMode: OverviewMode, val overviewHeightDp: Int, val maxRows: Int,
    val rowHeightDp: Int, val rowGapDp: Int, val listVerticalInsetDp: Int, val showSecondLine: Boolean,
) {
    val overviewCornerRadiusDp = if (overviewMode == OverviewMode.SEGMENTED_DECK) 12 else 10
}

internal object WidgetLayoutPolicy {
    fun plan(metrics: WidgetMetrics, format: WidgetFormat, header: WidgetHeaderPlan): WidgetLayoutPlan {
        val board = format == WidgetFormat.BOARD
        val limit = if (board) 4 else 3
        val gap = if (board) 6 else 5
        val rowGap = 2
        val listInset = 2
        val reserve = 2
        fun line(dp: Int) = ceil(dp * metrics.fontScale).toInt()
        val single = maxOf(if (board) 26 else 23, line(if (board) 18 else 17))
        val double = maxOf(36, line(17) + line(15))
        val maxSingle = maxOf(single, if (board) 36 else 40)
        val maxDouble = maxOf(double, 48)
        val available = metrics.innerHeightPx(format) - header.heightPx - metrics.px(reserve)

        fun layout(mode: OverviewMode, secondLine: Boolean): WidgetLayoutPlan {
            val overview = when (mode) {
                OverviewMode.NONE -> 0
                OverviewMode.SEGMENTED_DECK -> maxOf(30, line(21))
                OverviewMode.INLINE_SUMMARY -> maxOf(22, line(16))
            }
            val baseRow = if (secondLine) double else single
            val maxRow = if (secondLine) maxDouble else maxSingle
            // Glance resolves each spacer, inset and card to pixels independently.
            val slotChromePx = 2 * metrics.px(listInset)
            val taskBudget = available - metrics.px(gap) - metrics.px(overview) -
                (if (overview > 0) metrics.px(gap) else 0) - slotChromePx
            val baseRowPx = metrics.px(baseRow)
            val gapPx = metrics.px(rowGap)
            val rows = if (taskBudget <= 0) 0 else ((taskBudget + gapPx) / (baseRowPx + gapPx)).coerceIn(0, limit)
            val resolvedRow = if (rows <= 0) {
                baseRow
            } else {
                val perRowPx = (taskBudget - (rows - 1) * gapPx) / rows
                var candidate = floor(perRowPx / metrics.density).toInt().coerceIn(baseRow, maxRow)
                // Guard against pixel rounding overshoot when scaling dp back through metrics.px().
                while (candidate > baseRow && rows * metrics.px(candidate) + (rows - 1) * gapPx > taskBudget) {
                    candidate--
                }
                candidate
            }
            return WidgetLayoutPlan(
                metrics.horizontal(format), metrics.vertical(format), gap, mode, overview,
                rows, resolvedRow, rowGap, listInset, secondLine,
            )
        }

        val preferred = when {
            !metrics.showCounts -> OverviewMode.NONE
            board -> OverviewMode.SEGMENTED_DECK
            else -> OverviewMode.INLINE_SUMMARY
        }
        val rich = if (board) layout(preferred, true) else null
        if (rich != null && rich.maxRows == limit) return rich
        val simple = layout(preferred, false)
        if (simple.maxRows == limit) return simple
        val inline = if (preferred == OverviewMode.SEGMENTED_DECK) layout(OverviewMode.INLINE_SUMMARY, false) else simple
        if (inline.maxRows == limit) return inline
        if (rich != null && rich.maxRows >= 2) return rich
        if (inline.maxRows > 0 || preferred == OverviewMode.NONE) return inline
        val tasksOnly = layout(OverviewMode.NONE, false)
        if (tasksOnly.maxRows == 0 && metrics.px(inline.overviewHeightDp) + metrics.px(gap) <= available) return inline
        return tasksOnly
    }
}

// List inset (4+4dp), row padding (1+8 / 1+7dp), halo icon box (40 / 32dp), icon gap (3 / 2dp), trailing gap (6dp).
internal const val BOARD_ROW_CHROME_DP = 66f
internal const val COMPACT_ROW_CHROME_DP = 56f
private const val MIN_TITLE_DP = 72f

internal fun widgetTimeColumnWidthDp(
    widgetWidthDp: Float, horizontalPaddingDp: Float, fontScale: Float, compact: Boolean = false,
): Float {
    val em = 11f * fontScale
    val chrome = if (compact) COMPACT_ROW_CHROME_DP else BOARD_ROW_CHROME_DP
    val available = widgetWidthDp - 2 * horizontalPaddingDp - chrome - MIN_TITLE_DP
    return (5.0f * em).coerceIn(0f, available.coerceAtLeast(0f))
}

@Immutable
internal data class WidgetBadge(val label: String, val colorRes: Int, val route: MonitorRoute)

private const val UNCONFIRMED_STATE_LABEL = "状态未确认"

internal fun resolveWidgetBadge(snapshot: MonitorSnapshot?, link: LinkHealth): WidgetBadge {
    if (link == LinkHealth.UNSYNCED) return WidgetBadge("未同步", R.color.stale, MonitorRoute.Overview)
    if (link != LinkHealth.ONLINE) return WidgetBadge(if (snapshot == null) "离线" else "上次状态",
        R.color.stale, MonitorRoute.Overview)
    if (snapshot == null) return WidgetBadge("未同步", R.color.stale, MonitorRoute.Overview)

    val counts = effectiveSnapshotCounts(snapshot)
    return when {
        counts.pending > 0 -> WidgetBadge("待处理 ${counts.pending}",
            R.color.attention, MonitorRoute.Attention)
        counts.failed > 0 -> WidgetBadge("失败 ${counts.failed}", R.color.failed, MonitorRoute.Attention)
        snapshot.hasUnpairedWaitingRuns() || (counts.running == 0 && snapshot.hasUnknownOrMissingRuns()) ->
            WidgetBadge(UNCONFIRMED_STATE_LABEL, R.color.stale, MonitorRoute.Overview)
        else -> WidgetBadge(if (counts.running == 0) "全部空闲" else "无需关注", R.color.ended, MonitorRoute.Overview)
    }
}

internal enum class WidgetEmptyReason(val label: String?) {
    SPACE_LIMITED(null), UNSYNCED("等待首次快照"), OFFLINE_NO_CACHE("暂无快照"),
    UNKNOWN_STATE(UNCONFIRMED_STATE_LABEL), ALL_IDLE("当前空闲"),
}

@Immutable
internal data class WidgetDisplayRow(
    val route: MonitorRoute.RunDetail,
    val title: String,
    val disambiguationTag: String?,
    val state: WorkState,
    val secondLine: String,
    val auxiliaryTime: String,
    val brand: WidgetAgentBrand = WidgetAgentBrand.UNKNOWN,
    val projectName: String = "",
    val failureAcknowledged: Boolean = false,
)

@Immutable
internal data class WidgetTaskSection(val rows: List<WidgetDisplayRow>, val emptyReason: WidgetEmptyReason?)

private val widgetClock = DateTimeFormatter.ofPattern("HH:mm")
private val widgetWaitingStates = setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY)

internal fun widgetAuxiliaryTime(
    row: WidgetTaskRow, waitingSince: String?, dataAsOf: String?, link: LinkHealth, zone: ZoneId,
): String {
    if (link == LinkHealth.ONLINE && row.state in widgetWaitingStates) {
        formatWaitDuration(waitingSince, dataAsOf)?.let { return it }
    }
    return DisplayMapper.instant(row.run.stateObservedAt)?.atZone(zone)?.format(widgetClock) ?: "—"
}

private fun resolveWidgetEmptyReason(snapshot: MonitorSnapshot?, link: LinkHealth, maxRows: Int): WidgetEmptyReason = when {
    maxRows == 0 -> WidgetEmptyReason.SPACE_LIMITED
    snapshot == null && (link == LinkHealth.RELAY_DISCONNECTED || link == LinkHealth.COLLECTOR_STALE) ->
        WidgetEmptyReason.OFFLINE_NO_CACHE
    snapshot == null || link == LinkHealth.UNSYNCED -> WidgetEmptyReason.UNSYNCED
    else -> {
        val hasUnresolvedActive = snapshot.summary.runningCount > 0 ||
            snapshot.summary.pendingAttentionCount > 0 || snapshot.reportedUnreadFailureCount > 0
        if (snapshot.hasUnknownOrMissingRuns() || hasUnresolvedActive) WidgetEmptyReason.UNKNOWN_STATE
        else WidgetEmptyReason.ALL_IDLE
    }
}

internal fun planWidgetTasks(
    snapshot: MonitorSnapshot?, link: LinkHealth, plan: WidgetLayoutPlan, zone: ZoneId = ZoneId.systemDefault(),
): WidgetTaskSection {
    val selected = selectWidgetRows(snapshot, plan.maxRows)
    if (selected.isEmpty()) {
        return WidgetTaskSection(emptyList(), resolveWidgetEmptyReason(snapshot, link, plan.maxRows))
    }
    // Use the same priority and tie-breakers as selectWidgetRows for multiple requests on a run.
    requireNotNull(snapshot)
    val titles = SnapshotTitles(snapshot.runs, snapshot.projects)
    val pending = DisplayMapper.pending(snapshot.pendingItems)
    return WidgetTaskSection(selected.map { row ->
        val since = pending.firstOrNull { it.runId == row.run.runId && it.workState == row.state }?.waitingSince
        val projectName = titles.projectFor(row.run)
        WidgetDisplayRow(
            MonitorRoute.RunDetail(row.run.runId), runPrimaryTitle(row.run), titles.compactTags[row.run.runId], row.state,
            "${DisplayMapper.source(row.run.source)} · $projectName",
            widgetAuxiliaryTime(row, since, snapshot.dataAsOf, link, zone),
            WidgetAgentBrand.from(row.run.source),
            projectName,
            failureAcknowledged = row.state == WorkState.FAILED && row.run.failureAcknowledged,
        )
    }, null)
}

private val widgetProjectionPlan = WidgetLayoutPlan(
    horizontalPaddingDp = 15, verticalPaddingDp = 11, sectionGapDp = 6,
    overviewMode = OverviewMode.SEGMENTED_DECK, overviewHeightDp = 30, maxRows = 4,
    rowHeightDp = 36, rowGapDp = 2, listVerticalInsetDp = 2, showSecondLine = true,
)

private const val SINGLE_ROW_PROJECTION_LIMIT = 8

@Immutable
internal data class WidgetProjectGroupProjection(
    val projectKey: String,
    val brand: WidgetAgentBrand,
    val projectName: String,
    val totalCount: Int,
    val approvalCount: Int,
    val replyCount: Int,
    val failedCount: Int,
    val runningCount: Int,
    val highestState: WorkState,
    val focusRunId: String,
    val focusTitle: String,
)

@Immutable
internal data class WidgetDisplayProjection(
    val link: LinkHealth,
    val times: WidgetTimes,
    val badge: WidgetBadge,
    val overviewCounts: Triple<Int?, Int?, Int?>,
    val tasks: WidgetTaskSection,
    val pendingCount: Int,
    val failedCount: Int,
    val urgentPendingKeys: Set<String>,
    val failedRunIds: Set<String>,
    val singleRowGroups: List<WidgetProjectGroupProjection> = emptyList(),
    val hostShortName: String? = null,
)

internal fun buildWidgetProjection(
    snapshot: MonitorSnapshot?,
    transport: TransportState,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
    hostShortName: String? = null,
): WidgetDisplayProjection {
    val link = DisplayMapper.link(transport, snapshot)
    val counts = snapshot?.let(::effectiveSnapshotCounts)
    val failedIds = snapshot?.runs?.asSequence()
        ?.filter { it.isUnreadFailed }
        ?.mapTo(mutableSetOf()) { it.runId }
        .orEmpty()
    val pendingKeys = counts?.pendingItems?.mapTo(mutableSetOf()) { it.listKey() }.orEmpty()
    val singleRowGroups = snapshot?.let { current ->
        buildWidgetProjectGroups(current).take(SINGLE_ROW_PROJECTION_LIMIT).map { group ->
            WidgetProjectGroupProjection(
                group.projectKey, group.brand, group.projectName, group.totalCount,
                group.approvalCount, group.replyCount, group.failedCount, group.runningCount,
                group.highestState, group.focusRun.runId, group.focusTitle,
            )
        }
    }.orEmpty()
    return WidgetDisplayProjection(
        link = link,
        times = widgetTimes(snapshot, zone, today),
        badge = resolveWidgetBadge(snapshot, link),
        overviewCounts = widgetOverviewCounts(snapshot),
        tasks = planWidgetTasks(snapshot, link, widgetProjectionPlan, zone),
        pendingCount = counts?.pending ?: 0,
        failedCount = counts?.failed ?: 0,
        urgentPendingKeys = pendingKeys,
        failedRunIds = failedIds,
        singleRowGroups = singleRowGroups,
        hostShortName = hostShortName,
    )
}

internal fun shouldFlushWidgetImmediately(
    previous: WidgetDisplayProjection?,
    current: WidgetDisplayProjection,
): Boolean {
    if (previous == null) return true
    if (current.hostShortName != previous.hostShortName) return true
    if (current.link != previous.link &&
        (current.link == LinkHealth.RELAY_DISCONNECTED || current.link == LinkHealth.COLLECTOR_STALE)
    ) return true
    if (current.pendingCount > previous.pendingCount ||
        (current.pendingCount > 0 && current.urgentPendingKeys != previous.urgentPendingKeys)
    ) return true
    if (current.failedCount > previous.failedCount ||
        (current.failedCount > 0 && current.failedRunIds != previous.failedRunIds)
    ) return true
    return false
}

@OptIn(ExperimentalCoroutinesApi::class)
internal fun <T> Flow<T>.coalesceWidgetUpdates(
    debounceMs: Long = 450L,
    isUrgent: (previous: T?, current: T) -> Boolean,
): Flow<T> = channelFlow {
    val upstream = Channel<T>(Channel.CONFLATED)
    val producer = launch {
        try {
            collect { upstream.send(it) }
        } finally {
            upstream.close()
        }
    }
    var lastEmitted: T? = null
    var hasEmitted = false
    var pending: T? = null
    var hasPending = false
    var deadlineNanos = 0L

    suspend fun emitNow(value: T) {
        hasPending = false
        pending = null
        lastEmitted = value
        hasEmitted = true
        send(value)
    }

    while (true) {
        if (!hasPending) {
            val result = upstream.receiveCatching()
            if (result.isClosed) break
            val item = result.getOrThrow()
            if (debounceMs <= 0L || isUrgent(if (hasEmitted) lastEmitted else null, item)) {
                emitNow(item)
            } else {
                pending = item
                hasPending = true
                deadlineNanos = System.nanoTime() + debounceMs * 1_000_000L
            }
        } else {
            val remainingMs = (deadlineNanos - System.nanoTime()) / 1_000_000L
            if (remainingMs <= 0L) {
                @Suppress("UNCHECKED_CAST")
                emitNow(pending as T)
                continue
            }
            val received = select<ChannelResult<T>?> {
                upstream.onReceiveCatching { it }
                onTimeout(remainingMs) { null }
            }
            if (received == null) {
                @Suppress("UNCHECKED_CAST")
                emitNow(pending as T)
            } else if (received.isClosed) {
                @Suppress("UNCHECKED_CAST")
                emitNow(pending as T)
                break
            } else {
                val item = received.getOrThrow()
                if (isUrgent(if (hasEmitted) lastEmitted else null, item)) {
                    emitNow(item)
                } else {
                    pending = item
                }
            }
        }
    }
    producer.join()
}.conflate()

internal suspend fun <T, ID> refreshInstalledWidgets(
    widgets: List<T>,
    ids: suspend (T) -> List<ID>,
    update: suspend (T, ID) -> Unit,
    onFailure: (T) -> Unit,
): Boolean {
    var updated = false
    for (widget in widgets) {
        val installedIds = try {
            ids(widget)
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            onFailure(widget)
            continue
        }
        for (id in installedIds) {
            try {
                update(widget, id)
                updated = true
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                onFailure(widget)
            }
        }
    }
    return updated
}
