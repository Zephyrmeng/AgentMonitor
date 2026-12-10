package dev.agentmonitor

import android.net.ConnectivityManager
import com.sun.net.httpserver.HttpServer
import com.sun.net.httpserver.HttpsConfigurator
import com.sun.net.httpserver.HttpsServer
import java.net.InetSocketAddress
import java.util.concurrent.CopyOnWriteArrayList
import javax.net.ssl.SSLContext
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestCoroutineScheduler
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.mockito.Mockito.*

@OptIn(ExperimentalCoroutinesApi::class)
class RelayHandshakeBackoffTest {
    @Test fun remoteUpgrade429WaitsForRetryAfter() = checkHandshake(ConnectionMode.REMOTE, 429, "75")

    @Test fun dualRouteUpgrade429WaitsBeforeTryingEitherRoute() = checkHandshake(ConnectionMode.LAN, 429, "75")

    @Test fun remoteUpgrade503AlsoHonorsRetryAfter() = checkHandshake(ConnectionMode.REMOTE, 503, "75")

    @Test fun dualRouteUpgrade429WithoutRetryAfterWaitsBeforeFailover() = checkHandshake(ConnectionMode.LAN, 429, null)

    @Test fun revokedDirectCredentialsTakePrecedenceOverRetryAfter() {
        for (code in listOf(401, 403)) checkHandshake(ConnectionMode.LAN, code, "75")
    }

    private val deviceId = "12345678-1234-4abc-8def-123456789012"

    private class Peer(tls: SSLContext?, status: Int, retryAfter: String?) : AutoCloseable {
        private val address = InetSocketAddress("127.0.0.1", 0)
        private val server = if (tls == null) {
            HttpServer.create(address, 0)
        } else {
            HttpsServer.create(address, 0).apply { httpsConfigurator = HttpsConfigurator(tls) }
        }
        val port = server.address.port
        val endpoint = "${if (tls == null) "http" else "https"}://127.0.0.1:$port/"
        val requests = CopyOnWriteArrayList<String>()

        init {
            server.createContext("/") { exchange ->
                exchange.use {
                    requests.add(it.requestURI.toString())
                    val body = when (it.requestURI.path) {
                        "/api/v1/snapshot" -> Raw.snapshot(1, 1)
                        "/api/v1/events" -> Raw.page(1..1, 1)
                        else -> null
                    }
                    when {
                        body != null -> {
                            val bytes = body.toByteArray()
                            it.sendResponseHeaders(200, bytes.size.toLong())
                            it.responseBody.write(bytes)
                        }
                        it.requestURI.path == "/ws/v1/stream" && it.requestHeaders.getFirst("Upgrade").equals("websocket", true) -> {
                            if (retryAfter != null) it.responseHeaders.set("Retry-After", retryAfter)
                            it.sendResponseHeaders(status, -1)
                        }
                        else -> it.sendResponseHeaders(404, -1) // A pinned desktop may serve a legacy 404 on ping.
                    }
                }
            }
            server.start()
        }

        override fun close() = server.stop(0)
    }

    private fun checkHandshake(mode: ConnectionMode, status: Int, retryAfter: String?) {
        val identity = if (mode == ConnectionMode.LAN) TestIdentity(deviceId) else null
        val tls = identity?.serverContext()
        Peer(tls, status, retryAfter).use { primary ->
            tls?.let { Peer(it, status, retryAfter) }.use { alternate ->
                val profile = ConnectionProfile(
                    "fixture", mode, "Test relay", primary.endpoint, deviceId = identity?.let { deviceId },
                    spkiFingerprint = identity?.fingerprint,
                    altEndpoints = listOfNotNull(alternate?.let { EndpointCandidate("ts", "127.0.0.1", it.port) }),
                )
                val routes = DirectRouteTracker()
                if (alternate != null) {
                    // Begin with a matched LAN route. Any pre-retry ping of the healthy alternate is a failover.
                    val lan = profile.buildDirectProbeTargets().first { it.candidate.isLan }
                    routes.stagePreferredUpgrade(profile.profileId, EndpointProbeOutcome.Matched(lan))
                }
                val runtime = mock(MonitorRuntime::class.java)
                val app = testApplication(runtime, profile, routes)
                val clock = TestCoroutineScheduler()
                val dispatcher = StandardTestDispatcher(clock)
                val client = RelayStreamClient(app, profile, "test", {}, dispatcher)
                var disconnected = false
                doAnswer { disconnected = true }.`when`(runtime).setConnection(TransportState.DISCONNECTED)
                runBlocking {
                    val stream = launch(dispatcher) { client.run() }
                    try {
                        // OkHttp uses real I/O. Pump its callbacks without advancing the retry clock.
                        clock.pumpUntil { disconnected }
                        assertEquals(listOf("/api/v1/snapshot", "/api/v1/events?tail=true&limit=100",
                            "/ws/v1/stream?after_cursor=1&authority_id=A"), primary.requests.toList())
                        assertEquals(emptyList<String>(), alternate?.requests.orEmpty())
                        verify(runtime, never()).setConnection(TransportState.CONNECTED)
                        if (status == 401 || status == 403) {
                            verify(runtime).setPhase(ConnectionPhase.CREDENTIAL_REVOKED)
                            assertTrue("Revoked credentials must stop the stream", stream.isCompleted)
                        } else {
                            verify(runtime).setPhase(ConnectionPhase.UNREACHABLE)
                            val expectedMillis = (retryAfter?.toLong() ?: 1L) * 1_000
                            clock.advanceTimeBy(expectedMillis - 1)
                            clock.runCurrent()
                            verify(runtime, never()).addReconnect()
                            clock.advanceTimeBy(1)
                            clock.runCurrent()
                            verify(runtime).addReconnect()
                        }
                    } finally {
                        stream.cancel()
                        clock.pumpUntil { stream.isCompleted }
                    }
                }
            }
        }
    }

    private suspend fun TestCoroutineScheduler.pumpUntil(done: () -> Boolean) = withTimeout(10_000L) {
        while (!done()) {
            runCurrent()
            delay(1)
        }
    }

    private fun testApplication(
        runtime: MonitorRuntime,
        profile: ConnectionProfile,
        routes: DirectRouteTracker,
    ): MonitorApplication {
        val app = mock(MonitorApplication::class.java)
        `when`(app.applicationContext).thenReturn(app)
        `when`(app.monitor).thenReturn(runtime)
        `when`(app.getSystemService(ConnectivityManager::class.java)).thenReturn(mock(ConnectivityManager::class.java))
        `when`(runtime.store).thenReturn(SnapshotStore())
        `when`(runtime.connection).thenReturn(MutableStateFlow(TransportState.DISCONNECTED))
        `when`(runtime.phase).thenReturn(MutableStateFlow(ConnectionPhase.UNCONFIGURED))
        `when`(runtime.profiles).thenReturn(MutableStateFlow(ConnectionProfiles(listOf(profile))))
        `when`(runtime.manualRetrySignal).thenReturn(Channel(Channel.CONFLATED))
        `when`(runtime.directRoutes).thenReturn(routes)
        `when`(runtime.control).thenReturn(mock(ControlRuntimeCoordinator::class.java))
        `when`(runtime.lanDiscovery).thenReturn(mock(LanDiscoveryManager::class.java))
        return app
    }
}
