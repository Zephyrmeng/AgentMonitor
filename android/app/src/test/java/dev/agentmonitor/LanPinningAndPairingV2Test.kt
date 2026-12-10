package dev.agentmonitor

import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.InetAddress
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.MessageDigest
import java.security.Signature
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.security.spec.ECGenParameterSpec
import java.time.Instant
import java.util.Base64
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLServerSocket
import javax.net.ssl.SSLSocket
import kotlin.concurrent.thread
import kotlinx.coroutines.runBlocking
import okhttp3.Request
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

private const val DESKTOP = "12345678-1234-4abc-8def-123456789012"
private const val OTHER_DESKTOP = "12345678-1234-4abc-9def-123456789012"

class LanPinningAndPairingV2Test {
    private val now = Instant.ofEpochSecond(1_800_000_000)
    private val fingerprint = "sha256:" + "A".repeat(43)
    private val secret = "B".repeat(43)
    private val fields = "v=2&mode=lan&device_id=$DESKTOP&name=Studio%20%2B%20%F0%9F%90%9F" +
        "&host=192.0.2.8&port=8765&fp=$fingerprint&secret=$secret&exp=${now.epochSecond + 300}"
    private val uri = "agentmonitor://pair?$fields"
    private val viewer = "amv_" + "V".repeat(43)

    @Test
    fun v2DecodesUnicodeAndPercentExactlyOnceAndChecksExpiration() {
        val draft = (PairingUriParser.parse(uri, now = now) as PairingParseResult.Success).draft as PairingDraft.Lan
        assertEquals("Studio + 🐟", draft.name)
        assertEquals("192.0.2.8:8765", draft.hostDisplay)
        assertEquals(DESKTOP, draft.deviceId)
        assertFalse(draft.isExpired(now))
        assertTrue(draft.isExpired(now.plusSeconds(300)))
        assertTrue(PairingUriParser.parse(uri, now = now.plusSeconds(300)) is PairingParseResult.Failure)
        val encodedTwice = uri.replace("name=Studio%20%2B%20%F0%9F%90%9F", "name=A%2520B")
        val once = (PairingUriParser.parse(encodedTwice, now = now) as PairingParseResult.Success).draft
        assertEquals("A%20B", once.label)
    }

    @Test
    fun v2RejectsMalformedFieldsDuplicateKeysAndCollectorMarkers() {
        val malformed = listOf(
            "$uri&%76=2", "$uri&other=1", "$uri#fragment", "$uri\n",
            uri.replace("agentmonitor://pair", "agentmonitor://user@pair"),
            uri.replace("&port=8765", ""), uri.replace("mode=lan", "mode=remote"),
            uri.replace(DESKTOP, DESKTOP.uppercase()), uri.replace("-4abc", "-3abc"),
            uri.replace("host=192.0.2.8", "host=user%40192.0.2.8"),
            uri.replace("host=192.0.2.8", "host=%2531%2532%2537.0.0.1"),
            uri.replace("port=8765", "port=0"), uri.replace("port=8765", "port=65536"),
            uri.replace(fingerprint, "sha256:bad"), uri.replace(secret, "C".repeat(42) + "="),
            uri.replace(secret, "AmC1-" + "B".repeat(38)), uri.replace(secret, "aMc_" + "B".repeat(39)),
            uri.replace("Studio%20", "Studio%0A"),
            uri.replace("Studio%20%2B%20%F0%9F%90%9F", "x".repeat(41)),
            uri.substringBefore("exp=") + "exp=1e9",
            uri.substringBefore("exp=") + "exp=9223372036854775808",
        )
        malformed.forEach { assertTrue(it, PairingUriParser.parse(it, now = now) is PairingParseResult.Failure) }
        // Display name or random SPKI digest containing 'amc_' substring must not falsely trigger rejection.
        val benignName = uri.replace("Studio%20", "AmC_")
        assertTrue(PairingUriParser.parse(benignName, now = now) is PairingParseResult.Success)
    }

    @Test
    fun v2ParsesOptionalAltEndpointsInheritsDefaultPortDeduplicatesAndValidatesBounds() {
        val withAlts = "$uri&alt=ts:100.64.0.8,lan:192.168.31.10:9000,lan:192.0.2.8:8765," +
            "ts:100.64.0.8:8765,ts:[fd7a:115c:a1e0::1]:8766,ts:%5Bfd7a:115c:a1e0::2%5D"
        val parsed = (PairingUriParser.parse(withAlts, now = now) as PairingParseResult.Success).draft as PairingDraft.Lan
        assertEquals(
            listOf(
                EndpointCandidate("ts", "100.64.0.8", 8765),
                EndpointCandidate("lan", "192.168.31.10", 9000),
                EndpointCandidate("ts", "fd7a:115c:a1e0::1", 8766),
                EndpointCandidate("ts", "fd7a:115c:a1e0::2", 8765),
            ),
            parsed.altEndpoints,
        )
        assertTrue(parsed.hasTailscaleCandidate)
        // allCandidates keeps LAN candidates ahead of Tailscale candidates without duplicating primary endpoint.
        assertEquals(
            listOf(
                EndpointCandidate("lan", "192.0.2.8", 8765),
                EndpointCandidate("lan", "192.168.31.10", 9000),
                EndpointCandidate("ts", "100.64.0.8", 8765),
                EndpointCandidate("ts", "fd7a:115c:a1e0::1", 8766),
                EndpointCandidate("ts", "fd7a:115c:a1e0::2", 8765),
            ),
            parsed.allCandidates(),
        )

        val maxSix = (1..6).joinToString(",") { "ts:100.64.0.$it" }
        assertTrue(PairingUriParser.parse("$uri&alt=$maxSix", now = now) is PairingParseResult.Success)

        val invalidAlts = listOf(
            "$uri&alt=",
            "$uri&alt=ts:100.64.0.1,",
            "$uri&alt=,ts:100.64.0.1",
            "$uri&alt=ts:100.64.0.1,,lan:192.168.1.2",
            "$uri&alt=wg:100.64.0.1",
            "$uri&alt=TS:100.64.0.1",
            "$uri&alt=100.64.0.1:8765",
            "$uri&alt=ts:",
            "$uri&alt=ts::8765",
            "$uri&alt=ts:100.64.0.1:0",
            "$uri&alt=ts:100.64.0.1:65536",
            "$uri&alt=ts:100.64.0.1:abc",
            "$uri&alt=ts:fd7a:115c:a1e0::1:8765",
            "$uri&alt=ts:[192.168.1.2]:8765",
            "$uri&alt=ts:user%40100.64.0.1",
            "$uri&alt=ts:100.64.0.1%20",
            "$uri&alt=" + (1..7).joinToString(",") { "ts:100.64.0.$it" },
            "$uri&alt=ts:100.64.0.1&alt=ts:100.64.0.2",
        )
        for (bad in invalidAlts) {
            assertTrue("Expected failure for $bad", PairingUriParser.parse(bad, now = now) is PairingParseResult.Failure)
        }
    }

    @Test
    fun v1StillParsesRemoteAndRejectsCollectorCredentials() {
        val remote = "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.test&label=Office+Relay&token="
        val accepted = (PairingUriParser.parse(remote + "link+viewer") as PairingParseResult.Success).draft
        assertEquals("link+viewer", (accepted as PairingDraft.Remote).config.viewerToken)
        assertEquals("Office Relay", accepted.label)
        for (token in listOf("AMc_signingkey", "AmC1-signingkey", "%61mC_signingkey")) {
            assertTrue(PairingUriParser.parse(remote + token) is PairingParseResult.Failure)
        }
        assertEquals(null, RelayConfig.parse("https://relay.example.test", "AmC1-signingkey"))
    }

    @Test
    fun matchingP256PinRedeemsOfferOverRealTls() = runBlocking {
        val identity = TestIdentity(DESKTOP)
        TestTlsServer(identity, "127.0.0.1", body = """{"phone_id":"phone_fixture","viewer_token":"$viewer"}""").use { server ->
            val result = redeemPairingOffer(offer(identity, server), server.host, server.port, null)
            assertEquals(RedeemResult.Success("phone_fixture", viewer), result)
            val request = requireNotNull(server.requests.poll(2, TimeUnit.SECONDS))
            assertTrue(request.startsWith("POST /api/v1/pair/redeem HTTP/1.1"))
            assertTrue(request.contains("\"device_id\":\"$DESKTOP\""))
            assertTrue(request.contains("\"secret\":\"$secret\""))
        }
    }

    @Test
    fun swappedKeyAndWrongUuidSanNeverReceivePairingSecretOrBearer() = runBlocking {
        val pinned = TestIdentity(DESKTOP)
        val rotated = TestIdentity(DESKTOP)
        val wrongSan = TestIdentity(OTHER_DESKTOP, pinned.pair)
        for (imposter in listOf(rotated, wrongSan)) {
            TestTlsServer(imposter, "127.0.0.1").use { server ->
                val result = redeemPairingOffer(offer(pinned, server), server.host, server.port, null)
                assertEquals(RedeemResult.IdentityChanged, result)
                assertEquals(false, server.applicationData.poll(2, TimeUnit.SECONDS))
            }
            TestTlsServer(imposter, "127.0.0.1").use { server ->
                val transport = LanPinningClient("profile", DESKTOP, pinned.fingerprint, server.endpoint, null)
                try {
                    val request = Request.Builder().url(server.endpoint).header("Authorization", "Bearer $viewer").build()
                    transport.client.newCall(request).execute().close()
                    fail("An unpinned certificate must fail the TLS handshake")
                } catch (failure: IOException) {
                    assertTrue(failure.isLanIdentityFailure())
                } finally {
                    transport.close()
                }
                assertEquals(false, server.applicationData.poll(2, TimeUnit.SECONDS))
            }
        }
    }

    @Test
    fun pinnedInitialRequestsPreserveServerBackoffThroughOkHttp() = runBlocking {
        val identity = TestIdentity(DESKTOP)
        for ((snapshot, status, seconds) in listOf(Triple(true, 429, 27L), Triple(false, 503, 2_147_483_648L))) {
            TestTlsServer(identity, "127.0.0.1", "$status Backoff", retryAfter = seconds.toString()).use { server ->
                val config = RelayConfig(server.endpoint, viewer)
                val transport = LanPinningClient("fixture", DESKTOP, identity.fingerprint, server.endpoint, null)
                try {
                    if (snapshot) RelayStreamClient.fetchSnapshot(config, transport.client)
                    else RelayStreamClient.fetchPage(config, HistoryRequest(null, null), transport.client)
                    fail("Expected server backoff")
                } catch (response: HttpStatusException) {
                    assertEquals(status, response.code)
                    assertEquals(seconds, response.retryAfterSeconds)
                    assertTrue(response.requiresServerBackoff)
                } finally {
                    transport.close()
                }
            }
        }
    }

    @Test
    fun sameDesktopPinAcceptsAddressChangeWithNewEndpointScopedClient() {
        val identity = TestIdentity(DESKTOP)
        for (address in listOf("127.0.0.1", "::1")) {
            TestTlsServer(identity, address).use { server ->
                val transport = LanPinningClient("same-profile", DESKTOP, identity.fingerprint, server.endpoint, null)
                try {
                    val request = Request.Builder().url(server.endpoint).header("Authorization", "Bearer $viewer").build()
                    transport.client.newCall(request).execute().use { assertTrue(it.isSuccessful) }
                    assertTrue(server.requests.poll(2, TimeUnit.SECONDS).orEmpty().contains("Authorization: Bearer $viewer"))
                } finally {
                    transport.close()
                }
            }
        }
    }

    @Test
    fun remoteClientStillRejectsTheSameSelfSignedCertWithPlatformPki() = runBlocking {
        TestTlsServer(TestIdentity(DESKTOP), "127.0.0.1").use { server ->
            try {
                RelayStreamClient.fetchSnapshot(RelayConfig(server.endpoint, viewer))
                fail("Remote transport must require a trusted certificate")
            } catch (failure: IOException) {
                assertTrue(failure is javax.net.ssl.SSLHandshakeException)
                assertEquals(false, server.applicationData.poll(2, TimeUnit.SECONDS))
            }
        }
    }

    @Test
    fun expiredWrongUsageAndCaCertificatesAreRejected() {
        val certificates = listOf(
            TestIdentity(DESKTOP, digitalSignature = false),
            TestIdentity(DESKTOP, serverAuth = false),
            TestIdentity(DESKTOP, expired = true),
            TestIdentity(DESKTOP, ca = true),
        )
        for (identity in certificates) {
            val trust = LanTrustManager(DESKTOP, identity.fingerprint)
            try {
                trust.checkLeaf(identity.certificate)
                fail("Invalid leaf must be rejected")
            } catch (_: LanIdentityException) {
                // Expected with the correct pin and device ID.
            }
        }
    }

    @Test
    fun redeemMapsExpiredUsedRateLimitedAndInvalidViewerResponse() = runBlocking {
        val identity = TestIdentity(DESKTOP)
        val responses = listOf(
            Triple("410 Gone", "", RedeemResult.ExpiredOrUsed),
            Triple("429 Too Many Requests", "", RedeemResult.RateLimited(27)),
            Triple("200 OK", """{"phone_id":"phone_fixture","viewer_token":"AmC_write_example"}""", RedeemResult.InvalidResponse),
        )
        for ((status, body, expected) in responses) {
            TestTlsServer(identity, "127.0.0.1", status, body).use { server ->
                assertEquals(expected, redeemPairingOffer(offer(identity, server), server.host, server.port, null))
                assertNotNull(server.requests.poll(2, TimeUnit.SECONDS))
            }
        }
        TestTlsServer(identity, "127.0.0.1").use { server ->
            val expired = offer(identity, server).copy(expiresAt = 1)
            assertEquals(RedeemResult.ExpiredOrUsed, redeemPairingOffer(expired, server.host, server.port, null))
            assertTrue(server.requests.isEmpty())
        }
    }

    private fun offer(identity: TestIdentity, server: TestTlsServer) = PairingDraft.Lan(
        DESKTOP, "Fixture", server.endpoint, identity.fingerprint, secret, Instant.now().epochSecond + 300,
    )
}

private class TestTlsServer(
    identity: TestIdentity,
    val host: String,
    status: String = "200 OK",
    body: String = "",
    retryAfter: String = "27",
) : AutoCloseable {
    private val listener = identity.serverContext().serverSocketFactory
        .createServerSocket(0, 1, InetAddress.getByName(host)) as SSLServerSocket
    val port = listener.localPort
    val endpoint = requireNotNull(lanEndpoint(host, port))
    val requests = LinkedBlockingQueue<String>()
    val applicationData = LinkedBlockingQueue<Boolean>()

    private val worker = thread(isDaemon = true, name = "LAN TLS test peer") {
        try {
            (listener.accept() as SSLSocket).use { socket ->
                socket.soTimeout = 3_000
                socket.startHandshake()
                val input = socket.inputStream.bufferedReader(Charsets.US_ASCII)
                val requestLine = input.readLine() ?: return@use
                applicationData.add(true)
                val headers = generateSequence { input.readLine()?.takeIf(String::isNotEmpty) }.toList()
                val size = headers.firstOrNull { it.startsWith("Content-Length:", ignoreCase = true) }
                    ?.substringAfter(':')?.trim()?.toIntOrNull() ?: 0
                val payload = CharArray(size)
                var read = 0
                while (read < size) {
                    val amount = input.read(payload, read, size - read)
                    if (amount < 0) throw IOException("Truncated fixture request")
                    read += amount
                }
                requests.add((listOf(requestLine) + headers + payload.concatToString()).joinToString("\n"))
                val responseBody = body.toByteArray()
                val wire = "HTTP/1.1 $status\r\nContent-Length: ${responseBody.size}\r\n" +
                    "Retry-After: $retryAfter\r\nConnection: close\r\n\r\n"
                socket.outputStream.apply { write(wire.toByteArray()); write(responseBody); flush() }
            }
        } catch (_: IOException) {
            if (applicationData.isEmpty()) applicationData.offer(false)
        }
    }

    override fun close() {
        listener.close()
        worker.join(4_000L)
        check(!worker.isAlive)
    }
}

internal class TestIdentity(
    deviceId: String,
    val pair: KeyPair = KeyPairGenerator.getInstance("EC").apply { initialize(ECGenParameterSpec("secp256r1")) }.generateKeyPair(),
    digitalSignature: Boolean = true,
    serverAuth: Boolean = true,
    expired: Boolean = false,
    ca: Boolean = false,
) {
    val fingerprint = "sha256:" + Base64.getUrlEncoder().withoutPadding()
        .encodeToString(MessageDigest.getInstance("SHA-256").digest(pair.public.encoded))

    fun serverContext(): SSLContext {
        val keyStore = KeyStore.getInstance("PKCS12").apply {
            load(null)
            setKeyEntry("fixture", pair.private, charArrayOf(), arrayOf(certificate))
        }
        val keys = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm()).apply {
            init(keyStore, charArrayOf())
        }
        return SSLContext.getInstance("TLS").apply { init(keys.keyManagers, null, null) }
    }

    // Minimal DER fixture, signed by the real EC private key, parsed by the platform X.509 factory.
    val certificate: X509Certificate = run {
        val algorithm = sequence(oid(0x2a, 0x86, 0x48, 0xce, 0x3d, 4, 3, 2))
        val cn = sequence(der(0x31, sequence(oid(0x55, 4, 3), der(0x0c, "Fixture".toByteArray()))))
        val validity = sequence(
            der(0x18, "20200101000000Z".toByteArray()),
            der(0x18, (if (expired) "20210101000000Z" else "20990101000000Z").toByteArray()),
        )
        val extensions = sequence(
            sequence(oid(0x55, 0x1d, 0x13), der(4, if (ca) sequence(der(1, bytes(255))) else sequence())),
            sequence(oid(0x55, 0x1d, 0x0f), der(4, der(3, bytes(7, if (digitalSignature) 0x80 else 0)))),
            sequence(oid(0x55, 0x1d, 0x25), der(4, sequence(oid(0x2b, 6, 1, 5, 5, 7, 3, if (serverAuth) 1 else 2)))),
            sequence(oid(0x55, 0x1d, 0x11), der(4, sequence(der(0x86, "urn:uuid:$deviceId".toByteArray())))),
        )
        val tbs = sequence(der(0xa0, der(2, bytes(2))), der(2, bytes(1)), algorithm,
            cn, validity, cn, pair.public.encoded, der(0xa3, extensions))
        val signature = Signature.getInstance("SHA256withECDSA").run {
            initSign(pair.private)
            update(tbs)
            sign()
        }
        val encoded = sequence(tbs, algorithm, der(3, bytes(0) + signature))
        CertificateFactory.getInstance("X.509").generateCertificate(ByteArrayInputStream(encoded)) as X509Certificate
    }
}

private fun bytes(vararg values: Int) = ByteArray(values.size) { values[it].toByte() }
private fun sequence(vararg parts: ByteArray) = der(0x30, *parts)
private fun oid(vararg values: Int) = der(6, bytes(*values))

private fun der(tag: Int, vararg parts: ByteArray): ByteArray {
    val size = parts.sumOf { it.size }
    val header = when {
        size < 128 -> bytes(tag, size)
        size <= 255 -> bytes(tag, 0x81, size)
        else -> bytes(tag, 0x82, size shr 8, size and 255)
    }
    return ByteArrayOutputStream(header.size + size).apply {
        write(header)
        parts.forEach { write(it) }
    }.toByteArray()
}
