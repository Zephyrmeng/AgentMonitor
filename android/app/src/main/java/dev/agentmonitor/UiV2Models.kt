package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.Duration
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale

@Immutable
internal data class PendingAttention(val item: PendingItem, val run: MonitorRun) {
    val entryKey = item.listKey()
}

private val waitingWorkStates = setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY)

internal fun MonitorSnapshot.hasUnpairedWaitingRuns(): Boolean {
    val pairedWaits = pendingItems.asSequence()
        .filter { it.workState in waitingWorkStates }
        .mapTo(mutableSetOf()) { Triple(it.runId, it.turnId, it.workState) }
    return runs.any {
        it.workState in waitingWorkStates && Triple(it.runId, it.turnId, it.workState) !in pairedWaits
    }
}

internal fun MonitorSnapshot.hasUnknownOrMissingRuns(): Boolean =
    summary.totalRuns > runs.size || runs.any { it.workState == WorkState.UNKNOWN } || hasUnpairedWaitingRuns()

internal fun MonitorRun.failureEntryKey() = "failed/$runId"

@Immutable
internal data class AttentionQueue(
    val approvals: List<PendingAttention>,
    val replies: List<PendingAttention>,
    val failures: List<MonitorRun>,
    val summaryPendingCount: Int,
    val summaryFailedCount: Int,
) {
    private val detailPendingCount = approvals.size + replies.size
    val pendingCount = maxOf(detailPendingCount, summaryPendingCount)
    val failedCount = maxOf(failures.size, summaryFailedCount)
    val totalCount = pendingCount.toLong() + failedCount
    val totalBadgeCount = totalCount
    val unresolvedCount = (pendingCount - detailPendingCount).toLong() + (failedCount - failures.size)
    val hasFailure = failedCount > 0
    val pendingByRunId by lazy {
        (approvals + replies).map { it.item }.groupBy { it.runId }.mapValues { (_, items) ->
            items.minBy { DisplayMapper.instant(it.waitingSince)!! }
        }
    }
    val badgeText = when {
        totalBadgeCount == 0L -> null
        totalBadgeCount > 99 -> "99+"
        else -> totalBadgeCount.toString()
    }
    val oldestWaitingSince = listOfNotNull(approvals.firstOrNull(), replies.firstOrNull())
        .minByOrNull { DisplayMapper.instant(it.item.waitingSince)!! }?.item?.waitingSince

    fun countsLabel(): String = when {
        totalBadgeCount == 0L -> "无待处理项或未读失败"
        !hasFailure -> "$pendingCount 项待处理"
        pendingCount == 0 -> "$failedCount 项失败"
        else -> "$pendingCount 项待处理，$failedCount 项失败"
    }
    fun accessibilitySummary(): String =
        if (pendingCount > 0 && hasFailure)
            "${countsLabel()}，共 $totalBadgeCount 项" else countsLabel()
}

internal fun buildAttentionQueue(snapshot: MonitorSnapshot?): AttentionQueue {
    val runs = snapshot?.runs.orEmpty().associateBy { it.runId }
    // SnapshotValidator resolves every pending reference. Different requests on one run stay distinct.
    val pending = DisplayMapper.pending(snapshot?.pendingItems.orEmpty()).map { PendingAttention(it, runs.getValue(it.runId)) }
    val approvals = pending.filter { it.item.workState == WorkState.APPROVAL_REQUESTED }
    val replies = pending.filter { it.item.workState == WorkState.AWAITING_REPLY }
    val failures = runs.values.filter { it.isUnreadFailed }
        .sortedWith(compareByDescending<MonitorRun> { DisplayMapper.instant(it.stateObservedAt) }.thenBy { it.runId })
    return AttentionQueue(approvals, replies, failures, snapshot?.summary?.pendingAttentionCount ?: 0,
        snapshot?.reportedUnreadFailureCount ?: 0)
}

@Immutable
internal data class OverviewConclusion(
    val headline: String,
    val detail: String,
    val attentionAction: String?,
    val qualification: String? = null,
)

internal fun overviewCounts(snapshot: MonitorSnapshot): MonitorSummary {
    val counts = effectiveSnapshotCounts(snapshot)
    return snapshot.summary.copy(
        pendingAttentionCount = counts.pending,
        failedCount = maxOf(snapshot.summary.failedCount, snapshot.runs.count { it.workState == WorkState.FAILED }),
        runningCount = counts.running,
        recentEndedCount = maxOf(snapshot.summary.recentEndedCount, RunFilter.ENDED.visibleRuns(snapshot).size),
    )
}

internal fun overviewConclusion(
    snapshot: MonitorSnapshot, queue: AttentionQueue, counts: MonitorSummary, link: LinkHealth,
): OverviewConclusion {
    val attention = queue.totalCount > 0
    val uncertain = snapshot.hasUnknownOrMissingRuns()
    if (link == LinkHealth.UNSYNCED) {
        if (!attention && counts.runningCount == 0) {
            val firstSync = snapshot.macLastSeenAt == null && snapshot.runs.isEmpty() && snapshot.summary.totalRuns == 0
            return OverviewConclusion("同步中", if (firstSync) "等待首次同步确认" else "保留上次快照，等待确认最新状态", null)
        }
        val headline = when {
            attention -> queue.countsLabel()
            counts.failedCount > 0 -> "${counts.failedCount} 项失败（均已读）"
            uncertain -> "尚无已确认的待处理或失败"
            else -> "暂未发现待处理或失败"
        }
        val detail = buildList {
            if (counts.runningCount > 0) add("${counts.runningCount} 项运行中")
            if (uncertain || queue.unresolvedCount > 0) add("部分状态未确认")
            add("等待确认最新状态")
        }.joinToString(" · ")
        return OverviewConclusion(headline, detail, if (attention) "查看关注" else null, qualification = "同步中")
    }
    val cached = link != LinkHealth.ONLINE
    val headline = when {
        attention -> queue.countsLabel()
        counts.failedCount > 0 -> "${counts.failedCount} 项失败（均已读）"
        uncertain -> "尚无已确认的待处理或失败"
        cached -> "无待处理或失败"
        else -> "当前无待处理或失败"
    }
    val detail = buildList {
        if (counts.runningCount > 0) add("${counts.runningCount} 项运行中")
        if (attention && !queue.hasFailure && queue.unresolvedCount == 0L && isEmpty()) {
            waitedDurationLabel(queue.oldestWaitingSince, snapshot.dataAsOf)?.let { add("最久$it") }
        }
        if (uncertain || queue.unresolvedCount > 0) add("部分状态未确认")
        if (isEmpty()) add(if (attention) "无运行中任务" else "全部空闲")
    }.joinToString(" · ")
    return OverviewConclusion(headline, detail, if (attention) "查看关注" else null,
        qualification = if (cached) "上次快照" else null)
}

internal fun compactObservedTime(
    isoTime: String?, today: LocalDate? = null, zoneId: ZoneId = ZoneId.systemDefault(),
) = DisplayMapper.displayMinutes(isoTime, zoneId, today ?: LocalDate.now(zoneId))

internal fun LinkHealth.overviewLabel(): String = when (this) {
    LinkHealth.RELAY_DISCONNECTED -> "中继已断开"
    LinkHealth.UNSYNCED -> "同步中"
    else -> DisplayMapper.health(this)
}

internal fun overviewHealthTime(
    snapshot: MonitorSnapshot?, today: LocalDate? = null, zoneId: ZoneId = ZoneId.systemDefault(),
): String = snapshot?.dataAsOf?.let { "更新 ${compactObservedTime(it, today, zoneId)}" }
    ?: "快照 ${compactObservedTime(snapshot?.generatedAt, today, zoneId)}"

internal fun showsCachedSnapshot(transport: TransportState, snapshot: MonitorSnapshot?): Boolean =
    snapshot != null && (transport == TransportState.DISCONNECTED ||
        snapshot.linkHealth == LinkHealth.COLLECTOR_STALE || snapshot.linkHealth == LinkHealth.RELAY_DISCONNECTED)

// A tap in the inbox identifies one request. A project/lineage link identifies only the run.
internal fun detailPendingItem(items: List<PendingItem>, runId: String, requestKey: String?): PendingItem? {
    val forRun = items.filter { it.runId == runId }
    return forRun.firstOrNull { it.listKey() == requestKey } ?: forRun.minByOrNull { DisplayMapper.instant(it.waitingSince)!! }
}

internal fun waitedDurationLabel(waitingSince: String?, dataAsOf: String?): String? {
    val start = DisplayMapper.instant(waitingSince) ?: return null
    val end = DisplayMapper.instant(dataAsOf) ?: return null
    if (end < start) return null
    val elapsed = Duration.between(start, end)
    return when {
        elapsed.toHours() > 0 -> "已等 ${elapsed.toHours()} 小时 ${elapsed.toMinutes() % 60} 分"
        elapsed.toMinutes() > 0 -> "已等 ${elapsed.toMinutes()} 分"
        else -> "已等 ${elapsed.seconds} 秒"
    }
}

internal fun attentionFailureLine(
    run: MonitorRun, today: LocalDate? = null, zoneId: ZoneId = ZoneId.systemDefault(),
): String {
    val time = compactObservedTime(run.stateObservedAt, today, zoneId)
    val reason = failureReasonLine(run, today, zoneId) ?: return "发生于 $time"
    return if (run.lastToolError?.turnId == run.turnId || (run.lastToolError == null && run.failureReason != null)) {
        "$reason · $time"
    } else "$time · $reason"
}

internal fun isSameTurnToolErrorNewer(run: MonitorRun, error: ToolError? = run.lastToolError): Boolean {
    if (error == null || error.turnId != run.turnId) return false
    val runAt = DisplayMapper.instant(run.stateObservedAt) ?: return false
    val errAt = DisplayMapper.instant(error.observedAt) ?: return false
    return errAt.isAfter(runAt)
}

internal fun failureReasonLine(
    run: MonitorRun, today: LocalDate? = null, zoneId: ZoneId = ZoneId.systemDefault(),
): String? {
    val error = run.lastToolError
    val explicitReason = run.failureReason?.takeIf { run.workState == WorkState.FAILED }
    if (explicitReason != null &&
        !isSameTurnToolErrorNewer(run, error) &&
        (explicitReason != FailureReason.TOOL_ERROR || error?.turnId != run.turnId)
    ) {
        return DisplayMapper.failureReason(explicitReason)
    }
    if (error != null) {
        val message = DisplayMapper.error(error.errorCode)
        val failed = run.workState == WorkState.FAILED
        if (error.turnId == run.turnId) return if (failed) message else "工具报错 · $message"
        val label = if (failed) "上回合" else error.labelForTurn(run.turnId)
        return "$label ${compactObservedTime(error.observedAt, today, zoneId)} · $message"
    }
    val reason = explicitReason ?: return null
    return DisplayMapper.failureReason(reason)
}

internal fun ToolError.labelForTurn(currentTurnId: String) =
    if (turnId == currentTurnId) "工具报错" else "上回合工具报错"

internal fun ToolError.observationLine(
    currentTurnId: String, today: LocalDate? = null, zoneId: ZoneId = ZoneId.systemDefault(),
) = "${labelForTurn(currentTurnId)} · ${DisplayMapper.error(errorCode)} · ${compactObservedTime(observedAt, today, zoneId)}"

@Immutable
internal sealed interface ProjectTreeRow {
    val key: String

    @Immutable
    data class ProjectHeader(
        val projectId: String, val totalCount: Int, val runningCount: Int, val attentionCount: Int,
        val failedCount: Int, val collapsed: Boolean, val title: String = DisplayMapper.alias(projectId),
        val brands: List<WidgetAgentBrand> = emptyList(),
    ) : ProjectTreeRow {
        override val key = "project/$projectId"
    }

    @Immutable
    data class GroupHeader(
        override val key: String, val label: String, val ancestorGuides: List<Boolean> = emptyList(),
    ) : ProjectTreeRow {
        val depth: Int get() = ancestorGuides.size
    }

    @Immutable
    data class RunItem(
        val run: MonitorRun, val isLastChild: Boolean, val ancestorGuides: List<Boolean>,
    ) : ProjectTreeRow {
        val title: String get() = runPrimaryTitle(run)
        val depth: Int get() = ancestorGuides.size
        override val key = "run/${run.runId}"
    }
}

private val activeProjectBrandStates = setOf(
    WorkState.APPROVAL_REQUESTED,
    WorkState.AWAITING_REPLY,
    WorkState.FAILED,
    WorkState.RUNNING,
)

private fun projectBrandStateRank(state: WorkState): Int = when (state) {
    WorkState.APPROVAL_REQUESTED -> 0
    WorkState.AWAITING_REPLY -> 1
    WorkState.FAILED -> 2
    WorkState.RUNNING -> 3
    else -> 4
}

internal fun resolveProjectBrands(members: List<MonitorRun>): List<WidgetAgentBrand> {
    if (members.isEmpty()) return emptyList()
    val active = members.filter { it.workState in activeProjectBrandStates && !it.isAcknowledgedFailed }
    val candidates = if (active.isNotEmpty()) active else members
    val ordered = candidates.sortedWith(
        compareBy<MonitorRun> { if (it.isAcknowledgedFailed) 4 else projectBrandStateRank(it.workState) }
            .thenByDescending { DisplayMapper.instant(it.stateObservedAt) ?: Instant.MIN }
            .thenBy { WidgetAgentBrand.from(it.source).ordinal }
            .thenBy { it.runId },
    ).map { WidgetAgentBrand.from(it.source) }.distinct()
    val (known, unknown) = ordered.partition { it != WidgetAgentBrand.UNKNOWN }
    return if (known.isEmpty()) unknown else known + unknown
}

private data class DisplayProject(
    val projectId: String,
    val title: String,
    val tasks: List<TaskGroup>,
    val independentSessions: List<SessionGroup>,
)

private fun expandDisplayProjects(
    projects: List<MonitorProject>,
    runs: Map<String, MonitorRun>,
    titles: SnapshotTitles,
): List<DisplayProject> = buildList {
    for (project in projects) {
        if (project.projectId != UNMAPPED_PROJECT) {
            add(DisplayProject(project.projectId, titles.header(project), project.tasks, project.independentSessions))
            continue
        }
        val bucketNameByKey = linkedMapOf<String?, String>()
        val runBucket = mutableMapOf<String, String?>()
        val allIds = project.tasks.flatMap { it.runIds } + project.independentSessions.flatMap { it.runIds }
        for (runId in allIds) {
            val run = runs[runId] ?: continue
            val name = titles.unmappedProjectName(run) ?: effectiveUnmappedProjectName(run, runs)
            val key = name?.let(::visualTitleKey)?.takeIf { it.isNotEmpty() }
            runBucket[runId] = key
            if (key !in bucketNameByKey) bucketNameByKey[key] = name ?: "未映射项目"
        }
        if (bucketNameByKey.isEmpty()) {
            add(DisplayProject(project.projectId, titles.header(project), project.tasks, project.independentSessions))
            continue
        }
        for ((bucketKey, label) in bucketNameByKey) {
            val displayId = if (bucketKey == null) UNMAPPED_PROJECT else "$UNMAPPED_PROJECT/name/$bucketKey"
            val tasks = project.tasks.mapNotNull { task ->
                task.runIds.filter { runBucket[it] == bucketKey && it in runBucket }
                    .takeIf { it.isNotEmpty() }?.let { task.copy(runIds = it) }
            }
            val sessions = project.independentSessions.mapNotNull { session ->
                session.runIds.filter { runBucket[it] == bucketKey && it in runBucket }
                    .takeIf { it.isNotEmpty() }?.let { session.copy(runIds = it) }
            }
            add(DisplayProject(displayId, label, tasks, sessions))
        }
    }
}

internal fun projectUrgencyTier(members: Collection<MonitorRun>): Int = when {
    members.any {
        it.workState == WorkState.APPROVAL_REQUESTED ||
            it.workState == WorkState.AWAITING_REPLY ||
            it.isUnreadFailed
    } -> 0
    members.any { it.workState == WorkState.RUNNING } -> 1
    else -> 2
}

internal fun projectLatestObservedInstant(members: Collection<MonitorRun>): Instant =
    members.maxOfOrNull { DisplayMapper.instant(it.stateObservedAt) ?: Instant.MIN } ?: Instant.MIN

private data class PreparedDisplayProject(
    val project: DisplayProject,
    val groups: List<Pair<ProjectTreeRow.GroupHeader, List<MonitorRun>>>,
    val members: List<MonitorRun>,
)

internal fun buildProjectTree(
    projects: List<MonitorProject>, runs: Map<String, MonitorRun>, collapsedProjectIds: Set<String>,
    readingOrder: Map<String, Int>? = null,
    titles: SnapshotTitles = SnapshotTitles(runs.values, projects),
): List<ProjectTreeRow> = buildList {
    // Rebuild headings and branch guides around retained runs, including a run that changed groups.
    val preparedProjects = expandDisplayProjects(projects, runs, titles).mapNotNull { project ->
        val groups = buildList {
            fun group(key: String, label: String, ids: List<String>) {
                val members = ids.mapNotNull(runs::get)
                if (members.isNotEmpty()) add(ProjectTreeRow.GroupHeader("group/${project.projectId}/$key", label) to members)
            }
            for (task in project.tasks) group("task/${task.taskId}", taskGroupLabel(task), task.runIds)
            val sessionRunIds = project.independentSessions.flatMap { it.runIds }
            if (sessionRunIds.isNotEmpty()) group("sessions", sessionGroupLabel(), sessionRunIds)
        }
        if (groups.isEmpty()) null else PreparedDisplayProject(project, groups, groups.flatMap { it.second })
    }
    val orderedProjects = if (readingOrder != null) {
        preparedProjects.sortedBy { readingOrder["project/${it.project.projectId}"] ?: Int.MAX_VALUE }
    } else {
        preparedProjects.sortedWith(
            compareBy<PreparedDisplayProject> { projectUrgencyTier(it.members) }
                .thenByDescending { projectLatestObservedInstant(it.members) }
                .thenBy { visualTitleKey(it.project.title).lowercase(Locale.ROOT) }
                .thenBy { it.project.projectId },
        )
    }
    for ((project, groups, members) in orderedProjects) {
        val collapsed = project.projectId in collapsedProjectIds
        val presented = readingOrder?.let { order ->
            members.filter { "run/${it.runId}" in order }.sortedBy { order.getValue("run/${it.runId}") }
        } ?: members
        val keepCollapsedHeader = collapsed && readingOrder?.containsKey("project/${project.projectId}") == true
        if (presented.isEmpty() && !keepCollapsedHeader) continue
        add(ProjectTreeRow.ProjectHeader(
            project.projectId, members.size, members.count { it.workState == WorkState.RUNNING },
            members.count { it.workState == WorkState.APPROVAL_REQUESTED || it.workState == WorkState.AWAITING_REPLY },
            members.count { it.isUnreadFailed }, collapsed, project.title,
            brands = resolveProjectBrands(members),
        ))
        if (!collapsed) {
            val headerByRun = groups.flatMap { (header, group) -> group.map { it.runId to header } }.toMap()
            val tree = buildList {
                if (readingOrder == null) appendRunTree(presented) else appendAnchoredRuns(presented)
            }
            val emittedHeaders = mutableSetOf<String>()
            var activeGroup: String? = null
            var activeHeaderDepth = -1
            var activeHeaderGuides: List<Boolean>? = null
            for (row in tree) {
                val header = headerByRun.getValue(row.run.runId)
                val needsHeader = header.key != activeGroup ||
                    row.depth < activeHeaderDepth ||
                    (row.depth == activeHeaderDepth && row.ancestorGuides != activeHeaderGuides)
                if (needsHeader) {
                    // A cross-group branch keeps its own task/session label and follows its observed parent.
                    val key = if (emittedHeaders.add(header.key)) header.key else "${header.key}/before/${row.run.runId}"
                    add(header.copy(key = key, ancestorGuides = row.ancestorGuides))
                    activeGroup = header.key
                    activeHeaderDepth = row.depth
                    activeHeaderGuides = row.ancestorGuides
                }
                add(row)
            }
        }
    }
}

private fun MutableList<ProjectTreeRow.RunItem>.appendAnchoredRuns(ordered: List<MonitorRun>) {
    val effectiveParent = IntArray(ordered.size)
    val lastChild = IntArray(ordered.size) { -1 }
    val openById = mutableMapOf<String, Int>()
    var tip = -1
    for ((index, run) in ordered.withIndex()) {
        // Only ancestors on the preceding row's path still have a contiguous subtree.
        val parent = openById[run.parentRunId] ?: -1
        while (tip != parent) {
            openById.remove(ordered[tip].runId)
            tip = effectiveParent[tip]
        }
        effectiveParent[index] = parent
        if (parent >= 0) lastChild[parent] = index
        openById[run.runId] = index
        tip = index
    }
    val firstRow = size
    for ((index, run) in ordered.withIndex()) {
        val parent = effectiveParent[index]
        val guides = if (parent < 0) emptyList() else {
            val row = this[firstRow + parent]
            row.ancestorGuides + !row.isLastChild
        }
        add(ProjectTreeRow.RunItem(run, parent < 0 || lastChild[parent] == index, guides))
    }
}

private fun MutableList<ProjectTreeRow.RunItem>.appendRunTree(group: List<MonitorRun>) {
    val byId = group.associateBy { it.runId }
    val children = group.groupBy { it.parentRunId }
    val visited = mutableSetOf<String>()
    val stack = ArrayDeque<ProjectTreeRow.RunItem>()

    fun appendBranch(root: MonitorRun) {
        stack.addLast(ProjectTreeRow.RunItem(root, isLastChild = true, ancestorGuides = emptyList()))
        while (stack.isNotEmpty()) {
            val row = stack.removeLast()
            if (!visited.add(row.run.runId)) continue
            add(row)
            val branch = children[row.run.runId].orEmpty().filter { it.runId !in visited }
            if (branch.isEmpty()) continue
            val guides = row.ancestorGuides + !row.isLastChild
            for (index in branch.indices.reversed()) {
                stack.addLast(ProjectTreeRow.RunItem(branch[index], index == branch.lastIndex, guides))
            }
        }
    }
    for (run in group) if (run.parentRunId !in byId) appendBranch(run)
    // A cycle has no root. Keep each remaining instance visible exactly once.
    for (run in group) {
        if (run.runId in visited) continue
        // The first unvisited member might be a descendant of a cycle.
        val path = mutableSetOf<String>()
        var root = run
        while (path.add(root.runId)) root = byId.getValue(requireNotNull(root.parentRunId))
        appendBranch(root)
    }
}
