package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.text.Normalizer

internal const val UNMAPPED_PROJECT = "project-unmapped"
private const val TITLE_SEPARATOR = " · "

internal fun effectiveUnmappedProjectName(run: MonitorRun, runsById: Map<String, MonitorRun>): String? {
    var current: MonitorRun? = run
    val visited = mutableSetOf<String>()
    while (current != null && current.projectId == UNMAPPED_PROJECT && visited.add(current.runId)) {
        current.projectName?.takeIf { it.isNotBlank() }?.let { return it }
        current = current.parentRunId?.let(runsById::get)
    }
    return null
}

private fun joinTitleParts(parts: List<String>): String =
    parts.flatMap { it.split(TITLE_SEPARATOR) }.distinctBy(::visualTitleKey).joinToString(TITLE_SEPARATOR)

internal fun projectHeaderTitle(project: MonitorProject, runs: List<MonitorRun>): String {
    if (project.projectId == UNMAPPED_PROJECT) return "未映射项目"
    return project.projectName ?: runs.asSequence().filter { it.projectId == project.projectId }
        .mapNotNull { it.projectName }.filter { it.isNotBlank() }.distinct().singleOrNull()
        ?: DisplayMapper.alias(project.projectId)
}

internal fun runProjectTitle(run: MonitorRun, projects: List<MonitorProject>): String =
    runProjectTitle(run) { id -> projects.firstOrNull { it.projectId == id } }

private inline fun runProjectTitle(run: MonitorRun, projectById: (String) -> MonitorProject?): String {
    run.projectName?.let { return it }
    if (run.projectId == UNMAPPED_PROJECT) return "未映射项目"
    projectById(run.projectId)?.projectName?.let { return it }
    return DisplayMapper.alias(run.projectId)
}

// Only the comparison key is normalized. Keep protocol text intact for display.
internal fun visualTitleKey(title: String): String = buildString {
    var space = false
    Normalizer.normalize(title, Normalizer.Form.NFC).codePoints().forEach { cp ->
        when {
            Character.getType(cp) == Character.FORMAT.toInt() -> Unit
            Character.isWhitespace(cp) || Character.isSpaceChar(cp) -> space = isNotEmpty()
            else -> {
                if (space) append(' ')
                appendCodePoint(cp)
                space = false
            }
        }
    }
}

internal fun taskGroupLabel(task: TaskGroup): String =
    task.taskTitle?.let { "确认任务 · $it" } ?: "确认任务 ${DisplayMapper.alias(task.taskId)}"

internal fun sessionGroupLabel(): String = "独立会话"

internal fun runPrimaryTitle(run: MonitorRun): String =
    run.runTitle ?: run.taskTitle ?: DisplayMapper.alias(run.runId)

internal fun eventRunTitle(event: MonitorEvent, snapshot: MonitorSnapshot?): String {
    val payload = event.payload as? RunPayload ?: return DisplayMapper.alias(null)
    return snapshot?.runs?.firstOrNull { it.runId == payload.runId }?.let(::runPrimaryTitle)
        ?: payload.runTitle ?: payload.taskTitle ?: DisplayMapper.alias(payload.runId)
}

// Resolve against the whole snapshot so filtering or scrolling does not rename a visible row.
@Immutable
internal class SnapshotTitles(runs: Collection<MonitorRun>, projects: List<MonitorProject>) {
    private val runsById = runs.associateBy { it.runId }
    private val runsByProject = runs.groupBy { it.projectId }
    fun header(project: MonitorProject): String =
        projectHeaderTitle(project, runsByProject[project.projectId].orEmpty())

    private val projectsById = projects.associateBy { it.projectId }
    fun unmappedProjectName(run: MonitorRun): String? = effectiveUnmappedProjectName(run, runsById)
    fun projectFor(run: MonitorRun): String =
        (if (run.projectId == UNMAPPED_PROJECT) unmappedProjectName(run) else null)
            ?: runProjectTitle(run, projectsById::get)

    private val sameTitles = runs.distinctBy { it.runId }.groupBy { visualTitleKey(runPrimaryTitle(it)) }
        .values.filter { it.size > 1 }
    private val tagParts = resolveRunTags(sameTitles, ::projectFor, ::overviewProjectKey)
    private val projectHeaders by lazy { projectsById.mapValues { (_, project) -> header(project) } }
    private fun overviewProjectKey(run: MonitorRun): String = if (run.projectId == UNMAPPED_PROJECT) {
        unmappedProjectName(run)?.let(::visualTitleKey)?.takeIf { it.isNotEmpty() }
            ?.let { "$UNMAPPED_PROJECT/name/$it" } ?: UNMAPPED_PROJECT
    } else {
        run.projectId
    }
    private fun overviewHeaderFor(run: MonitorRun): String = if (run.projectId == UNMAPPED_PROJECT) {
        unmappedProjectName(run) ?: "未映射项目"
    } else {
        projectHeaders[run.projectId].orEmpty()
    }

    val tags by lazy {
        buildMap {
            for (group in sameTitles) {
                val labels = group.associateWith { run -> joinTitleParts(tagParts.getValue(run.runId).map { it.text }) }
                val keys = labels.values.map(::visualTitleKey).toSet()
                val resolved = if (keys.size == group.size && "" !in keys) labels else shortRunTags(group)
                for ((run, text) in resolved) put(run.runId, text)
            }
        }
    }

    private fun attentionText(run: MonitorRun): String = joinTitleParts(
        listOf(projectFor(run), DisplayMapper.source(run.source)) + tagParts[run.runId].orEmpty().map { it.text }
    )

    private val attentionLabels by lazy { resolveSurfaceLabels(::attentionText) }
    fun attentionSubtitle(run: MonitorRun): String = attentionLabels[run.runId] ?: attentionText(run)

    private fun overviewText(run: MonitorRun): String {
        val source = visualTitleKey(DisplayMapper.source(run.source))
        val header = visualTitleKey(overviewHeaderFor(run))
        val parts = tagParts.getValue(run.runId).filterNot {
            val key = visualTitleKey(it.text)
            key == source || (it.canUseProjectHeader && key == header)
        }
        return joinTitleParts(parts.map { it.text })
    }

    private val overviewLabels by lazy {
        resolveSurfaceLabels(::overviewText) { run ->
            listOf(visualTitleKey(overviewHeaderFor(run)), DisplayMapper.source(run.source))
        }
    }
    fun overviewDisambiguation(run: MonitorRun): String? = overviewLabels[run.runId]?.ifEmpty { null }

    private fun resolveSurfaceLabels(
        label: (MonitorRun) -> String,
        context: (MonitorRun) -> List<String> = { emptyList() },
    ): Map<String, String> = buildMap {
        for (group in sameTitles) {
            val labels = group.associateWith(label)
            for ((run, text) in labels) put(run.runId, text)
            val collisions = group.groupBy { context(it) + visualTitleKey(labels.getValue(it)) }
                .values.filter { it.size > 1 }.flatten()
            if (collisions.isEmpty()) continue

            val ids = shortRunTags(group)
            // A natural label may already contain a segment such as "#one".
            val used = labels.values.flatMap { visualTitleKey(it).split(TITLE_SEPARATOR) }.toMutableSet()
            for (run in collisions.sortedBy { it.runId }) {
                val id = ids.getValue(run)
                var suffix = id
                var ordinal = 2
                while (!used.add(suffix)) suffix = "$id-${ordinal++}"
                val text = labels.getValue(run)
                put(run.runId, if (text.isEmpty()) suffix else text + TITLE_SEPARATOR + suffix)
            }
        }
    }

    // Use short tags for the whole collision group when space is limited.
    val compactTags by lazy {
        buildMap {
            for (group in sameTitles) {
                val short = if (group.any { tags.getValue(it.runId).length > 8 }) shortRunTags(group) else null
                for (run in group) put(run.runId, short?.get(run) ?: tags.getValue(run.runId))
            }
        }
    }
}

internal fun disambiguateRuns(runs: Collection<MonitorRun>, projects: List<MonitorProject>): Map<String, String> =
    SnapshotTitles(runs, projects).tags

private data class TagPart(val text: String, val canUseProjectHeader: Boolean = false)

private fun resolveRunTags(
    groups: List<List<MonitorRun>>,
    projectLabel: (MonitorRun) -> String,
    projectKey: (MonitorRun) -> String = { it.projectId },
): Map<String, List<TagPart>> =
    buildMap {
        for (group in groups) {
            val firstKey = projectKey(group.first())
            val singleProject = firstKey != UNMAPPED_PROJECT && group.all { projectKey(it) == firstKey }
            val dimensions = listOf<(MonitorRun) -> TagPart>(
                { TagPart(projectLabel(it), canUseProjectHeader = singleProject) },
                { TagPart(DisplayMapper.source(it.source)) }, { TagPart(DisplayMapper.alias(it.worktreeId)) },
            )
            val labels = group.associateWith { mutableListOf<TagPart>() }
            var tied = listOf(group)
            for (dimension in dimensions) {
                tied = tied.flatMap { members ->
                    val parts = members.groupBy(dimension)
                    if (parts.size > 1) {
                        for ((label, part) in parts) part.forEach { labels.getValue(it).add(label) }
                    }
                    parts.values.filter { it.size > 1 }
                }
            }
            for (members in tied) {
                for ((run, tag) in shortRunTags(members)) labels.getValue(run).add(TagPart(tag))
            }
            for ((run, parts) in labels) put(run.runId, parts)
        }
    }

private fun shortRunTags(group: List<MonitorRun>): Map<MonitorRun, String> {
    val tags = shortRunIdTags(group.map { it.runId })
    return group.associateWith { tags.getValue(it.runId) }
}

internal fun shortRunIdTags(ids: Collection<String>): Map<String, String> {
    val tails = ids.associateWith { id ->
        val suffix = id.substringAfterLast('-').ifEmpty { id }
        "#" + suffix.takeLast(6)
    }
    if (tails.values.toSet().size == ids.size) return tails
    val hashes = ids.associateWith { "#" + it.hashCode().toUInt().toString(36) }
    if (hashes.values.toSet().size == ids.size) return hashes
    return ids.sorted().mapIndexed { index, id -> id to "#${(index + 1).toString(36)}" }.toMap()
}
