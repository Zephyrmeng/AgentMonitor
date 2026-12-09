package dev.agentmonitor

import android.graphics.Typeface
import android.text.SpannableString
import android.text.SpannableStringBuilder
import android.text.Spanned
import android.text.style.ForegroundColorSpan
import android.text.style.StyleSpan
import androidx.compose.runtime.Immutable
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

internal enum class StatusNotificationTone(val accentColor: Int, val symbolColor: Int) {
    ATTENTION(0xFFFBBF24.toInt(), 0xFFFBBF24.toInt()),
    FAILED(0xFFFCA5A5.toInt(), 0xFFF87171.toInt()),
    RUNNING(0xFF60A5FA.toInt(), 0xFF60A5FA.toInt()),
    IDLE(0xFF4ADE80.toInt(), 0xFF4ADE80.toInt()),
    MUTED(0xFF94A3B8.toInt(), 0xFF94A3B8.toInt()),
}

internal const val ISLAND_LINE_MAX_UNITS = 30

internal fun codePointDisplayUnits(cp: Int): Int = when {
    Character.getType(cp) == Character.FORMAT.toInt() ||
        Character.getType(cp) == Character.NON_SPACING_MARK.toInt() ||
        cp == 0xFE0F || cp == 0xFE0E || cp == 0x200D -> 0
    cp in 0x20..0x7E || cp == 0x00B7 || cp == 0x2026 -> 1
    cp >= 0x1100 -> 2
    else -> 1
}

internal fun islandDisplayWidth(text: String): Int {
    var units = 0
    var index = 0
    while (index < text.length) {
        val cp = text.codePointAt(index)
        units += codePointDisplayUnits(cp)
        index += Character.charCount(cp)
    }
    return units
}

internal fun truncateToIslandWidth(text: String, maxUnits: Int = ISLAND_LINE_MAX_UNITS): String {
    if (maxUnits <= 0) return ""
    if (islandDisplayWidth(text) <= maxUnits) return text
    if (maxUnits == 1) return "…"
    val limit = maxUnits - 1
    var used = 0
    var index = 0
    var safeEnd = 0
    while (index < text.length) {
        val cp = text.codePointAt(index)
        val cpWidth = codePointDisplayUnits(cp)
        if (used + cpWidth > limit) break
        used += cpWidth
        index += Character.charCount(cp)
        // Include trailing zero-width combining marks belonging to this cluster, but stop before ZWJ.
        while (index < text.length) {
            val nextCp = text.codePointAt(index)
            if (nextCp == 0x200D || codePointDisplayUnits(nextCp) > 0) break
            index += Character.charCount(nextCp)
        }
        if (cp != 0x200D) safeEnd = index
    }
    return text.substring(0, safeEnd).trimEnd(' ', '·') + "…"
}

@Immutable
internal data class IslandMetricSpec(
    val primaryLabel: String,
    val primaryCount: Int,
    val primaryUnit: String = "项",
    val secondaryLabel: String,
    val stopwatchSince: Instant? = null,
    val secondaryStaticText: String? = null,
)

@Immutable
internal data class SuperIslandContent(
    val title: String,
    val metricTitle: String,
    val subText: String,
    val tone: StatusNotificationTone,
    val brandSource: Source?,
    val lines: List<String>,
    val metric: IslandMetricSpec? = null,
) {
    val compactText: String get() = lines.firstOrNull().orEmpty()
    val expandedText: String get() = lines.joinToString("\n")
}

@Immutable
internal data class StatusLine(
    val text: String,
    val boldRange: IntRange? = null,
    val symbolColor: Int? = null,
    val symbolRange: IntRange? = null,
) {
    fun styledText(): SpannableString = SpannableString(text).apply {
        boldRange?.let { setSpan(StyleSpan(Typeface.BOLD), it.first, it.last + 1, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE) }
        if (symbolColor != null && symbolRange != null) {
            setSpan(
                ForegroundColorSpan(symbolColor),
                symbolRange.first, symbolRange.last + 1, Spanned.SPAN_EXCLUSIVE_EXCLUSIVE,
            )
        }
    }
}

@Immutable
internal data class StatusNotificationContent(
    val title: String,
    val subText: String,
    val tone: StatusNotificationTone,
    val focusLine: StatusLine,
    val secondaryLine: StatusLine? = null,
    val otherWork: String? = null,
) {
    fun styledText(): Spanned = SpannableStringBuilder(focusLine.styledText()).apply {
        secondaryLine?.let { append('\n').append(it.styledText()) }
        otherWork?.let { append('\n').append(it) }
    }
}

private const val FOCUS_TITLE_LIMIT = 18
private val focusStates = setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY, WorkState.FAILED, WorkState.RUNNING)
private val waitingStates = setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY)

private data class StatusFocus(val runId: String, val state: WorkState, val waitingSince: String? = null)

internal fun statusNotificationTone(snapshot: MonitorSnapshot?, transport: TransportState): StatusNotificationTone {
    val link = DisplayMapper.link(transport, snapshot)
    if (link != LinkHealth.ONLINE || snapshot == null) return StatusNotificationTone.MUTED
    val counts = effectiveSnapshotCounts(snapshot)
    return when {
        counts.pending > 0 -> StatusNotificationTone.ATTENTION
        counts.failed > 0 -> StatusNotificationTone.FAILED
        counts.running > 0 -> StatusNotificationTone.RUNNING
        snapshot.hasUnknownOrMissingRuns() -> StatusNotificationTone.MUTED
        else -> StatusNotificationTone.IDLE
    }
}

internal fun formatWaitDuration(waitingSince: String?, dataAsOf: String?): String? {
    val start = DisplayMapper.instant(waitingSince) ?: return null
    val end = DisplayMapper.instant(dataAsOf) ?: return null
    if (end < start) return null
    val wait = Duration.between(start, end)
    return when {
        wait.seconds < 60 -> "等 ${wait.seconds} 秒"
        wait.toMinutes() < 60 -> "等 ${wait.toMinutes()} 分"
        wait.toHours() <= 99 -> "等 ${wait.toHours()} 小时"
        else -> "等 ${wait.toDays()} 天"
    }
}

private fun recentFirstRuns(runs: List<MonitorRun>, state: WorkState): List<StatusFocus> =
    runs.asSequence()
        .filter { if (state == WorkState.FAILED) it.isUnreadFailed else it.workState == state }
        .sortedWith(
            compareByDescending<MonitorRun> { DisplayMapper.instant(it.stateObservedAt) ?: Instant.MIN }
                .thenBy { it.runId },
        )
        .map { StatusFocus(it.runId, it.workState) }
        .toList()

private fun collectFocusInstances(snapshot: MonitorSnapshot, counts: EffectiveSnapshotCounts): List<StatusFocus> {
    // Do not promote lower-priority runs when a higher-priority summary count lacks detail items.
    val topCategoryMissing = when {
        counts.pending > 0 -> counts.pendingItems.isEmpty()
        counts.failed > 0 -> snapshot.runs.none { it.isUnreadFailed }
        counts.running > 0 -> snapshot.runs.none { it.workState == WorkState.RUNNING }
        else -> false
    }
    if (topCategoryMissing) return emptyList()

    val ordered = buildList {
        for (item in DisplayMapper.pending(counts.pendingItems)) {
            add(StatusFocus(item.runId, item.workState, item.waitingSince))
        }
        addAll(recentFirstRuns(snapshot.runs, WorkState.FAILED))
        addAll(recentFirstRuns(snapshot.runs, WorkState.RUNNING))
    }
    return ordered.distinctBy { it.runId }.take(2)
}

private fun String.focusPrefix(limit: Int = FOCUS_TITLE_LIMIT): String =
    if (codePointCount(0, length) > limit) substring(0, offsetByCodePoints(0, limit)) + "…" else this

private fun String.withFocusSuffix(suffix: String): String {
    val budget = FOCUS_TITLE_LIMIT - suffix.codePointCount(0, suffix.length) - 1
    val shortTitle = if (codePointCount(0, length) <= budget) this else focusPrefix(budget - 1)
    return "$shortTitle $suffix"
}

private fun buildCompactFocusTitles(snapshot: MonitorSnapshot, shownIds: Set<String>): Map<String, String> {
    if (shownIds.isEmpty()) return emptyMap()
    if (snapshot.runs.none { it.runTitle != null || it.taskTitle != null }) {
        return shownIds.associateWith { DisplayMapper.alias(it).focusPrefix() }
    }
    val runs = snapshot.runs.associateBy { it.runId }
    val candidates = snapshot.pendingItems.mapTo(mutableSetOf()) { it.runId }
    snapshot.runs.filter { it.workState in focusStates && !it.isAcknowledgedFailed }.mapTo(candidates) { it.runId }
    candidates.addAll(shownIds)
    val titles = candidates.associateWith { id -> runs[id]?.let(::runPrimaryTitle) ?: DisplayMapper.alias(id) }
    val labels = titles.mapValuesTo(mutableMapOf()) { it.value.focusPrefix() }
    val byPrefix = candidates.groupBy { visualTitleKey(labels.getValue(it)) }
    val tags = disambiguateRuns(snapshot.runs, snapshot.projects)
    val needsSuffix = candidates.filterTo(mutableSetOf()) { it in tags }
    byPrefix.values.filter { it.size > 1 }.forEach { needsSuffix.addAll(it) }
    if (needsSuffix.isEmpty()) return labels

    val suffixes = shortRunIdTags(runs.keys + candidates)
    val pending = ArrayDeque(needsSuffix)
    while (pending.isNotEmpty()) {
        val id = pending.removeFirst()
        val title = titles.getValue(id)
        val suffix = suffixes.getValue(id)
        val compact = title.withFocusSuffix(suffix)
        val label = if (visualTitleKey(compact) in byPrefix) title.withFocusSuffix("[$suffix]") else compact
        labels[id] = label
        for (peer in byPrefix[visualTitleKey(label)].orEmpty()) {
            if (needsSuffix.add(peer)) pending.addLast(peer)
        }
    }
    return labels
}

private fun StatusFocus.formatLine(
    link: LinkHealth,
    snapshot: MonitorSnapshot,
    title: String,
    project: String?,
): StatusLine {
    val online = link == LinkHealth.ONLINE
    val stateLabel = if (state == WorkState.AWAITING_REPLY) "待答复" else DisplayMapper.work(state)
    val displayState = if (online) stateLabel else "上次$stateLabel"
    val symbol = if (online) DisplayMapper.workSymbol(state) else "○"
    val symbolColor = if (!online) StatusNotificationTone.MUTED.symbolColor else when (state) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> StatusNotificationTone.ATTENTION.symbolColor
        WorkState.FAILED -> StatusNotificationTone.FAILED.symbolColor
        WorkState.RUNNING -> StatusNotificationTone.RUNNING.symbolColor
        else -> StatusNotificationTone.IDLE.symbolColor
    }
    val waitTag = if (online && state in waitingStates) {
        formatWaitDuration(waitingSince, snapshot.dataAsOf)?.let { "（$it）" }
    } else null
    val projectSuffix = project?.takeIf {
        it.isNotBlank() && visualTitleKey(it) != visualTitleKey(title)
    }?.let { " · $it" }.orEmpty()

    val prefix = "$symbol "
    val stateStart = prefix.length
    val stateEnd = stateStart + displayState.length - 1
    val text = buildString {
        append(prefix)
        append(displayState)
        if (waitTag != null) {
            append(waitTag)
            append("· ")
        } else {
            append(" · ")
        }
        append(title)
        append(projectSuffix)
    }
    return StatusLine(
        text = text,
        boldRange = stateStart..stateEnd,
        symbolColor = symbolColor,
        symbolRange = 0 until symbol.length,
    )
}

private fun remainingWork(
    counts: EffectiveSnapshotCounts,
    shown: List<StatusFocus>,
    recentEndedCount: Int,
): String? {
    val approvals = counts.pendingItems.count { it.workState == WorkState.APPROVAL_REQUESTED }
    val shownByState = shown.groupingBy { it.state }.eachCount()
    val activeParts = buildList {
        fun addCount(state: WorkState?, label: String, count: Int) {
            val shownCount = state?.let { shownByState[it] ?: 0 } ?: 0
            val remaining = count - shownCount
            if (remaining > 0) add("$label $remaining")
        }
        addCount(WorkState.APPROVAL_REQUESTED, "待审批", approvals)
        addCount(WorkState.AWAITING_REPLY, "待答复", counts.pendingItems.size - approvals)
        addCount(null, "待办", counts.pending - counts.pendingItems.size)
        addCount(WorkState.FAILED, "失败", counts.failed)
        addCount(WorkState.RUNNING, "运行", counts.running)
    }
    if (activeParts.isEmpty()) return null
    val parts = buildList {
        addAll(activeParts)
        if (recentEndedCount > 0 && shown.isNotEmpty()) add("最近结束 $recentEndedCount")
    }
    val prefix = if (shown.isNotEmpty()) "其余：" else ""
    return prefix + parts.joinToString(" · ")
}

private fun notificationSubtitle(snapshot: MonitorSnapshot?, link: LinkHealth, zone: ZoneId, today: LocalDate): String {
    val dataTime = DisplayMapper.displayMinutes(snapshot?.dataAsOf, zone, today)
    val macTime = DisplayMapper.displayMinutes(snapshot?.macLastSeenAt, zone, today)
    val sameDay = dataTime != "—" && dataTime == macTime &&
        DisplayMapper.instant(snapshot?.dataAsOf)?.atZone(zone)?.toLocalDate() ==
        DisplayMapper.instant(snapshot?.macLastSeenAt)?.atZone(zone)?.toLocalDate()
    val times = if (sameDay) "$dataTime 同步" else "数据 $dataTime · 心跳 $macTime"
    return if (link == LinkHealth.ONLINE) "电脑在线 · $times" else times
}

internal fun buildStatusNotificationContent(
    snapshot: MonitorSnapshot?,
    transport: TransportState,
    isSamplePreview: Boolean = false,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
    connectionStatus: ConnectionStatus? = null,
): StatusNotificationContent {
    if (!isSamplePreview && connectionStatus != null && connectionStatus.phase != ConnectionPhase.CONNECTED) {
        return disconnectedStatusContent(connectionStatus, zone, today)
    }
    val link = DisplayMapper.link(transport, snapshot)
    val counts = snapshot?.let(::effectiveSnapshotCounts)
    val tone = statusNotificationTone(snapshot, transport)
    val heading = when {
        link == LinkHealth.RELAY_DISCONNECTED -> if (snapshot == null) "中继已断开" else "中继已断开 · 上次状态"
        link == LinkHealth.COLLECTOR_STALE -> "心跳已过期 · 上次状态"
        link == LinkHealth.UNSYNCED || snapshot == null || counts == null -> "等待监控快照"
        counts.pending > 0 && counts.failed > 0 -> "${counts.pending} 项待处理 · ${counts.failed} 项失败"
        counts.pending > 0 -> "${counts.pending} 项待处理"
        counts.failed > 0 -> "${counts.failed} 项失败"
        counts.running > 0 -> "${counts.running} 项运行中"
        snapshot.hasUnknownOrMissingRuns() -> "状态未确认"
        else -> "当前空闲"
    }
    val focused = if (snapshot != null && counts != null) collectFocusInstances(snapshot, counts) else emptyList()
    val labels = if (snapshot != null && focused.isNotEmpty()) {
        buildCompactFocusTitles(snapshot, focused.mapTo(mutableSetOf()) { it.runId })
    } else emptyMap()
    val runsById = snapshot?.runs?.associateBy { it.runId }.orEmpty()
    val snapshotTitles = snapshot?.let { SnapshotTitles(it.runs, it.projects) }
    val showProjectNames = snapshot != null && (
        snapshot.projects.any { it.projectName != null } ||
            snapshot.runs.any { it.projectName != null }
        )

    fun formatFocus(item: StatusFocus): StatusLine {
        val run = runsById[item.runId]
        val project = if (showProjectNames && run != null) snapshotTitles?.projectFor(run) else null
        return item.formatLine(link, requireNotNull(snapshot), labels.getValue(item.runId), project)
    }

    val focusLine = if (focused.isNotEmpty()) {
        formatFocus(focused.first())
    } else {
        when {
            snapshot == null || counts == null -> StatusLine("等待监控快照")
            counts.pending > 0 || counts.failed > 0 || counts.running > 0 ||
                (snapshot.summary.totalRuns > 0 && snapshot.runs.isEmpty()) -> StatusLine("实例明细暂缺")
            snapshot.hasUnknownOrMissingRuns() -> StatusLine("状态未确认")
            link != LinkHealth.ONLINE -> StatusLine("上次无运行中任务")
            snapshot.summary.recentEndedCount > 0 -> StatusLine(
                text = "✓ 无阻塞项 · 最近 24h 已结束 ${snapshot.summary.recentEndedCount} 项",
                boldRange = 2..5,
                symbolColor = StatusNotificationTone.IDLE.symbolColor,
                symbolRange = 0..0,
            )
            else -> StatusLine(
                text = "✓ 当前无运行中任务",
                symbolColor = StatusNotificationTone.IDLE.symbolColor,
                symbolRange = 0..0,
            )
        }
    }

    val otherWork = counts?.let { remainingWork(it, focused, snapshot.summary.recentEndedCount) }
    val secondaryLine = when {
        focused.size >= 2 -> formatFocus(focused[1])
        focused.size == 1 && otherWork == null && link != LinkHealth.ONLINE ->
            StatusLine("恢复连接后将自动同步最新状态")
        else -> null
    }

    return StatusNotificationContent(
        title = if (isSamplePreview) "样张 · $heading" else heading,
        subText = notificationSubtitle(snapshot, link, zone, today),
        tone = tone,
        focusLine = focusLine,
        secondaryLine = secondaryLine,
        otherWork = otherWork,
    )
}

@Immutable
internal data class StatusRenderSignature(
    val content: StatusNotificationContent,
    val chipText: String?,
    val requestPromotion: Boolean,
    val ongoing: Boolean,
    val isSamplePreview: Boolean = false,
    val sampleGeneration: Long = 0L,
    val canPostPromoted: Boolean = false,
    val islandContent: SuperIslandContent? = null,
    val styleMode: LiveUpdateStyleMode = LiveUpdateStyleMode.COMPACT_LIST,
    val tapRouteOverride: MonitorRoute? = null,
    val quickApprovalSpec: QuickApprovalSpec? = null,
)

internal data class StatusPublishResult(val active: Boolean, val notified: Boolean)

internal class StatusNotificationDeduplicator {
    private val lastPosted = mutableMapOf<Int, StatusRenderSignature>()

    @Synchronized
    fun isUnchanged(id: Int, signature: StatusRenderSignature): Boolean = lastPosted[id] == signature

    @Synchronized
    fun recordPosted(id: Int, signature: StatusRenderSignature) {
        lastPosted[id] = signature
    }

    @Synchronized
    fun invalidate(id: Int) {
        lastPosted.remove(id)
    }

    @Synchronized
    fun invalidateAll() {
        lastPosted.clear()
    }
}

/** Serializes status-card publishing against session teardown so stopped services cannot revive notifications. */
internal class StatusSessionGuard {
    private val lock = Any()
    private var nextGeneration = 0L
    private var activeGeneration: Long? = null

    fun begin(): Long = synchronized(lock) {
        val generation = ++nextGeneration
        activeGeneration = generation
        generation
    }

    fun end(generation: Long, onEnded: () -> Unit = {}): Boolean = synchronized(lock) {
        if (activeGeneration != generation) return false
        activeGeneration = null
        onEnded()
        true
    }

    fun <T> runIfActive(generation: Long?, inactiveValue: T, block: () -> T): T = synchronized(lock) {
        if (generation != null && activeGeneration != generation) return inactiveValue
        block()
    }
}

internal fun disconnectedStatusContent(
    status: ConnectionStatus,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
): StatusNotificationContent {
    val time = status.lastVerifiedAt?.let { "最后更新 ${DisplayMapper.displayMinutes(it.toString(), zone, today)}" }
        ?: "尚未同步"
    return StatusNotificationContent(
        title = status.phase.badge,
        subText = if (status.stale) "数据已过期" else "电脑连接",
        tone = StatusNotificationTone.MUTED,
        focusLine = StatusLine(status.phase.label),
        secondaryLine = StatusLine(time),
    )
}
