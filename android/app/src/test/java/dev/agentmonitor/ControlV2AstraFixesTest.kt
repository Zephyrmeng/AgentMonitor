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

    @Test
    fun recordOutcomeEnforcesExpectedCommandIdAndNeverDowngradesTerminalToUnknown() {
        val storage = MemoryStringStorage()
        val journal = ControlJournalStore(storage = storage, idGenerator = { "cmd-1" })
        journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)

        assertNull(
            "mismatched commandId must not mutate journal",
            journal.recordOutcome(
                CONTROL_ACTION_ID,
                CONTROL_CREATED_AT,
                ControlJournalStatus.APPLIED,
                "wrong",
                expectedCommandId = "cmd-other",
            ),
        )
        assertEquals(ControlJournalStatus.CLAIMED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)

        val settled = journal.recordOutcome(
            CONTROL_ACTION_ID,
            CONTROL_CREATED_AT,
            ControlJournalStatus.APPLIED,
            "ok",
            expectedCommandId = "cmd-1",
        )
        assertEquals(ControlJournalStatus.APPLIED, settled?.status)

        assertNull(
            "late UNKNOWN must never overwrite terminal APPLIED",
            journal.recordOutcome(
                CONTROL_ACTION_ID,
                CONTROL_CREATED_AT,
                ControlJournalStatus.UNKNOWN,
                "late_timeout",
                expectedCommandId = "cmd-1",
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
                    CONTROL_ACTION_ID,
                    CONTROL_CREATED_AT,
                    ControlJournalStatus.UNKNOWN,
                    "interrupted",
                    expectedCommandId = "cmd-1",
                )

                val notifQueryEntered = CompletableDeferred<String>()
                val releaseNotifQuery = CompletableDeferred<ControlQueryResult>()
                var uiQueryResult: ControlQueryResult = ControlQueryResult.NotFound
                val uiTransport = object : ControlTransport {
                    override suspend fun fetchState(): ControlStateFetchResult =
                        ControlStateFetchResult.Unavailable("unused")
                    override suspend fun submitCommand(request: ControlCommandRequest): ControlSubmitResult =
                        ControlSubmitResult.Applied(request.commandId)
                    override suspend fun queryCommand(commandId: String): ControlQueryResult = uiQueryResult
                }
                val coordinator = ControlRuntimeCoordinator(
                    scope = appScope,
                    journal = journal,
                    transportFactory = { uiTransport },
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

                // 1) Notification starts reconciling cmd-1 and blocks on query.
                val slowNotif = async(Dispatchers.Default) { notifHandler.quickApprove() }
                assertEquals("cmd-1", withTimeout(3_000L) { notifQueryEntered.await() })

                // 2) UI also reconciles cmd-1, receives COMMAND_NOT_FOUND (404), and unlocks the pin.
                assertIs<ControlSubmitResult.Uncertain>(coordinator.submitAction(actionFor(), ControlKind.APPROVE))
                assertNull(journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT))

                // 3) User explicitly chooses DENY, minting and settling cmd-2.
                val freshDeny = coordinator.submitAction(actionFor(), ControlKind.DENY, reason = "改选拒绝")
                assertEquals("cmd-2", assertIs<ControlSubmitResult.Applied>(freshDeny).commandId)
                coordinator.clearFeedback()

                // 4) Notification's stale query for cmd-1 finally arrives; cmd-2 must survive untouched.
                releaseNotifQuery.complete(lateOldQuery)
                assertEquals(NotificationControlOutcome.UNCERTAIN, withTimeout(3_000L) { slowNotif.await() })

                val finalEntry = journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)
                assertEquals("cmd-2", finalEntry?.commandId)
                assertEquals(ControlJournalKindAndStatus(ControlKind.DENY, ControlJournalStatus.APPLIED),
                    ControlJournalKindAndStatus(finalEntry?.kind, finalEntry?.status))
                assertTrue("stale cmd-1 completion must not emit misleading notification feedback", notifFeedbacks.isEmpty())
                assertNull(coordinator.feedback.value)
            } finally {
                appScope.cancel()
            }
        }
    }

    private data class ControlJournalKindAndStatus(
        val kind: ControlKind?,
        val status: ControlJournalStatus?,
    )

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

        for (ambiguousBody in listOf(
            "",
            "<html>404 Not Found</html>",
            """{"error":"NOT_FOUND","message":"generic route missing"}""",
        )) {
            ControlTestHttpServer {
                ControlHttpResponse(404, ambiguousBody)
            }.use { server ->
                val journal = ControlJournalStore(idGenerator = { CONTROL_COMMAND_ID })
                journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)
                journal.recordOutcome(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.UNKNOWN, "timeout")
                val coordinator = ControlRuntimeCoordinator(
                    scope = this,
                    journal = journal,
                    transportFactory = { server.client() },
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
            val endpointA = endpointFor(8443).copy(profileId = "host-a")
            val endpointB = endpointFor(9443).copy(profileId = "host-b")

            val coordinator = ControlRuntimeCoordinator(
                scope = appScope,
                journal = ControlJournalStore(),
                transportFactory = { ep ->
                    object : ControlTransport {
                        override suspend fun fetchState() = ControlStateFetchResult.Unavailable("unused")
                        override suspend fun queryCommand(commandId: String) = ControlQueryResult.NotFound
                        override suspend fun submitCommand(request: ControlCommandRequest): ControlSubmitResult =
                            if (ep.profileId == "host-a") {
                                enteredA.complete(Unit)
                                finishA.await()
                            } else {
                                enteredB.complete(Unit)
                                finishB.await()
                            }
                    }
                },
                delayFn = {},
            )

            val actionA = actionFor(createdAt = "2026-12-04T00:00:00Z")
            val actionB = actionFor(createdAt = "2026-12-04T00:02:00Z")
            coordinator.onDirectStreamAttached(endpointA)
            coordinator.onControlStateFrame(controlState(actions = listOf(actionA)))
            val genA = coordinator.currentConnectionGeneration()
            val jobA = launch(Dispatchers.Default) {
                coordinator.submitAction(actionA, ControlKind.APPROVE)
            }
            withTimeout(3_000L) { enteredA.await() }
            assertEquals(setOf(CONTROL_ACTION_ID), coordinator.inFlightActionIds.value)

            // Disconnecting clears stuck in-flight UI state right away.
            coordinator.onStreamDisconnected()
            assertTrue(coordinator.inFlightActionIds.value.isEmpty())

            // Attach B and start submitting an action that shares the same actionId on B.
            coordinator.onDirectStreamAttached(endpointB)
            coordinator.onControlStateFrame(controlState(actions = listOf(actionB)))
            val genB = coordinator.currentConnectionGeneration()
            assertTrue(genB > genA)
            val jobB = launch(Dispatchers.Default) {
                coordinator.submitAction(actionB, ControlKind.APPROVE)
            }
            withTimeout(3_000L) { enteredB.await() }
            assertEquals(setOf(CONTROL_ACTION_ID), coordinator.inFlightActionIds.value)

            // A's late completion must neither clear B's in-flight marker nor dismiss B's open sheet.
            val resultA = ControlSubmitResult.Applied("cmd-a")
            finishA.complete(resultA)
            jobA.join()
            assertEquals(setOf(CONTROL_ACTION_ID), coordinator.inFlightActionIds.value)
            assertFalse(
                shouldDismissControlSheetAfterSubmit(
                    result = resultA,
                    submittedGeneration = genA,
                    currentGeneration = coordinator.currentConnectionGeneration(),
                    submittedActionId = actionA.actionId,
                    submittedCreatedAt = actionA.createdAt,
                    currentSelectedActionId = actionB.actionId,
                    currentPendingActions = coordinator.state.value.pendingActions,
                ),
            )

            val resultB = ControlSubmitResult.Applied("cmd-b")
            finishB.complete(resultB)
            jobB.join()
            assertTrue(coordinator.inFlightActionIds.value.isEmpty())
            assertTrue(
                shouldDismissControlSheetAfterSubmit(
                    result = resultB,
                    submittedGeneration = genB,
                    currentGeneration = coordinator.currentConnectionGeneration(),
                    submittedActionId = actionB.actionId,
                    submittedCreatedAt = actionB.createdAt,
                    currentSelectedActionId = actionB.actionId,
                    currentPendingActions = coordinator.state.value.pendingActions,
                ),
            )
            // Same generation, but user opened a different action or action was repinned: do not dismiss.
            assertFalse(
                shouldDismissControlSheetAfterSubmit(
                    result = resultB,
                    submittedGeneration = genB,
                    currentGeneration = genB,
                    submittedActionId = actionB.actionId,
                    submittedCreatedAt = actionB.createdAt,
                    currentSelectedActionId = "other-action",
                    currentPendingActions = emptyList(),
                ),
            )
            assertFalse(
                shouldDismissControlSheetAfterSubmit(
                    result = ControlSubmitResult.AlreadyResolved("cmd-b"),
                    submittedGeneration = genB,
                    currentGeneration = genB,
                    submittedActionId = actionB.actionId,
                    submittedCreatedAt = actionB.createdAt,
                    currentSelectedActionId = actionB.actionId,
                    currentPendingActions = listOf(actionB.copy(createdAt = "2026-12-04T00:04:00Z")),
                ),
            )
        } finally {
            appScope.cancel()
        }
    }

    @Test
    fun oversizedObservationExceptionPreservesExponentialBackoffAndDetailScreenAvoidsDuplicateStaleHint() = runBlocking {
        val profile = ConnectionProfile(
            "lan-single",
            ConnectionMode.LAN,
            "Desktop",
            "https://192.168.1.2:8765/",
            serviceName = "desktop",
        )
        val lanExit = directAttemptFailure(
            failure = OversizedObservationException("exceeds 4 MiB"),
            profile = profile,
            selected = null,
            cooldowns = EndpointCooldowns(),
            setPhase = {},
            hasReadyAlternate = { false },
            checkAuthorization = { true },
        )
        assertEquals(AttemptExit.OVERSIZED, lanExit)
        assertFalse(shouldResetReconnectBackoff(hadConnection = true, exit = AttemptExit.OVERSIZED))
        assertTrue(shouldResetReconnectBackoff(hadConnection = true, exit = AttemptExit.DISCONNECTED))

        // Consecutive post-handshake oversized frames escalate 1s -> 2s -> 4s -> 8s instead of resetting to 1s.
        var waitMillis = 1_000L
        val schedule = mutableListOf<Long>()
        repeat(4) {
            if (shouldResetReconnectBackoff(hadConnection = true, exit = AttemptExit.OVERSIZED)) {
                waitMillis = 1_000L
            }
            schedule += waitMillis
            waitMillis = nextReconnectWaitMillis(waitMillis, interruptedEarly = false)
        }
        assertEquals(listOf(1_000L, 2_000L, 4_000L, 8_000L), schedule)

        // R19: RunDetail hero shows stale hint once; detail activity card uses DisplayMapper.activityLine(run).
        val baseSnap = requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_ONLY)).received.snapshot
        val t0 = Instant.parse("2026-12-05T10:00:00Z")
        val staleRef = t0.plusSeconds(1_800L).toString()
        val run = baseSnap.runs.first().copy(
            workState = WorkState.RUNNING,
            stateObservedAt = t0.toString(),
            activity = ActivityKind.THINKING,
            activityDetail = null,
        )
        val heroTime = detailHeroTimeLabel(
            run = run,
            pending = null,
            dataAsOf = t0.toString(),
            today = LocalDate.of(2026, 12, 5),
            zoneId = ZoneId.of("Asia/Shanghai"),
            referenceAt = staleRef,
        )
        assertTrue(heroTime.label.contains(DisplayMapper.STALE_ACTIVITY_HINT))
        assertEquals("思考中", DisplayMapper.activityLine(run))
    }
}
