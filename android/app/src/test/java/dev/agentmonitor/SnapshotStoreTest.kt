package dev.agentmonitor

import java.time.Instant
import java.time.ZoneId
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class SnapshotStoreTest {
    private val firstReceipt = Instant.parse("2026-12-04T04:01:00Z")
    private val secondReceipt = firstReceipt.plusSeconds(2)
    private val run = MonitorRun(
        source = Source.CODEX_CLI, projectId = "project", worktreeId = null, taskId = null,
        taskIdConfirmed = false, runId = "run-1", parentRunId = null, sessionId = "s1",
        turnId = "turn", workState = WorkState.RUNNING,
        capabilities = Capabilities(Coverage.UNKNOWN, Coverage.UNKNOWN), lastToolError = null,
        stateObservedAt = "2026-12-04T04:00:00Z",
    )
    private val approval = PendingItem(
        projectId = "project", runId = "run-1", sessionId = "s1", turnId = "turn",
        requestId = "r1", workState = WorkState.APPROVAL_REQUESTED,
        waitingSince = "2026-12-04T04:00:00.100Z",
    )

    @Test
    fun higherVersionAtomicallyReplacesAndOmittedWaitsDisappear() {
        val store = SnapshotStore()
        assertNull(store.current.value)
        assertEquals(MergeOutcome.ACCEPTED, store.install(snapshot(4, listOf(approval)), firstReceipt))
        assertEquals(MergeOutcome.ACCEPTED, store.install(snapshot(5), secondReceipt))
        val installed = requireNotNull(store.current.value)
        assertEquals(5L, installed.snapshot.snapshotVersion)
        assertEquals(secondReceipt, installed.receivedAt)
        assertTrue(installed.snapshot.pendingItems.isEmpty())
    }

    @Test
    fun olderAndEqualVersionsPreserveTheWholeLocalCopyAndReceipt() {
        val store = SnapshotStore()
        assertEquals(MergeOutcome.ACCEPTED, store.install(snapshot(4), firstReceipt))
        val installed = store.current.value
        assertEquals(MergeOutcome.REJECTED_STALE_VERSION, store.install(snapshot(3), secondReceipt))
        assertEquals(MergeOutcome.REJECTED_STALE_VERSION, store.install(snapshot(4, listOf(approval)), secondReceipt))
        assertSame(installed, store.current.value)
        assertEquals(firstReceipt, store.current.value?.receivedAt)
    }

    @Test
    fun approvalsAreFirstAndTimesAreComparedAsInstants() {
        val reply = approval.copy(requestId = "reply", workState = WorkState.AWAITING_REPLY,
            waitingSince = "2026-12-04T03:00:00Z")
        val earlierApproval = approval.copy(requestId = null, waitingSince = "2026-12-04T04:00:00Z")
        val tiedApproval = approval.copy(requestId = "r2", waitingSince = "2026-12-04T04:00:00.1Z")
        assertEquals(listOf(earlierApproval, approval, tiedApproval, reply),
            DisplayMapper.pending(listOf(reply, tiedApproval, approval, earlierApproval)))
    }

    @Test
    fun disconnectedAndStaleLinksKeepThePreviousWorkAndWaits() {
        val view = snapshot(4, listOf(approval))
        val store = SnapshotStore()
        assertEquals(MergeOutcome.ACCEPTED, store.install(view, firstReceipt))
        assertEquals(LinkHealth.RELAY_DISCONNECTED, DisplayMapper.link(TransportState.DISCONNECTED, view))
        assertEquals(LinkHealth.UNSYNCED, DisplayMapper.link(TransportState.UNSYNCED, view))
        val stale = view.copy(snapshotVersion = 5, linkHealth = LinkHealth.COLLECTOR_STALE)
        assertEquals(MergeOutcome.ACCEPTED, store.install(stale, secondReceipt))
        assertEquals(LinkHealth.COLLECTOR_STALE, DisplayMapper.link(TransportState.CONNECTED, stale))
        assertEquals(WorkState.RUNNING, store.current.value?.snapshot?.runs?.single()?.workState)
        assertEquals(listOf(approval), store.current.value?.snapshot?.pendingItems)
    }

    @Test
    fun displayUsesClosedLabelsMasksUnsafeIdsAndLocalizesAbsoluteTime() {
        assertEquals("工具不可用", DisplayMapper.error(ToolErrorCode.UNAVAILABLE))
        assertEquals("等待答复", DisplayMapper.work(WorkState.AWAITING_REPLY))
        assertEquals("Codex CLI", DisplayMapper.source(Source.CODEX_CLI))
        assertEquals("已隐藏", DisplayMapper.alias("/private/example"))
        assertEquals("已隐藏", DisplayMapper.alias("sh -c command"))
        assertEquals("已隐藏", DisplayMapper.alias("line1\nline2"))
        assertEquals("运行中 · 已隐藏", DisplayMapper.runLine(run.copy(runId = "private payload")))
        assertEquals("run-1", DisplayMapper.alias("run-1"))
        assertTrue(DisplayMapper.time("2026-12-04T04:00:00Z", ZoneId.of("Asia/Shanghai"))
            .startsWith("2026-12-04 12:00:00"))
    }

    @Test
    fun invalidWireSnapshotsAndCachesPreserveTheLastReceipt() {
        val store = SnapshotStore()
        val raw = Raw.snapshot(4, 1)
        assertEquals(MergeOutcome.ACCEPTED, store.restoreCache(raw, firstReceipt.toString()))
        val original = store.current.value
        val newer = Raw.snapshot(5, 2)
        val mutations = listOf(
            "2026-12-04T01:02:03.123456Z" to "2026-02-30T00:00:00Z",
            Raw.time to "2026-12-04T00:00:00+00:00",
            Raw.time to "2026-12-04T00:00:00",
            Raw.time to "2026-12-04t00:00:00Z",
            Raw.time to "2026-12-04T24:00:00Z",
            Raw.time to "2026-12-04T00:00:00.1234567Z",
            "\"project_id\":\"p\"" to "\"project_id\":\"p/q\"",
            "\"authority_id\":\"A\"" to "\"authority_id\":\"库\"",
            "\"pending_attention_count\":1" to "\"pending_attention_count\":-1",
            "\"supported\":0" to "\"supported\":-1",
            "\"waiting_since\":\"${Raw.time}\"" to "\"waiting_since\":\"bad\"",
            "\"state_observed_at\":\"${Raw.time}\"" to "\"state_observed_at\":\"bad\"",
            "\"observed_at\":\"${Raw.time}\"" to "\"observed_at\":\"bad\"",
            "\"event_id\":\"tool-err\"" to "\"event_id\":\"tool/err\"",
            "\"mac_last_seen_at\":\"${Raw.time}\"" to "\"mac_last_seen_at\":\"bad\"",
            "\"data_as_of\":null" to "\"data_as_of\":\"bad\"",
            "approval_requested" to "running",
            "approval_requested" to "failed",
            Raw.project to "${Raw.project},${Raw.project}",
            Raw.run to "${Raw.run},${Raw.run}",
            Raw.task to "${Raw.task},${Raw.task}",
            Raw.session to "${Raw.session},${Raw.session}",
            Raw.pending to "${Raw.pending},${Raw.pending}",
            "\"run_ids\":[\"r\"]" to "\"run_ids\":[\"absent\"]",
            "\"task_id_confirmed\":false" to "\"task_id_confirmed\":true",
            "\"task_id\":null" to "\"task_id\":\"unconfirmed\"",
            "\"read_only\":true" to "\"read_only\":false",
            "\"protocol_version\":1" to "\"protocol_version\":\"1\"",
            "\"link_health\":\"online\"" to "\"link_health\":\"other\"",
            "\"snapshot_version\":5" to "\"snapshot_version\":0",
            "\"cursor_seq\":2" to "\"cursor_seq\":-1",
            "\"data_as_of\":null," to "",
            "\"data_as_of\":null" to "\"data_as_of\":null,\"extra\":123",
        )
        for ((from, to) in mutations) {
            assertTrue("Fixture missing $from", from in newer)
            val bad = newer.replace(from, to)
            assertThrows(IllegalArgumentException::class.java) { WireProtocol.snapshot(bad) }
            assertEquals(from, MergeOutcome.REJECTED_INVALID, store.restoreCache(bad, secondReceipt.toString()))
            assertSame(original, store.current.value)
        }
        val badModel = WireProtocol.snapshot(newer).copy(runs = emptyList())
        assertEquals(MergeOutcome.REJECTED_INVALID, store.install(badModel, secondReceipt))
        assertEquals(MergeOutcome.REJECTED_INVALID, store.resetBaseline(badModel, secondReceipt))
        assertEquals(MergeOutcome.REJECTED_INVALID, store.restoreCache(raw, "bad receipt"))
        assertSame(original, store.current.value)
    }

    @Test
    fun ungroupedRunIsRejectedOnInstallAndRawCacheRestore() {
        val store = SnapshotStore()
        assertEquals(MergeOutcome.ACCEPTED, store.restoreCache(Raw.snapshot(4, 1), firstReceipt.toString()))
        val original = requireNotNull(store.current.value)
        val raw = Raw.snapshot(5, 2).replace(Raw.session, Raw.ungroupedSession)
        val model = Json.decodeFromString(MonitorSnapshot.serializer(), raw)
        assertEquals(MergeOutcome.REJECTED_INVALID, store.install(model, secondReceipt))
        assertSame(original, store.current.value)
        assertEquals(firstReceipt, store.current.value?.receivedAt)
        assertEquals(MergeOutcome.REJECTED_INVALID, store.restoreCache(raw, secondReceipt.toString()))
        assertSame(original, store.current.value)
        assertEquals(firstReceipt, store.current.value?.receivedAt)
    }

    @Test
    fun groupAndPendingOwnershipAreCheckedForInstallAndRawCache() {
        val independent = Raw.snapshot(5, 2)
        val member = """"run_ids":["r"]"""
        val empty = """"run_ids":[]"""
        val taskProject = Raw.project.replace(Raw.session, Raw.session.replace(member, empty))
            .replace(Raw.task, Raw.task.replace(empty, member))
        val confirmedRun = Raw.run.replace(""""task_id":null,"task_id_confirmed":false""",
            """"task_id":"task","task_id_confirmed":true""")
        val confirmed = independent.replace(Raw.project, taskProject).replace(Raw.run, confirmedRun)
        val duplicate = """"run_ids":["r","r"]"""
        fun pending(field: String, value: String, replacement: String) =
            independent.replace(Raw.pending, Raw.pending.replace("\"$field\":\"$value\"", "\"$field\":\"$replacement\""))

        val invalid = mapOf(
            "duplicate in task" to confirmed.replace(member, duplicate),
            "duplicate in independent session" to independent.replace(member, duplicate),
            "shared across groups" to confirmed.replace(empty, member),
            "wrong project in task" to confirmed.replaceFirst(""""project_id":"p"""", """"project_id":"q""""),
            "wrong project in session" to independent.replaceFirst(Raw.project, Raw.project.replace("\"p\"", "\"q\"")),
            "wrong task" to confirmed.replaceFirst(""""task_id":"task"""", """"task_id":"other""""),
            "unconfirmed run in task" to independent.replace(Raw.project, taskProject),
            "confirmed run in independent session" to independent.replace(Raw.run, confirmedRun),
            "wrong session" to independent.replace(Raw.session, Raw.session.replace("\"s\"", "\"other\"")),
            "missing pending run" to pending("run_id", "r", "missing"),
            "wrong pending project" to pending("project_id", "p", "other"),
            "wrong pending session" to pending("session_id", "s", "other"),
        )
        val store = SnapshotStore()
        assertEquals(MergeOutcome.ACCEPTED, store.restoreCache(Raw.snapshot(4, 1), firstReceipt.toString()))
        val original = requireNotNull(store.current.value)
        for ((label, raw) in invalid) {
            val model = Json.decodeFromString(MonitorSnapshot.serializer(), raw)
            assertEquals(label, MergeOutcome.REJECTED_INVALID, store.install(model, secondReceipt))
            assertSame(label, original, store.current.value)
            assertEquals(label, MergeOutcome.REJECTED_INVALID, store.restoreCache(raw, secondReceipt.toString()))
            assertSame(label, original, store.current.value)
            assertEquals(label, firstReceipt, store.current.value?.receivedAt)
        }

        val oldTurn = pending("turn_id", "t", "earlier")
        for (raw in listOf(confirmed, oldTurn)) {
            val model = WireProtocol.snapshot(raw)
            assertEquals(MergeOutcome.ACCEPTED, SnapshotStore().install(model, secondReceipt))
            val restored = SnapshotStore()
            assertEquals(MergeOutcome.ACCEPTED, restored.restoreCache(raw, secondReceipt.toString()))
            assertEquals(ReceivedSnapshot(model, secondReceipt), restored.current.value)
        }
    }

    @Test
    fun damagedCacheOnColdStartLeavesStoreEmptyAndValidPendingKeysStayDistinct() {
        val store = SnapshotStore()
        assertEquals(MergeOutcome.REJECTED_INVALID, store.restoreCache("{", firstReceipt.toString()))
        assertNull(store.current.value)
        val variants = listOf(approval.copy(requestId = null), approval.copy(requestId = "null"),
            approval.copy(runId = "r:a", sessionId = "s"), approval.copy(runId = "r", sessionId = "a:s"))
        assertEquals(variants.size, variants.map { it.listKey() }.toSet().size)
    }

    @Test
    fun onlyExplicitReplacementCanSwitchAuthorityIncludingLegacyCache() {
        val store = SnapshotStore()
        val legacy = Raw.snapshot(12, 1).replace(""""authority_id":"A",""", "")
        assertEquals(MergeOutcome.ACCEPTED, store.restoreCache(legacy, firstReceipt.toString()))
        val next = WireProtocol.snapshot(Raw.snapshot(1, 0))
        assertEquals(MergeOutcome.REJECTED_AUTHORITY_MISMATCH, store.install(next, secondReceipt))
        assertEquals(firstReceipt, store.current.value?.receivedAt)
        assertEquals(MergeOutcome.RESET_ACCEPTED, store.replaceAuthoritySnapshot(next, secondReceipt))
        assertEquals(MergeOutcome.REJECTED_STALE_VERSION, store.replaceAuthoritySnapshot(next, firstReceipt))
        assertEquals(secondReceipt, store.current.value?.receivedAt)
    }

    private fun snapshot(version: Long, pending: List<PendingItem> = emptyList()): MonitorSnapshot {
        val counts = CoverageCounts(0, 0, 1)
        return MonitorSnapshot(
            protocolVersion = 1, readOnly = true, snapshotVersion = version,
            generatedAt = "2026-12-04T04:00:00Z", macLastSeenAt = "2026-12-04T04:00:00Z",
            dataAsOf = "2026-12-04T04:00:00Z", cursorSeq = version,
            linkHealth = LinkHealth.ONLINE, summary = MonitorSummary(pending.size, 1, 0, 0, 1),
            pendingItems = pending,
            projects = listOf(MonitorProject(
                projectId = run.projectId, tasks = emptyList(),
                independentSessions = listOf(SessionGroup(run.sessionId, listOf(run.runId))),
            )),
            runs = listOf(run),
            capabilitiesSummary = CapabilitiesSummary(counts, counts),
        )
    }
}
