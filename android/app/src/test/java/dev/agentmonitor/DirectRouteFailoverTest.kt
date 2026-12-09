package dev.agentmonitor

import java.io.IOException
import java.net.InetAddress
import java.net.SocketTimeoutException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test

class DirectRouteFailoverTest {
    private val dual = ConnectionProfile(
        "dual", ConnectionMode.LAN, "Desktop", "https://192.168.1.2:8765/", serviceName = "desktop",
        altEndpoints = listOf(EndpointCandidate("ts", "100.64.0.2", 8765)),
    )
    private val lan = dual.buildDirectProbeTargets().first()
    private val ts = dual.buildDirectProbeTargets().last()
    private val discovered = LanService("desktop", "Desktop", "desktop", lan.endpoint, null, InetAddress.getLoopbackAddress())
    private var now = 0L
    private val cooldowns = EndpointCooldowns { now }
    private val phases = mutableListOf<ConnectionPhase>()
    private val probes = mutableListOf<DirectProbeTarget>()

    private suspend fun race(targets: List<DirectProbeTarget>): DirectProbeTarget {
        val result = EndpointRacer.raceTargets(targets, cooldowns = cooldowns) {
            probes.add(it)
            EndpointProbeOutcome.Matched(it)
        }
        return (result as EndpointRaceResult.Winner).matched.target
    }

    private suspend fun fail(failure: IOException, selected: DirectProbeTarget?, profile: ConnectionProfile = dual) =
        directAttemptFailure(failure, profile, selected?.candidate, cooldowns, phases::add) {
            assertFalse("Dual-route recovery must not depend on NSD", profile.hasTailscaleCandidate)
            false
        }

    private val sync = SyncCoordinator(SnapshotStore(), { state ->
        if (state == TransportState.CONNECTED) phases.add(ConnectionPhase.CONNECTED)
    }, {}, {}, { true })

    private suspend fun connect() {
        sync.prepareSubscription({ WireProtocol.snapshot(Raw.snapshot(1, 1)) }) {
            WireProtocol.page(Raw.page(1..1, 1))
        }
        sync.frame(WireProtocol.frame(Raw.replay(IntRange.EMPTY, 1)))
        sync.frame(WireProtocol.frame(Raw.frame("snapshot", 1, 1)))
    }

    @Test fun snapshotTimeoutAfterMatchedPingHandsOffToTailscaleUntilCooldownExpires() = runBlocking {
        val targets = dual.buildDirectProbeTargets()
        val first = race(targets)
        assertEquals(lan, first)
        val exit = try {
            sync.prepareSubscription({ throw SocketTimeoutException("snapshot") }) { error("unexpected history fetch") }
            error("expected snapshot timeout")
        } catch (failure: IOException) {
            fail(failure, first)
        }
        assertEquals(AttemptExit.RETRY_ALTERNATE, exit)
        probes.clear()
        assertEquals(ts, race(targets))
        assertEquals(listOf(ts), probes)
        connect()
        now = 44_999L
        assertNull(EndpointRacer.probeLanUpgrade(targets, cooldowns) { error("premature LAN upgrade") })
        assertEquals(listOf(ConnectionPhase.CONNECTED), phases)
        now++
        assertEquals(lan, EndpointRacer.probeLanUpgrade(targets, cooldowns) { EndpointProbeOutcome.Matched(it) }?.target)
        assertEquals(lan, race(targets))
    }

    @Test fun grantedLanLosingPermissionLeavesTailscaleAvailableEvenAfterAnOfflineRetry() = runBlocking {
        val targets = approvedDirectTargets(dual, true) { discovered }
        val granted = race(targets)
        assertEquals(discovered.serviceName, granted.serviceName)
        assertEquals(AttemptExit.RETRY_ALTERNATE, fail(LanAuthorizationRequired(), granted))
        for (failure in listOf(LanAuthorizationRequired(), DiscoveryUnavailable())) {
            val available = approvedDirectTargets(dual, true) { throw failure }
            assertEquals(listOf(ts), available)
            val offline = EndpointRacer.raceTargets(available, cooldowns = cooldowns) {
                EndpointProbeOutcome.Unreachable(it.candidate, "offline")
            } as EndpointRaceResult.AllFailed
            assertFalse(offline.isTerminalIdentityFailure)
            assertEquals(AttemptExit.DISCONNECTED, fail(IOException("unreachable"), null))
            assertEquals(ts, race(available))
        }
        connect()
        assertEquals(listOf(ConnectionPhase.CONNECTED), phases)
    }

    @Test fun lanOnlyMissingGrantHoldsForAuthorizationAndHardFailuresNeverCoolEndpoints() = runBlocking {
        val single = dual.copy(altEndpoints = emptyList())
        try {
            approvedDirectTargets(single, true) { throw LanAuthorizationRequired() }
            fail("missing grant must reach the stream client")
        } catch (failure: LanAuthorizationRequired) {
            assertEquals(AttemptExit.TERMINAL, fail(failure, null, single))
        }
        assertEquals(AttemptExit.TERMINAL, fail(SocketTimeoutException(), lan, single))
        assertEquals(AttemptExit.TERMINAL, fail(HttpStatusException(403, null), lan))
        assertEquals(AttemptExit.TERMINAL, fail(IOException(LanIdentityException()), lan))
        assertEquals(listOf(ConnectionPhase.AWAITING_AUTHORIZATION, ConnectionPhase.AWAITING_AUTHORIZATION,
            ConnectionPhase.CREDENTIAL_REVOKED, ConnectionPhase.IDENTITY_CHANGED), phases)
        assertFalse(cooldowns.isCooling(lan.candidate))
    }

    @Test fun failedGrantedEndpointAllowsTailscaleHandoffBeforeRediscovery() = runBlocking {
        cooldowns.markFailed(lan.candidate)
        val fast = raceApprovedDirectTargets(dual, true, cooldowns, { error("NSD delayed healthy Tailscale") }) {
            probes.add(it)
            EndpointProbeOutcome.Matched(it)
        } as EndpointRaceResult.Winner
        assertEquals(listOf(ts), probes)
        assertEquals(ts, fast.matched.target)

        probes.clear()
        val fallback = raceApprovedDirectTargets(dual, true, cooldowns, { discovered }) {
            probes.add(it)
            if (it == ts) EndpointProbeOutcome.Unreachable(it.candidate, "offline") else EndpointProbeOutcome.Matched(it)
        } as EndpointRaceResult.Winner
        assertEquals(listOf(ts.candidate, lan.candidate), probes.map { it.candidate })
        assertEquals(discovered.serviceName, fallback.matched.target.serviceName)
    }

    @Test fun cooledLanIsTriedLastIfTheFreshTailscaleEndpointIsOffline() = runBlocking {
        cooldowns.markFailed(lan.candidate)
        val result = EndpointRacer.raceTargets(listOf(lan, ts), cooldowns = cooldowns) {
            probes.add(it)
            if (it == ts) EndpointProbeOutcome.Unreachable(it.candidate, "offline") else EndpointProbeOutcome.Matched(it)
        } as EndpointRaceResult.Winner
        assertEquals(listOf(ts, lan), probes)
        assertEquals(lan, result.matched.target)
    }

    @Test fun dualRouteHistoryHonorsServerBackoffAndSurfacesUnqualifiedGatewayFailures() = runBlocking {
        connect()
        assertEquals(7_000L, sync.refreshLiveHistory({ throw HttpStatusException(503, 7) }, {}, failoverOnIo = true))
        try {
            sync.refreshLiveHistory({ throw HttpStatusException(502, null) }, {}, failoverOnIo = true)
            error("expected route failure")
        } catch (failure: HttpStatusException) {
            assertEquals(502, failure.code)
        }
    }

    @Test fun liveHistoryTransportFailurePropagatesAndAllCoolingRoutesStillRetry() = runBlocking {
        connect()
        val timeout = SocketTimeoutException("page")
        try {
            sync.refreshLiveHistory({ throw timeout }, {}, failoverOnIo = true)
            error("expected a transport failure")
        } catch (failure: IOException) {
            assertSame(timeout, failure)
            fail(failure, lan)
        }
        assertFalse(cooldowns.isCooling(lan.candidate.copy(kind = "ts")))
        assertFalse(cooldowns.isCooling(lan.candidate.copy(port = 8766)))
        fail(IOException("WS closed"), ts)
        assertEquals(lan, race(dual.buildDirectProbeTargets()))
        cooldowns.clear()
        assertFalse(cooldowns.isCooling(lan.candidate))
        assertFalse(cooldowns.isCooling(ts.candidate))
    }
}
