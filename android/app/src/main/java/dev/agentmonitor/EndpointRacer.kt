package dev.agentmonitor

import android.net.Network
import java.io.IOException
import java.net.InetAddress
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import okhttp3.HttpUrl
import okhttp3.Request

internal const val DEFAULT_LAN_GRACE_WINDOW_MS = 250L
internal const val DEFAULT_ENDPOINT_PROBE_TIMEOUT_MS = 3_500L
internal const val LAN_UPGRADE_PROBE_INTERVAL_MS = 60_000L

@Serializable
private data class LanPingResponse(
    val ok: Boolean = true,
    val device_id: String? = null,
)

private val lanPingJson = Json { ignoreUnknownKeys = true }

internal data class DirectProbeTarget(
    val candidate: EndpointCandidate,
    val endpoint: HttpUrl,
    val network: Network? = null,
    val address: InetAddress? = null,
    val serviceName: String? = null,
)

internal sealed interface EndpointProbeOutcome {
    val candidate: EndpointCandidate

    data class Matched(
        val target: DirectProbeTarget,
        val legacy404Compat: Boolean = false,
    ) : EndpointProbeOutcome {
        override val candidate: EndpointCandidate get() = target.candidate
        val endpoint: HttpUrl get() = target.endpoint
    }

    data class IdentityMismatch(
        override val candidate: EndpointCandidate,
        val reason: String,
    ) : EndpointProbeOutcome

    data class Unreachable(
        override val candidate: EndpointCandidate,
        val reason: String,
    ) : EndpointProbeOutcome
}

internal enum class EndpointFailureClassification {
    UNREACHABLE,
    PRIVATE_ADDRESS_MISMATCH,
    IDENTITY_MISMATCH,
}

internal sealed interface EndpointRaceResult {
    data class Winner(
        val matched: EndpointProbeOutcome.Matched,
        val suppressedPrivateMismatch: Boolean = false,
    ) : EndpointRaceResult {
        val candidate: EndpointCandidate get() = matched.candidate
    }

    data class AllFailed(
        val classification: EndpointFailureClassification,
        val outcomes: List<EndpointProbeOutcome>,
    ) : EndpointRaceResult {
        val isTerminalIdentityFailure: Boolean
            get() = classification == EndpointFailureClassification.IDENTITY_MISMATCH
    }
}

private sealed interface RaceChannelEvent {
    data class Completed(val outcome: EndpointProbeOutcome) : RaceChannelEvent
    data object GraceExpired : RaceChannelEvent
}

internal suspend fun probeEndpointIdentity(
    profileId: String,
    deviceId: String,
    spkiFingerprint: String,
    target: DirectProbeTarget,
    timeoutMillis: Long = DEFAULT_ENDPOINT_PROBE_TIMEOUT_MS,
): EndpointProbeOutcome = withContext(Dispatchers.IO) {
    val transport = try {
        LanPinningClient(
            profileId = profileId.ifBlank { "probe:$deviceId" },
            deviceId = deviceId,
            fingerprint = spkiFingerprint,
            endpoint = target.endpoint,
            network = target.network,
            resolvedAddress = target.address,
            connectTimeoutMillis = timeoutMillis,
            callTimeoutMillis = timeoutMillis,
        )
    } catch (_: IllegalArgumentException) {
        return@withContext EndpointProbeOutcome.Unreachable(target.candidate, "invalid_endpoint")
    }
    val pingUrl = target.endpoint.newBuilder().addPathSegments("api/v1/lan/ping").build()
    // Strictly unauthenticated: never send viewer Bearer token or pairing secret before identity is verified.
    val request = Request.Builder().url(pingUrl).get().build()
    try {
        transport.client.newCall(request).awaitResponse { response ->
            when (response.code) {
                200 -> {
                    val source = response.body?.source()
                        ?: return@awaitResponse EndpointProbeOutcome.IdentityMismatch(target.candidate, "empty_ping_body")
                    if (source.request(4097)) {
                        return@awaitResponse EndpointProbeOutcome.IdentityMismatch(target.candidate, "oversized_ping_body")
                    }
                    val parsed = try {
                        lanPingJson.decodeFromString<LanPingResponse>(source.readUtf8())
                    } catch (_: IllegalArgumentException) {
                        return@awaitResponse EndpointProbeOutcome.IdentityMismatch(target.candidate, "malformed_ping_json")
                    }
                    if (parsed.ok && parsed.device_id == deviceId) {
                        EndpointProbeOutcome.Matched(target = target, legacy404Compat = false)
                    } else {
                        EndpointProbeOutcome.IdentityMismatch(target.candidate, "device_id_mismatch")
                    }
                }
                404 -> {
                    // TLS SPKI fingerprint + urn:uuid:<deviceId> SAN already succeeded during TLS handshake.
                    // HTTP 404 keeps backward compatibility with v1.1 desktop servers prior to /api/v1/lan/ping.
                    EndpointProbeOutcome.Matched(target = target, legacy404Compat = true)
                }
                else -> EndpointProbeOutcome.Unreachable(target.candidate, "http_${response.code}")
            }
        }
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (failure: IOException) {
        if (failure.isLanIdentityFailure()) {
            EndpointProbeOutcome.IdentityMismatch(target.candidate, "tls_pin_mismatch")
        } else {
            EndpointProbeOutcome.Unreachable(target.candidate, failure.message ?: "io_error")
        }
    } finally {
        transport.close()
    }
}

// Owned by one profile's stream client on its serial sync dispatcher.
internal class EndpointCooldowns(private val nowMillis: () -> Long = { System.nanoTime() / 1_000_000L }) {
    private val deadlines = mutableMapOf<EndpointCandidate, Long>()

    fun markFailed(candidate: EndpointCandidate) {
        val now = nowMillis()
        deadlines.values.removeAll { it <= now }
        deadlines[candidate] = now + 45_000L
    }

    fun isCooling(candidate: EndpointCandidate): Boolean = deadlines[candidate]?.let { it > nowMillis() } == true

    fun hasCoolingLan(): Boolean = deadlines.keys.any { it.isLan && isCooling(it) }

    fun clear() = deadlines.clear()
}

internal object EndpointRacer {
    suspend fun raceEndpoints(
        candidates: List<EndpointCandidate>,
        deviceId: String,
        spkiFingerprint: String,
        profileId: String = "race:$deviceId",
        graceWindowMs: Long = DEFAULT_LAN_GRACE_WINDOW_MS,
        timeoutMillis: Long = DEFAULT_ENDPOINT_PROBE_TIMEOUT_MS,
        probe: (suspend (DirectProbeTarget) -> EndpointProbeOutcome)? = null,
    ): EndpointRaceResult {
        val targets = mergeDistinctCandidates(candidates).mapNotNull { candidate ->
            candidate.toHttpUrl()?.let { url -> DirectProbeTarget(candidate, url) }
        }
        return raceTargets(
            targets = targets,
            graceWindowMs = graceWindowMs,
            probe = probe ?: { target ->
                probeEndpointIdentity(profileId, deviceId, spkiFingerprint, target, timeoutMillis)
            },
        )
    }

    suspend fun raceTargets(
        targets: List<DirectProbeTarget>,
        graceWindowMs: Long = DEFAULT_LAN_GRACE_WINDOW_MS,
        cooldowns: EndpointCooldowns? = null,
        probe: suspend (DirectProbeTarget) -> EndpointProbeOutcome,
    ): EndpointRaceResult {
        val allCandidates = targets.map { it.candidate }
        val (cooling, ready) = targets.partition { cooldowns?.isCooling(it.candidate) == true }
        val first = raceBatch(ready.ifEmpty { cooling }, allCandidates, graceWindowMs, probe)
        if (first !is EndpointRaceResult.AllFailed || first.isTerminalIdentityFailure ||
            ready.isEmpty() || cooling.isEmpty()
        ) return first

        // The preferred batch was unreachable. A cooled endpoint may already have recovered.
        return when (val fallback = raceBatch(cooling, allCandidates, graceWindowMs, probe)) {
            is EndpointRaceResult.Winner -> fallback.copy(suppressedPrivateMismatch =
                fallback.suppressedPrivateMismatch || first.classification == EndpointFailureClassification.PRIVATE_ADDRESS_MISMATCH)
            is EndpointRaceResult.AllFailed -> {
                val outcomes = first.outcomes + fallback.outcomes
                EndpointRaceResult.AllFailed(classifyWorstEndpointFailure(allCandidates, outcomes), outcomes)
            }
        }
    }

    private suspend fun raceBatch(
        targets: List<DirectProbeTarget>,
        allCandidates: List<EndpointCandidate>,
        graceWindowMs: Long,
        probe: suspend (DirectProbeTarget) -> EndpointProbeOutcome,
    ): EndpointRaceResult = coroutineScope {
        if (targets.isEmpty()) {
            return@coroutineScope EndpointRaceResult.AllFailed(EndpointFailureClassification.UNREACHABLE, emptyList())
        }
        val hasTailscaleCandidate = allCandidates.any { it.isTailscale }
        val events = Channel<RaceChannelEvent>(Channel.UNLIMITED)
        val probeJobs = targets.map { target ->
            launch { events.trySend(RaceChannelEvent.Completed(probe(target))) }
        }

        var remainingTotal = targets.size
        var remainingLan = targets.count { it.candidate.isLan }
        var firstMatchedTs: EndpointProbeOutcome.Matched? = null
        var graceTimerJob: Job? = null
        var suppressedPrivateMismatch = false
        val failedOutcomes = ArrayList<EndpointProbeOutcome>(targets.size)

        fun cancelRemaining() {
            graceTimerJob?.cancel()
            probeJobs.forEach { it.cancel() }
            events.close()
        }

        try {
            while (remainingTotal > 0 || firstMatchedTs != null) {
                when (val event = events.receive()) {
                    is RaceChannelEvent.Completed -> {
                        val outcome = event.outcome
                        remainingTotal--
                        if (outcome.candidate.isLan) remainingLan--

                        if (outcome is EndpointProbeOutcome.Matched) {
                            if (outcome.candidate.isLan) {
                                cancelRemaining()
                                return@coroutineScope EndpointRaceResult.Winner(outcome, suppressedPrivateMismatch)
                            }
                            if (firstMatchedTs == null) firstMatchedTs = outcome
                            if (remainingLan <= 0 || graceWindowMs <= 0L) {
                                val winner = checkNotNull(firstMatchedTs)
                                cancelRemaining()
                                return@coroutineScope EndpointRaceResult.Winner(winner, suppressedPrivateMismatch)
                            }
                            if (graceTimerJob == null) {
                                graceTimerJob = launch {
                                    delay(graceWindowMs)
                                    events.trySend(RaceChannelEvent.GraceExpired)
                                }
                            }
                        } else {
                            failedOutcomes += outcome
                            if (outcome is EndpointProbeOutcome.IdentityMismatch &&
                                outcome.candidate.isLan && hasTailscaleCandidate
                            ) {
                                suppressedPrivateMismatch = true
                            }
                            val readyTs = firstMatchedTs
                            if (readyTs != null && remainingLan <= 0) {
                                cancelRemaining()
                                return@coroutineScope EndpointRaceResult.Winner(readyTs, suppressedPrivateMismatch)
                            }
                            if (remainingTotal <= 0 && readyTs == null) break
                        }
                    }

                    RaceChannelEvent.GraceExpired -> {
                        val readyTs = firstMatchedTs
                        if (readyTs != null) {
                            cancelRemaining()
                            return@coroutineScope EndpointRaceResult.Winner(readyTs, suppressedPrivateMismatch)
                        }
                    }
                }
            }
        } finally {
            cancelRemaining()
        }

        val classification = classifyWorstEndpointFailure(allCandidates, failedOutcomes)
        EndpointRaceResult.AllFailed(classification = classification, outcomes = failedOutcomes)
    }

    suspend fun probeLanUpgrade(
        lanTargets: List<DirectProbeTarget>,
        cooldowns: EndpointCooldowns? = null,
        probe: suspend (DirectProbeTarget) -> EndpointProbeOutcome,
    ): EndpointProbeOutcome.Matched? {
        val onlyLan = lanTargets.filter { it.candidate.isLan && cooldowns?.isCooling(it.candidate) != true }
        if (onlyLan.isEmpty()) return null
        return (raceTargets(onlyLan, graceWindowMs = 0L, probe = probe) as? EndpointRaceResult.Winner)?.matched
    }
}

/**
 * Adopts persona:HubRouteSelector.worst() anti-false-positive rule:
 * On multi-route hosts (with Tailscale fallback configured), a LAN RFC1918/private IP collision
 * on an unfamiliar Wi-Fi network is downgraded to PRIVATE_ADDRESS_MISMATCH so it neither blocks
 * Tailscale nor locks the profile into terminal IDENTITY_CHANGED when Tailscale is temporarily offline.
 */
internal fun classifyWorstEndpointFailure(
    allCandidates: List<EndpointCandidate>,
    failedOutcomes: List<EndpointProbeOutcome>,
): EndpointFailureClassification {
    if (failedOutcomes.isEmpty()) return EndpointFailureClassification.UNREACHABLE
    val hasTailscaleRoute = allCandidates.any { it.isTailscale }
    if (failedOutcomes.any { it is EndpointProbeOutcome.IdentityMismatch && it.candidate.isTailscale }) {
        return EndpointFailureClassification.IDENTITY_MISMATCH
    }
    if (failedOutcomes.any { it is EndpointProbeOutcome.IdentityMismatch && it.candidate.isLan }) {
        return if (hasTailscaleRoute) {
            EndpointFailureClassification.PRIVATE_ADDRESS_MISMATCH
        } else {
            EndpointFailureClassification.IDENTITY_MISMATCH
        }
    }
    return EndpointFailureClassification.UNREACHABLE
}
