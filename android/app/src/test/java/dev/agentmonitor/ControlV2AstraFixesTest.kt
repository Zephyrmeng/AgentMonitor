package dev.agentmonitor

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ControlV2AstraFixesTest {

    private class StubTransport(
        private val onSubmit: suspend (ControlCommandRequest) -> ControlSubmitResult = {
            ControlSubmitResult.Applied(it.commandId)
        },
        private val onQuery: suspend (String) -> ControlQueryResult = { ControlQueryResult.NotFound },
    ) : ControlTransport {
        override suspend fun fetchState() = ControlStateFetchResult.Unavailable("unused")
        override suspend fun submitCommand(request: ControlCommandRequest) = onSubmit(request)
        override suspend fun queryCommand(commandId: String) = onQuery(commandId)
    }

    @Test
    fun recordOutcomeEnforcesExpectedCommandIdAndNeverDowngradesTerminalToUnknown() {
        val storage = MemoryStringStorage()
        val journal = ControlJournalStore(storage = storage, idGenerator = { "cmd-1" })
        journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)

        assertNull(
            "mismatched commandId must not mutate journal",
            journal.recordOutcome(
                CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.APPLIED, "wrong", "cmd-other",
            ),
        )
        assertEquals(ControlJournalStatus.CLAIMED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)

        val settled = journal.recordOutcome(
            CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.APPLIED, "ok", expectedCommandId = "cmd-1",
        )
        assertEquals(ControlJournalStatus.APPLIED, settled?.status)

        assertNull(
            "late UNKNOWN must never overwrite terminal APPLIED",
            journal.recordOutcome(
                CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.UNKNOWN, "late_timeout", "cmd-1",
            ),
        )
        assertEquals(ControlJournalStatus.APPLIED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)
        assertFalse(journal.releaseUnreceivedUnknown(CONTROL_ACTION_ID, CONTROL_CREATED_AT, "cmd-1"))
        assertEquals(
            ControlJournalStatus.APPLIED,
            ControlJournalStore(storage = storage).entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status,
        )
    }

    @Test
    fun concurrentUiAndNotificationReconcileAfter404UnlockNeverOverwritesFreshCommand() = runBlocking {
        for (lateOldQuery in listOf(
            ControlQueryResult.NotFound,
            ControlQueryResult.Unavailable("late network blip"),
            ControlQueryResult.Found(recordFor(ControlCommandStatus.REJECTED).copy(commandId = "cmd-1", reason = "stale")),
        )) {
            val appScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
            try {
                val ids = ArrayDeque(listOf("cmd-1", "cmd-2"))
                val journal = ControlJournalStore(idGenerator = { ids.removeFirst() })
                journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)
                journal.recordOutcome(
                    CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.UNKNOWN, "interrupted", "cmd-1",
                )

                val notifQueryEntered = CompletableDeferred<String>()
                val releaseNotifQuery = CompletableDeferred<ControlQueryResult>()
                val coordinator = ControlRuntimeCoordinator(
                    scope = appScope,
                    journal = journal,
                    transportFactory = { StubTransport(onQuery = { ControlQueryResult.NotFound }) },
                    delayFn = {},
                )
                coordinator.onDirectStreamAttached(endpointFor(8443))
                coordinator.onControlStateFrame(controlState())

                val notifFeedbacks = mutableListOf<String>()
                val notifHandler = ControlNotificationActionHandler(
                    isQuickApprovalEnabled = { true },
                    isLiveDirectOnline = { true },
                    isDeviceLocked = { false },
                    currentProfileId = { QUICK_PROFILE_ID },
                    journal = journal,
                    fetchLatestState = { ControlStateFetchResult.Success(controlState()) },
                    submitCommand = { error("reconcile path must not POST") },
                    queryCommand = { cid ->
                        notifQueryEntered.complete(cid)
                        releaseNotifQuery.await()
                    },
                    onFeedback = { msg, _ -> notifFeedbacks += msg },
                    delayFn = {},
                )

                val slowNotif = async(Dispatchers.Default) { notifHandler.quickApprove() }
                assertEquals("cmd-1", withTimeout(3_000L) { notifQueryEntered.await() })

                assertIs<ControlSubmitResult.Uncertain>(coordinator.submitAction(actionFor(), ControlKind.APPROVE))
                assertNull(journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT))

                val freshDeny = coordinator.submitAction(actionFor(), ControlKind.DENY, reason = "改选拒绝")
                assertEquals("cmd-2", assertIs<ControlSubmitResult.Applied>(freshDeny).commandId)
                coordinator.clearFeedback()

                releaseNotifQuery.complete(lateOldQuery)
                assertEquals(NotificationControlOutcome.UNCERTAIN, withTimeout(3_000L) { slowNotif.await() })

                val finalEntry = journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)
                assertEquals("cmd-2", finalEntry?.commandId)
                assertEquals(ControlKind.DENY, finalEntry?.kind)
                assertEquals(ControlJournalStatus.APPLIED, finalEntry?.status)
                assertTrue("stale cmd-1 completion must not emit notification feedback", notifFeedbacks.isEmpty())
                assertNull(coordinator.feedback.value)
            } finally {
                appScope.cancel()
            }
        }
    }

    @Test
    fun queryCommandClassifiesOnlyExplicitCommandNotFoundPayloadAsNotFound() = runBlocking {
        ControlTestHttpServer {
            ControlHttpResponse(404, """{"error":"COMMAND_NOT_FOUND","message":"Control command not found."}""")
        }.use { server ->
            val client = server.client()
            try {
                assertEquals(ControlQueryResult.NotFound, client.queryCommand(CONTROL_COMMAND_ID))
                assertIs<ControlQueryResult.Unavailable>(client.queryCommand("bad id with spaces"))
            } finally {
                client.close()
            }
        }

        for (ambiguousBody in listOf("", "<html>404 Not Found</html>", """{"error":"NOT_FOUND"}""")) {
            ControlTestHttpServer { ControlHttpResponse(404, ambiguousBody) }.use { server ->
                val journal = ControlJournalStore(idGenerator = { CONTROL_COMMAND_ID })
                journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)
                journal.recordOutcome(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.UNKNOWN, "timeout")
                val coordinator = ControlRuntimeCoordinator(
                    scope = this, journal = journal, transportFactory = { server.client() },
                )
                coordinator.onDirectStreamAttached(endpointFor(server.port))
                coordinator.onControlStateFrame(controlState())

                assertIs<ControlSubmitResult.Uncertain>(coordinator.submitAction(actionFor(), ControlKind.APPROVE))
                assertEquals(
                    "ambiguous 404 ($ambiguousBody) must keep UNKNOWN locked",
                    ControlJournalStatus.UNKNOWN,
                    journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status,
                )
            }
        }
    }

    @Test
    fun disconnectClearsInFlightImmediatelyAndLateFinallyNeverClearsNewSessionInFlightOrSheet() = runBlocking {
        val appScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
        try {
            val enteredA = CompletableDeferred<Unit>()
            val finishA = CompletableDeferred<ControlSubmitResult>()
            val enteredB = CompletableDeferred<Unit>()
            val finishB = CompletableDeferred<ControlSubmitResult>()
            val coordinator = ControlRuntimeCoordinator(
                scope = appScope,
                journal = ControlJournalStore(),
                transportFactory = { ep ->
                    StubTransport(onSubmit = {
                        if (ep.profileId == "host-a") {
                            enteredA.complete(Unit)
                            finishA.await()
                        } else {
                            enteredB.complete(Unit)
                            finishB.await()
                        }
                    })
                },
                delayFn = {},
            )

            val actionA = actionFor(createdAt = "2026-12-04T00:00:00Z")
            val actionB = actionFor(createdAt = "2026-12-04T00:02:00Z")
            coordinator.onDirectStreamAttached(endpointFor(8443).copy(profileId = "host-a"))
            coordinator.onControlStateFrame(controlState(actions = listOf(actionA)))
            val genA = coordinator.currentConnectionGeneration()
            val jobA = launch(Dispatchers.Default) { coordinator.submitAction(actionA, ControlKind.APPROVE) }
            withTimeout(3_000L) { enteredA.await() }
            assertEquals(setOf(CONTROL_ACTION_ID), coordinator.inFlightActionIds.value)

            coordinator.onStreamDisconnected()
            assertTrue(coordinator.inFlightActionIds.value.isEmpty())

            coordinator.onDirectStreamAttached(endpointFor(9443).copy(profileId = "host-b"))
            coordinator.onControlStateFrame(controlState(actions = listOf(actionB)))
            val genB = coordinator.currentConnectionGeneration()
            assertTrue(genB > genA)
            val jobB = launch(Dispatchers.Default) { coordinator.submitAction(actionB, ControlKind.APPROVE) }
            withTimeout(3_000L) { enteredB.await() }
            assertEquals(setOf(CONTROL_ACTION_ID), coordinator.inFlightActionIds.value)

            val resultA = ControlSubmitResult.Applied("cmd-a")
            finishA.complete(resultA)
            jobA.join()
            assertEquals(setOf(CONTROL_ACTION_ID), coordinator.inFlightActionIds.value)
            assertFalse(
                shouldDismissControlSheetAfterSubmit(
                    resultA, genA, coordinator.currentConnectionGeneration(),
                    actionA.actionId, actionA.createdAt, actionB.actionId, coordinator.state.value.pendingActions,
                ),
            )

            val resultB = ControlSubmitResult.Applied("cmd-b")
            finishB.complete(resultB)
            jobB.join()
            assertTrue(coordinator.inFlightActionIds.value.isEmpty())
            assertTrue(
                shouldDismissControlSheetAfterSubmit(
                    resultB, genB, coordinator.currentConnectionGeneration(),
                    actionB.actionId, actionB.createdAt, actionB.actionId, coordinator.state.value.pendingActions,
                ),
            )
            assertFalse(
                shouldDismissControlSheetAfterSubmit(
                    resultB, genB, genB, actionB.actionId, actionB.createdAt, "other-action", emptyList(),
                ),
            )
            assertFalse(
                shouldDismissControlSheetAfterSubmit(
                    ControlSubmitResult.AlreadyResolved("cmd-b"), genB, genB,
                    actionB.actionId, actionB.createdAt, actionB.actionId,
                    listOf(actionB.copy(createdAt = "2026-12-04T00:04:00Z")),
                ),
            )
        } finally {
            appScope.cancel()
        }
    }

    @Test
    fun oversizedObservationExceptionPreservesExponentialBackoffAndDetailScreenAvoidsDuplicateStaleHint() = runBlocking {
        val profile = ConnectionProfile(
            "lan-single", ConnectionMode.LAN, "Desktop", "https://192.168.1.2:8765/", serviceName = "desktop",
        )
        val lanExit = directAttemptFailure(
            OversizedObservationException("exceeds 4 MiB"), profile, null, EndpointCooldowns(), {}, { false }, { true },
        )
        assertEquals(AttemptExit.OVERSIZED, lanExit)
        assertFalse(shouldResetReconnectBackoff(hadConnection = true, exit = AttemptExit.OVERSIZED))
        assertTrue(shouldResetReconnectBackoff(hadConnection = true, exit = AttemptExit.DISCONNECTED))

        var waitMillis = 1_000L
        val schedule = mutableListOf<Long>()
        repeat(4) {
            if (shouldResetReconnectBackoff(hadConnection = true, exit = AttemptExit.OVERSIZED)) waitMillis = 1_000L
            schedule += waitMillis
            waitMillis = nextReconnectWaitMillis(waitMillis, interruptedEarly = false)
        }
        assertEquals(listOf(1_000L, 2_000L, 4_000L, 8_000L), schedule)

        val baseSnap = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
        val t0 = Instant.parse("2026-12-05T10:00:00Z")
        val run = baseSnap.runs.first().copy(
            workState = WorkState.RUNNING, stateObservedAt = t0.toString(),
            activity = ActivityKind.THINKING, activityDetail = null,
        )
        val heroTime = detailHeroTimeLabel(
            run = run, pending = null, dataAsOf = t0.toString(),
            today = LocalDate.of(2026, 12, 5), zoneId = ZoneId.of("Asia/Shanghai"),
            referenceAt = t0.plusSeconds(1_800L).toString(),
        )
        assertTrue(heroTime.label.contains(DisplayMapper.STALE_ACTIVITY_HINT))
        assertEquals("思考中", DisplayMapper.activityLine(run))
    }

    @Test
    fun sameGenerationRepinnedCreatedAtSurvivesLateTerminalResponseAndKeepsSheetOpen() = runBlocking {
        val appScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
        try {
            val enteredOld = CompletableDeferred<ControlCommandRequest>()
            val finishOld = CompletableDeferred<ControlSubmitResult>()
            var cleanups = 0
            val coordinator = ControlRuntimeCoordinator(
                scope = appScope,
                journal = ControlJournalStore(idGenerator = { "cmd-old-pin" }),
                transportFactory = {
                    StubTransport(onSubmit = { req ->
                        enteredOld.complete(req)
                        finishOld.await()
                    })
                },
                delayFn = {},
                onTerminalCleanup = { cleanups++ },
            )

            val oldAction = actionFor(createdAt = "2026-12-04T00:00:00Z")
            val repinnedAction = actionFor(createdAt = "2026-12-04T00:02:00Z")
            coordinator.onDirectStreamAttached(endpointFor(8443))
            coordinator.onControlStateFrame(controlState(actions = listOf(oldAction)))
            val gen = coordinator.currentConnectionGeneration()

            val oldJob = async(Dispatchers.Default) { coordinator.submitAction(oldAction, ControlKind.APPROVE) }
            withTimeout(3_000L) { enteredOld.await() }

            // Desktop re-emits the same actionId with a newer createdAt within the SAME connection generation.
            coordinator.onControlStateFrame(controlState(actions = listOf(repinnedAction)))
            coordinator.clearFeedback()

            val oldResult = ControlSubmitResult.Applied("cmd-old-pin")
            finishOld.complete(oldResult)
            assertIs<ControlSubmitResult.Applied>(withTimeout(3_000L) { oldJob.await() })

            assertEquals(
                ControlJournalStatus.APPLIED,
                coordinator.journal.entryFor(CONTROL_ACTION_ID, oldAction.createdAt)?.status,
            )
            assertEquals(listOf(repinnedAction), coordinator.state.value.pendingActions)
            assertNull("late response for old pin must not emit misleading feedback", coordinator.feedback.value)
            assertEquals(0, cleanups)
            assertFalse(
                shouldDismissControlSheetAfterSubmit(
                    oldResult, gen, coordinator.currentConnectionGeneration(),
                    oldAction.actionId, oldAction.createdAt, repinnedAction.actionId,
                    coordinator.state.value.pendingActions,
                ),
            )
        } finally {
            appScope.cancel()
        }
    }

    @Test
    fun sameGenerationSlowReconcileFinallyDoesNotClearConcurrentFreshSubmitInFlightMarker() = runBlocking {
        val appScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
        try {
            val ids = ArrayDeque(listOf("cmd-1", "cmd-2"))
            val journal = ControlJournalStore(idGenerator = { ids.removeFirst() })
            journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)
            journal.recordOutcome(
                CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.UNKNOWN, "interrupted", "cmd-1",
            )

            val uiQueryEntered = CompletableDeferred<String>()
            val finishUiQuery = CompletableDeferred<ControlQueryResult>()
            val freshSubmitEntered = CompletableDeferred<String>()
            val finishFreshSubmit = CompletableDeferred<ControlSubmitResult>()
            val coordinator = ControlRuntimeCoordinator(
                scope = appScope,
                journal = journal,
                transportFactory = {
                    StubTransport(
                        onSubmit = { req ->
                            freshSubmitEntered.complete(req.commandId)
                            finishFreshSubmit.await()
                        },
                        onQuery = { cid ->
                            uiQueryEntered.complete(cid)
                            finishUiQuery.await()
                        },
                    )
                },
                delayFn = {},
            )
            coordinator.onDirectStreamAttached(endpointFor(8443))
            coordinator.onControlStateFrame(controlState())

            val slowReconcile = async(Dispatchers.Default) {
                coordinator.submitAction(actionFor(), ControlKind.APPROVE)
            }
            assertEquals("cmd-1", withTimeout(3_000L) { uiQueryEntered.await() })
            assertEquals(setOf(CONTROL_ACTION_ID), coordinator.inFlightActionIds.value)

            val notifHandler = quickHandler(
                journal = journal,
                fetch = { ControlStateFetchResult.Success(controlState()) },
                query = { ControlQueryResult.NotFound },
            )
            assertEquals(NotificationControlOutcome.UNCERTAIN, notifHandler.quickApprove())
            assertNull(journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT))

            val freshSubmit = async(Dispatchers.Default) {
                coordinator.submitAction(actionFor(), ControlKind.DENY, reason = "重新提交")
            }
            assertEquals("cmd-2", withTimeout(3_000L) { freshSubmitEntered.await() })
            assertEquals(setOf(CONTROL_ACTION_ID), coordinator.inFlightActionIds.value)

            // Slow reconcile for cmd-1 finishes first: cmd-2's in-flight marker MUST stay active.
            finishUiQuery.complete(ControlQueryResult.Unavailable("late timeout"))
            assertIs<ControlSubmitResult.Uncertain>(withTimeout(3_000L) { slowReconcile.await() })
            assertEquals(setOf(CONTROL_ACTION_ID), coordinator.inFlightActionIds.value)
            assertEquals("cmd-2", journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.commandId)
            assertEquals(ControlJournalStatus.CLAIMED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)

            finishFreshSubmit.complete(ControlSubmitResult.Applied("cmd-2"))
            assertIs<ControlSubmitResult.Applied>(withTimeout(3_000L) { freshSubmit.await() })
            assertTrue(coordinator.inFlightActionIds.value.isEmpty())
            assertEquals(ControlJournalStatus.APPLIED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)
        } finally {
            appScope.cancel()
        }
    }
}
