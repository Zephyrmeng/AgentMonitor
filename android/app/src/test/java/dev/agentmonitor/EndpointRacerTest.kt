package dev.agentmonitor

import java.io.IOException
import java.net.InetAddress
import java.security.KeyStore
import java.time.Instant
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLServerSocket
import javax.net.ssl.SSLSocket
import kotlin.concurrent.thread
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private const val TARGET_DEVICE_ID = "12345678-1234-4abc-8def-123456789012"
private const val FOREIGN_DEVICE_ID = "12345678-1234-4abc-9def-123456789012"

class EndpointRacerTest {
    private val secret = "B".repeat(43)
    private val viewerToken = "amv_" + "V".repeat(43)

    @Test
    fun lanWinsWithin250msGraceWindowEvenWhenTailscaleRespondsFirst() = runBlocking {
        val lanCandidate = EndpointCandidate("lan", "192.168.31.10", 8765)
        val tsCandidate = EndpointCandidate("ts", "100.64.0.8", 8765)
        val tsMatchedGate = CompletableDeferred<Unit>()

        val result = EndpointRacer.raceEndpoints(
            candidates = listOf(lanCandidate, tsCandidate),
            deviceId = TARGET_DEVICE_ID,
            spkiFingerprint = "sha256:" + "A".repeat(43),
            graceWindowMs = 250L,
        ) { target ->
            if (target.candidate.isTailscale) {
                tsMatchedGate.complete(Unit)
                EndpointProbeOutcome.Matched(target)
            } else {
                // Guarantee Tailscale finishes first and enters the 250ms grace window before LAN responds.
                tsMatchedGate.await()
                delay(35L)
                EndpointProbeOutcome.Matched(target)
            }
        }

        assertTrue(result is EndpointRaceResult.Winner)
        val winner = result as EndpointRaceResult.Winner
        assertEquals(EndpointCandidate.KIND_LAN, winner.candidate.kind)
        assertEquals("192.168.31.10", winner.candidate.host)
    }

    @Test
    fun lanRespondingFirstShortCircuitsImmediatelyAndCancelsPendingTailscale() = runBlocking {
        val lanCandidate = EndpointCandidate("lan", "192.168.31.10", 8765)
        val tsCandidate = EndpointCandidate("ts", "100.64.0.8", 8765)
        val tsStarted = CompletableDeferred<Unit>()
        val tsCancelled = AtomicBoolean(false)

        val result = EndpointRacer.raceEndpoints(
            candidates = listOf(lanCandidate, tsCandidate),
            deviceId = TARGET_DEVICE_ID,
            spkiFingerprint = "sha256:" + "A".repeat(43),
            graceWindowMs = 250L,
        ) { target ->
            if (target.candidate.isTailscale) {
                tsStarted.complete(Unit)
                try {
                    awaitCancellation()
                } finally {
                    tsCancelled.set(true)
                }
            } else {
                tsStarted.await()
                EndpointProbeOutcome.Matched(target)
            }
        }

        assertTrue(result is EndpointRaceResult.Winner)
        assertEquals(EndpointCandidate.KIND_LAN, (result as EndpointRaceResult.Winner).candidate.kind)
        assertTrue("Pending Tailscale probe should be cancelled once LAN wins", tsCancelled.get())
    }

    @Test
    fun tailscaleWinsAfterGraceWindowOrImmediatelyOnceAllLanCandidatesFail() = runBlocking {
        val lanCandidate = EndpointCandidate("lan", "192.168.31.10", 8765)
        val tsCandidate = EndpointCandidate("ts", "100.64.0.8", 8765)

        // Case 1: LAN blackholes past the 250ms grace window -> Tailscale wins and cancels hanging LAN probe.
        val lanCancelled = AtomicBoolean(false)
        val startNs = System.nanoTime()
        val graceWinner = EndpointRacer.raceEndpoints(
            candidates = listOf(lanCandidate, tsCandidate),
            deviceId = TARGET_DEVICE_ID,
            spkiFingerprint = "sha256:" + "A".repeat(43),
            graceWindowMs = 250L,
        ) { target ->
            if (target.candidate.isTailscale) {
                EndpointProbeOutcome.Matched(target)
            } else {
                try {
                    awaitCancellation()
                } finally {
                    lanCancelled.set(true)
                }
            }
        }
        val elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startNs)
        assertTrue(graceWinner is EndpointRaceResult.Winner)
        assertEquals(EndpointCandidate.KIND_TS, (graceWinner as EndpointRaceResult.Winner).candidate.kind)
        assertTrue("Hanging LAN probe must be cancelled on grace expiry", lanCancelled.get())
        assertTrue("Expected ~250ms grace wait, got ${elapsedMs}ms", elapsedMs in 200L..1_500L)

        // Case 2: LAN fails early -> Tailscale returns immediately without waiting out a long grace timer.
        val tsMatchedGate = CompletableDeferred<Unit>()
        val earlyStartNs = System.nanoTime()
        val earlyWinner = EndpointRacer.raceEndpoints(
            candidates = listOf(lanCandidate, tsCandidate),
            deviceId = TARGET_DEVICE_ID,
            spkiFingerprint = "sha256:" + "A".repeat(43),
            graceWindowMs = 3_000L,
        ) { target ->
            if (target.candidate.isTailscale) {
                tsMatchedGate.complete(Unit)
                EndpointProbeOutcome.Matched(target)
            } else {
                tsMatchedGate.await()
                EndpointProbeOutcome.Unreachable(target.candidate, "connection_refused")
            }
        }
        val earlyElapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - earlyStartNs)
        assertTrue(earlyWinner is EndpointRaceResult.Winner)
        assertEquals(EndpointCandidate.KIND_TS, (earlyWinner as EndpointRaceResult.Winner).candidate.kind)
        assertTrue("Should short-circuit as soon as last LAN fails, got ${earlyElapsedMs}ms", earlyElapsedMs < 1_000L)
    }

    @Test
    fun lanPingSupportsV12JsonLegacy404CompatAndRejectsWrongDeviceIdWithoutSendingBearer() = runBlocking {
        val identity = TestIdentity(TARGET_DEVICE_ID)
        val candidate = EndpointCandidate("lan", "127.0.0.1", 8765)

        // 1) v1.2 /api/v1/lan/ping HTTP 200 with matching device_id succeeds and sends zero Authorization header.
        MultiRequestTlsServer(identity) { path ->
            assertEquals("/api/v1/lan/ping", path)
            "200 OK" to """{"ok":true,"device_id":"$TARGET_DEVICE_ID"}"""
        }.use { server ->
            val target = DirectProbeTarget(candidate.copy(port = server.port), server.endpoint)
            val outcome = probeEndpointIdentity("p1", TARGET_DEVICE_ID, identity.fingerprint, target)
            assertTrue(outcome is EndpointProbeOutcome.Matched)
            assertFalse((outcome as EndpointProbeOutcome.Matched).legacy404Compat)
            val rawReq = requireNotNull(server.requests.poll(2, TimeUnit.SECONDS))
            assertTrue(rawReq.startsWith("GET /api/v1/lan/ping HTTP/1.1"))
            assertFalse("Identity preflight must never carry Bearer token", rawReq.contains("Authorization", ignoreCase = true))
        }

        // 2) Legacy v1.1 desktop returning HTTP 404 after passing TLS SPKI + SAN pinning is accepted as compatible.
        MultiRequestTlsServer(identity) { "404 Not Found" to """{"error":"not_found"}""" }.use { server ->
            val target = DirectProbeTarget(candidate.copy(port = server.port), server.endpoint)
            val outcome = probeEndpointIdentity("p1", TARGET_DEVICE_ID, identity.fingerprint, target)
            assertTrue(outcome is EndpointProbeOutcome.Matched)
            assertTrue((outcome as EndpointProbeOutcome.Matched).legacy404Compat)
        }

        // 3) HTTP 200 with mismatched device_id or ok=false is strictly rejected as IdentityMismatch.
        for (badBody in listOf(
            """{"ok":true,"device_id":"$FOREIGN_DEVICE_ID"}""",
            """{"ok":false,"device_id":"$TARGET_DEVICE_ID"}""",
            """not-json""",
        )) {
            MultiRequestTlsServer(identity) { "200 OK" to badBody }.use { server ->
                val target = DirectProbeTarget(candidate.copy(port = server.port), server.endpoint)
                val outcome = probeEndpointIdentity("p1", TARGET_DEVICE_ID, identity.fingerprint, target)
                assertTrue("Expected IdentityMismatch for $badBody, got $outcome", outcome is EndpointProbeOutcome.IdentityMismatch)
            }
        }
    }

    @Test
    fun unfamiliarWifiPrivateIpCollisionNeverLeaksTokenNeverBlocksTailscaleAndNeverLocksIdentity() = runBlocking {
        val trustedDesktop = TestIdentity(TARGET_DEVICE_ID)
        val cafeStrangerDevice = TestIdentity(FOREIGN_DEVICE_ID)

        // Scenario A: Private LAN IP collides with another TLS server on cafe Wi-Fi while Tailscale is online.
        MultiRequestTlsServer(cafeStrangerDevice) {
            "200 OK" to """{"ok":true,"device_id":"$FOREIGN_DEVICE_ID"}"""
        }.use { strangerLan ->
            MultiRequestTlsServer(trustedDesktop) {
                "200 OK" to """{"ok":true,"device_id":"$TARGET_DEVICE_ID"}"""
            }.use { tailscale ->
                val candidates = listOf(
                    EndpointCandidate("lan", strangerLan.host, strangerLan.port),
                    EndpointCandidate("ts", tailscale.host, tailscale.port),
                )
                val race = EndpointRacer.raceEndpoints(
                    candidates = candidates,
                    deviceId = TARGET_DEVICE_ID,
                    spkiFingerprint = trustedDesktop.fingerprint,
                )
                assertTrue(race is EndpointRaceResult.Winner)
                val winner = race as EndpointRaceResult.Winner
                assertEquals(EndpointCandidate.KIND_TS, winner.candidate.kind)
                assertEquals(tailscale.port, winner.candidate.port)
                assertTrue(winner.suppressedPrivateMismatch)
                // TLS handshake rejected cafeStrangerDevice before sending any HTTP application bytes.
                assertEquals(false, strangerLan.applicationDataReceived.poll(2, TimeUnit.SECONDS))
                assertTrue(strangerLan.requests.isEmpty())
            }
        }

        // Scenario B: Private LAN IP collides on cafe Wi-Fi AND Tailscale is currently unreachable ->
        // Must downgrade to PRIVATE_ADDRESS_MISMATCH (non-terminal) instead of terminal IDENTITY_CHANGED!
        MultiRequestTlsServer(cafeStrangerDevice) { "200 OK" to "{}" }.use { strangerLan ->
            val deadTsPort = allocateClosedPort()
            val candidates = listOf(
                EndpointCandidate("lan", strangerLan.host, strangerLan.port),
                EndpointCandidate("ts", "127.0.0.1", deadTsPort),
            )
            val allFailed = EndpointRacer.raceEndpoints(
                candidates = candidates,
                deviceId = TARGET_DEVICE_ID,
                spkiFingerprint = trustedDesktop.fingerprint,
                timeoutMillis = 1_500L,
            )
            assertTrue(allFailed is EndpointRaceResult.AllFailed)
            val failed = allFailed as EndpointRaceResult.AllFailed
            assertEquals(EndpointFailureClassification.PRIVATE_ADDRESS_MISMATCH, failed.classification)
            assertFalse("Private IP collision must not lock multi-route profile as terminal identity failure", failed.isTerminalIdentityFailure)
        }

        // Scenario C: If the Tailscale endpoint itself presents a changed identity (or single-route LAN-only changes),
        // terminal IDENTITY_MISMATCH is still reported.
        MultiRequestTlsServer(cafeStrangerDevice) { "200 OK" to "{}" }.use { rotatedTs ->
            val failedTs = EndpointRacer.raceEndpoints(
                candidates = listOf(EndpointCandidate("ts", rotatedTs.host, rotatedTs.port)),
                deviceId = TARGET_DEVICE_ID,
                spkiFingerprint = trustedDesktop.fingerprint,
            ) as EndpointRaceResult.AllFailed
            assertEquals(EndpointFailureClassification.IDENTITY_MISMATCH, failedTs.classification)
            assertTrue(failedTs.isTerminalIdentityFailure)
        }
    }

    @Test
    fun pairingRedeemRacesToTailscaleWithoutDoubleSpendingSecretAndPreservesAllEndpoints() = runBlocking {
        val identity = TestIdentity(TARGET_DEVICE_ID)
        val closedLanPort = allocateClosedPort()

        // 1) Primary LAN unreachable at scan time, Tailscale reachable -> redeems over Tailscale and saves both endpoints.
        MultiRequestTlsServer(identity) { path ->
            when (path) {
                "/api/v1/lan/ping" -> "200 OK" to """{"ok":true,"device_id":"$TARGET_DEVICE_ID"}"""
                "/api/v1/pair/redeem" -> "200 OK" to """{"phone_id":"phone_ts","viewer_token":"$viewerToken"}"""
                else -> "404 Not Found" to ""
            }
        }.use { tsServer ->
            val primaryLanUrl = requireNotNull(lanEndpoint("127.0.0.1", closedLanPort))
            val tsAlt = EndpointCandidate("ts", tsServer.host, tsServer.port)
            val draft = PairingDraft.Lan(
                deviceId = TARGET_DEVICE_ID,
                name = "MacBook Pro",
                endpoint = primaryLanUrl,
                spkiFingerprint = identity.fingerprint,
                secret = secret,
                expiresAt = Instant.now().epochSecond + 300,
                altEndpoints = listOf(tsAlt),
            )
            val session = raceRedeemPairingOffer(draft, selection = null, probeTimeoutMillis = 1_500L)
            assertEquals(RedeemResult.Success("phone_ts", viewerToken), session.result)
            assertEquals(EndpointCandidate.KIND_TS, session.winningTarget?.candidate?.kind)

            val (savedPrimary, savedAlts) = resolveSavedLanEndpoints(draft, selection = null, session.winningTarget)
            assertEquals(primaryLanUrl.toString(), savedPrimary)
            assertEquals(listOf(tsAlt), savedAlts)
        }

        // 2) Both LAN and Tailscale online -> LAN wins preflight and redeem is sent ONCE only to LAN.
        val lanRedeems = AtomicInteger(0)
        val tsRedeems = AtomicInteger(0)
        MultiRequestTlsServer(identity) { path ->
            if (path == "/api/v1/pair/redeem") {
                lanRedeems.incrementAndGet()
                "200 OK" to """{"phone_id":"phone_lan","viewer_token":"$viewerToken"}"""
            } else "200 OK" to """{"ok":true,"device_id":"$TARGET_DEVICE_ID"}"""
        }.use { lanServer ->
            MultiRequestTlsServer(identity) { path ->
                if (path == "/api/v1/pair/redeem") tsRedeems.incrementAndGet()
                "200 OK" to """{"ok":true,"device_id":"$TARGET_DEVICE_ID"}"""
            }.use { tsServer ->
                val draft = PairingDraft.Lan(
                    deviceId = TARGET_DEVICE_ID,
                    name = "Mac Studio",
                    endpoint = lanServer.endpoint,
                    spkiFingerprint = identity.fingerprint,
                    secret = secret,
                    expiresAt = Instant.now().epochSecond + 300,
                    altEndpoints = listOf(EndpointCandidate("ts", tsServer.host, tsServer.port)),
                )
                val session = raceRedeemPairingOffer(draft, selection = null)
                assertEquals(RedeemResult.Success("phone_lan", viewerToken), session.result)
                assertEquals(1, lanRedeems.get())
                assertEquals("One-time pairing secret must never be sent to losing candidate", 0, tsRedeems.get())
            }
        }
    }

    @Test
    fun lanUpgradeProbeRouteChannelLabelsAndTroubleshootingHintsCoverAllDirectCombinations() = runBlocking {
        val profileBoth = ConnectionProfile(
            profileId = "p-dual",
            mode = ConnectionMode.LAN,
            displayName = "Office Mac",
            endpoint = "https://192.168.1.20:8765/",
            deviceId = TARGET_DEVICE_ID,
            spkiFingerprint = "sha256:" + "A".repeat(43),
            altEndpoints = listOf(EndpointCandidate("ts", "100.64.0.8", 8765)),
        )
        val profileLanOnly = profileBoth.copy(profileId = "p-lan", altEndpoints = emptyList())

        // upgradeRace: only probes LAN candidates while connected over Tailscale.
        val lanTargets = profileBoth.lanOnlyProbeTargets()
        assertEquals(1, lanTargets.size)
        assertEquals(EndpointCandidate.KIND_LAN, lanTargets.single().candidate.kind)
        assertNull(
            EndpointRacer.probeLanUpgrade(lanTargets) {
                EndpointProbeOutcome.Unreachable(it.candidate, "away_from_home")
            },
        )
        val upgraded = EndpointRacer.probeLanUpgrade(lanTargets) { EndpointProbeOutcome.Matched(it) }
        assertNotNull(upgraded)
        assertEquals("192.168.1.20", upgraded?.candidate?.host)

        // UI channel labels distinguish LAN vs Tailscale without breaking default LAN display.
        val tsRoute = ActiveDirectRoute("p-dual", EndpointCandidate.KIND_TS, "https://100.64.0.8:8765/")
        val lanRoute = ActiveDirectRoute("p-dual", EndpointCandidate.KIND_LAN, "https://192.168.1.20:8765/")
        assertEquals("Tailscale", resolveDeckHostHeader(profileBoth, LinkHealth.ONLINE, compactMode = false, tsRoute).modeLabel)
        assertEquals("TS", resolveDeckHostHeader(profileBoth, LinkHealth.ONLINE, compactMode = true, tsRoute).modeLabel)
        assertEquals("局域网", resolveDeckHostHeader(profileBoth, LinkHealth.ONLINE, compactMode = false, lanRoute).modeLabel)

        val diagTs = formatDiagnosticsActiveProfile(profileBoth, TransportState.CONNECTED, tsRoute)
        assertEquals("Tailscale", diagTs.modeLabel)
        assertEquals("100.64.0.8:8765", diagTs.endpointLabel)

        val switcherTs = buildHostQuickSwitcherItems(
            ConnectionProfiles(listOf(profileBoth), "p-dual"),
            ConnectionPhase.CONNECTED,
            LinkHealth.ONLINE,
            tsRoute,
        ).single()
        assertEquals("Tailscale", switcherTs.modeLabel)
        assertEquals("100.64.0.8:8765", switcherTs.endpointSummary)

        // Multi-route profile leaving Wi-Fi enters UNREACHABLE (with Tailscale guidance) rather than LEFT_LAN_NO_REMOTE.
        assertEquals(
            ConnectionPhase.UNREACHABLE,
            unreachablePhase(ConnectionMode.LAN, hasRemote = false, leftLan = true, hasTailscale = true),
        )

        val dualHints = buildDisconnectTroubleshootingHints(profileBoth, ConnectionPhase.UNREACHABLE).joinToString("\n")
        assertTrue(dualHints.contains("AgentMonitor 正在运行"))
        assertTrue(dualHints.contains("Wi-Fi") && dualHints.contains("防火墙"))
        assertTrue(dualHints.contains("Tailscale"))

        val lanOnlyHints = buildDisconnectTroubleshootingHints(profileLanOnly, ConnectionPhase.UNREACHABLE).joinToString("\n")
        assertTrue(lanOnlyHints.contains("Wi-Fi"))
        assertFalse(lanOnlyHints.contains("Tailscale"))
    }
}

private fun allocateClosedPort(): Int =
    java.net.ServerSocket(0, 1, InetAddress.getByName("127.0.0.1")).use { it.localPort }

private class MultiRequestTlsServer(
    identity: TestIdentity,
    val host: String = "127.0.0.1",
    private val handler: (path: String) -> Pair<String, String>,
) : AutoCloseable {
    private val keyStore = KeyStore.getInstance("PKCS12").apply {
        load(null)
        setKeyEntry("fixture", identity.pair.private, charArrayOf(), arrayOf(identity.certificate))
    }
    private val kmf = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm()).apply {
        init(keyStore, charArrayOf())
    }
    private val sslContext = SSLContext.getInstance("TLS").apply { init(kmf.keyManagers, null, null) }
    private val serverSocket =
        sslContext.serverSocketFactory.createServerSocket(0, 8, InetAddress.getByName(host)) as SSLServerSocket
    val port: Int = serverSocket.localPort
    val endpoint = requireNotNull(lanEndpoint(host, port))
    val requests = LinkedBlockingQueue<String>()
    val applicationDataReceived = LinkedBlockingQueue<Boolean>()

    private val acceptor = thread(isDaemon = true, name = "MultiRequestTlsServer") {
        while (!serverSocket.isClosed) {
            val socket = try {
                serverSocket.accept() as SSLSocket
            } catch (_: IOException) {
                break
            }
            thread(isDaemon = true, name = "MultiRequestTlsWorker") {
                try {
                    socket.use { tls ->
                        tls.soTimeout = 3_000
                        tls.startHandshake()
                        val reader = tls.inputStream.bufferedReader(Charsets.US_ASCII)
                        val requestLine = reader.readLine() ?: return@use
                        applicationDataReceived.offer(true)
                        val headers = generateSequence { reader.readLine()?.takeIf(String::isNotEmpty) }.toList()
                        val length = headers.firstOrNull { it.startsWith("Content-Length:", ignoreCase = true) }
                            ?.substringAfter(':')?.trim()?.toIntOrNull() ?: 0
                        val bodyChars = CharArray(length)
                        var offset = 0
                        while (offset < length) {
                            val n = reader.read(bodyChars, offset, length - offset)
                            if (n < 0) break
                            offset += n
                        }
                        requests.offer((listOf(requestLine) + headers + bodyChars.concatToString()).joinToString("\n"))
                        val path = requestLine.split(' ').getOrNull(1)?.substringBefore('?').orEmpty()
                        val (status, respBody) = handler(path)
                        val bytes = respBody.toByteArray(Charsets.UTF_8)
                        val head = "HTTP/1.1 $status\r\nContent-Type: application/json\r\n" +
                            "Content-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
                        tls.outputStream.apply {
                            write(head.toByteArray(Charsets.US_ASCII))
                            write(bytes)
                            flush()
                        }
                    }
                } catch (_: IOException) {
                    applicationDataReceived.offer(false)
                }
            }
        }
    }

    override fun close() {
        serverSocket.close()
        acceptor.join(3_000L)
    }
}
