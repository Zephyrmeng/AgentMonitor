package dev.agentmonitor

import androidx.compose.runtime.Immutable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.style.Hyphens
import androidx.compose.ui.text.style.LineBreak
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import kotlin.math.abs

internal const val OVERVIEW_TOP_DECK_ITEM_KEY = "top-deck"

internal fun shouldShowOverviewTopDeckItem(
    sampleScenario: SampleScenario,
    showConnectionCard: Boolean,
    showSummaryDeck: Boolean,
): Boolean = sampleScenario != SampleScenario.NONE || showConnectionCard || showSummaryDeck

internal val DECK_KPI_FILTERS = listOf(
    RunFilter.ALL,
    RunFilter.PENDING,
    RunFilter.RUNNING,
    RunFilter.FAILED,
    RunFilter.ENDED,
)

internal enum class KpiCellTone { NEUTRAL, WARN, RUN, FAIL, MUTED }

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
    DeckKpiCell(
        RunFilter.FAILED,
        "✕ 失败",
        counts.failedCount,
        if (counts.failedCount > 0) KpiCellTone.FAIL else KpiCellTone.MUTED,
    ),
    DeckKpiCell(
        RunFilter.ENDED,
        "最近结束",
        counts.recentEndedCount,
        if (counts.recentEndedCount > 0) KpiCellTone.NEUTRAL else KpiCellTone.MUTED,
    ),
)

internal fun formatBreakableProjectTitle(title: String): String {
    if (title.isEmpty()) return title
    val out = StringBuilder(title.length + 8)
    for (i in title.indices) {
        val ch = title[i]
        out.append(ch)
        if ((ch == '-' || ch == '/' || ch == '_') && i + 1 < title.length) {
            val next = title[i + 1]
            if (!next.isWhitespace() && next != '\u200B' && next != ch) {
                out.append('\u200B')
            }
        }
    }
    return out.toString()
}

internal fun TextStyle.withFriendlyHyphenBreak(): TextStyle =
    copy(lineBreak = LineBreak.Simple, hyphens = Hyphens.None)

internal fun activeDeckFilter(filter: RunFilter): RunFilter =
    if (filter in DECK_KPI_FILTERS) filter else RunFilter.ALL

internal fun shouldUseMultiRowKpiRail(
    railWidthDp: Float,
    fontScale: Float,
    naturalWidthsPx: IntArray,
    gapPx: Int,
    innerMaxWidthPx: Int,
): Boolean {
    if (railWidthDp < 310f || fontScale >= 1.2f) return true
    if (naturalWidthsPx.isEmpty() || innerMaxWidthPx <= 0) return false
    val required = naturalWidthsPx.sum() + gapPx * (naturalWidthsPx.size - 1)
    return required > innerMaxWidthPx
}

internal fun allocateKpiRowSlotWidths(naturalWidthsPx: IntArray, slotSpacePx: Int): IntArray {
    val count = naturalWidthsPx.size
    if (count == 0) return IntArray(0)
    if (slotSpacePx <= 0) return IntArray(count)
    val naturalSum = naturalWidthsPx.sum()
    if (naturalSum <= 0 || naturalSum >= slotSpacePx) {
        return IntArray(count) { col -> slotSpacePx / count + if (col < slotSpacePx % count) 1 else 0 }
    }
    val extra = slotSpacePx - naturalSum
    val baseExtra = extra / count
    val remExtra = extra % count
    return IntArray(count) { col -> naturalWidthsPx[col] + baseExtra + if (col < remExtra) 1 else 0 }
}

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

internal fun resolveDeckHostHeader(
    profile: ConnectionProfile?,
    link: LinkHealth,
    compactMode: Boolean = false,
    activeDirectRoute: ActiveDirectRoute? = null,
): DeckHostHeaderModel {
    if (profile == null) {
        return DeckHostHeaderModel(title = link.overviewLabel(), modeLabel = null)
    }
    val matchedDirect = activeDirectRoute?.takeIf {
        profile.mode == ConnectionMode.LAN && it.profileId == profile.profileId
    }
    val modeLabel = when (link) {
        LinkHealth.ONLINE -> when {
            profile.mode == ConnectionMode.REMOTE -> if (compactMode) "远程" else profile.mode.label
            matchedDirect?.isTailscale == true -> if (compactMode) matchedDirect.compactChannelLabel() else matchedDirect.channelLabel
            else -> profile.mode.label
        }
        LinkHealth.COLLECTOR_STALE -> if (compactMode) "过期" else "心跳过期"
        LinkHealth.RELAY_DISCONNECTED -> if (compactMode) "已断开" else "连接断开"
        LinkHealth.UNSYNCED -> if (compactMode) "同步" else "同步中"
    }
    return DeckHostHeaderModel(title = profile.displayName, modeLabel = modeLabel)
}

internal fun compactAttentionPillText(queue: AttentionQueue, compactMode: Boolean = false): String? {
    if (queue.totalCount <= 0L) return null
    val parts = buildList {
        if (queue.pendingCount > 0) add("▲${queue.pendingCount}")
        if (queue.failedCount > 0) add("✕${queue.failedCount}")
    }
    if (parts.isEmpty()) return null
    return if (compactMode) parts.joinToString(" ") else "${parts.joinToString(" · ")} →"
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
        private val keyOverride: String? = null,
    ) : OverviewProjectListItem {
        override val key: String get() = keyOverride ?: header.key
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
        private val customKey: String? = null,
    ) : OverviewProjectListItem {
        override val key: String get() = customKey ?: model.key
        override val contentType: String get() = "project-run"
    }

    @Immutable
    data class SectionHeading(
        override val key: String,
        val title: String,
        val count: Int,
    ) : OverviewProjectListItem {
        override val contentType: String get() = "section-heading"
        override val position: CardSegmentPosition get() = CardSegmentPosition.SINGLE
        override val isLastInSection: Boolean get() = false
    }
}

internal fun flattenOverviewProjectSegments(
    sections: List<OverviewProjectUiSection>,
    keyPrefix: String = "",
): List<OverviewProjectListItem> = buildList {
    for (section in sections) {
        val header = if (keyPrefix.isEmpty()) section.header else section.header.copy(
            projectId = section.header.projectId,
        )
        val rows = if (header.collapsed) emptyList() else section.rows
        if (rows.isEmpty()) {
            val single = OverviewProjectListItem.Header(header, CardSegmentPosition.SINGLE, isLastInSection = true)
            add(if (keyPrefix.isEmpty()) single else single.withPrefix(keyPrefix))
            continue
        }
        val top = OverviewProjectListItem.Header(header, CardSegmentPosition.TOP, isLastInSection = false)
        add(if (keyPrefix.isEmpty()) top else top.withPrefix(keyPrefix))
        val lastIndex = rows.lastIndex
        rows.forEachIndexed { index, row ->
            val isFirst = index == 0
            val isLast = index == lastIndex
            val pos = if (isLast) CardSegmentPosition.BOTTOM else CardSegmentPosition.MIDDLE
            when (row) {
                is OverviewProjectUiRow.GroupHeading -> {
                    val gRow = if (keyPrefix.isEmpty()) row.row else row.row.copy(key = "$keyPrefix${row.row.key}")
                    add(OverviewProjectListItem.Group(gRow, pos, isFirstRow = isFirst, isLastInSection = isLast))
                }
                is OverviewProjectUiRow.RunCard -> add(
                    OverviewProjectListItem.Run(
                        row.model, pos, isFirstRow = isFirst, isLastInSection = isLast,
                        customKey = if (keyPrefix.isEmpty()) null else "$keyPrefix${row.model.key}",
                    ),
                )
            }
        }
    }
}

private fun OverviewProjectListItem.Header.withPrefix(prefix: String): OverviewProjectListItem.Header =
    copy(header = header.copy(projectId = header.projectId), keyOverride = "$prefix${header.key}")

internal fun buildAcknowledgedFailedSegments(
    projects: List<MonitorProject>,
    ackedRuns: Map<String, MonitorRun>,
    collapsedProjectIds: Set<String>,
    pendingByRunId: Map<String, PendingItem>,
    dataAsOf: String?,
    childCounts: Map<String, Int>,
    titles: SnapshotTitles,
    highlights: Map<String, RunHighlight>,
): List<OverviewProjectListItem> {
    if (ackedRuns.isEmpty()) return emptyList()
    val rows = buildProjectTree(projects, ackedRuns, collapsedProjectIds, titles = titles)
    if (rows.isEmpty()) return emptyList()
    val uiSections = projectOverviewSections(
        sections = groupProjectTreeSections(rows),
        pendingByRunId = pendingByRunId,
        dataAsOf = dataAsOf,
        childCounts = childCounts,
        titles = titles,
        highlights = highlights,
    )
    val flattened = flattenOverviewProjectSegments(uiSections, keyPrefix = "acked/")
    if (flattened.isEmpty()) return emptyList()
    return buildList(flattened.size + 1) {
        add(OverviewProjectListItem.SectionHeading("acked-failures-heading", "已读失败", ackedRuns.size))
        addAll(flattened)
    }
}
