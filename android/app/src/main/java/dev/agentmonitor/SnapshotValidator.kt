package dev.agentmonitor

import java.time.Instant
import java.time.LocalDateTime
import java.time.ZoneOffset
import java.time.format.DateTimeParseException

internal object SnapshotValidator {
    val id = Regex("[A-Za-z0-9][A-Za-z0-9._:-]{0,95}")
    private val utc = Regex("""[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?Z""")
    private val waits = setOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY)

    fun instant(value: String?): Instant? {
        if (value == null || !utc.matches(value) || value.startsWith("0000")) return null
        return try {
            // ISO_LOCAL_DATE_TIME is strict, including day of month, hour 24 and second 60.
            LocalDateTime.parse(value.dropLast(1)).toInstant(ZoneOffset.UTC)
        } catch (_: DateTimeParseException) {
            null
        }
    }

    fun time(value: String) = require(instant(value) != null)
    fun ids(vararg values: String?) = require(values.all { it == null || id.matches(it) })
    private fun requireId(value: String?) = require(value == null || id.matches(value))
    private fun requireNonNegative(counts: CoverageCounts) =
        require(counts.supported >= 0 && counts.unsupported >= 0 && counts.unknown >= 0)

    private fun displayText(value: String?, maxCodePoints: Int) {
        if (value == null) return
        require(value.codePointCount(0, value.length) in 1..maxCodePoints)
        fun edgeSpace(cp: Int) = Character.isWhitespace(cp) || Character.isSpaceChar(cp) || cp == 0xFEFF
        require(!edgeSpace(value.codePointAt(0)) && !edgeSpace(value.codePointBefore(value.length)))
        require(value.codePoints().noneMatch { cp ->
            Character.isISOControl(cp) || cp == 0x2028 || cp == 0x2029 || cp in 0xD800..0xDFFF
        })
    }

    private fun runTitles(projectName: String?, taskTitle: String?, runTitle: String?, confirmed: Boolean) {
        require(confirmed || taskTitle == null)
        displayText(projectName, 64)
        displayText(taskTitle, 80)
        displayText(runTitle, 80)
    }

    fun validate(s: MonitorSnapshot) {
        require(s.protocolVersion == 1 && s.readOnly && s.snapshotVersion >= 1 && s.cursorSeq >= 0)
        requireId(s.authorityId)
        time(s.generatedAt)
        s.macLastSeenAt?.let(::time)
        s.dataAsOf?.let(::time)
        with(s.summary) {
            require(
                pendingAttentionCount >= 0 && runningCount >= 0 && failedCount >= 0 &&
                    recentEndedCount >= 0 && totalRuns >= 0,
            )
        }
        requireNonNegative(s.capabilitiesSummary.approvalWait)
        requireNonNegative(s.capabilitiesSummary.parentRelation)
        val runs = HashMap<String, MonitorRun>(s.runs.size * 2)
        for (r in s.runs) {
            require(runs.put(r.runId, r) == null)
            requireId(r.projectId)
            requireId(r.worktreeId)
            requireId(r.taskId)
            requireId(r.runId)
            requireId(r.parentRunId)
            requireId(r.sessionId)
            requireId(r.turnId)
            require(r.taskIdConfirmed == (r.taskId != null))
            runTitles(r.projectName, r.taskTitle, r.runTitle, r.taskIdConfirmed)
            time(r.stateObservedAt)
            r.lastToolError?.let {
                requireId(it.eventId)
                requireId(it.turnId)
                time(it.observedAt)
            }
        }
        val projects = HashSet<String>(s.projects.size * 2)
        val groupedRuns = HashSet<String>(s.runs.size * 2)
        for (project in s.projects) {
            requireId(project.projectId)
            displayText(project.projectName, 64)
            require(projects.add(project.projectId))
            val tasks = HashSet<String>(project.tasks.size * 2)
            for (task in project.tasks) {
                requireId(task.taskId)
                displayText(task.taskTitle, 80)
                require(tasks.add(task.taskId))
                for (id in task.runIds) {
                    val run = requireNotNull(runs[id])
                    require(groupedRuns.add(id) && run.projectId == project.projectId)
                    require(run.taskIdConfirmed && run.taskId == task.taskId)
                }
            }
            val sessions = HashSet<String>(project.independentSessions.size * 2)
            for (session in project.independentSessions) {
                requireId(session.sessionId)
                require(sessions.add(session.sessionId))
                for (id in session.runIds) {
                    val run = requireNotNull(runs[id])
                    require(groupedRuns.add(id) && run.projectId == project.projectId)
                    require(!run.taskIdConfirmed && run.taskId == null && run.sessionId == session.sessionId)
                }
            }
        }
        require(groupedRuns == runs.keys)
        val keys = HashSet<String>(s.pendingItems.size * 2)
        for (p in s.pendingItems) {
            requireId(p.projectId)
            requireId(p.runId)
            requireId(p.sessionId)
            requireId(p.turnId)
            requireId(p.requestId)
            val run = requireNotNull(runs[p.runId])
            require(p.projectId == run.projectId && p.sessionId == run.sessionId)
            require(p.workState in waits && keys.add(p.listKey()))
            time(p.waitingSince)
        }
    }

    fun validate(e: MonitorEvent) {
        require(e.protocolVersion == 1 && e.seq >= 1)
        requireId(e.eventId)
        requireId(e.producerId)
        requireId(e.producerEpoch)
        time(e.observedAt)
        when (val p = e.payload) {
            is HeartbeatPayload -> require(e.eventType == EventType.HEARTBEAT && p.status == "alive")
            is RunPayload -> {
                require(e.eventType != EventType.HEARTBEAT)
                requireId(p.projectId)
                requireId(p.worktreeId)
                requireId(p.taskId)
                requireId(p.runId)
                requireId(p.parentRunId)
                requireId(p.sessionId)
                requireId(p.turnId)
                requireId(p.requestId)
                require(p.taskIdConfirmed == (p.taskId != null))
                runTitles(p.projectName, p.taskTitle, p.runTitle, p.taskIdConfirmed)
                require((p.errorCode != null) == (e.eventType == EventType.TOOL_FAILED))
                require(p.waitState == null || (p.waitState in waits && e.eventType == EventType.ACTIVITY_CONFIRMED))
            }
        }
    }
}

// Slash is outside the ID alphabet. An empty component denotes only a null request.
internal fun PendingItem.listKey() =
    "pending/$runId/$sessionId/$turnId/${requestId.orEmpty()}/${workState.name}"
