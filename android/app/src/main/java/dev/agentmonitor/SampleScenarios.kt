package dev.agentmonitor

import java.time.Instant
import java.time.temporal.ChronoUnit

data class SampleBundle(
    val scenario: SampleScenario,
    val received: ReceivedSnapshot,
    val transport: TransportState,
    val timeline: List<TimelineEntry>,
)

object SampleScenarios {
    private const val monitorProject = "proj-agent-monitor"
    private const val opsProject = "proj-ops-check"
    private const val uiTask = "task-ui-soft-glass"

    fun build(scenario: SampleScenario): SampleBundle? {
        if (scenario == SampleScenario.NONE) return null
        val generated = Instant.now().truncatedTo(ChronoUnit.SECONDS)
        val stale = scenario == SampleScenario.STALE_OFFLINE
        val asOf = if (stale) generated.minusSeconds(25 * 60L) else generated

        fun run(
            name: String, source: Source, state: WorkState, secondsAgo: Long,
            title: String?, taskId: String? = null, parent: String? = null, session: String = name,
        ): MonitorRun {
            val observed = asOf.minusSeconds(secondsAgo)
            val turn = "turn-$name"
            val error = if (state == WorkState.FAILED) {
                ToolError("error-$name", observed.minusSeconds(2).toString(), turn, ToolErrorCode.TIMEOUT)
            } else null
            return MonitorRun(
                source = source, projectId = if (taskId == null) opsProject else monitorProject,
                worktreeId = if (taskId == null) null else "wt-ui", taskId = taskId,
                taskIdConfirmed = taskId != null, runId = "run-$name", parentRunId = parent,
                sessionId = "session-$session", turnId = turn, workState = state,
                capabilities = Capabilities(
                    approvalWait = if (state == WorkState.APPROVAL_REQUESTED) Coverage.SUPPORTED else Coverage.UNKNOWN,
                    parentRelation = if (taskId == null) Coverage.UNKNOWN else Coverage.SUPPORTED,
                ),
                lastToolError = error, stateObservedAt = observed.toString(),
                projectName = if (taskId == null) "发布前巡检" else "AgentMonitor",
                taskTitle = if (taskId == uiTask) "柔光玻璃与状态监控优化" else null,
                runTitle = title,
            )
        }

        val main = run("ag-main", Source.ANTIGRAVITY, WorkState.RUNNING, 12, "主控编排与接口契约核对", taskId = uiTask)
        val child = run("codex-ui", Source.CODEX_CLI, WorkState.APPROVAL_REQUESTED, 20, "核验首页主结论与暗色对比度", uiTask, main.runId)
        val runs = buildList {
            add(main)
            add(if (scenario == SampleScenario.RUNNING_ONLY) child.copy(workState = WorkState.RUNNING) else child)
            if (scenario == SampleScenario.RUNNING_AND_PENDING) {
                add(run("ops-reply", Source.CODEX_DESKTOP, WorkState.AWAITING_REPLY, 40, "确认预发环境配置变更范围"))
                add(run("ops-turn", Source.CODEX_CLI, WorkState.TURN_ENDED, 180, "核验发布前回归测试基线", session = "ops-history"))
            }
            if (scenario != SampleScenario.RUNNING_ONLY) {
                add(run("ops-check", Source.CODEX_CLI, WorkState.FAILED, 60, "核验发布前回归测试基线"))
            }
            if (scenario == SampleScenario.RUNNING_AND_PENDING) {
                add(run("ops-done", Source.CODEX_CLI, WorkState.COMPLETED, 90, "归档构建产物与校验清单", session = "ops-history"))
            }
        }
        val pending = runs.filter {
            it.workState == WorkState.APPROVAL_REQUESTED || it.workState == WorkState.AWAITING_REPLY
        }.map {
            PendingItem(it.projectId, it.runId, it.sessionId, it.turnId, requestId(it), it.workState, it.stateObservedAt)
        }
        val projects = runs.groupBy { it.projectId }.map { (project, members) ->
            val (assigned, independent) = members.partition { it.taskIdConfirmed }
            MonitorProject(
                projectId = project, projectName = members.first().projectName,
                tasks = assigned.groupBy { requireNotNull(it.taskId) }.map { (id, group) ->
                    TaskGroup(id, group.map { it.runId }, group.first().taskTitle)
                },
                independentSessions = independent.groupBy { it.sessionId }.map { (id, group) ->
                    SessionGroup(id, group.map { it.runId })
                },
            )
        }
        val timeline = timeline(runs)
        val snapshot = MonitorSnapshot(
            protocolVersion = 1, readOnly = true, snapshotVersion = 1, authorityId = "sample-preview",
            generatedAt = generated.toString(), macLastSeenAt = asOf.toString(), dataAsOf = asOf.toString(),
            cursorSeq = timeline.last().cursorSeq, linkHealth = if (stale) LinkHealth.COLLECTOR_STALE else LinkHealth.ONLINE,
            summary = MonitorSummary(
                pendingAttentionCount = pending.size, runningCount = runs.count { it.workState == WorkState.RUNNING },
                failedCount = runs.count { it.workState == WorkState.FAILED },
                // All sample runs are within V1's 24h window. Its terminal category includes explicit failures.
                recentEndedCount = runs.count { it.workState in recentTerminalStates }, totalRuns = runs.size,
            ),
            pendingItems = pending, projects = projects, runs = runs,
            capabilitiesSummary = CapabilitiesSummary(
                coverageCounts(runs.map { it.capabilities.approvalWait }),
                coverageCounts(runs.map { it.capabilities.parentRelation }),
            ),
            usageSummary = sampleUsageSummary(asOf),
        )
        return SampleBundle(
            scenario, ReceivedSnapshot(snapshot, generated),
            if (stale) TransportState.DISCONNECTED else TransportState.CONNECTED, timeline,
        )
    }

    private fun sampleUsageSummary(asOf: Instant): UsageSummary {
        val reset5h = asOf.plusSeconds(3 * 3600L).toString()
        val reset7d = asOf.plusSeconds(4 * 24 * 3600L).toString()
        return UsageSummary(
            capturedAt = asOf.toString(),
            sources = listOf(
                UsageSourceSummary(
                    source = Source.ANTIGRAVITY,
                    quotaKind = "multi_bucket",
                    quotaState = "fresh",
                    sourceUpdatedAt = asOf.toString(),
                    todayTotalTokens = 850_000L,
                    todayInputTokens = 260_000L,
                    todayCachedInputTokens = 510_000L,
                    todayOutputTokens = 80_000L,
                    buckets = listOf(
                        UsageBucket("gemini_7d", "Gemini · 7d", "7d", isPrimaryBucket = true, usedPct = 6.0, resetAt = reset7d),
                        UsageBucket("gemini_5h", "Gemini · 5h", "5h", isPrimaryBucket = true, usedPct = 15.0, resetAt = reset5h),
                        UsageBucket("claude_gpt_7d", "Claude/GPT · 7d", "7d", isPrimaryBucket = false, usedPct = 45.0, resetAt = reset7d),
                        UsageBucket("claude_gpt_5h", "Claude/GPT · 5h", "5h", isPrimaryBucket = false, usedPct = 70.0, resetAt = reset5h),
                    ),
                ),
                UsageSourceSummary(
                    source = Source.CODEX_CLI,
                    window5hUsedPct = 42.0,
                    window5hResetAt = reset5h,
                    window7dUsedPct = 26.0,
                    window7dResetAt = reset7d,
                    todayTotalTokens = 1_240_000L,
                    todayInputTokens = 310_000L,
                    todayCachedInputTokens = 840_000L,
                    todayOutputTokens = 90_000L,
                    quotaKind = "rolling_windows",
                    quotaState = "fresh",
                    sourceUpdatedAt = asOf.toString(),
                    planLabel = "Plus",
                    creditsRemaining = 120.0,
                    creditsUnit = "Credits",
                ),
                UsageSourceSummary(
                    source = Source.CLAUDE_CODE,
                    window5hUsedPct = 63.0,
                    window5hResetAt = reset5h,
                    window7dUsedPct = 82.0,
                    window7dResetAt = reset7d,
                    todayTotalTokens = 310_000L,
                    todayInputTokens = 96_000L,
                    todayCachedInputTokens = 182_000L,
                    todayOutputTokens = 32_000L,
                    quotaKind = "rolling_windows",
                    quotaState = "fresh",
                    sourceUpdatedAt = asOf.toString(),
                ),
                UsageSourceSummary(
                    source = Source.WORKBUDDY,
                    quotaKind = "local_usage_only",
                    quotaState = "fresh",
                    sourceUpdatedAt = asOf.toString(),
                    todayUsedCredits = 12.5,
                    creditsUnit = "Credits",
                ),
            ),
        )
    }

    private val recentTerminalStates = setOf(WorkState.TURN_ENDED, WorkState.COMPLETED, WorkState.FAILED, WorkState.CANCELLED)

    private fun coverageCounts(coverage: List<Coverage>) = CoverageCounts(
        coverage.count { it == Coverage.SUPPORTED }, coverage.count { it == Coverage.UNSUPPORTED },
        coverage.count { it == Coverage.UNKNOWN },
    )

    private fun requestId(run: MonitorRun) = when (run.workState) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> "request-${run.runId}"
        else -> null
    }

    private fun timeline(runs: List<MonitorRun>): List<TimelineEntry> {
        fun event(run: MonitorRun, type: EventType, time: String, id: String, code: ToolErrorCode? = null) =
            MonitorEvent(
                protocolVersion = 1, eventId = id, producerId = "sample-collector", producerEpoch = "sample-epoch",
                seq = 1, observedAt = time, eventType = type, isReplay = true,
                payload = RunPayload(
                    run.source, run.projectId, run.worktreeId, run.taskId, run.taskIdConfirmed, run.runId,
                    run.parentRunId, run.sessionId, run.turnId, requestId(run), run.capabilities, errorCode = code,
                    projectName = run.projectName, taskTitle = run.taskTitle, runTitle = run.runTitle,
                    activity = run.activity, activityDetail = run.activityDetail, failureReason = run.failureReason,
                ),
            )
        val events = buildList {
            for (run in runs) {
                run.lastToolError?.let { add(event(run, EventType.TOOL_FAILED, it.observedAt, it.eventId, it.errorCode)) }
                val type = when (run.workState) {
                    WorkState.RUNNING -> EventType.TURN_STARTED
                    WorkState.APPROVAL_REQUESTED -> EventType.APPROVAL_REQUESTED
                    WorkState.AWAITING_REPLY -> EventType.REPLY_REQUESTED
                    WorkState.FAILED -> EventType.RUN_FAILED
                    WorkState.TURN_ENDED -> EventType.TURN_ENDED
                    WorkState.COMPLETED -> EventType.RUN_COMPLETED
                    else -> error("Unsupported sample state ${run.workState}")
                }
                add(event(run, type, run.stateObservedAt, "event-${run.runId}"))
            }
        }
        return events.sortedBy { it.observedAt }.mapIndexed { index, event ->
            val seq = index + 1L
            TimelineEntry(seq, event.copy(seq = seq), event.observedAt, isReplay = true, shouldAlert = false)
        }
    }
}

internal fun shouldHandleSampleDismiss(receivedGeneration: Long, currentGeneration: Long): Boolean =
    receivedGeneration == currentGeneration
