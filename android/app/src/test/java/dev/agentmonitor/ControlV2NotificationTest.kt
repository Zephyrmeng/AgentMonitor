package dev.agentmonitor

import java.util.concurrent.atomic.AtomicReference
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

    @Test
    fun quickApprovalSelectionRequiresEnabledDirectControlScope() {
        val state = controlState()
        assertNull(selectQuickApprovalAction(state, isDirectLan = true, quickApprovalEnabled = false))
        assertNull(selectQuickApprovalAction(state, isDirectLan = false, quickApprovalEnabled = true))
        assertNull(selectQuickApprovalAction(controlState(enabled = false), true, true))
        assertNull(selectQuickApprovalAction(controlState(scope = ControlScope.ANSWER_ONLY), true, true))
        assertNull(selectQuickApprovalAction(controlState(scope = ControlScope.READ_ONLY), true, true))
        assertNull(
            selectQuickApprovalAction(
                controlState(
                    actions = listOf(
                        actionFor(kind = ControlActionKind.QUESTION, allowed = listOf(ControlKind.REPLY)),
                    ),
                ),
                true,
                true,
            ),
        )

        val spec = requireNotNull(selectQuickApprovalAction(state, true, true))
        assertEquals(CONTROL_ACTION_ID, spec.actionId)
        assertEquals(CONTROL_CREATED_AT, spec.expectedCreatedAt)
        assertEquals("批准写入文件", spec.title)
        assertTrue(spec.allowApprove)
        assertTrue(spec.allowDeny)
        assertEquals("$CONTROL_ACTION_ID|$CONTROL_CREATED_AT|true|true", spec.signatureKey)
        val approveOnly = requireNotNull(
            selectQuickApprovalAction(
                controlState(actions = listOf(actionFor(allowed = listOf(ControlKind.APPROVE)))),
                true,
                true,
            ),
        )
        assertTrue(approveOnly.allowApprove)
        assertFalse(approveOnly.allowDeny)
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
            quickHandler(journal, enabled = false, fetch = probe),
            quickHandler(journal, online = false, fetch = probe),
        )) {
            assertEquals(
                NotificationControlOutcome.BLOCKED_OFFLINE,
                handler.execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE),
            )
        }
        assertEquals("defence 1 must not touch the network", 0, network)
        assertTrue(journal.entries().isEmpty())

        val lockedJournal = ControlJournalStore()
        val locked = quickHandler(lockedJournal, locked = true, fetch = probe)
        assertEquals(
            NotificationControlOutcome.BLOCKED_LOCKED,
            locked.execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE),
        )
        assertEquals(0, network)
        assertTrue("defence 2 must not occupy the journal", lockedJournal.entries().isEmpty())

        journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.DENY)
        assertEquals(
            NotificationControlOutcome.BLOCKED_DUPLICATE,
            quickHandler(journal, fetch = probe)
                .execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE),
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
            first.execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)
        }
        entered.await()
        assertEquals(
            NotificationControlOutcome.BLOCKED_DUPLICATE,
            second.execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE),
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
            stale.execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE),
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
            moved.execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE),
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
            narrowed.execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE),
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
            handler.execute(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE),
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
}
