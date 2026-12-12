package dev.agentmonitor

import java.net.URI
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ControlV2NotificationTest {

    private val snapshot = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING)).received.snapshot
    private val observed = snapshot.pendingItems.single { it.workState == WorkState.APPROVAL_REQUESTED }
        .copy(runId = CONTROL_RUN_ID, requestId = "observed-request-alias")
    private val matchingSnapshot = snapshot.copy(pendingItems = listOf(observed))

    @Test
    fun quickApprovalSelectionRequiresEnabledDirectControlScope() {
        fun select(state: ControlState = controlState(), profile: String? = QUICK_PROFILE_ID, enabled: Boolean = true) =
            selectQuickApprovalAction(state, profile, enabled, matchingSnapshot)

        assertNull(select(enabled = false))
        assertNull(select(profile = null))
        assertNull(select(controlState(enabled = false)))
        assertNull(select(controlState(scope = ControlScope.ANSWER_ONLY)))
        assertNull(select(controlState(scope = ControlScope.READ_ONLY)))
        val question = actionFor(kind = ControlActionKind.QUESTION, allowed = listOf(ControlKind.REPLY))
        assertNull(select(controlState(actions = listOf(question))))

        val spec = requireNotNull(select())
        assertEquals(QUICK_PROFILE_ID, spec.profileId)
        assertEquals(CONTROL_ACTION_ID, spec.actionId)
        assertEquals(CONTROL_CREATED_AT, spec.expectedCreatedAt)
        assertEquals("批准写入文件", spec.title)
        assertTrue(spec.allowApprove)
        assertTrue(spec.allowDeny)
        val approveOnly = actionFor(allowed = listOf(ControlKind.APPROVE))
        val narrowed = requireNotNull(select(controlState(actions = listOf(approveOnly, question))))
        assertTrue(narrowed.allowApprove)
        assertFalse(narrowed.allowDeny)
    }

    @Test
    fun concurrentActionsOrUnconfirmedObservationHideBothButtons() {
        val actions = listOf(actionFor(), actionFor().copy(actionId = "other-action"))
        assertNull(selectQuickApprovalAction(controlState(actions), QUICK_PROFILE_ID, true, matchingSnapshot))
        val other = observed.copy(runId = "other-run")
        for (items in listOf(emptyList(), listOf(other), listOf(observed, other), listOf(observed, observed.copy(requestId = "second")))) {
            assertNull(selectQuickApprovalAction(controlState(), QUICK_PROFILE_ID, true, snapshot.copy(pendingItems = items)))
        }
        assertNull(selectQuickApprovalAction(controlState(), QUICK_PROFILE_ID, true, null))
    }

    @Test
    fun pendingIntentIdentityDependsOnEveryPinnedField() {
        val target = NotificationControlIntentData("host /+#", CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)
        val variants = listOf(
            target, target.copy(profileId = "host%20/+#"), target.copy(actionId = "act-2"),
            target.copy(expectedCreatedAt = "2026-12-04T00:00:09Z"), target.copy(kind = ControlKind.DENY),
        )
        val uri = URI(target.dataUri)
        assertEquals("agentmonitor-ctrl", uri.scheme)
        assertEquals("approve", uri.host)
        assertEquals("/host%20%2F%2B%23/$CONTROL_ACTION_ID", uri.rawPath)
        assertEquals("created=$CONTROL_CREATED_AT", uri.query)
        assertEquals(variants.size, variants.map { it.dataUri }.distinct().size)
        assertEquals(variants.size, variants.map { it.requestCode }.distinct().size)
        assertEquals(target.dataUri, target.copy().dataUri)
        assertEquals(target.requestCode, target.copy().requestCode)
    }

    @Test
    fun missingKeyguardManagerBlocksApproval() {
        assertTrue(isDeviceKeyguardLocked(null))
    }

    @Test
    fun changeDuringStateFetchReleasesUnissuedClaimWithoutPosting() = runBlocking {
        for (change in listOf("lock", "disable", "disconnect", "switch profile")) {
            var changed = false
            val journal = ControlJournalStore()
            val handler = quickHandler(
                journal,
                enabled = { !(changed && change == "disable") },
                online = { !(changed && change == "disconnect") },
                locked = { changed && change == "lock" },
                profile = { if (changed && change == "switch profile") "other-host" else QUICK_PROFILE_ID },
                fetch = {
                    assertEquals(ControlJournalStatus.CLAIMED, journal.entries().single().status)
                    changed = true
                    ControlStateFetchResult.Success(controlState())
                },
                onState = { error("blocked click must not publish fetched state") },
                submit = { error("blocked click must not POST") },
            )
            val expected = if (change == "lock") NotificationControlOutcome.BLOCKED_LOCKED else NotificationControlOutcome.BLOCKED_OFFLINE
            assertEquals(change, expected, handler.quickApprove())
            assertTrue(change, journal.entries().isEmpty())
        }
    }

    @Test
    fun cancelledStateFetchReleasesUnissuedClaim() = runBlocking {
        val journal = ControlJournalStore()
        val handler = quickHandler(
            journal,
            fetch = { throw CancellationException("service stopped") },
            submit = { error("cancelled click must not POST") },
        )
        val failure = runCatching { handler.quickApprove() }.exceptionOrNull()
        assertTrue(failure is CancellationException)
        assertTrue(journal.entries().isEmpty())
    }

    @Test
    fun finalCheckCatchesRelockImmediatelyBeforeSubmission() = runBlocking {
        var locked = false
        val journal = ControlJournalStore()
        val handler = quickHandler(
            journal, locked = { locked },
            fetch = { ControlStateFetchResult.Success(controlState()) },
            onState = { locked = true },
            submit = { error("blocked click must not POST") },
        )
        assertEquals(NotificationControlOutcome.BLOCKED_LOCKED, handler.quickApprove())
        assertTrue(journal.entries().isEmpty())
    }

    @Test
    fun secondApprovalArrivingAfterRenderRequiresInAppSelection() = runBlocking {
        val journal = ControlJournalStore()
        val handler = quickHandler(
            journal,
            fetch = { ControlStateFetchResult.Success(controlState(listOf(actionFor(), actionFor().copy(actionId = "other")))) },
            submit = { error("ambiguous click must not POST") },
        )
        assertEquals(NotificationControlOutcome.BLOCKED_STALE_STATE, handler.quickApprove())
        assertTrue(journal.entries().isEmpty())
    }

    @Test
    fun quickApprovalBlocksOfflineLockedAndDuplicateClicks() = runBlocking {
        var network = 0
        val journal = ControlJournalStore()
        val probe: suspend () -> ControlStateFetchResult = {
            network++
            ControlStateFetchResult.Unavailable("no")
        }
        for (handler in listOf(
            quickHandler(journal, enabled = { false }, fetch = probe),
            quickHandler(journal, profile = { "other-host" }, fetch = probe),
            quickHandler(journal, online = { false }, fetch = probe),
        )) {
            assertEquals(
                NotificationControlOutcome.BLOCKED_OFFLINE,
                handler.quickApprove(),
            )
        }
        assertEquals("defence 1 must not touch the network", 0, network)
        assertTrue(journal.entries().isEmpty())

        val lockedJournal = ControlJournalStore()
        val locked = quickHandler(lockedJournal, locked = { true }, fetch = probe)
        assertEquals(
            NotificationControlOutcome.BLOCKED_LOCKED,
            locked.quickApprove(),
        )
        assertEquals(0, network)
        assertTrue("defence 2 must not occupy the journal", lockedJournal.entries().isEmpty())

        journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.DENY)
        assertEquals(
            NotificationControlOutcome.BLOCKED_DUPLICATE,
            quickHandler(journal, fetch = probe)
                .quickApprove(),
        )
        assertEquals(0, network)

        val gate = CompletableDeferred<ControlStateFetchResult>()
        val entered = CompletableDeferred<Unit>()
        val concurrent = ControlJournalStore()
        var submits = 0
        val first = quickHandler(
            concurrent,
            fetch = {
                entered.complete(Unit)
                gate.await()
            },
            submit = {
                submits++
                ControlSubmitResult.Applied(CONTROL_COMMAND_ID)
            },
        )
        val second = quickHandler(concurrent, fetch = { error("duplicate must not read state") })
        val running = async(Dispatchers.Default) {
            first.quickApprove()
        }
        entered.await()
        assertEquals(
            NotificationControlOutcome.BLOCKED_DUPLICATE,
            second.quickApprove(),
        )
        gate.complete(ControlStateFetchResult.Success(controlState()))
        assertEquals(NotificationControlOutcome.APPLIED, running.await())
        assertEquals("defence 3 must submit exactly once", 1, submits)
    }

    @Test
    fun quickApprovalBlocksStaleStateAndChangedPins() = runBlocking {
        var submits = 0
        val staleDelays = mutableListOf<Long>()
        var staleRefresh = 0
        val staleJournal = ControlJournalStore()
        val stale = quickHandler(
            staleJournal,
            delays = staleDelays,
            refresh = { staleRefresh++ },
            fetch = { ControlStateFetchResult.Success(controlState(actions = emptyList())) },
            submit = {
                submits++
                ControlSubmitResult.Applied(CONTROL_COMMAND_ID)
            },
        )
        assertEquals(
            NotificationControlOutcome.BLOCKED_STALE_STATE,
            stale.quickApprove(),
        )
        assertEquals("defence 4 must not submit", 0, submits)
        assertEquals(listOf(1_500L), staleDelays)
        assertEquals(1, staleRefresh)
        assertEquals(
            ControlJournalStatus.ALREADY_RESOLVED,
            staleJournal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status,
        )

        val pinDelays = mutableListOf<Long>()
        var pinRefresh = 0
        val pinJournal = ControlJournalStore()
        val moved = quickHandler(
            pinJournal,
            delays = pinDelays,
            refresh = { pinRefresh++ },
            fetch = {
                ControlStateFetchResult.Success(
                    controlState(actions = listOf(actionFor(createdAt = "2026-12-04T00:00:09Z"))),
                )
            },
            submit = {
                submits++
                ControlSubmitResult.Applied(CONTROL_COMMAND_ID)
            },
        )
        assertEquals(
            NotificationControlOutcome.BLOCKED_PIN_MISMATCH,
            moved.quickApprove(),
        )
        assertEquals("defence 5 must not submit", 0, submits)
        assertEquals(listOf(1_500L), pinDelays)
        assertEquals(1, pinRefresh)
        assertEquals(
            ControlJournalStatus.REJECTED,
            pinJournal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status,
        )

        val narrowed = quickHandler(
            ControlJournalStore(),
            fetch = {
                ControlStateFetchResult.Success(
                    controlState(actions = listOf(actionFor(allowed = listOf(ControlKind.DENY)))),
                )
            },
            submit = {
                submits++
                ControlSubmitResult.Applied(CONTROL_COMMAND_ID)
            },
        )
        assertEquals(
            NotificationControlOutcome.BLOCKED_PIN_MISMATCH,
            narrowed.quickApprove(),
        )
        assertEquals(0, submits)
    }

    @Test
    fun quickApprovalAppliesOnceAndDebouncesGhostNotificationCleanup() = runBlocking {
        val journal = ControlJournalStore(idGenerator = { CONTROL_COMMAND_ID })
        val delays = mutableListOf<Long>()
        var refreshes = 0
        val submitted = AtomicReference<ControlCommandRequest?>(null)
        val synced = AtomicReference<ControlState?>(null)
        val handler = quickHandler(
            journal,
            delays = delays,
            refresh = { refreshes++ },
            onState = { synced.set(it) },
            fetch = { ControlStateFetchResult.Success(controlState()) },
            submit = {
                submitted.set(it)
                ControlSubmitResult.Applied(CONTROL_COMMAND_ID)
            },
        )
        assertEquals(
            NotificationControlOutcome.APPLIED,
            handler.quickApprove(),
        )
        val request = requireNotNull(submitted.get())
        assertEquals(CONTROL_COMMAND_ID, request.commandId)
        assertEquals(CONTROL_ACTION_ID, request.actionId)
        assertEquals(ControlKind.APPROVE, request.kind)
        assertEquals(CONTROL_CREATED_AT, request.expectedCreatedAt)
        assertNull("quick approval never attaches answer_text", request.answerText)
        assertEquals("defence 6 debounces the ghost notification", listOf(1_500L), delays)
        assertEquals(1, refreshes)
        assertEquals(
            ControlJournalStatus.APPLIED,
            journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status,
        )
        assertNotNull(synced.get())
    }

    @Test
    fun cancelledCommandSubmitTransitionsToUnknownAndReconcilesOriginalCommandId() = runBlocking {
        val ids = ArrayDeque(listOf("cmd-notif-1", "cmd-should-not-mint"))
        val journal = ControlJournalStore(idGenerator = { ids.removeFirst() })
        val submitEntered = CompletableDeferred<ControlCommandRequest>()
        val hangSubmit = CompletableDeferred<ControlSubmitResult>()
        var submits = 0
        var queries = 0
        val handler = quickHandler(
            journal = journal,
            fetch = { ControlStateFetchResult.Success(controlState()) },
            submit = { req ->
                submits++
                submitEntered.complete(req)
                hangSubmit.await()
            },
            query = { commandId ->
                queries++
                assertEquals("cmd-notif-1", commandId)
                ControlQueryResult.Found(recordFor(ControlCommandStatus.APPLIED).copy(commandId = commandId))
            },
        )

        val job = async(Dispatchers.Default) { handler.quickApprove() }
        val firstRequest = submitEntered.await()
        assertEquals("cmd-notif-1", firstRequest.commandId)
        job.cancel()
        val cancellation = runCatching { job.await() }.exceptionOrNull()
        assertTrue(cancellation is CancellationException)

        val afterCancel = journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)
        assertEquals(ControlJournalStatus.UNKNOWN, afterCancel?.status)
        assertEquals("cmd-notif-1", afterCancel?.commandId)

        assertEquals(NotificationControlOutcome.APPLIED, handler.quickApprove())
        assertEquals("reconcile must not re-POST", 1, submits)
        assertEquals(1, queries)
        assertEquals(ControlJournalStatus.APPLIED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)
    }

    @Test
    fun notificationReconcileUnlocksOn404NotFoundWithoutAutoRepostingAndAllowsRetry() = runBlocking {
        val ids = ArrayDeque(listOf("cmd-n1", "cmd-n2"))
        val journal = ControlJournalStore(idGenerator = { ids.removeFirst() })
        val submitEntered = CompletableDeferred<Unit>()
        val hangFirst = CompletableDeferred<ControlSubmitResult>()
        var firstAttempt = true
        var submits = 0
        var queryResult: ControlQueryResult = ControlQueryResult.Unavailable("offline")
        val feedbacks = mutableListOf<Pair<String, Boolean>>()
        val handler = ControlNotificationActionHandler(
            isQuickApprovalEnabled = { true },
            isLiveDirectOnline = { true },
            isDeviceLocked = { false },
            currentProfileId = { QUICK_PROFILE_ID },
            journal = journal,
            fetchLatestState = { ControlStateFetchResult.Success(controlState()) },
            submitCommand = { req ->
                submits++
                if (firstAttempt) {
                    submitEntered.complete(Unit)
                    hangFirst.await()
                } else {
                    ControlSubmitResult.Applied(req.commandId)
                }
            },
            queryCommand = { queryResult },
            onFeedback = { msg, err -> feedbacks += msg to err },
            delayFn = {},
        )

        val cancelledJob = async(Dispatchers.Default) { handler.quickApprove() }
        submitEntered.await()
        cancelledJob.cancel()
        runCatching { cancelledJob.await() }
        assertEquals(ControlJournalStatus.UNKNOWN, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)

        // Unavailable keeps UNKNOWN locked.
        firstAttempt = false
        assertEquals(NotificationControlOutcome.UNCERTAIN, handler.quickApprove())
        assertEquals(1, submits)
        assertEquals(ControlJournalStatus.UNKNOWN, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)

        // Explicit 404 NotFound unlocks the journal without auto-POSTing; the next tap succeeds with cmd-n2.
        queryResult = ControlQueryResult.NotFound
        assertEquals(NotificationControlOutcome.UNCERTAIN, handler.quickApprove())
        assertEquals(1, submits)
        assertNull(journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT))
        assertTrue(feedbacks.last().first.contains("未查到此前命令记录"))

        assertEquals(NotificationControlOutcome.APPLIED, handler.quickApprove())
        assertEquals(2, submits)
        assertEquals("cmd-n2", journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.commandId)
        assertEquals(ControlJournalStatus.APPLIED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)
    }
}
