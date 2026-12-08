package dev.agentmonitor

import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CyclicBarrier
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.WebSocketListener
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class ControlV2Test {

    @Test
    fun controlStateFrameParsesEveryFieldAndKeepsV1PipelineUntouched() {
        val frame = controlStateFrame()
        assertTrue(WireProtocol.isControlStateFrame(frame))
        val state = ControlWireProtocol.parseControlStateFrame(frame)
        assertTrue(state.controlEnabled)
        assertEquals(ControlScope.CONTROL, state.deviceScope)
        assertEquals(3, state.onlineControllableClients)
        assertTrue(state.inResumeGrace)
        val action = state.pendingActions.single()
        assertEquals(CONTROL_ACTION_ID, action.actionId)
        assertEquals(ControlActionKind.APPROVAL, action.actionKind)
        assertEquals(CONTROL_CREATED_AT, action.createdAt)
        assertEquals(listOf("once", "always"), action.options)
        assertEquals(listOf(ControlKind.APPROVE, ControlKind.DENY, ControlKind.CANCEL), action.allowedKinds)
        assertEquals(ControlRiskLevel.HIGH, action.riskLevel)
        assertEquals("shell", action.toolName)
        assertEquals("写入 3 个文件", action.summary)
        assertEquals("diff --stat 3 files", action.detail)
        assertEquals("AgentMonitor", action.projectName)
        assertFalse(action.canFallbackLocal)

        // Absent optional keys fall back to the documented defaults.
        val minimal = ControlWireProtocol.parseControlStateFrame(minimalControlStateFrame())
        assertEquals(ControlScope.ANSWER_ONLY, minimal.deviceScope)
        assertEquals(0, minimal.onlineControllableClients)
        assertFalse(minimal.inResumeGrace)
        val question = minimal.pendingActions.single()
        assertEquals(listOf(ControlKind.REPLY, ControlKind.CANCEL), question.allowedKinds)
        assertTrue(question.canFallbackLocal)
        assertNull(question.riskLevel)
        assertTrue(question.options.isEmpty())

        // V1 frames never classify as control frames, so the diversion hook cannot swallow them.
        val initialText = Raw.frame("snapshot", 1, 1)
        assertFalse(WireProtocol.isControlStateFrame(initialText))
        assertFalse(WireProtocol.isControlStateFrame(Raw.frame("snapshot_update", 2, 2)))
        assertFalse(WireProtocol.isControlStateFrame("""{"type":"initial_snapshot"}"""))
        assertThrows(IllegalArgumentException::class.java) { WireProtocol.frame(frame) }

        val installed = AtomicInteger()
        val store = SnapshotStore { _, _, _ -> installed.incrementAndGet() }
        val scope = CoroutineScope(Dispatchers.Default + SupervisorJob())
        try {
            val control = ControlRuntimeCoordinator(scope = scope)
            val initial = WireProtocol.frame(initialText) as StreamFrame.Initial
            store.installValidated(initial.snapshot, Instant.now())
            assertEquals("V1 baseline persists normally", 1, installed.get())

            // Mirrors RelayStreamClient.handleControlFrameIfPresent: consumed before V1 decode.
            control.onControlStateFrame(ControlWireProtocol.parseControlStateFrame(frame))
            assertEquals(1, control.state.value.pendingActions.size)
            assertEquals("control_state never reaches SnapshotStore", 1, installed.get())
            assertEquals(initial.snapshot.cursorSeq, store.current.value?.snapshot?.cursorSeq)

            control.onDirectStreamAttached(endpointFor(9443))
            assertNotNull(control.activeDirectEndpoint.value)
            control.onStreamDisconnected()
            assertNull(control.activeDirectEndpoint.value)
            assertTrue("offline keeps no action cards", control.state.value.pendingActions.isEmpty())
            assertEquals(0, control.state.value.onlineControllableClients)
            assertFalse(control.state.value.inResumeGrace)
        } finally {
            scope.cancel()
        }
    }

    @Test
    fun lanStreamNegotiatesControlV2WhileRemoteRelayNeverDoes() {
        assertEquals("display_titles,live_telemetry", RelayStreamClient.NEGOTIATED_FEATURES)
        assertEquals("display_titles,live_telemetry,control_v2", LAN_NEGOTIATED_FEATURES)
        fun capture(includeControl: Boolean): String = HandshakeCapture().use { capture ->
            val config = RelayConfig(
                requireNotNull("http://127.0.0.1:${capture.port}/".toHttpUrlOrNull()),
                CONTROL_TEST_VIEWER,
            )
            val socket = RelayStreamClient.openStream(
                config, Subscription(7L, "A"), object : WebSocketListener() {}, includeControl = includeControl,
            )
            try {
                requireNotNull(capture.requests.poll(5, TimeUnit.SECONDS)) { "missing WS handshake" }
            } finally {
                socket.cancel()
            }
        }
        val lan = capture(true).lowercase()
        assertTrue(lan.startsWith("get /ws/v1/stream?after_cursor=7&authority_id=a"))
        assertTrue(lan.contains("x-agent-monitor-features: display_titles,live_telemetry,control_v2"))
        assertTrue(lan.contains("authorization: bearer ${CONTROL_TEST_VIEWER.lowercase()}"))
        val remote = capture(false).lowercase()
        assertTrue(remote.contains("x-agent-monitor-features: display_titles,live_telemetry"))
        assertFalse("remote relay must never negotiate control_v2", remote.contains("control_v2"))
    }

    @Test
    fun answerTextIsWhitelistedToReplyCommandsOnly() {
        for (kind in listOf(ControlKind.APPROVE, ControlKind.DENY, ControlKind.CANCEL)) {
            assertFalse(commandRequest(kind).toWireJson().contains("answer_text"))
            assertThrows(IllegalArgumentException::class.java) { commandRequest(kind, "继续").toWireJson() }
        }
        for (blank in listOf(null, "   ")) {
            assertThrows(IllegalArgumentException::class.java) {
                commandRequest(ControlKind.REPLY, blank).toWireJson()
            }
        }
        assertThrows(IllegalArgumentException::class.java) {
            commandRequest(ControlKind.REPLY, "x".repeat(4_097)).toWireJson()
        }
        val reply = Json.parseToJsonElement(
            commandRequest(ControlKind.REPLY, "继续执行").toWireJson(),
        ) as JsonObject
        assertEquals(
            setOf("command_id", "action_id", "kind", "expected_created_at", "answer_text"),
            reply.keys,
        )
        assertEquals("继续执行", reply.getValue("answer_text").jsonPrimitive.content)
        assertEquals("reply", reply.getValue("kind").jsonPrimitive.content)
        assertEquals(CONTROL_COMMAND_ID, reply.getValue("command_id").jsonPrimitive.content)
        assertEquals(CONTROL_CREATED_AT, reply.getValue("expected_created_at").jsonPrimitive.content)
    }

    @Test
    fun directClientIsHardenedAndSpkiPinnedOverRealLocalTls() = runBlocking {
        val identity = TestIdentity(CONTROL_DEVICE_ID)
        ControlTestTlsServer(identity) { request ->
            if (request.path == "/api/v2/control/state") {
                ControlHttpResponse(200, controlStateResponse())
            } else {
                ControlHttpResponse(404, "")
            }
        }.use { server ->
            val good = ControlClient.fromDirectEndpoint(endpointFor(server.port, identity.fingerprint))
            try {
                assertEquals(
                    listOf(false, false, false),
                    listOf(
                        good.httpClient.retryOnConnectionFailure,
                        good.httpClient.followRedirects,
                        good.httpClient.followSslRedirects,
                    ),
                )
                val state = assertIs<ControlStateFetchResult.Success>(good.fetchState(), "pinned").state
                assertEquals(ControlScope.CONTROL, state.deviceScope)
                assertEquals(CONTROL_ACTION_ID, state.pendingActions.single().actionId)
            } finally {
                good.close()
            }
            assertEquals(1, server.count("GET", "/api/v2/control/state"))

            val rotated = ControlClient.fromDirectEndpoint(
                endpointFor(server.port, TestIdentity(CONTROL_DEVICE_ID).fingerprint),
            )
            try {
                assertIs<ControlStateFetchResult.Unavailable>(rotated.fetchState(), "rotated pin")
            } finally {
                rotated.close()
            }
            assertEquals("mismatched pin is never served", 1, server.count("GET", "/api/v2/control/state"))
        }
    }

    @Test
    fun forbiddenResponsesStayForbiddenAndNeverSurfaceAsRevokedCredentials() = runBlocking {
        ControlTestHttpServer {
            ControlHttpResponse(403, """{"error":"CONTROL_DISABLED","message":"远程控制已关闭"}""")
        }.use { server ->
            val client = server.client()
            val submitted = assertIs<ControlSubmitResult.Forbidden>(client.submitCommand(commandRequest()))
            assertEquals("CONTROL_DISABLED", submitted.errorCode)
            assertTrue(submitted.controlDisabled)
            val fetched = assertIs<ControlStateFetchResult.Forbidden>(client.fetchState())
            assertEquals("CONTROL_DISABLED", fetched.errorCode)
            client.close()
        }
        ControlTestHttpServer {
            ControlHttpResponse(403, """{"error":"SCOPE_FORBIDDEN","message":"只读设备"}""")
        }.use { server ->
            val client = server.client()
            assertEquals("SCOPE_FORBIDDEN", assertIs<ControlStateFetchResult.Forbidden>(client.fetchState()).errorCode)
            val submitted = assertIs<ControlSubmitResult.Forbidden>(client.submitCommand(commandRequest()))
            assertFalse(submitted.controlDisabled)
            client.close()
        }
    }

    @Test
    fun conflictGoneAndUncertainStatusesMapExactly() = runBlocking {
        suspend fun submitOnce(spec: ControlHttpResponse): ControlSubmitResult =
            ControlTestHttpServer { spec }.use { it.client().submitCommand(commandRequest()) }
        val already = assertIs<ControlSubmitResult.AlreadyResolved>(
            submitOnce(ControlHttpResponse(409, """{"error":"ALREADY_RESOLVED","message":"已在别处处理"}""")),
        )
        assertEquals("已在别处处理", already.reason)
        val stale = assertIs<ControlSubmitResult.Rejected>(
            submitOnce(ControlHttpResponse(409, """{"error":"STALE_ACTION_PIN","message":"动作已变更"}""")),
        )
        assertEquals("STALE_ACTION_PIN", stale.errorCode)
        assertIs<ControlSubmitResult.Expired>(
            submitOnce(ControlHttpResponse(410, """{"error":"EXPIRED","message":"动作已过期"}""")),
        )
        val uncertain = assertIs<ControlSubmitResult.Uncertain>(
            submitOnce(ControlHttpResponse(503, """{"error":"DISPATCH_UNCERTAIN","message":"未知"}""")),
        )
        assertEquals(CONTROL_COMMAND_ID, uncertain.commandId)
    }

    @Test
    fun timeoutAndAbruptDisconnectReconcileWithOnePostAndOneReadOnlyQuery() = runBlocking {
        for (query in listOf(
            ControlHttpResponse(200, appliedRecord()),
            ControlHttpResponse(404, """{"error":"NOT_FOUND"}"""),
        )) {
            ControlTestHttpServer { request ->
                when (request.method) {
                    "POST" -> ControlHttpResponse(200, appliedRecord(), delayMillis = 1_500L)
                    "GET" -> query
                    else -> ControlHttpResponse(500, "")
                }
            }.use { server ->
                val result = server.client(callTimeoutMillis = 500L).submitCommand(commandRequest())
                assertEquals(1, server.count("POST", "/api/v2/control/commands"))
                assertEquals(1, server.count("GET", "/api/v2/control/commands/$CONTROL_COMMAND_ID"))
                if (query.status == 200) {
                    assertEquals(CONTROL_COMMAND_ID, assertIs<ControlSubmitResult.Applied>(result).commandId)
                } else {
                    assertIs<ControlSubmitResult.Uncertain>(result, "404 verification")
                }
            }
        }
        ControlTestHttpServer { request ->
            if (request.method == "POST") {
                ControlHttpResponse(200, "", drop = true)
            } else {
                ControlHttpResponse(200, appliedRecord())
            }
        }.use { server ->
            assertIs<ControlSubmitResult.Applied>(server.client().submitCommand(commandRequest()), "drop")
            assertEquals(1, server.count("POST", "/api/v2/control/commands"))
            assertEquals(1, server.count("GET", "/api/v2/control/commands/$CONTROL_COMMAND_ID"))
        }
    }

    @Test
    fun journalClaimIsAtomicPerPinAndRecoversAfterRestart() {
        val journal = ControlJournalStore()
        val barrier = CyclicBarrier(8)
        val results = CopyOnWriteArrayList<ControlClaimResult>()
        val workers = (0 until 8).map {
            thread(name = "journal-claim-$it") {
                barrier.await()
                results.add(journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE))
            }
        }
        workers.forEach { it.join(10_000L) }
        assertEquals(8, results.size)
        assertEquals(1, results.count { it is ControlClaimResult.Claimed })
        assertEquals(7, results.count { it is ControlClaimResult.InFlight })
        val ids = results.map { item ->
            when (val claim = requireNotNull(item)) {
                is ControlClaimResult.Claimed -> claim.entry.commandId
                is ControlClaimResult.InFlight -> claim.entry.commandId
                is ControlClaimResult.AlreadySettled -> claim.entry.commandId
                is ControlClaimResult.NeedsReconcile -> claim.entry.commandId
            }
        }.toSet()
        assertEquals("all duplicate taps share one command id", 1, ids.size)

        // A different expected_created_at is a different pin key and may claim independently.
        val repinned = assertIs<ControlClaimResult.Claimed>(
            journal.claim(CONTROL_ACTION_ID, "2026-12-04T00:00:02Z", ControlKind.DENY), "repin",
        )
        assertNotEquals(ids.single(), repinned.entry.commandId)

        journal.recordOutcome(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.APPLIED, "applied")
        val settled = assertIs<ControlClaimResult.AlreadySettled>(
            journal.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE), "settled",
        )
        assertEquals(ControlJournalStatus.APPLIED, settled.entry.status)

        val storage = MemoryStringStorage()
        val store = ControlJournalStore(storage)
        val claimed = assertIs<ControlClaimResult.Claimed>(
            store.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE), "first",
        )
        store.recordOutcome(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlJournalStatus.UNKNOWN, "timeout")
        val restored = ControlJournalStore(storage)
        assertEquals(
            ControlJournalStatus.UNKNOWN,
            restored.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status,
        )
        val reconciled = assertIs<ControlClaimResult.NeedsReconcile>(
            restored.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE), "reconcile",
        )
        assertEquals(
            "reconcile reuses the original command id",
            claimed.entry.commandId,
            reconciled.entry.commandId,
        )
        assertEquals(1, restored.entries().size)
    }

    @Test
    fun coordinatorReleasesForbiddenClaimsAndRefreshesWithoutRevokingCredentials() = runBlocking {
        ControlTestHttpServer { request ->
            when (request.path) {
                "/api/v2/control/commands" ->
                    ControlHttpResponse(403, """{"error":"CONTROL_DISABLED","message":"远程控制已关闭"}""")
                "/api/v2/control/state" ->
                    ControlHttpResponse(403, """{"error":"SCOPE_FORBIDDEN","message":"只读设备"}""")
                else -> ControlHttpResponse(500, "")
            }
        }.use { server ->
            val scope = CoroutineScope(Dispatchers.Default + SupervisorJob())
            try {
                val journal = ControlJournalStore()
                val coordinator = ControlRuntimeCoordinator(
                    scope = scope,
                    journal = journal,
                    transportFactory = { server.client() },
                )
                assertFalse("quick approval ships disabled", coordinator.quickApprovalEnabled.value)
                coordinator.onDirectStreamAttached(endpointFor(server.port))
                coordinator.onControlStateFrame(controlState())
                val before = coordinator.state.value

                val result = assertIs<ControlSubmitResult.Forbidden>(
                    coordinator.submitAction(actionFor(), ControlKind.APPROVE),
                )
                assertEquals("CONTROL_DISABLED", result.errorCode)
                assertEquals(1, server.count("POST", "/api/v2/control/commands"))
                assertNull("an unissued claim must be released", journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT))
                assertTrue(coordinator.feedback.value!!.isError)
                assertTrue(coordinator.inFlightActionIds.value.isEmpty())

                withTimeout(5_000L) {
                    while (coordinator.state.value.pendingActions.isNotEmpty()) delay(20L)
                }
                assertEquals(1, server.count("GET", "/api/v2/control/state"))
                // The read-only observation state survives the forbidden control refresh.
                assertTrue(coordinator.state.value.controlEnabled)
                assertEquals(before.onlineControllableClients, coordinator.state.value.onlineControllableClients)
            } finally {
                scope.cancel()
            }
        }
    }

    @Test
    fun coordinatorReconcilesUnknownWithReadOnlyQueryAndDebouncesCleanup() = runBlocking {
        val journal = ControlJournalStore(idGenerator = { CONTROL_COMMAND_ID })
        val transport = FakeControlTransport(ControlSubmitResult.Uncertain(CONTROL_COMMAND_ID, "网络超时"))
        val delayed = CompletableDeferred<Long>()
        val cleaned = CompletableDeferred<Unit>()
        val coordinator = ControlRuntimeCoordinator(
            scope = this,
            journal = journal,
            transportFactory = { transport },
            delayFn = { delayed.complete(it) },
            onTerminalCleanup = { cleaned.complete(Unit) },
        )
        coordinator.onDirectStreamAttached(endpointFor(8443))
        coordinator.onControlStateFrame(controlState())

        assertIs<ControlSubmitResult.Uncertain>(coordinator.submitAction(actionFor(), ControlKind.APPROVE))
        assertEquals(ControlJournalStatus.UNKNOWN, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)
        assertEquals(1, transport.submitCount.get())
        assertEquals(1, coordinator.state.value.pendingActions.size)

        transport.query = ControlQueryResult.Found(recordFor(ControlCommandStatus.APPLIED))
        assertIs<ControlSubmitResult.Applied>(coordinator.submitAction(actionFor(), ControlKind.APPROVE))
        assertEquals("an UNKNOWN pin never reissues a POST", 1, transport.submitCount.get())
        assertEquals(1, transport.queryCount.get())
        assertEquals(listOf(CONTROL_COMMAND_ID), transport.queried.toList())
        assertTrue(coordinator.state.value.pendingActions.isEmpty())
        assertEquals(ControlJournalStatus.APPLIED, journal.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)
        assertEquals(1_500L, withTimeout(2_000L) { delayed.await() })
        withTimeout(2_000L) { cleaned.await() }
    }

    @Test
    fun persistedClaimedJournalRecoversToUnknownAfterProcessRestart() {
        val backing = mutableMapOf<String, String>()
        val storage = object : StringStorage {
            override fun read(key: String): String? = backing[key]
            override fun write(changes: Map<String, String?>, durable: Boolean): Boolean {
                changes.forEach { (k, v) -> if (v == null) backing.remove(k) else backing[k] = v }
                return true
            }
        }
        val beforeCrash = ControlJournalStore(storage = storage, idGenerator = { CONTROL_COMMAND_ID })
        val claimed = beforeCrash.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)
        assertIs<ControlClaimResult.Claimed>(claimed)
        assertEquals(ControlJournalStatus.CLAIMED, beforeCrash.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)?.status)

        val afterRestart = ControlJournalStore(storage = storage, idGenerator = { "cmd-should-not-mint" })
        val recovered = afterRestart.entryFor(CONTROL_ACTION_ID, CONTROL_CREATED_AT)
        assertEquals(ControlJournalStatus.UNKNOWN, recovered?.status)
        assertEquals(CONTROL_COMMAND_ID, recovered?.commandId)

        val retryClaim = afterRestart.claim(CONTROL_ACTION_ID, CONTROL_CREATED_AT, ControlKind.APPROVE)
        val reconcile = assertIs<ControlClaimResult.NeedsReconcile>(retryClaim)
        assertEquals(CONTROL_COMMAND_ID, reconcile.entry.commandId)
        assertEquals(ControlJournalStatus.UNKNOWN, reconcile.entry.status)
    }
}
