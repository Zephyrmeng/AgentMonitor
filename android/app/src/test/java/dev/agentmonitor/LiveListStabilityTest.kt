package dev.agentmonitor

import androidx.compose.runtime.saveable.SaverScope
import androidx.compose.runtime.snapshots.Snapshot
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class LiveListStabilityTest {
    private val context = ReadingContext("A", SampleScenario.NONE)
    private val base = SampleScenarios.build(SampleScenario.RUNNING_ONLY)!!.received.snapshot
    private fun run(id: String, state: WorkState = WorkState.RUNNING) =
        base.runs.first().copy(runId = id, workState = state, projectId = "p", parentRunId = null)
    private val a = run("a")
    private val b = run("b")
    private val c = run("c")
    private val initial = ReadingList(context, listOf(a, b))

    private fun ReadingList<MonitorRun>.observe(
        latest: List<MonitorRun>, anchored: Boolean = true, context: ReadingContext = this.context,
    ) = update(latest, context, anchored, MonitorRun::runId)

    @Test fun anchoredReorderAndPrependKeepFreshPayloadsAtTheSamePositions() {
        val error = ToolError("event", a.stateObservedAt, a.turnId, ToolErrorCode.DENIED)
        val failed = a.copy(workState = WorkState.FAILED, lastToolError = error)
        val reordered = initial.observe(listOf(c, b, failed))
        assertEquals(listOf(failed, b), reordered.items)
        assertSame(failed, reordered.items.first())
        assertEquals(PendingListChange(1, true), reordered.pending)
        val newer = failed.copy(stateObservedAt = "2026-12-05T12:00:00Z")
        val pending = reordered.observe(listOf(c, newer, b))
        assertEquals(listOf(newer, b), pending.items)
        assertEquals(PendingListChange(1, false), pending.pending)
        assertNull(pending.observe(listOf(newer, b)).pending)
    }

    @Test fun removedRowsDisappearImmediatelyIncludingLastRowWithPendingReplacement() {
        val waiting = initial.observe(listOf(b, c))
        assertEquals(listOf(b), waiting.items)
        assertEquals(PendingListChange(1, false), waiting.pending)
        val replaced = waiting.observe(listOf(c))
        assertTrue(replaced.items.isEmpty())
        assertEquals(replaced, replaced.observe(listOf(c)))
        assertEquals(ReadingList(context, listOf(b)), initial.observe(listOf(b)))
        assertNull(replaced.observe(emptyList()).pending)
    }

    @Test fun contentsAloneNeverRaiseReorderNotice() {
        val updated = listOf(a.copy(workState = WorkState.APPROVAL_REQUESTED), b.copy(stateObservedAt = "later"))
        assertEquals(ReadingList(context, updated), initial.observe(updated))
        val reordered = initial.observe(updated.reversed())
        assertEquals(updated, reordered.items)
        assertEquals(PendingListChange(0, true), reordered.pending)
    }

    @Test fun topTapFilterScenarioCollapseAuthorityAndInitialLoadAdoptCanonicalOrder() {
        val latest = listOf(c, b, a)
        val held = initial.observe(latest)
        assertEquals(ReadingList(context, latest), held.observe(latest, anchored = false))
        for (changed in listOf(
            context.copy(releaseGeneration = 1), context.copy(filter = RunFilter.PENDING),
            context.copy(scenario = SampleScenario.RUNNING_ONLY), context.copy(collapsedProjects = setOf("p")),
            context.copy(authority = "B"),
        )) {
            val released = held.observe(latest, context = changed)
            assertEquals(ReadingList(changed, latest), released)
            assertEquals(released, released.observe(latest))
        }
        val empty = held.observe(emptyList())
        assertEquals(ReadingList(context, latest), empty.observe(latest))
    }

    @Test fun attentionUsesEachRequestIdentityAndKeepsWaitsFailuresAndSummaryLive() {
        val failed = a.copy(workState = WorkState.FAILED)
        val approval = PendingItem("p", a.runId, a.sessionId, a.turnId, "r1", WorkState.APPROVAL_REQUESTED, a.stateObservedAt)
        val reply = approval.copy(workState = WorkState.AWAITING_REPLY)
        fun queue(rows: List<MonitorRun>, vararg requests: PendingItem) =
            buildAttentionQueue(base.copy(runs = rows, pendingItems = requests.toList(), summary = base.summary.copy(
                pendingAttentionCount = requests.size, failedCount = rows.count { it.workState == WorkState.FAILED },
            )))
        val original = queue(listOf(failed), approval, reply).listEntries()
        assertEquals(3, original.map { it.key }.distinct().size)
        val newRequest = approval.copy(requestId = "r2")
        val newWait = reply.copy(waitingSince = "2026-12-05T12:00:00Z")
        val error = ToolError("error", a.stateObservedAt, a.turnId, ToolErrorCode.DENIED)
        val latest = queue(listOf(failed.copy(lastToolError = error), b.copy(workState = WorkState.FAILED)),
            approval, newRequest, newWait)
        val held = ReadingList(context, original).update(latest.listEntries(), context, true, AttentionListEntry::key)
        assertEquals(original.map { it.key }, held.items.map { it.key })
        assertEquals(newWait, held.items[1].pending?.item)
        assertEquals(error, held.items.last().run.lastToolError)
        assertEquals(2, held.pending?.insertedCount)
        assertEquals(5L, latest.totalBadgeCount)
        val resolved = queue(listOf(b.copy(workState = WorkState.FAILED))).listEntries()
        assertTrue(held.update(resolved, context, true, AttentionListEntry::key).items.isEmpty())
    }

    @Test fun treeRebuildsUniqueHeadingsForRetainedRunsAndCountsDeferredChildren() {
        val projects = listOf(MonitorProject("p", listOf(TaskGroup("T", listOf("a", "c"))),
            listOf(SessionGroup("S", listOf("b")))))
        val runs = listOf(a, b.copy(parentRunId = "a"), c).associateBy { it.runId }
        val initialTree = buildProjectTree(projects, runs, emptySet())
        val nextProjects = listOf(MonitorProject("q", emptyList(), listOf(SessionGroup("S", listOf("newProjectRun")))),
            MonitorProject("p", listOf(TaskGroup("T", listOf("new", "c", "a"))), listOf(SessionGroup("S", listOf("b")))))
        val nextRuns = runs + listOf(run("new"), run("newProjectRun").copy(projectId = "q"),
            a.copy(workState = WorkState.FAILED)).associateBy { it.runId }
        fun tree(order: Map<String, Int>?) = buildProjectTree(nextProjects, nextRuns, emptySet(), order)
        val held = ReadingList(context, initialTree).update(tree(null), context, true, ProjectTreeRow::key,
            ::tree, { it is ProjectTreeRow.RunItem })
        val keys = held.items.map { it.key }
        assertEquals(listOf("project/p", "group/p/task/T", "run/a", "group/p/sessions", "run/b",
            "group/p/task/T/before/c", "run/c"), keys)
        assertEquals(keys.size, keys.toSet().size)
        assertEquals(2, held.pending?.insertedCount)
        val header = held.items.first() as ProjectTreeRow.ProjectHeader
        assertEquals(4, header.totalCount)
        assertEquals(1, header.failedCount)

        // Parent disappears, its child moves to a new project and the third run changes task.
        val moved = listOf(nextProjects.first().copy(independentSessions = listOf(SessionGroup("S", listOf("b")))),
            MonitorProject("p", listOf(TaskGroup("other", listOf("c", "new"))), emptyList()))
        val remaining = nextRuns - "a" + ("b" to runs.getValue("b").copy(projectId = "q"))
        fun movedTree(order: Map<String, Int>?) = buildProjectTree(moved, remaining, emptySet(), order)
        val result = held.update(movedTree(null), context, true, ProjectTreeRow::key, ::movedTree)
        assertEquals(listOf("project/p", "group/p/task/other", "run/c", "project/q", "group/q/sessions", "run/b"),
            result.items.map { it.key })
        assertTrue(result.items.filterIsInstance<ProjectTreeRow.RunItem>().all { it.depth == 0 })
    }

    @Test fun repeatedTreeChangesNeverDuplicateRunOrHeaderKeysOrLeaveOrphanHeadings() {
        val random = kotlin.random.Random(81)
        val permanent = (1..12).map { "stable-$it" }
        var held = ReadingList<ProjectTreeRow>(context, emptyList())
        repeat(40) { revision ->
            val ids = (permanent + "transient-$revision").shuffled(random)
            val runs = ids.mapIndexed { i, id ->
                val group = random.nextInt(3).toString()
                run(id).copy(projectId = if (i % 3 == 0) "q" else "p",
                    taskId = group, taskIdConfirmed = true, parentRunId = ids.getOrNull(i - 3))
            }.associateBy { it.runId }
            val projects = runs.values.groupBy { it.projectId }.map { (project, members) ->
                MonitorProject(project, members.groupBy { it.taskId!! }.map { (task, group) ->
                    TaskGroup(task, group.map { it.runId })
                }, emptyList())
            }.shuffled(random)
            fun tree(order: Map<String, Int>?) = buildProjectTree(projects, runs, emptySet(), order)
            held = held.update(tree(null), context, true, ProjectTreeRow::key, ::tree)
            val keys = held.items.map { it.key }
            assertEquals(keys.size, keys.toSet().size)
            val shown = held.items.filterIsInstance<ProjectTreeRow.RunItem>().map { it.run.runId }.toSet()
            assertEquals(if (revision == 0) ids.toSet() else permanent.toSet(), shown)
            var project = ""
            var group = ""
            for ((index, row) in held.items.withIndex()) {
                when (row) {
                    is ProjectTreeRow.ProjectHeader -> {
                        project = row.projectId
                        assertTrue(held.items.getOrNull(index + 1) is ProjectTreeRow.GroupHeader)
                    }
                    is ProjectTreeRow.GroupHeader -> {
                        group = row.key.substringBefore("/before/")
                        assertTrue(held.items.getOrNull(index + 1) is ProjectTreeRow.RunItem)
                    }
                    is ProjectTreeRow.RunItem -> {
                        assertEquals(runs.getValue(row.run.runId), row.run)
                        assertEquals(project, row.run.projectId)
                        assertEquals("group/$project/task/${row.run.taskId}", group)
                    }
                }
            }
        }
    }

    @Test fun baselineAndIdenticalSnapshotsDoNotStartOrExtendHighlights() {
        for (state in WorkState.entries) {
            val snapshot = listOf(a.copy(workState = state))
            val seeded = RunHighlightTracker().observe(snapshot, 0)
            assertTrue(seeded.highlights.isEmpty())
            assertTrue(seeded.observe(snapshot, 50).highlights.isEmpty())
        }
        for (state in listOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY, WorkState.FAILED,
            WorkState.COMPLETED, WorkState.TURN_ENDED)) {
            val changed = listOf(a.copy(workState = state))
            val active = RunHighlightTracker().observe(listOf(a), 0).observe(changed, 100)
            val pulse = active.highlights.getValue("a")
            assertEquals(RunHighlight(state, 100), pulse)
            assertSame(pulse, active.observe(changed, 400).highlights["a"])
            assertTrue(active.observe(changed, 700).highlights.isEmpty())
        }
    }

    @Test fun onlyNewRunningOrUrgentRunsFlashAfterBaseline() {
        val seeded = RunHighlightTracker().observe(emptyList(), 0)
        for (state in WorkState.entries) {
            val current = seeded.observe(listOf(run("new", state)), 10)
            val expected = state in setOf(WorkState.RUNNING, WorkState.APPROVAL_REQUESTED,
                WorkState.AWAITING_REPLY, WorkState.FAILED)
            assertEquals(expected, current.highlights.containsKey("new"))
            assertTrue(current.observe(emptyList(), 11).highlights.isEmpty())
        }
        val idle = listOf(a.copy(workState = WorkState.IDLE))
        val unchanged = seeded.observe(idle, 1).observe(listOf(a), 2).observe(listOf(a), 3)
        assertTrue(unchanged.highlights.isEmpty())
        assertTrue(seeded.observe(idle, 1).observe(listOf(a.copy(workState = WorkState.COMPLETED)), 2).highlights.isEmpty())
    }

    @Test fun rapidTransitionsReplaceOrCancelOnlyTheAffectedRun() {
        val started = RunHighlightTracker().observe(listOf(a), 0).observe(listOf(a, b), 1)
        fun step(tracker: RunHighlightTracker, state: WorkState, time: Long) =
            tracker.observe(listOf(a.copy(workState = state), b), time)
        val urgent = step(started, WorkState.AWAITING_REPLY, 5)
        val failure = step(urgent, WorkState.FAILED, 25)
        assertEquals(RunHighlight(WorkState.FAILED, 5), failure.highlights["a"])
        assertSame(started.highlights["b"], failure.highlights["b"])
        val running = step(failure, WorkState.RUNNING, 30)
        assertFalse(running.highlights.containsKey("a"))
        assertEquals(RunHighlight(WorkState.COMPLETED, 40), step(running, WorkState.COMPLETED, 40).highlights["a"])
        assertTrue(step(failure, WorkState.APPROVAL_REQUESTED, 900).highlights.isEmpty())
    }

    @Test fun singleShotEnvelopeReturnsToRestEvenWhenCardIsRecomposedLater() {
        val pulse = RunHighlight(WorkState.FAILED, 1000)
        assertEquals(0f, pulse.intensity(1000), 0f)
        assertTrue(pulse.intensity(1075) in 0.49f..0.51f)
        assertEquals(1f, pulse.intensity(1150), 0f)
        assertTrue(pulse.intensity(1375) in 0.49f..0.51f)
        assertEquals(0f, pulse.intensity(1600), 0f)
        assertEquals(0f, pulse.intensity(9000), 0f)
    }

    @Test fun orphanBetweenSiblingsClosesTheParentBranchUntilRelease() {
        val root = run("p")
        val runs = listOf(root, a.copy(parentRunId = "p"), run("x").copy(parentRunId = "p"),
            b.copy(parentRunId = "x"), c.copy(parentRunId = "p"))
        for (descendants in listOf(emptyList(), listOf(run("c1").copy(parentRunId = "c")))) {
            val original = runs + descendants
            val project = MonitorProject("p", listOf(TaskGroup("T", original.map { it.runId })), emptyList())
            val byId = original.associateBy { it.runId }
            val initialTree = buildProjectTree(listOf(project), byId, emptySet())
            assertEquals(original, initialTree.filterIsInstance<ProjectTreeRow.RunItem>().map { it.run })

            fun nextTree(order: Map<String, Int>?) = buildProjectTree(listOf(project), byId - "x", emptySet(), order)
            val canonical = nextTree(null)
            val held = ReadingList(context, initialTree).update(canonical, context, true, ProjectTreeRow::key, ::nextTree)
            val rows = held.items.filterIsInstance<ProjectTreeRow.RunItem>()
            assertEquals(original.filter { it.runId != "x" }, rows.map { it.run })
            assertEquals(listOf(0, 1, 0, 0) + descendants.map { 1 }, rows.map { it.depth })
            assertTrue(rows.all { it.isLastChild })
            assertEquals(listOf(emptyList(), listOf(false), emptyList(), emptyList()) + descendants.map { listOf(false) },
                rows.map { it.ancestorGuides })
            assertEquals(PendingListChange(0, true), held.pending)

            val released = held.update(canonical, context, false, ProjectTreeRow::key, ::nextTree)
            val full = released.items.filterIsInstance<ProjectTreeRow.RunItem>()
            assertEquals(listOf("p", "a", "c") + descendants.map { it.runId } + "b", full.map { it.run.runId })
            assertEquals(listOf(0, 1, 1) + descendants.map { 2 } + 0, full.map { it.depth })
            assertEquals(listOf(true, false, true) + descendants.map { true } + true, full.map { it.isLastChild })
            assertEquals(listOf(emptyList(), listOf(false), listOf(false)) + descendants.map { listOf(false, false) } +
                listOf(emptyList<Boolean>()), full.map { it.ancestorGuides })
            assertNull(released.pending)
        }
    }

    private fun approval(run: MonitorRun, id: String = "r1"): AttentionListEntry {
        val item = PendingItem("p", run.runId, run.sessionId, run.turnId, id, WorkState.APPROVAL_REQUESTED, run.stateObservedAt)
        return AttentionListEntry(run, PendingAttention(item, run))
    }

    private fun reply(entry: AttentionListEntry): AttentionListEntry {
        val item = entry.pending!!.item.copy(workState = WorkState.AWAITING_REPLY)
        return AttentionListEntry(entry.run, PendingAttention(item, entry.run))
    }

    private fun failure(run: MonitorRun) = AttentionListEntry(run.copy(workState = WorkState.FAILED))

    private fun ReadingList<AttentionRow>.refresh(
        entries: List<AttentionListEntry>, anchored: Boolean = true, context: ReadingContext = this.context,
    ) =
        update(buildAttentionRows(entries), context, anchored, AttentionRow::currentKey,
            { buildAttentionRows(entries, it) }, { it is AttentionRow.Entry }, AttentionRow::anchorKey)

    private val saverScope = object : SaverScope { override fun canBeSaved(value: Any) = true }

    private fun SavedAnchor.encode() = with(savedAnchorSaver) {
        requireNotNull(saverScope.save(CommittedValue(this@encode)))
    }

    private fun ReadingList<AttentionRow>.restore(
        entries: List<AttentionListEntry>, scrolled: Boolean = true,
        encoded: ArrayList<String> = savedAnchor(true, AttentionRow::anchorKey).encode(),
    ): ReadingList<AttentionRow> {
        val saved = requireNotNull(savedAnchorSaver.restore(encoded)).value
        val anchored = isReadingAnchored(scrolled, releasing = false, saved.isEmptyAnchorFor(context))
        return restoreReadingList(saved.keys, saved.contextKey, buildAttentionRows(entries), context,
            anchored, AttentionRow::currentKey, { buildAttentionRows(entries, it) }, { it is AttentionRow.Entry },
            AttentionRow::anchorKey)
    }

    @Test fun anchoredAttentionRendersOriginalSlotsAndHeaderWithLatestStateAndDeepLink() {
        val first = approval(a)
        val second = approval(b)
        val initial = ReadingList(context, buildAttentionRows(listOf(first, second)))
        val changed = reply(first)
        val latest = listOf(second, changed)
        val held = initial.refresh(latest)
        assertEquals(initial.items.map { it.renderKey }, held.items.map { it.renderKey })
        assertEquals(listOf(AttentionRow.Header(WorkState.APPROVAL_REQUESTED, "待审批"),
            AttentionRow.Entry(changed, first.key), AttentionRow.Entry(second)), held.items)
        val card = (held.items[1] as AttentionRow.Entry).entry
        assertEquals(WorkState.AWAITING_REPLY, card.state)
        assertEquals(changed.key, card.pending?.entryKey)
        assertEquals(PendingListChange(0, true), held.pending)
        assertEquals(held, initial.restore(latest))
        assertEquals(held, held.refresh(latest))
        assertEquals(held, held.restore(latest))

        val released = held.refresh(latest, anchored = false)
        assertEquals(listOf(AttentionRow.Header(WorkState.APPROVAL_REQUESTED, "待审批"), AttentionRow.Entry(second),
            AttentionRow.Header(WorkState.AWAITING_REPLY, "等待答复"), AttentionRow.Entry(changed)), released.items)
        assertNull(released.pending)
    }

    @Test fun requestMatchAlwaysPrecedesAnEarlierFailedSlotAndExactMatchAlwaysWins() {
        val request = approval(a)
        val failed = failure(a)
        val changed = reply(request)
        // This order can arise when entries in two anchored sections evolve in place.
        val start = ReadingList<AttentionRow>(context, listOf(AttentionRow.Header(WorkState.FAILED, "明确失败"),
            AttentionRow.Entry(failed), AttentionRow.Header(request.state, "待审批"), AttentionRow.Entry(request)))
        val onlyReply = start.refresh(listOf(changed))
        assertEquals(listOf(AttentionRow.Header(request.state, "待审批"), AttentionRow.Entry(changed, request.key)),
            onlyReply.items)
        assertEquals(PendingListChange(0, true), onlyReply.pending)
        assertEquals(onlyReply, start.restore(listOf(changed)))

        val both = listOf(request, changed, failed)
        val initial = ReadingList(context, buildAttentionRows(both))
        assertEquals(3, both.map { it.key }.distinct().size)
        assertEquals(initial.items.size, initial.items.distinctBy { it.renderKey }.size)
        val held = initial.refresh(listOf(changed, failed))
        assertEquals(buildAttentionRows(listOf(changed, failed)), held.items)
        assertNull(held.pending)
        // The old key returns as a new entry while its render slot still displays the reply.
        val returned = onlyReply.restore(listOf(request, changed))
        assertEquals(onlyReply.items, returned.items)
        assertEquals(PendingListChange(1, true), returned.pending)
        assertEquals(buildAttentionRows(listOf(request, changed)), returned.refresh(listOf(request, changed), false).items)
    }

    @Test fun earlierEvolvedFailureCannotClaimSurvivingRequestsReplyOnALaterUpdate() {
        val dropped = approval(a, "older")
        val staying = approval(a)
        val initial = ReadingList(context, buildAttentionRows(listOf(dropped, staying)))
        val withFailure = initial.refresh(listOf(staying, failure(a)))
        assertEquals(listOf(dropped.key, staying.key), withFailure.items.filterIsInstance<AttentionRow.Entry>()
            .map { it.renderKey })
        assertEquals(failure(a), (withFailure.items[1] as AttentionRow.Entry).entry)
        val latest = listOf(reply(staying))
        val held = withFailure.refresh(latest)
        assertEquals(listOf(AttentionRow.Header(staying.state, "待审批"), AttentionRow.Entry(latest.single(), staying.key)),
            held.items)
        assertEquals(PendingListChange(0, true), held.pending)
        assertEquals(held, withFailure.restore(latest))
    }

    @Test fun attentionHighlightsFollowTheChangedRequestOnASharedRunFor600ms() {
        val first = approval(a)
        val second = approval(a, "r2")
        val initial = RunHighlightTracker().observeAttention(listOf(first, second), 0)
        assertTrue(initial.highlights.isEmpty())
        val changed = reply(first)
        val latest = listOf(second, changed)
        val held = initial.observeAttention(latest, 10)
        assertEquals(mapOf(changed.key to RunHighlight(WorkState.AWAITING_REPLY, 10)), held.highlights)
        assertEquals(held.highlights, held.observeAttention(latest, 609).highlights)
        assertTrue(held.observeAttention(latest, 610).highlights.isEmpty())
        val failed = failure(a)
        assertEquals(mapOf(failed.key to RunHighlight(WorkState.FAILED, 650)),
            held.observeAttention(listOf(second, failed), 650).highlights)
    }

    @Test fun restoredFailureAndNewRequestKeepOriginalSlotAndOnlyCountNewCards() {
        val first = approval(a)
        val second = approval(b)
        val initial = ReadingList(context, buildAttentionRows(listOf(first, second)))
        val failed = failure(a)
        val held = initial.restore(listOf(second, failed))
        assertEquals(initial.items.map { it.renderKey }, held.items.map { it.renderKey })
        assertEquals(listOf(failed, second), held.items.filterIsInstance<AttentionRow.Entry>().map { it.entry })
        assertEquals(PendingListChange(0, true), held.pending)
        assertEquals(held, initial.refresh(listOf(second, failed)))
        val next = reply(approval(a, "different"))
        val evolved = held.restore(listOf(second, next))
        assertEquals(AttentionRow.Entry(next, first.key), evolved.items[1])
        assertEquals(PendingListChange(0, true), evolved.pending)
        assertEquals(evolved, held.refresh(listOf(second, next)))

        val replacement = listOf(approval(c), failure(c))
        val gone = held.restore(replacement)
        assertTrue(gone.items.isEmpty())
        assertEquals(PendingListChange(2, false), gone.pending)
        assertEquals(gone, held.refresh(replacement))
        assertEquals(gone, gone.refresh(replacement))
    }

    @Test fun replacementNoticeSurvivesRemeasureAtTopAndTwoTabRoundTripsUntilRelease() {
        val original = ReadingList(context, buildAttentionRows(listOf(approval(a), approval(b))))
        val replacement = listOf(approval(c), failure(run("d")))
        fun ReadingList<AttentionRow>.anchored(scrolled: Boolean, releasing: Boolean = false) =
            isReadingAnchored(scrolled, releasing, holdsEmptyReplacementFor(context))
        val expected = ReadingList<AttentionRow>(context, emptyList(), PendingListChange(2, false))
        var held = original.refresh(replacement, original.anchored(scrolled = true))
        assertEquals(expected, held)
        // Only the page title remains; measurement resets both the index and offset to zero.
        repeat(2) {
            val anchored = held.anchored(scrolled = false)
            held = held.refresh(replacement, anchored)
            assertEquals(expected, held)
            val encoded = held.savedAnchor(anchored, AttentionRow::anchorKey).encode()
            assertEquals(listOf(context.saveKey()), encoded)
            held = held.restore(replacement, scrolled = false, encoded = encoded)
            assertEquals(expected, held)
        }
        val anchored = held.anchored(scrolled = false, releasing = true)
        assertFalse(anchored)
        val clicked = context.copy(releaseGeneration = context.releaseGeneration + 1)
        val released = held.refresh(replacement, anchored, clicked)
        assertEquals(ReadingList(clicked, buildAttentionRows(replacement)), released)
        val cleared = released.savedAnchor(anchored, AttentionRow::anchorKey).encode()
        assertEquals(emptyList<String>(), cleared)
        assertEquals(SavedAnchor(null, null), savedAnchorSaver.restore(cleared)?.value)
        val empty = held.refresh(emptyList(), held.anchored(scrolled = false))
        assertEquals(ReadingList<AttentionRow>(context, emptyList()), empty)
        assertFalse(empty.anchored(scrolled = false))
        assertEquals(cleared, empty.savedAnchor(true, AttentionRow::anchorKey).encode())
    }

    @Test fun scrollingBackToTopWithASurvivingCardReleasesTheReplacement() {
        val latest = listOf(b, c)
        val held = initial.observe(latest)
        assertEquals(listOf(b), held.items)
        assertEquals(PendingListChange(1, false), held.pending)
        val anchored = isReadingAnchored(scrolled = false, releasing = false, held.holdsEmptyReplacementFor(context))
        assertEquals(ReadingList(context, latest), held.observe(latest, anchored))
    }

    @Test fun anchoredTreeGuidesFollowOnlyEarlierSurvivingParents() {
        val d = run("d").copy(parentRunId = "a")
        val runs = listOf(a, b.copy(parentRunId = "a"), c.copy(parentRunId = "b"), d)
        val ids = runs.map { it.runId }
        val project = MonitorProject("p", listOf(TaskGroup("T", ids)), emptyList())
        fun rows(order: List<String>): List<ProjectTreeRow.RunItem> =
            buildProjectTree(listOf(project), runs.associateBy { it.runId }, emptySet(),
                order.withIndex().associate { "run/${it.value}" to it.index }).filterIsInstance<ProjectTreeRow.RunItem>()
        val tree = rows(ids)
        assertEquals(ids, tree.map { it.run.runId })
        assertEquals(listOf(true, false, true, true), tree.map { it.isLastChild })
        assertEquals(listOf(emptyList(), listOf(false), listOf(false, true), listOf(false)), tree.map { it.ancestorGuides })
        val orphan = rows(listOf("a", "c", "d"))
        assertEquals(listOf("a", "c", "d"), orphan.map { it.run.runId })
        assertEquals(listOf(emptyList<Boolean>(), emptyList(), emptyList()), orphan.map { it.ancestorGuides })
        assertTrue(orphan.all { it.isLastChild })
        // Intervening root a closes b, so c can no longer attach to it.
        assertEquals(emptyList<Boolean>(), rows(listOf("b", "a", "c", "d"))[2].ancestorGuides)
    }

    @Test fun committingReadingListAndHighlightHistoryDoesNotWriteComposeState() {
        val reading = CommittedValue(initial)
        val highlights = CommittedValue(RunHighlightTracker())
        val next = initial.observe(listOf(b, a))
        val tracker = highlights.value.observe(listOf(a), 10)
        val writes = mutableListOf<Any>()
        Snapshot.observe(null, { writes.add(it) }) {
            reading.commit(next)
            highlights.commit(tracker)
        }
        assertSame(next, reading.value)
        assertSame(tracker, highlights.value)
        assertTrue(writes.isEmpty())
    }

    @Test fun restoreReadingListRetainsDeferredPrependAcrossTabRoundTrip() {
        val latest = listOf(c, a, b)
        val savedKeys = listOf("a", "b")
        val restored = restoreReadingList(savedKeys, context.saveKey(), latest, context, anchored = true, MonitorRun::runId)
        assertEquals(listOf(a, b), restored.items)
        assertEquals(PendingListChange(1, false), restored.pending)
        val atTop = restoreReadingList(savedKeys, context.saveKey(), latest, context, anchored = false, MonitorRun::runId)
        assertEquals(latest, atTop.items)
        assertNull(atTop.pending)
        val wrongFilter = restoreReadingList(savedKeys, context.saveKey(), latest,
            context.copy(filter = RunFilter.FAILED), anchored = true, MonitorRun::runId)
        assertEquals(latest, wrongFilter.items)
        assertNull(wrongFilter.pending)
    }
}
