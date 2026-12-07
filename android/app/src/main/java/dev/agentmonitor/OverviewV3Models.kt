package dev.agentmonitor

import androidx.compose.runtime.Immutable
import androidx.compose.ui.graphics.Color
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import kotlin.math.abs

internal val DECK_KPI_FILTERS = listOf(RunFilter.ALL, RunFilter.PENDING, RunFilter.RUNNING, RunFilter.FAILED)

internal enum class KpiCellTone { NEUTRAL, WARN, RUN, FAIL }

@Immutable
internal data class DeckKpiCell(
    val filter: RunFilter,
    val label: String,
    val count: Int,
    val tone: KpiCellTone,
)

internal enum class SummaryBadgeTone { FAIL, WARN, RUN, NEUTRAL }

@Immutable
internal data class ProjectSummaryBadge(val text: String, val tone: SummaryBadgeTone)

@Immutable
internal data class ProjectCardSection(
    val header: ProjectTreeRow.ProjectHeader,
    val rows: List<ProjectTreeRow>,
)

@Immutable
internal data class ScrollCompactTracker(
    val lastIndex: Int = 0,
    val lastOffset: Int = 0,
    val compact: Boolean = false,
)

internal fun buildDeckKpiCells(counts: MonitorSummary): List<DeckKpiCell> = listOf(
    DeckKpiCell(RunFilter.ALL, "全部", counts.totalRuns, KpiCellTone.NEUTRAL),
    DeckKpiCell(RunFilter.PENDING, "▲ 待处理", counts.pendingAttentionCount, KpiCellTone.WARN),
    DeckKpiCell(RunFilter.RUNNING, "● 运行", counts.runningCount, KpiCellTone.RUN),
    DeckKpiCell(RunFilter.FAILED, "✕ 失败", counts.failedCount, KpiCellTone.FAIL),
)

internal fun activeDeckFilter(filter: RunFilter): RunFilter =
    if (filter in DECK_KPI_FILTERS) filter else RunFilter.ALL

internal fun commandDeckSyncTime(
    snapshot: MonitorSnapshot?,
    today: LocalDate? = null,
    zoneId: ZoneId = ZoneId.systemDefault(),
): String = when {
    snapshot == null -> "—"
    snapshot.dataAsOf != null -> compactObservedTime(snapshot.dataAsOf, today, zoneId)
    else -> compactObservedTime(snapshot.generatedAt, today, zoneId)
}

internal fun offlineBannerLabel(
    link: LinkHealth,
    snapshot: MonitorSnapshot?,
    today: LocalDate? = null,
    zoneId: ZoneId = ZoneId.systemDefault(),
): String {
    val status = when (link) {
        LinkHealth.COLLECTOR_STALE -> "○ 电脑心跳已过期"
        else -> "○ 中继已断开"
    }
    val stamp = when {
        snapshot?.dataAsOf != null -> "截至 ${compactObservedTime(snapshot.dataAsOf, today, zoneId)}"
        snapshot != null -> "快照 ${compactObservedTime(snapshot.generatedAt, today, zoneId)}"
        else -> null
    }
    return if (stamp != null) "$status · 显示上次快照（$stamp）" else "$status · 保留上次快照"
}

internal fun activeComputerChipLabel(profile: ConnectionProfile?): String? =
    profile?.let { "${it.displayName} · ${it.mode.label}" }

@Immutable
internal data class DeckHostHeaderModel(
    val title: String,
    val modeLabel: String?,
)

internal fun resolveDeckHostHeader(profile: ConnectionProfile?, link: LinkHealth): DeckHostHeaderModel {
    if (profile == null) {
        return DeckHostHeaderModel(title = link.overviewLabel(), modeLabel = null)
    }
    val modeLabel = when (link) {
        LinkHealth.ONLINE -> profile.mode.label
        LinkHealth.COLLECTOR_STALE -> "心跳过期"
        LinkHealth.RELAY_DISCONNECTED -> "连接断开"
        LinkHealth.UNSYNCED -> "同步中"
    }
    return DeckHostHeaderModel(title = profile.displayName, modeLabel = modeLabel)
}

internal fun compactAttentionPillText(queue: AttentionQueue): String? {
    if (queue.totalCount <= 0L) return null
    val parts = buildList {
        if (queue.pendingCount > 0) add("▲${queue.pendingCount}")
        if (queue.failedCount > 0) add("✕${queue.failedCount}")
    }
    return parts.takeIf { it.isNotEmpty() }?.let { "${it.joinToString(" · ")} →" }
}

internal fun attentionStripText(queue: AttentionQueue): String? {
    if (queue.totalCount <= 0L) return null
    val parts = buildList {
        if (queue.pendingCount > 0) add("▲ ${queue.pendingCount} 项待处理")
        if (queue.failedCount > 0) add("✕ ${queue.failedCount} 项失败")
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

internal fun projectMonogram(title: String): String {
    val trimmed = title.trim()
    if (trimmed.isEmpty()) return "#"
    val result = StringBuilder(4)
    var taken = 0
    var index = 0
    while (index < trimmed.length && taken < 2) {
        val cp = trimmed.codePointAt(index)
        index += Character.charCount(cp)
        if (!Character.isWhitespace(cp)) {
            result.appendCodePoint(cp)
            taken++
        }
    }
    val raw = result.toString().ifEmpty { "#" }
    return raw.uppercase(Locale.ROOT)
}

internal fun projectSummaryBadge(header: ProjectTreeRow.ProjectHeader): ProjectSummaryBadge = when {
    header.failedCount > 0 -> ProjectSummaryBadge("✕ ${header.failedCount} 失败", SummaryBadgeTone.FAIL)
    header.attentionCount > 0 -> ProjectSummaryBadge("▲ ${header.attentionCount} 待处理", SummaryBadgeTone.WARN)
    header.runningCount > 0 -> ProjectSummaryBadge("● ${header.runningCount} 运行", SummaryBadgeTone.RUN)
    else -> ProjectSummaryBadge("${header.totalCount} 项", SummaryBadgeTone.NEUTRAL)
}

internal fun groupProjectTreeSections(rows: List<ProjectTreeRow>): List<ProjectCardSection> {
    if (rows.isEmpty()) return emptyList()
    val sections = mutableListOf<ProjectCardSection>()
    var currentHeader: ProjectTreeRow.ProjectHeader? = null
    var currentChildren = mutableListOf<ProjectTreeRow>()
    for (row in rows) {
        if (row is ProjectTreeRow.ProjectHeader) {
            currentHeader?.let { sections += ProjectCardSection(it, currentChildren) }
            currentHeader = row
            currentChildren = mutableListOf()
        } else if (currentHeader != null) {
            currentChildren += row
        }
    }
    currentHeader?.let { sections += ProjectCardSection(it, currentChildren) }
    return sections
}

internal fun updateScrollCompact(
    previous: ScrollCompactTracker,
    firstVisibleItemIndex: Int,
    firstVisibleItemScrollOffset: Int,
    compactThresholdPx: Int = 36,
    expandNearTopPx: Int = 16,
    hysteresisPx: Int = 6,
): ScrollCompactTracker {
    val index = firstVisibleItemIndex.coerceAtLeast(0)
    val offset = firstVisibleItemScrollOffset.coerceAtLeast(0)
    if (index == 0 && offset <= expandNearTopPx) {
        return ScrollCompactTracker(index, offset, compact = false)
    }
    if (index > previous.lastIndex) {
        return ScrollCompactTracker(index, offset, compact = true)
    }
    if (index < previous.lastIndex) {
        return ScrollCompactTracker(index, offset, compact = false)
    }
    val delta = offset - previous.lastOffset
    if (abs(delta) < hysteresisPx) return previous
    val nextCompact = when {
        delta > 0 -> index > 0 || offset > compactThresholdPx
        else -> false
    }
    return ScrollCompactTracker(index, offset, compact = nextCompact)
}

internal fun kpiSliderFill(dark: Boolean, tinted: Boolean): Color = when {
    !dark -> capsuleFill(dark = false, tinted = tinted)
    tinted -> Color(0xF0222F44)
    else -> Color(0xFF222F44)
}

@Immutable
internal sealed interface OverviewProjectListItem {
    val key: String
    val contentType: String
    val position: CardSegmentPosition
    val isLastInSection: Boolean

    @Immutable
    data class Header(
        val header: ProjectTreeRow.ProjectHeader,
        override val position: CardSegmentPosition,
        override val isLastInSection: Boolean,
    ) : OverviewProjectListItem {
        override val key: String get() = header.key
        override val contentType: String get() = "project-header"
    }

    @Immutable
    data class Group(
        val row: ProjectTreeRow.GroupHeader,
        override val position: CardSegmentPosition,
        val isFirstRow: Boolean,
        override val isLastInSection: Boolean,
    ) : OverviewProjectListItem {
        override val key: String get() = row.key
        override val contentType: String get() = "project-group"
    }

    @Immutable
    data class Run(
        val model: OverviewRunUiModel,
        override val position: CardSegmentPosition,
        val isFirstRow: Boolean,
        override val isLastInSection: Boolean,
    ) : OverviewProjectListItem {
        override val key: String get() = model.key
        override val contentType: String get() = "project-run"
    }
}

internal fun flattenOverviewProjectSegments(
    sections: List<OverviewProjectUiSection>,
): List<OverviewProjectListItem> = buildList {
    for (section in sections) {
        val rows = if (section.header.collapsed) emptyList() else section.rows
        if (rows.isEmpty()) {
            add(OverviewProjectListItem.Header(section.header, CardSegmentPosition.SINGLE, isLastInSection = true))
            continue
        }
        add(OverviewProjectListItem.Header(section.header, CardSegmentPosition.TOP, isLastInSection = false))
        val lastIndex = rows.lastIndex
        rows.forEachIndexed { index, row ->
            val isFirst = index == 0
            val isLast = index == lastIndex
            val pos = if (isLast) CardSegmentPosition.BOTTOM else CardSegmentPosition.MIDDLE
            when (row) {
                is OverviewProjectUiRow.GroupHeading ->
                    add(OverviewProjectListItem.Group(row.row, pos, isFirstRow = isFirst, isLastInSection = isLast))
                is OverviewProjectUiRow.RunCard ->
                    add(OverviewProjectListItem.Run(row.model, pos, isFirstRow = isFirst, isLastInSection = isLast))
            }
        }
    }
}
