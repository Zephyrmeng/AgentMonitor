package dev.agentmonitor

import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ControlV2LifecycleRaceTest {

    private class GatedControlTransport(
        private val onFetch: suspend () -> ControlStateFetchResult = {
            ControlStateFetchResult.Unavailable("unused")
        },
        private val onSubmit: suspend (ControlCommandRequest) -> ControlSubmitResult = {
            ControlSubmitResult.Applied(it.commandId)
        },
        private val onQuery: suspend (String) -> ControlQueryResult = {
            ControlQueryResult.NotFound
        },
        private val onClosed: () -> Unit = {},
    ) : ControlTransport {
        val fetchCount = AtomicInteger()
        val submitCount = AtomicInteger()
        val queryCount = AtomicInteger()
        val closeCount = AtomicInteger()
        val submitted = CopyOnWriteArrayList<ControlCommandRequest>()
        val queried = CopyOnWriteArrayList<String>()

        override suspend fun fetchState(): ControlStateFetchResult {
            fetchCount.incrementAndGet()
            return onFetch()
        }

        override suspend fun submitCommand(request: ControlCommandRequest): ControlSubmitResult {
            submitted += request
            submitCount.incrementAndGet()
            return onSubmit(request)
        }

        override suspend fun queryCommand(commandId: String): ControlQueryResult {
            queried += commandId
            queryCount.incrementAndGet()
            return onQuery(commandId)
        }

        override fun close() {
            closeCount.incrementAndGet()
            onClosed()
        }
    }

    @Test
    fun cancelledUiSubmitTransitionsClaimedToUnknownAndReconcilesAppliedWithoutReposting() = runBlocking {
        val appScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
        val uiScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
        try {
            val storage = MemoryStringStorage()
            val ids = ArrayDeque(listOf("cmd-first", "cmd-should-not-mint"))
            val journal = ControlJournalStore(storage = storage, idGenerator = { ids.removeFirst() })
            val submitEntered = CompletableDeferred<ControlCommandRequest>()
            val neverFinishes = CompletableDeferred<ControlSubmitResult>()
            var queryResponse: ControlQueryResult = ControlQueryResult.NotFound
            val cleaned = CompletableDeferred<Unit>()
            val transport = GatedControlTransport(
                onSubmit = { req ->
                    submitEntered.complete(req)
                    neverFinishes.await()
                },
                onQuery = { queryResponse },
            )
            val coordinator = ControlRuntimeCoordinator(
                scope = appScope,
                journal = journal,
                transportFactory = { transport },
                delayFn = {},
                onTerminalCleanup = { cleaned.complete(Unit) },
            )
            coordinator.onDirectStreamAttached(endpointFor(8443))
            coordinator.onControlStateFrame(controlState())

            val cancelledRef = CompletableDeferred<Throwable?>()
            val uiJob = uiScope.launch {
                try {
                    coordinator.submitAction(actionFor(), ControlKind.APPROVE)
                    cancelledRef.complete(null)
                } catch (t: Throwable) {
                    cancelledRef.complete(t)
                    if (t is CancellationException) throw t
                }
            }
            val firstReq = withTimeout(3_000L) { submitEntered.await() }
            assertEquals("cmd-first", firstReq.commandId)
            assertTrue(CONTROL_ACTION_ID in coordinator.inFlightActionIds.value)
            assertEquals(ControlJournalStatus.CLAIMED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)

            uiScope.cancel()
            uiJob.join()
            assertTrue(withTimeout(3_000L) { cancelledRef.await() } is CancellationException)
            assertTrue(coordinator.inFlightActionIds.value.isEmpty())
            val afterCancel = journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)
            assertEquals(ControlJournalStatus.UNKNOWN, afterCancel?.status)
            assertEquals("cmd-first", afterCancel?.commandId)
            assertEquals(
                ControlJournalStatus.UNKNOWN,
                ControlJournalStore(storage = storage).entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status,
            )

            queryResponse = ControlQueryResult.Found(recordFor(ControlCommandStatus.APPLIED).copy(commandId = "cmd-first"))
            val reconciled = coordinator.submitAction(actionFor(), ControlKind.APPROVE)
            assertEquals("cmd-first", assertIs<ControlSubmitResult.Applied>(reconciled).commandId)
            assertEquals("cancelled pin must reconcile via GET without re-POSTing", 1, transport.submitCount.get())
            assertEquals(listOf("cmd-first"), transport.queried.toList())
            assertEquals(ControlJournalStatus.APPLIED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)
            assertTrue(coordinator.state.value.pendingActions.isEmpty())
            withTimeout(2_000L) { cleaned.await() }
        } finally {
            uiScope.cancel()
            appScope.cancel()
        }
    }

    @Test
    fun cancelledUiSubmitUnlocksJournalOn404NotFoundWithoutAutoRepostingAndAllowsFreshRetry() = runBlocking {
        val appScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
        try {
            val storage = MemoryStringStorage()
            val ids = ArrayDeque(listOf("cmd-1", "cmd-2"))
            val journal = ControlJournalStore(storage = storage, idGenerator = { ids.removeFirst() })
            val enteredFirst = CompletableDeferred<Unit>()
            val hangFirst = CompletableDeferred<ControlSubmitResult>()
            var blockSubmit = true
            val transport = GatedControlTransport(
                onSubmit = { req ->
                    if (blockSubmit) {
                        enteredFirst.complete(Unit)
                        hangFirst.await()
                    } else {
                        ControlSubmitResult.Applied(req.commandId)
                    }
                },
                onQuery = { ControlQueryResult.NotFound },
            )
            val coordinator = ControlRuntimeCoordinator(
                scope = appScope,
                journal = journal,
                transportFactory = { transport },
                delayFn = {},
            )
            coordinator.onDirectStreamAttached(endpointFor(8443))
            coordinator.onControlStateFrame(controlState())

            val firstAttempt = launch(Dispatchers.Default) {
                coordinator.submitAction(actionFor(), ControlKind.APPROVE)
            }
            withTimeout(3_000L) { enteredFirst.await() }
            firstAttempt.cancelAndJoin()
            assertEquals(ControlJournalStatus.UNKNOWN, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)

            // Second tap hits 404 NotFound: unlocks journal without silently issuing a new POST.
            blockSubmit = false
            val secondResult = coordinator.submitAction(actionFor(), ControlKind.APPROVE)
            val uncertain = assertIs<ControlSubmitResult.Uncertain>(secondResult)
            assertEquals("cmd-1", uncertain.commandId)
            assertTrue(uncertain.message.contains("未查到此前命令记录"))
            assertEquals("404 reconcile must not auto-reissue POST", 1, transport.submitCount.get())
            assertEquals(listOf("cmd-1"), transport.queried.toList())
            assertNull("404 must unlock in-memory journal", journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT))
            assertNull(
                "404 must unlock persisted journal",
                ControlJournalStore(storage = storage).entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT),
            )
            assertEquals(1, coordinator.state.value.pendingActions.size)

            // Third explicit tap may choose a different kind (DENY) and mints a fresh commandId.
            val thirdResult = coordinator.submitAction(actionFor(), ControlKind.DENY, reason = "改选拒绝")
            assertEquals("cmd-2", assertIs<ControlSubmitResult.Applied>(thirdResult).commandId)
            assertEquals(2, transport.submitCount.get())
            assertEquals(ControlKind.DENY, transport.submitted.last().kind)
            assertEquals("改选拒绝", transport.submitted.last().reason)
            assertEquals(ControlJournalStatus.APPLIED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)
        } finally {
            appScope.cancel()
        }
    }

    @Test
    fun reconcileKeepsUnknownLockedWhenQueryReturnsUnavailableOrForbidden() = runBlocking {
        for (nonUnlocking in listOf(
            ControlQueryResult.Unavailable("network down"),
            ControlQueryResult.Forbidden("SCOPE_FORBIDDEN", "read only"),
        )) {
            val journal = ControlJournalStore(idGenerator = { "cmd-keep" })
            journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)
            journal.recordOutcome(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.UNKNOWN, "cancelled")
            val transport = FakeControlTransport(
                submit = ControlSubmitResult.Applied("cmd-unexpected"),
                query = nonUnlocking,
            )
            val coordinator = ControlRuntimeCoordinator(
                scope = this,
                journal = journal,
                transportFactory = { transport },
            )
            coordinator.onDirectStreamAttached(endpointFor(8443))
            coordinator.onControlStateFrame(controlState())

            assertIs<ControlSubmitResult.Uncertain>(coordinator.submitAction(actionFor(), ControlKind.APPROVE))
            assertEquals(0, transport.submitCount.get())
            assertEquals(1, transport.queryCount.get())
            val retained = journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)
            assertEquals(ControlJournalStatus.UNKNOWN, retained?.status)
            assertEquals("cmd-keep", retained?.commandId)
        }
    }

    @Test
    fun staleRefreshStateResponsesAcrossDisconnectAndProfileSwitchNeverPolluteNewConnection() = runBlocking {
        val actionA = actionFor().copy(actionId = "act-host-a", title = "A 电脑操作")
        val actionB = actionFor().copy(actionId = "act-host-b", title = "B 电脑操作")
        val stateA = controlState(actions = listOf(actionA))
        val stateB = controlState(actions = listOf(actionB), scope = ControlScope.ANSWER_ONLY)
        val endpointA = endpointFor(8443).copy(profileId = "host-a")
        val endpointB = endpointFor(9443).copy(profileId = "host-b", deviceId = "11111111-2222-4333-8444-555555555555")

        // 1) Forbidden-triggered background refreshJob is actively cancelled and closed on disconnect.
        val cancelScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
        try {
            val fetchEntered = CompletableDeferred<Unit>()
            val hangFetch = CompletableDeferred<ControlStateFetchResult>()
            val transportClosed = CompletableDeferred<Unit>()
            val transportA = GatedControlTransport(
                onFetch = {
                    fetchEntered.complete(Unit)
                    hangFetch.await()
                },
                onSubmit = { ControlSubmitResult.Forbidden("CONTROL_DISABLED", "已关闭", true) },
                onClosed = {
                    if (fetchEntered.isCompleted) transportClosed.complete(Unit)
                },
            )
            val coordinator = ControlRuntimeCoordinator(
                scope = cancelScope,
                transportFactory = { ep ->
                    if (ep.profileId == "host-a") transportA else FakeControlTransport(ControlSubmitResult.Applied("cmd-b"))
                },
            )
            coordinator.onDirectStreamAttached(endpointA)
            coordinator.onControlStateFrame(stateA)
            assertIs<ControlSubmitResult.Forbidden>(coordinator.submitAction(actionA, ControlKind.APPROVE))
            withTimeout(3_000L) { fetchEntered.await() }

            coordinator.onStreamDisconnected()
            withTimeout(3_000L) { transportClosed.await() }
            coordinator.onDirectStreamAttached(endpointB)
            coordinator.onControlStateFrame(stateB)
            coordinator.clearFeedback()
            assertEquals(stateB, coordinator.state.value)
            assertNull(coordinator.feedback.value)
        } finally {
            cancelScope.cancel()
        }

        // 2) Even if an external/uncancelled refreshState returns after B attaches, every branch is rejected by generation.
        val staleOutcomes = listOf(
            ControlStateFetchResult.Success(stateA),
            ControlStateFetchResult.Forbidden("SCOPE_FORBIDDEN", "只读设备"),
            ControlStateFetchResult.Unauthorized,
            ControlStateFetchResult.Unavailable("late error"),
        )
        for (staleOutcome in staleOutcomes) {
            val appScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
            try {
                val fetchEnteredA = CompletableDeferred<Unit>()
                val releaseFetchA = CompletableDeferred<ControlStateFetchResult>()
                val transportA = GatedControlTransport(
                    onFetch = {
                        fetchEnteredA.complete(Unit)
                        releaseFetchA.await()
                    },
                )
                val transportB = FakeControlTransport(submit = ControlSubmitResult.Applied("cmd-b"))
                val coordinator = ControlRuntimeCoordinator(
                    scope = appScope,
                    transportFactory = { ep -> if (ep.profileId == "host-a") transportA else transportB },
                )

                coordinator.onDirectStreamAttached(endpointA)
                coordinator.onControlStateFrame(stateA)
                var refreshReturn: ControlStateFetchResult? = null
                val directRefresh = launch(Dispatchers.Default) {
                    refreshReturn = coordinator.refreshState()
                }
                withTimeout(3_000L) { fetchEnteredA.await() }

                coordinator.onStreamDisconnected()
                coordinator.onDirectStreamAttached(endpointB)
                coordinator.onControlStateFrame(stateB)
                coordinator.clearFeedback()

                releaseFetchA.complete(staleOutcome)
                directRefresh.join()

                assertIs<ControlStateFetchResult.Unavailable>(refreshReturn)
                assertEquals("stale response $staleOutcome must not overwrite B", stateB, coordinator.state.value)
                assertEquals(listOf("act-host-b"), coordinator.state.value.pendingActions.map { it.actionId })
                assertNull("stale response $staleOutcome must not emit feedback on B", coordinator.feedback.value)
                assertEquals(1, transportA.closeCount.get())
            } finally {
                appScope.cancel()
            }
        }
    }

    @Test
    fun staleInFlightSubmitRecordsJournalWithoutPollutingNewConnectionOrRefreshingNewEndpoint() = runBlocking {
        for (lateSubmit in listOf(
            ControlSubmitResult.Forbidden("CONTROL_DISABLED", "A 已关闭控制", true),
            ControlSubmitResult.Expired("cmd-a", "A 操作已过期"),
        )) {
            val appScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
            try {
                val journal = ControlJournalStore(idGenerator = { "cmd-a" })
                val enteredA = CompletableDeferred<Unit>()
                val gateA = CompletableDeferred<ControlSubmitResult>()
                val endpointA = endpointFor(8443).copy(profileId = "host-a")
                val endpointB = endpointFor(9443).copy(profileId = "host-b")
                val transportA = GatedControlTransport(
                    onSubmit = {
                        enteredA.complete(Unit)
                        gateA.await()
                    },
                )
                val transportB = GatedControlTransport()
                val coordinator = ControlRuntimeCoordinator(
                    scope = appScope,
                    journal = journal,
                    transportFactory = { ep -> if (ep.profileId == "host-a") transportA else transportB },
                    delayFn = {},
                )

                // Both hosts happen to surface CONTROL_ACTION_ID; A's late settlement must not drop B's card.
                val stateB = controlState(actions = listOf(actionFor(createdAt = "2026-12-04T00:01:00Z")))
                coordinator.onDirectStreamAttached(endpointA)
                coordinator.onControlStateFrame(controlState())
                val inFlightA = launch(Dispatchers.Default) {
                    coordinator.submitAction(actionFor(), ControlKind.APPROVE)
                }
                withTimeout(3_000L) { enteredA.await() }

                coordinator.onStreamDisconnected()
                coordinator.onDirectStreamAttached(endpointB)
                coordinator.onControlStateFrame(stateB)
                coordinator.clearFeedback()

                gateA.complete(lateSubmit)
                inFlightA.join()

                assertEquals(stateB, coordinator.state.value)
                assertNull(coordinator.feedback.value)
                assertEquals("A's Forbidden must never refresh B", 0, transportB.fetchCount.get())
                if (lateSubmit is ControlSubmitResult.Expired) {
                    assertEquals(
                        ControlJournalStatus.EXPIRED,
                        journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status,
                    )
                } else {
                    assertNull(journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT))
                }
            } finally {
                appScope.cancel()
            }
        }
    }

    @Test
    fun sameHostRepairingWithRotatedViewerTokenAndDisconnectedTailFramesRejectStaleUpdates() = runBlocking {
        val appScope = CoroutineScope(Dispatchers.Default + SupervisorJob())
        try {
            val oldEndpoint = endpointFor(8443).copy(viewerToken = "amv_" + "1".repeat(43))
            val newEndpoint = oldEndpoint.copy(viewerToken = "amv_" + "2".repeat(43))
            assertFalse(oldEndpoint.matchesIdentity(newEndpoint))
            assertTrue(newEndpoint.matchesIdentity(newEndpoint.copy()))

            val fetchEntered = CompletableDeferred<Unit>()
            val fetchGate = CompletableDeferred<ControlStateFetchResult>()
            val oldTransport = GatedControlTransport(
                onFetch = {
                    fetchEntered.complete(Unit)
                    fetchGate.await()
                },
            )
            val coordinator = ControlRuntimeCoordinator(
                scope = appScope,
                transportFactory = { ep ->
                    if (ep.viewerToken == oldEndpoint.viewerToken) oldTransport else FakeControlTransport(ControlSubmitResult.Applied("cmd-new"))
                },
            )

            val freshState = controlState(actions = listOf(actionFor().copy(actionId = "act-repaired")))
            val staleState = controlState(actions = listOf(actionFor().copy(actionId = "act-old-token")))
            coordinator.onDirectStreamAttached(oldEndpoint)
            val directRefresh = launch(Dispatchers.Default) { coordinator.refreshState() }
            withTimeout(3_000L) { fetchEntered.await() }

            // Re-pairing the same desktop keeps profileId/endpoint/deviceId/SPKI but rotates viewerToken.
            coordinator.onDirectStreamAttached(newEndpoint)
            coordinator.onControlStateFrame(freshState)
            fetchGate.complete(ControlStateFetchResult.Unauthorized)
            directRefresh.join()

            assertEquals(freshState, coordinator.state.value)
            assertNull("old token 401 must not warn after re-pairing", coordinator.feedback.value)
            assertFalse(coordinator.onControlStateSynced(oldEndpoint, staleState))
            assertEquals(freshState, coordinator.state.value)
            assertTrue(coordinator.onControlStateSynced(newEndpoint, staleState))
            assertEquals(staleState, coordinator.state.value)

            // Late WS frame arriving after disconnect must be ignored under stateLock.
            coordinator.onStreamDisconnected()
            coordinator.onControlStateFrame(freshState)
            assertTrue(coordinator.state.value.pendingActions.isEmpty())
        } finally {
            appScope.cancel()
        }
    }
}
