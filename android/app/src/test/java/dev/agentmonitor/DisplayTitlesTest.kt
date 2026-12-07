package dev.agentmonitor

import java.time.Instant
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class DisplayTitlesTest {
    private val sample = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING))
    private val snapshot = sample.received.snapshot
    private val run = snapshot.runs.first { it.taskIdConfirmed }
    private val project = snapshot.projects.single { it.projectId == run.projectId }
    private val task = project.tasks.single()
    private val event = sample.timeline.first { it.event.payload.runId == run.runId }.event
    private val payload = event.payload as RunPayload

    private fun withRun(updated: MonitorRun) =
        snapshot.copy(runs = snapshot.runs.map { if (it.runId == updated.runId) updated else it })

    private fun withProject(updated: MonitorProject) =
        snapshot.copy(projects = snapshot.projects.map { if (it.projectId == updated.projectId) updated else it })

    private fun checkFields(name: String?, title: String?, valid: Boolean) {
        val cases = listOf<() -> Unit>(
            { SnapshotValidator.validate(withRun(run.copy(projectName = name))) },
            { SnapshotValidator.validate(withRun(run.copy(taskTitle = title))) },
            { SnapshotValidator.validate(withRun(run.copy(runTitle = title))) },
            { SnapshotValidator.validate(withProject(project.copy(projectName = name))) },
            { SnapshotValidator.validate(withProject(project.copy(tasks = listOf(task.copy(taskTitle = title))))) },
            { SnapshotValidator.validate(event.copy(payload = payload.copy(projectName = name))) },
            { SnapshotValidator.validate(event.copy(payload = payload.copy(taskTitle = title))) },
            { SnapshotValidator.validate(event.copy(payload = payload.copy(runTitle = title))) },
        )
        for (validate in cases) {
            if (valid) validate() else assertThrows(IllegalArgumentException::class.java) { validate() }
        }
    }

    @Test fun acceptsOptionalSingleLineNamesAndCountsSupplementaryCharactersOnce() {
        checkFields(null, null, true)
        for (title in listOf("中", "Review 接口 🧪 #12", "A\u00a0B", "A\uFEFFB")) checkFields(title, title, true)
        checkFields("🧪".repeat(64), "🧪".repeat(80), true)
        checkFields("🧪".repeat(65), "🧪".repeat(81), false)
    }

    @Test fun rejectsInvalidTextInEveryProtocolLocation() {
        val controls = (0..31) + (127..159) + listOf(0x2028, 0x2029, 0xD800, 0xDFFF)
        for (cp in controls) {
            val text = "左${cp.toChar()}右"
            checkFields(text, text, false)
        }
        checkFields("", "", false)
        for (space in listOf(" ", "\t", "\u00a0", "\u2007", "\u202f", "\u3000", "\uFEFF")) {
            for (text in listOf("A$space", "${space}A")) checkFields(text, text, false)
        }
    }

    @Test fun unconfirmedTaskCannotAcquireATitleViaSnapshotOrEvent() {
        val independent = snapshot.runs.first { !it.taskIdConfirmed }
        assertThrows(IllegalArgumentException::class.java) {
            SnapshotValidator.validate(withRun(independent.copy(taskTitle = "无归属")))
        }
        val invalid = payload.copy(taskIdConfirmed = false, taskId = null, taskTitle = "无归属")
        assertThrows(IllegalArgumentException::class.java) { SnapshotValidator.validate(event.copy(payload = invalid)) }
        SnapshotValidator.validate(event.copy(payload = invalid.copy(taskTitle = null)))
    }

    @Test fun titlesUseOnlyReportedNamesAndTheirOwnIdentifiers() {
        val bare = run.copy(runTitle = null, taskTitle = null, runId = "run-a".repeat(12))
        assertEquals(DisplayMapper.alias(bare.runId), runPrimaryTitle(bare))
        assertEquals("确认映射", runPrimaryTitle(bare.copy(taskTitle = "确认映射")))
        assertEquals("核对接口", runPrimaryTitle(bare.copy(runTitle = "核对接口", taskTitle = "确认映射")))
        val named = run.copy(projectName = "观察到的项目")
        val members = listOf(run.copy(projectId = "other"), run.copy(projectName = null), named)
        assertEquals("项目汇总", projectHeaderTitle(project.copy(projectName = "项目汇总"), members))
        assertEquals("观察到的项目", projectHeaderTitle(project.copy(projectName = null), members))
        assertEquals("opaque-42", projectHeaderTitle(project.copy(projectId = "opaque-42", projectName = null), members))
        assertEquals("任务 · 柔光玻璃与状态监控优化", taskGroupLabel(task))
        assertEquals("任务 task-ui-soft-glass", taskGroupLabel(task.copy(taskTitle = null)))
        assertEquals("所属任务" to task.taskTitle, detailTaskLabel(run.copy(taskTitle = null), project))
        assertEquals("所属任务" to run.taskId, detailTaskContext(run))
        val independent = snapshot.runs.single { it.runId == "run-ops-done" }
        assertEquals("会话" to independent.sessionId, detailTaskLabel(independent, project))
        assertEquals("归档构建产物与校验清单", runPrimaryTitle(independent))
        assertEquals("run-ops-done", runPrimaryTitle(independent.copy(runTitle = null, taskTitle = null)))
    }

    @Test fun unmappedHeaderStaysNeutralWhileEachRunKeepsItsDirectory() {
        val alpha = snapshot.runs.single { it.workState == WorkState.FAILED }
            .copy(projectId = "project-unmapped", projectName = "Alpha")
        val beta = alpha.copy(runId = "beta", sessionId = "beta-session", projectName = "Beta")
        val runs = listOf(alpha, beta)
        val bucket = MonitorProject(alpha.projectId, emptyList(),
            runs.map { SessionGroup(it.sessionId, listOf(it.runId)) }, projectName = "不可继承")
        val projects = listOf(bucket)
        val data = snapshot.copy(runs = runs, projects = projects, pendingItems = emptyList(),
            summary = MonitorSummary(0, 0, 2, 0, 2))
        SnapshotValidator.validate(data)
        val rows = buildProjectTree(projects, runs.associateBy { it.runId }, emptySet())
        assertEquals(listOf("Alpha", "Beta"), rows.filterIsInstance<ProjectTreeRow.ProjectHeader>().map { it.title })
        assertEquals(listOf("project-unmapped/name/Alpha", "project-unmapped/name/Beta"),
            rows.filterIsInstance<ProjectTreeRow.ProjectHeader>().map { it.projectId })
        val nameless = alpha.copy(runId = "nameless", sessionId = "nameless-session", projectName = null)
        val withNameless = buildProjectTree(
            listOf(bucket.copy(independentSessions = bucket.independentSessions + SessionGroup(nameless.sessionId, listOf(nameless.runId)))),
            (runs + nameless).associateBy { it.runId }, emptySet(),
        )
        assertEquals(listOf("Alpha", "Beta", "未映射项目"),
            withNameless.filterIsInstance<ProjectTreeRow.ProjectHeader>().map { it.title })
        assertEquals("未映射项目", projectHeaderTitle(bucket, listOf(alpha)))
        assertEquals("未映射项目", runProjectTitle(alpha.copy(projectName = null), projects))
        assertEquals(listOf("Alpha", "Beta"), runs.map { runProjectTitle(it, projects) })
        assertEquals(mapOf(alpha.runId to "Alpha", beta.runId to "Beta"), disambiguateRuns(runs, projects))
        val plan = testLayout(WidgetMetrics(400f, 320f, 1f, false, 1f), WidgetFormat.BOARD)
        val widgets = planWidgetTasks(data, LinkHealth.ONLINE, plan).rows.associateBy { it.route.runId }
        for (member in runs) assertEquals("${DisplayMapper.source(member.source)} · ${member.projectName}",
            widgets.getValue(member.runId).secondLine)

        val mapped = project.copy(projectName = null)
        val mixedNames = runs.map { it.copy(projectId = mapped.projectId) }
        assertEquals(DisplayMapper.alias(mapped.projectId), projectHeaderTitle(mapped, mixedNames))
        assertEquals("Alpha", projectHeaderTitle(mapped, mixedNames.take(1)))
        assertEquals("汇总", runProjectTitle(mixedNames.first().copy(projectName = null),
            listOf(mapped.copy(projectName = "汇总"))))
    }

    @Test fun invisibleFormatCharactersAndWhitespaceOnlyChangeTheComparisonKey() {
        val first = run.copy(runId = "run-alpha", runTitle = "核验 接口")
        // BOM, joiner, and a supplementary-plane format character.
        for (format in listOf("\uFEFF", "\u200D", String(Character.toChars(0xE0001)))) {
            val title = "核${format}验 \u00a0 接口"
            val second = first.copy(runId = "run-beta", runTitle = title)
            val titles = SnapshotTitles(listOf(first, second), snapshot.projects)
            assertEquals(mapOf("run-alpha" to "#alpha", "run-beta" to "#beta"), titles.tags)
            assertEquals(titles.tags, titles.compactTags)
            assertEquals(title, runPrimaryTitle(second))
        }
    }

    @Test fun canonicallyEquivalentTitlesGetDistinctTagsAndKeepTheirOriginalSpelling() {
        val first = run.copy(runId = "run-12", runTitle = "Café 验收")
        val second = first.copy(runId = "run-34", runTitle = "Cafe\u0301 验收")
        assertEquals(mapOf("run-12" to "#12", "run-34" to "#34"),
            disambiguateRuns(listOf(first, second), snapshot.projects))
        assertEquals("Café 验收", runPrimaryTitle(first))
        assertEquals("Cafe\u0301 验收", runPrimaryTitle(second))
    }

    @Test fun attentionSubtitleShowsProjectAndSourceOnceAndKeepsAnIndependentTag() {
        val alpha = run.copy(runId = "run-12", projectName = "Alpha", source = Source.CODEX_DESKTOP)
        val peer = alpha.copy(runId = "run-34")
        fun subtitle(other: MonitorRun) = SnapshotTitles(listOf(alpha, other), snapshot.projects).attentionSubtitle(alpha)
        assertEquals("Alpha · Codex 桌面", subtitle(peer.copy(projectName = "Beta")))
        assertEquals("Alpha · Codex 桌面", subtitle(peer.copy(source = Source.CODEX_CLI)))
        assertEquals("Alpha · Codex 桌面 · #12", subtitle(peer))
    }

    @Test fun threeUnmappedRunsShowEachDirectoryAndSourceOnceOnBothCards() {
        val desktop = run.copy(runId = "alpha-desktop", runTitle = "核验", projectId = "project-unmapped",
            projectName = "Alpha", source = Source.CODEX_DESKTOP)
        val runs = listOf(desktop.copy(runId = "beta", projectName = "Beta"),
            desktop.copy(runId = "alpha-cli", source = Source.CODEX_CLI), desktop)
        val titles = SnapshotTitles(runs, listOf(project.copy(projectId = desktop.projectId)))

        assertEquals(listOf("Beta · Codex 桌面", "Alpha · Codex CLI", "Alpha · Codex 桌面"),
            runs.map(titles::attentionSubtitle))
        val overview = runs.map(titles::overviewDisambiguation)
        assertEquals(listOf("Beta", "Alpha", "Alpha"), overview)
        assertEquals(3, runs.map { DisplayMapper.source(it.source) }.zip(overview).distinct().size)
    }

    @Test fun repeatedWorktreeLabelsGetStableIdsOnlyOnCollidingCards() {
        val alpha = run.copy(runId = "run-one", runTitle = "核验", projectId = "project-unmapped",
            projectName = "Alpha", worktreeId = "Alpha", source = Source.ANTIGRAVITY)
        val runs = listOf(alpha.copy(runId = "run-beta", projectName = "Beta", worktreeId = "Beta"),
            alpha, alpha.copy(runId = "run-two", worktreeId = "Antigravity"))
        val bucket = project.copy(projectId = alpha.projectId)
        for (order in listOf(runs, runs.reversed())) {
            val titles = SnapshotTitles(order, listOf(bucket))
            val subtitles = runs.map(titles::attentionSubtitle)
            assertEquals(listOf("Beta · Antigravity", "Alpha · Antigravity · #one",
                "Alpha · Antigravity · #two"), subtitles)
            val overview = runs.map(titles::overviewDisambiguation)
            assertEquals(listOf("Beta", "Alpha · #one", "Alpha · #two"), overview)
            assertEquals(3, subtitles.map(::visualTitleKey).distinct().size)
            assertEquals(3, runs.zip(overview).map { (member, tag) ->
                listOf(titles.header(bucket), DisplayMapper.source(member.source), tag.orEmpty()).map(::visualTitleKey)
            }.distinct().size)
        }
        val namedLikeFallback = alpha.copy(runId = "run-extra", projectName = "Alpha · #one")
        val extended = runs + namedLikeFallback
        val titles = SnapshotTitles(extended, listOf(bucket))
        assertEquals("Alpha · #one", titles.overviewDisambiguation(namedLikeFallback))
        assertEquals(4, extended.map(titles::overviewDisambiguation).distinct().size)
    }

    @Test fun unmappedSplitAndSessionHeadingsStayStableAcrossHierarchyAndAnchoring() {
        val parent = run.copy(runId = "p1", projectId = "project-unmapped", projectName = "demo_web",
            sessionId = "s1", workState = WorkState.TURN_ENDED)
        val child = run.copy(runId = "c1", projectId = "project-unmapped", projectName = null,
            parentRunId = "p1", sessionId = "s1", workState = WorkState.RUNNING)
        val peerParent = run.copy(runId = "p2", projectId = "project-unmapped", projectName = "demo_web",
            sessionId = "s2", workState = WorkState.RUNNING)
        val peerChild = run.copy(runId = "c2", projectId = "project-unmapped", projectName = "demo_web",
            parentRunId = "p2", sessionId = "s2", workState = WorkState.RUNNING)
        val peerThird = run.copy(runId = "p3", projectId = "project-unmapped", projectName = "demo_web",
            sessionId = "s3", workState = WorkState.RUNNING)
        val allRuns = listOf(parent, child, peerParent, peerChild, peerThird)
        val bucket = MonitorProject("project-unmapped", emptyList(), listOf(
            SessionGroup("s1", listOf("p1", "c1")),
            SessionGroup("s2", listOf("p2", "c2")),
            SessionGroup("s3", listOf("p3")),
        ))
        val titles = SnapshotTitles(allRuns, listOf(bucket))
        // Child inherits parent's directory name even when parent is filtered out.
        val filteredTree = buildProjectTree(listOf(bucket), mapOf("c1" to child), emptySet(), titles = titles)
        assertEquals(listOf("demo_web"), filteredTree.filterIsInstance<ProjectTreeRow.ProjectHeader>().map { it.title })

        // Consecutive independent sessions with nested parent-child runs emit one single "独立会话" header.
        val fullTree = buildProjectTree(listOf(bucket), allRuns.associateBy { it.runId }, emptySet(), titles = titles)
        assertEquals(listOf("独立会话"), fullTree.filterIsInstance<ProjectTreeRow.GroupHeader>().map { it.label })
        assertEquals(listOf("p1", "c1", "p2", "c2", "p3"),
            fullTree.filterIsInstance<ProjectTreeRow.RunItem>().map { it.run.runId })

        // Cross-group indented session followed by a top-level session re-emits a depth-0 header.
        val tRun = run.copy(runId = "t1", projectId = "p", taskId = "T", taskIdConfirmed = true)
        val sChild = run.copy(runId = "sc", projectId = "p", parentRunId = "t1", sessionId = "s1")
        val sRoot = run.copy(runId = "sr", projectId = "p", sessionId = "s2")
        val mixedProject = MonitorProject("p", listOf(TaskGroup("T", listOf("t1"))),
            listOf(SessionGroup("s1", listOf("sc")), SessionGroup("s2", listOf("sr"))))
        val mixedTree = buildProjectTree(listOf(mixedProject), listOf(tRun, sChild, sRoot).associateBy { it.runId }, emptySet())
        val headers = mixedTree.filterIsInstance<ProjectTreeRow.GroupHeader>()
        assertEquals(listOf(0, 1, 0), headers.map { it.depth })
        assertEquals(listOf("任务 T", "独立会话", "独立会话"), headers.map { it.label })

        // Anchored list with a prepended independent session does not falsely flag reordered.
        val ctx = ReadingContext("auth", SampleScenario.NONE, RunFilter.ALL, emptySet())
        val sOld = run.copy(runId = "old", projectId = "p", sessionId = "s-old")
        val sNew = run.copy(runId = "new", projectId = "p", sessionId = "s-new")
        val p1 = listOf(MonitorProject("p", emptyList(), listOf(SessionGroup("s-old", listOf("old")))))
        val p2 = listOf(MonitorProject("p", emptyList(), listOf(SessionGroup("s-new", listOf("new")), SessionGroup("s-old", listOf("old")))))
        val r2 = mapOf("new" to sNew, "old" to sOld)
        val initial = buildProjectTree(p1, mapOf("old" to sOld), emptySet())
        val updated = ReadingList(ctx, initial).update(
            buildProjectTree(p2, r2, emptySet()), ctx, true, ProjectTreeRow::key,
            retainOrder = { order -> buildProjectTree(p2, r2, emptySet(), order) },
            countInsertion = { it is ProjectTreeRow.RunItem },
        )
        assertEquals(1, updated.pending?.insertedCount)
        assertEquals(false, updated.pending?.reordered)
    }

    @Test fun equivalentDirectoryNamesOnlyNeedIdsOnSurfacesWithMatchingHeaders() {
        val first = run.copy(runId = "run-one", projectId = "p1", projectName = "Café", runTitle = "核验",
            source = Source.ANTIGRAVITY)
        val second = first.copy(runId = "run-two", projectId = "p2", projectName = "Cafe\u0301")
        val runs = listOf(first, second)
        fun titles(secondHeader: String) = SnapshotTitles(runs, listOf(
            project.copy(projectId = "p1", projectName = "Résumé"),
            project.copy(projectId = "p2", projectName = secondHeader),
        ))
        val distinctHeaders = titles("其他项目")
        assertEquals(listOf("Café · Antigravity · #one", "Cafe\u0301 · Antigravity · #two"),
            runs.map(distinctHeaders::attentionSubtitle))
        assertEquals(listOf("Café", "Cafe\u0301"), runs.map(distinctHeaders::overviewDisambiguation))
        assertEquals(listOf("Café · #one", "Cafe\u0301 · #two"),
            runs.map(titles("Re\u0301sume\u0301")::overviewDisambiguation))
    }

    @Test fun overviewDropsOnlyProjectPartsCoveredByTheHeaderWithinOneMappedProject() {
        val name = "Alpha · 发布"
        val alpha = run.copy(runId = "alpha", runTitle = "核验", projectName = name)
        val beta = alpha.copy(runId = "beta", projectName = "Beta")
        val projects = listOf(project.copy(projectName = name))
        val titles = SnapshotTitles(listOf(alpha, beta), projects)
        assertNull(titles.overviewDisambiguation(alpha))
        assertEquals("Beta", titles.overviewDisambiguation(beta))

        val crossProject = SnapshotTitles(listOf(alpha, beta.copy(projectId = "other")), projects)
        assertEquals(name, crossProject.overviewDisambiguation(alpha))
        val peer = alpha.copy(runId = "peer", worktreeId = "wt-peer")
        val worktrees = SnapshotTitles(listOf(alpha, peer, peer.copy(runId = "twin")), projects)
        assertEquals("wt-peer · #peer", worktrees.overviewDisambiguation(peer))
        assertEquals("$name · ${DisplayMapper.source(peer.source)} · wt-peer · #peer", worktrees.attentionSubtitle(peer))
    }

    @Test fun technicalFieldsKeepTheFullParentIdImmediatelyAfterTheRunId() {
        val parent = "parent-" + "long-".repeat(12) + "id"
        val child = run.copy(parentRunId = parent)
        assertEquals(listOf("完整实例 ID" to child.runId, "父实例 ID" to parent), technicalIdFields(child).take(2))
        assertFalse(technicalIdFields(child.copy(parentRunId = null)).any { it.first == "父实例 ID" })
    }

    @Test fun alertTitlePrefersTheMatchingSnapshotEvenIfItOnlyHasAnId() {
        val reported = event.copy(payload = payload.copy(runTitle = "事件实例", taskTitle = "事件任务"))
        assertEquals(run.runTitle, eventRunTitle(reported, snapshot))
        assertEquals(run.runId, eventRunTitle(reported, withRun(run.copy(runTitle = null, taskTitle = null))))
        assertEquals("事件实例", eventRunTitle(reported, snapshot.copy(runs = emptyList())))
        assertEquals("事件任务", eventRunTitle(event.copy(payload = payload.copy(runTitle = null, taskTitle = "事件任务")), null))
        assertEquals(run.runId, eventRunTitle(event.copy(payload = payload.copy(runTitle = null, taskTitle = null)), null))
    }

    @Test fun collisionsPreferProjectThenSourceThenWorktreeAndLeaveOtherRowsQuiet() {
        val first = run.copy(runId = "first", runTitle = "相同标题", worktreeId = "wt-A")
        val separate = first.copy(runId = "separate", runTitle = "另一标题")
        fun tags(second: MonitorRun): Map<String, String> =
            disambiguateRuns(listOf(first, second, separate, first), snapshot.projects)
        val second = first.copy(runId = "second")
        assertEquals(mapOf("first" to "AgentMonitor", "second" to "发布前巡检"),
            tags(second.copy(projectId = "proj-ops-check", projectName = null, source = Source.CODEX_CLI)))
        assertEquals(mapOf("first" to "Antigravity", "second" to "Codex CLI"),
            tags(second.copy(source = Source.CODEX_CLI, worktreeId = "wt-B")))
        assertEquals(mapOf("first" to "wt-A", "second" to "wt-B"), tags(second.copy(worktreeId = "wt-B")))
        assertTrue(SnapshotTitles(listOf(first, first), snapshot.projects).tags.isEmpty())
    }

    @Test fun ambiguousAliasesAndIdenticalTailAndHashStillGetDistinctStableLabels() {
        // Java's Aa and BB have the same hash; the long middle and shared tail also hide the difference in aliases.
        val prefix = "r".repeat(32)
        val runs = listOf("Aa", "BB").map { run.copy(runId = "$prefix${it}-common", runTitle = null, taskTitle = null) }
        assertEquals(1, runs.map(::runPrimaryTitle).distinct().size)
        val tags = SnapshotTitles(runs, snapshot.projects).tags
        assertEquals(2, tags.values.distinct().size)
        assertTrue(tags.values.all { it.startsWith("#") })
        assertEquals(tags, SnapshotTitles(runs.reversed(), snapshot.projects).tags)
    }

    @Test fun partialCollisionsKeepEachRunDistinct() {
        val ops = snapshot.runs.single { it.runId == "run-ops-check" }
        val runs = listOf(run.copy(runTitle = ops.runTitle), ops, ops.copy(runId = "other", source = Source.CODEX_DESKTOP))
        val titles = SnapshotTitles(runs, snapshot.projects)
        assertEquals("AgentMonitor", titles.tags[run.runId])
        assertEquals("发布前巡检 · Codex CLI", titles.tags[ops.runId])
        assertEquals("发布前巡检 · Codex 桌面", titles.tags["other"])
        assertEquals(3, titles.compactTags.values.distinct().size)
    }

    @Test fun widgetAndTreeKeepStableIdentityWhenTitlesArrive() {
        val legacy = WireProtocol.snapshot(Raw.snapshot(1, 1))
        val titled = legacy.copy(
            runs = listOf(legacy.runs.single().copy(runTitle = "核验接口 🧪", projectName = "项目别名")),
            projects = listOf(legacy.projects.single().copy(projectName = "正式项目")),
        )
        for ((data, name, title) in listOf(Triple(legacy, "p", "r"), Triple(titled, "正式项目", "核验接口 🧪"))) {
            val rows = buildProjectTree(data.projects, data.runs.associateBy { it.runId }, emptySet())
            assertEquals("project/p", rows.first().key)
            assertEquals(name, (rows.first() as ProjectTreeRow.ProjectHeader).title)
            assertEquals("run/r", rows.last().key)
            assertEquals(title, (rows.last() as ProjectTreeRow.RunItem).title)
            val expectedProject = data.runs.single().projectName?.let { " · $it" }.orEmpty()
            assertEquals("▲ 待审批 · $title$expectedProject", buildStatusNotificationContent(data, TransportState.CONNECTED).focusLine.text)
            for (format in WidgetFormat.entries) {
                val plan = testLayout(WidgetMetrics(400f, 320f, 1.3f, false, 1f), format)
                assertEquals(format == WidgetFormat.BOARD, plan.showSecondLine)
                val widget = planWidgetTasks(data, LinkHealth.ONLINE, plan).rows.single()
                assertEquals(title, widget.title)
                assertEquals("Codex CLI · ${data.runs.single().projectName ?: name}", widget.secondLine)
                assertEquals(MonitorRoute.RunDetail("r"), widget.route)
                assertNull(widget.disambiguationTag)
            }
        }
    }

    @Test fun widgetSuffixUsesAllRunsEvenWhenTheOtherCardIsOutsideTheRowBudget() {
        val plan = testLayout(WidgetMetrics(400f, 320f, 1f, false, 1f), WidgetFormat.BOARD).copy(maxRows = 3)
        val widgets = planWidgetTasks(snapshot, LinkHealth.ONLINE, plan).rows
        val failed = widgets.single { it.route.runId == "run-ops-check" }
        assertFalse(widgets.any { it.route.runId == "run-ops-turn" })
        assertEquals("核验发布前回归测试基线", failed.title)
        assertTrue(requireNotNull(failed.disambiguationTag).startsWith("#"))
        assertNull(widgets.first().disambiguationTag)
    }

    @Test fun statusTruncatesAfterEighteenCodePointsWithoutSplittingEmoji() {
        val focused = snapshot.runs.single { it.workState == WorkState.APPROVAL_REQUESTED }
        val prefix = "测".repeat(17) + "🧪"
        for ((title, expected) in listOf(prefix to prefix, prefix + "续" to "$prefix…")) {
            val data = withRun(focused.copy(runTitle = title))
            assertEquals("▲ 待审批（等 20 秒）· $expected · AgentMonitor", buildStatusNotificationContent(data, TransportState.CONNECTED).focusLine.text)
        }
    }

    @Test fun oldExplicitNullAndNamedWireSnapshotsRoundTripThroughStorePersistence() {
        val legacy = Raw.snapshot(1, 1)
        fun fields(text: String, vararg entries: String) = "{" + entries.joinToString(",") + "," + text.drop(1)
        fun wire(name: String, title: String, taskTitle: String): String {
            val group = fields(Raw.task, """"task_title":$taskTitle""")
            val project = fields(Raw.project, """"project_name":$name""").replace(Raw.task, group)
            val run = fields(Raw.run, """"project_name":$name""", """"run_title":$title""", """"task_title":null""")
            return legacy.replace(Raw.project, project).replace(Raw.run, run)
        }
        val receipt = Instant.parse(Raw.time)
        for (raw in listOf(legacy, wire("null", "null", "null"), wire("\"监控 🧪\"", "\"Check 接口 🧪\"", "\"回归 ✅\""))) {
            val decoded = WireProtocol.snapshot(raw)
            val named = "Check" in raw
            assertEquals(if (named) "Check 接口 🧪" else null, decoded.runs.single().runTitle)
            assertEquals(if (named) "监控 🧪" else null, decoded.projects.single().projectName)
            assertEquals(decoded.projects.single().projectName, decoded.runs.single().projectName)
            assertEquals(if (named) "回归 ✅" else null, decoded.projects.single().tasks.single().taskTitle)
            var cached: String? = null
            val store = SnapshotStore { local, _, _ -> cached = WireProtocol.encodeSnapshot(local.snapshot) }
            assertEquals(MergeOutcome.ACCEPTED, store.install(decoded, receipt))
            val restored = SnapshotStore()
            assertEquals(MergeOutcome.ACCEPTED, restored.restoreCache(cached, receipt.toString()))
            assertEquals(ReceivedSnapshot(decoded, receipt), restored.current.value)
        }
    }

    @Test fun confirmedTaskTitleSurvivesColdStartAndEventReplay() {
        val named = run.copy(runTitle = null, taskTitle = "核对协议 🧪")
        val stored = withRun(named)
        val cold = SnapshotStore()
        assertEquals(MergeOutcome.ACCEPTED, cold.restoreCache(WireProtocol.encodeSnapshot(stored), Raw.time))
        assertEquals(named.taskTitle, runPrimaryTitle(requireNotNull(cold.current.value).snapshot.runs.single { it.runId == named.runId }))

        val replay = Raw.replay(1..1, 1)
            .replace(""""task_id":null,"task_id_confirmed":false""", """"task_id":"task","task_id_confirmed":true""")
            .replace(""""request_id":null""", """"request_id":null,"project_name":"项目 🧪","task_title":"任务 🧪","run_title":null""")
        val frame = WireProtocol.frame(replay) as StreamFrame.Replay
        val event = frame.events.single().event
        assertEquals("项目 🧪", (event.payload as RunPayload).projectName)
        assertEquals("任务 🧪", eventRunTitle(event, null))
    }

    @Test fun renamedRowsKeepOverviewAndAttentionReadingKeys() {
        val original = snapshot.runs.single { it.workState == WorkState.APPROVAL_REQUESTED }
        val renamed = withRun(original.copy(runTitle = "修改后的标题"))
        fun tree(data: MonitorSnapshot, order: Map<String, Int>? = null) =
            buildProjectTree(data.projects, data.runs.associateBy { it.runId }, emptySet(), order)
        val oldTree = tree(snapshot)
        val anchored = tree(renamed, oldTree.mapIndexed { i, row -> row.key to i }.toMap())
        assertEquals(oldTree.map { it.key }, anchored.map { it.key })
        assertTrue(anchored.filterIsInstance<ProjectTreeRow.RunItem>().any { it.title == "修改后的标题" })
        val oldAttention = buildAttentionRows(buildAttentionQueue(snapshot).listEntries())
        val retained = buildAttentionRows(buildAttentionQueue(renamed).listEntries(),
            oldAttention.mapIndexed { i, row -> row.anchorKey to i }.toMap())
        assertEquals(oldAttention.map { it.renderKey }, retained.map { it.renderKey })
        assertEquals(oldAttention.map { it.anchorKey }, retained.map { it.anchorKey })
    }

    @Test fun wireRejectsMalformedTitleTypesAndEscapedLoneSurrogatesInEvents() {
        val page = Raw.page(1..1, 1)
        fun withTitle(literal: String) = page.replace(Raw.identity, Raw.identity + ""","run_title":$literal""")
        for (literal in listOf("false", "123", "[]", "{}", """"\uD800"""", """"\uDC00"""")) {
            assertThrows(IllegalArgumentException::class.java) { WireProtocol.page(withTitle(literal)) }
        }
        for (literal in listOf("null", """"\uD83E\uDDEA"""")) {
            val event = WireProtocol.page(withTitle(literal)).events.single().event
            assertEquals(if (literal == "null") null else "🧪", (event.payload as RunPayload).runTitle)
        }
    }
}
