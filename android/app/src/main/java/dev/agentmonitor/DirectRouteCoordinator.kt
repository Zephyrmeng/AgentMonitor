package dev.agentmonitor

import android.os.Build
import androidx.compose.runtime.Immutable
import java.io.IOException
import java.util.Locale
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

@Immutable
internal data class ActiveDirectRoute(
    val profileId: String,
    val kind: String,
    val endpoint: String,
) {
    val isTailscale: Boolean get() = kind == EndpointCandidate.KIND_TS
    val isLan: Boolean get() = kind == EndpointCandidate.KIND_LAN
    val channelLabel: String get() = if (isTailscale) "Tailscale" else "局域网"
    fun compactChannelLabel(): String = if (isTailscale) "TS" else "局域网"
}

internal class RouteUpgradeRequested : IOException("Upgrading direct observation stream from Tailscale to LAN")

internal class DirectRouteTracker {
    private val activeValue = MutableStateFlow<ActiveDirectRoute?>(null)
    val activeRoute: StateFlow<ActiveDirectRoute?> = activeValue.asStateFlow()
    val foregroundUpgradeSignal = Channel<Unit>(Channel.CONFLATED)

    @Volatile
    private var stagedUpgrade: Pair<String, EndpointProbeOutcome.Matched>? = null

    fun setActive(profileId: String, kind: String, endpoint: HttpUrl) {
        activeValue.value = ActiveDirectRoute(profileId, kind, endpoint.toString())
    }

    fun clearForProfile(profileId: String?) {
        if (profileId == null || activeValue.value?.profileId == profileId) {
            activeValue.value = null
        }
        if (profileId == null || stagedUpgrade?.first == profileId) {
            stagedUpgrade = null
        }
    }

    fun clearExcept(activeProfileId: String?) {
        if (activeValue.value?.profileId != activeProfileId) {
            activeValue.value = null
        }
        if (stagedUpgrade?.first != activeProfileId) {
            stagedUpgrade = null
        }
    }

    fun stagePreferredUpgrade(profileId: String, matched: EndpointProbeOutcome.Matched) {
        stagedUpgrade = profileId to matched
    }

    fun consumePreferredUpgrade(profileId: String): EndpointProbeOutcome.Matched? {
        val current = stagedUpgrade ?: return null
        stagedUpgrade = null
        return current.second.takeIf { current.first == profileId }
    }

    fun notifyAppForegrounded() {
        foregroundUpgradeSignal.trySend(Unit)
    }
}

internal val ConnectionProfile.hasTailscaleCandidate: Boolean
    get() = mode == ConnectionMode.LAN && (
        altEndpoints.any { it.isTailscale } ||
            endpoint.toHttpUrlOrNull()?.host?.let(::isTailscaleHostLiteral) == true
        )

internal val ConnectionProfile.hasLanCandidate: Boolean
    get() {
        if (mode != ConnectionMode.LAN) return false
        val primaryUrl = endpoint.toHttpUrlOrNull()
        val primaryIsLan = primaryUrl != null && inferPrimaryEndpointKind(primaryUrl, altEndpoints) == EndpointCandidate.KIND_LAN
        return primaryIsLan || altEndpoints.any { it.isLan } || !serviceName.isNullOrBlank()
    }

internal fun ConnectionProfile.buildDirectProbeTargets(
    discovered: LanService? = null,
    requireNsdForLan: Boolean = false,
): List<DirectProbeTarget> {
    if (mode != ConnectionMode.LAN) return emptyList()
    val targetsByKey = LinkedHashMap<Pair<String, Int>, DirectProbeTarget>()
    if (discovered != null) {
        val candidate = EndpointCandidate(EndpointCandidate.KIND_LAN, discovered.endpoint.host, discovered.endpoint.port)
        val key = candidate.host.lowercase(Locale.ROOT) to candidate.port
        targetsByKey[key] = DirectProbeTarget(
            candidate = candidate,
            endpoint = discovered.endpoint,
            network = discovered.network,
            address = discovered.address,
            serviceName = discovered.serviceName,
        )
    }
    val storedUrl = endpoint.toHttpUrlOrNull()
    val staticCandidates = buildList {
        if (storedUrl != null) {
            val primaryKind = inferPrimaryEndpointKind(storedUrl, altEndpoints)
            add(EndpointCandidate(primaryKind, storedUrl.host, storedUrl.port))
        }
        addAll(altEndpoints)
    }
    for (candidate in mergeDistinctCandidates(staticCandidates)) {
        if (requireNsdForLan && candidate.isLan) continue
        val url = candidate.toHttpUrl() ?: continue
        val key = url.host.lowercase(Locale.ROOT) to url.port
        if (key !in targetsByKey) {
            targetsByKey[key] = DirectProbeTarget(candidate = candidate, endpoint = url)
        }
    }
    val lanFirst = targetsByKey.values.filter { it.candidate.isLan }
    val tailscale = targetsByKey.values.filterNot { it.candidate.isLan }
    return lanFirst + tailscale
}

internal fun ConnectionProfile.lanOnlyProbeTargets(
    discovered: LanService? = null,
    requireNsdForLan: Boolean = false,
): List<DirectProbeTarget> = buildDirectProbeTargets(discovered, requireNsdForLan).filter { it.candidate.isLan }

internal data class RedeemedLanSession(
    val result: RedeemResult,
    val winningTarget: DirectProbeTarget? = null,
)

internal fun buildPairingProbeTargets(
    draft: PairingDraft.Lan,
    selection: LanService? = null,
    requireNsdForLan: Boolean = false,
): List<DirectProbeTarget> {
    val byAddress = LinkedHashMap<Pair<String, Int>, DirectProbeTarget>()
    if (selection != null) {
        val candidate = EndpointCandidate(EndpointCandidate.KIND_LAN, selection.endpoint.host, selection.endpoint.port)
        val key = candidate.host.lowercase(Locale.ROOT) to candidate.port
        byAddress[key] = DirectProbeTarget(
            candidate = candidate,
            endpoint = selection.endpoint,
            network = selection.network,
            address = selection.address,
            serviceName = selection.serviceName,
        )
    }
    for (candidate in draft.allCandidates()) {
        if (requireNsdForLan && candidate.isLan) continue
        val url = candidate.toHttpUrl() ?: continue
        val key = url.host.lowercase(Locale.ROOT) to url.port
        if (key !in byAddress) {
            byAddress[key] = DirectProbeTarget(candidate = candidate, endpoint = url)
        }
    }
    val lanFirst = byAddress.values.filter { it.candidate.isLan }
    val others = byAddress.values.filterNot { it.candidate.isLan }
    return lanFirst + others
}

internal suspend fun raceRedeemPairingOffer(
    draft: PairingDraft.Lan,
    selection: LanService? = null,
    requireNsdForLan: Boolean = false,
    graceWindowMs: Long = DEFAULT_LAN_GRACE_WINDOW_MS,
    probeTimeoutMillis: Long = DEFAULT_ENDPOINT_PROBE_TIMEOUT_MS,
    probe: (suspend (DirectProbeTarget) -> EndpointProbeOutcome)? = null,
    redeem: suspend (DirectProbeTarget) -> RedeemResult = { target ->
        redeemPairingOffer(draft, target.endpoint.host, target.endpoint.port, target.network, target.address)
    },
): RedeemedLanSession {
    if (draft.isExpired()) return RedeemedLanSession(RedeemResult.ExpiredOrUsed)
    val targets = buildPairingProbeTargets(draft, selection, requireNsdForLan)
    if (targets.isEmpty()) return RedeemedLanSession(RedeemResult.Unreachable)
    if (targets.size == 1) {
        val single = targets.first()
        val result = redeem(single)
        return RedeemedLanSession(result, single.takeIf { result is RedeemResult.Success })
    }
    val actualProbe = probe ?: { target ->
        probeEndpointIdentity("pairing:${draft.deviceId}", draft.deviceId, draft.spkiFingerprint, target, probeTimeoutMillis)
    }
    return when (val race = EndpointRacer.raceTargets(targets, graceWindowMs, probe = actualProbe)) {
        is EndpointRaceResult.Winner -> {
            val winnerTarget = race.matched.target
            val primaryRedeem = redeem(winnerTarget)
            if (primaryRedeem != RedeemResult.Unreachable) {
                if (primaryRedeem == RedeemResult.IdentityChanged && draft.hasTailscaleCandidate && winnerTarget.candidate.isLan) {
                    RedeemedLanSession(RedeemResult.Unreachable)
                } else {
                    RedeemedLanSession(primaryRedeem, winnerTarget.takeIf { primaryRedeem is RedeemResult.Success })
                }
            } else {
                val remaining = targets.filterNot {
                    it.endpoint.host.equals(winnerTarget.endpoint.host, ignoreCase = true) &&
                        it.endpoint.port == winnerTarget.endpoint.port
                }
                for (fallback in remaining) {
                    if (actualProbe(fallback) is EndpointProbeOutcome.Matched) {
                        val nextRedeem = redeem(fallback)
                        if (nextRedeem != RedeemResult.Unreachable) {
                            return RedeemedLanSession(nextRedeem, fallback.takeIf { nextRedeem is RedeemResult.Success })
                        }
                    }
                }
                RedeemedLanSession(RedeemResult.Unreachable)
            }
        }
        is EndpointRaceResult.AllFailed -> RedeemedLanSession(
            if (race.isTerminalIdentityFailure) RedeemResult.IdentityChanged else RedeemResult.Unreachable,
        )
    }
}

internal fun resolveSavedLanEndpoints(
    draft: PairingDraft.Lan,
    selection: LanService?,
    winningTarget: DirectProbeTarget?,
): Pair<String, List<EndpointCandidate>> {
    val preferredPrimaryUrl = selection?.endpoint
        ?: draft.endpoint.takeIf { !isTailscaleHostLiteral(it.host) }
        ?: winningTarget?.endpoint
        ?: draft.endpoint
    val primaryKey = preferredPrimaryUrl.host.lowercase(Locale.ROOT) to preferredPrimaryUrl.port
    val primaryDefaultKind = if (isTailscaleHostLiteral(preferredPrimaryUrl.host)) {
        EndpointCandidate.KIND_TS
    } else {
        EndpointCandidate.KIND_LAN
    }
    val allKnown = buildList {
        if (selection != null) {
            add(EndpointCandidate(EndpointCandidate.KIND_LAN, selection.endpoint.host, selection.endpoint.port))
        }
        addAll(draft.allCandidates())
        if (winningTarget != null) {
            add(winningTarget.candidate)
        }
    }
    val altList = mergeDistinctCandidates(allKnown).filterNot { candidate ->
        val key = candidate.host.lowercase(Locale.ROOT) to candidate.port
        key == primaryKey && candidate.kind == primaryDefaultKind
    }
    return preferredPrimaryUrl.toString() to altList
}

internal fun buildDisconnectTroubleshootingHints(
    profile: ConnectionProfile?,
    phase: ConnectionPhase,
): List<String> {
    if (profile == null || phase == ConnectionPhase.CONNECTED || phase == ConnectionPhase.SYNCING ||
        phase == ConnectionPhase.PAIRING || phase.requiresPairingAction
    ) return emptyList()
    if (profile.mode == ConnectionMode.REMOTE) {
        return listOf(
            "请确认手机网络正常、远程中继地址可达，且电脑端 AgentMonitor 采集器正在运行。",
        )
    }
    val hasLan = profile.hasLanCandidate
    val hasTs = profile.hasTailscaleCandidate
    return buildList {
        add("请确认电脑端 AgentMonitor 正在运行且已点「开启监控」。")
        if (hasLan) {
            add("同一局域网：请确认手机与电脑连接同一非访客 Wi-Fi（未开启 AP 隔离），并在电脑防火墙（如 Windows 防火墙）放行端口。")
        }
        if (hasTs) {
            add(
                if (hasLan) "不在同一 Wi-Fi：请确认手机与电脑均已开启 Tailscale 并登录同一网络。"
                else "请确认手机与电脑均已开启 Tailscale 并处于已连接状态。",
            )
        }
    }
}

internal data class ResolvedDirectTransport(
    val endpoint: HttpUrl,
    val pinned: LanPinningClient,
    val serviceName: String?,
    val candidate: EndpointCandidate,
    val usedNsdGrant: Boolean,
    val network: android.net.Network? = null,
    val resolvedAddress: java.net.InetAddress? = null,
)

internal fun MonitorRuntime.recordDiscoveredLanService(profileId: String, service: LanService) {
    profileStore.update(profileId, durable = false) { existing ->
        val newEndpointStr = service.endpoint.toString()
        val oldUrl = existing.endpoint.toHttpUrlOrNull()
        val preservedAlts = buildList {
            if (oldUrl != null && !oldUrl.host.equals(service.endpoint.host, ignoreCase = true)) {
                val oldKind = inferPrimaryEndpointKind(oldUrl, existing.altEndpoints)
                if (oldKind == EndpointCandidate.KIND_TS) {
                    add(EndpointCandidate(EndpointCandidate.KIND_TS, oldUrl.host, oldUrl.port))
                }
            }
            addAll(existing.altEndpoints)
        }
        val cleanedAlts = mergeDistinctCandidates(preservedAlts).filterNot {
            it.isLan && it.host.equals(service.endpoint.host, ignoreCase = true) && it.port == service.endpoint.port
        }
        existing.copy(
            endpoint = newEndpointStr,
            serviceName = service.serviceName.ifBlank { existing.serviceName },
            altEndpoints = cleanedAlts,
        )
    }
}

internal suspend fun raceApprovedDirectTargets(
    profile: ConnectionProfile,
    hasLocalTransport: Boolean,
    cooldowns: EndpointCooldowns,
    rediscover: suspend (ConnectionProfile) -> LanService?,
    probe: suspend (DirectProbeTarget) -> EndpointProbeOutcome,
): EndpointRaceResult {
    // A failed granted LAN stream must not delay its replacement behind another NSD lookup.
    val freshTs = profile.buildDirectProbeTargets(requireNsdForLan = true)
        .filterNot { cooldowns.isCooling(it.candidate) }
    val fastFailures = if (hasLocalTransport && cooldowns.hasCoolingLan() && freshTs.isNotEmpty()) {
        when (val fast = EndpointRacer.raceTargets(freshTs, probe = probe)) {
            is EndpointRaceResult.Winner -> return fast
            is EndpointRaceResult.AllFailed -> {
                if (fast.isTerminalIdentityFailure) return fast
                fast.outcomes.associateBy { it.candidate }
            }
        }
    } else emptyMap()
    val targets = approvedDirectTargets(profile, hasLocalTransport, rediscover)
    return EndpointRacer.raceTargets(targets, cooldowns = cooldowns) { target ->
        fastFailures[target.candidate] ?: probe(target)
    }
}

internal suspend fun resolveDirectAttemptTransport(
    runtime: MonitorRuntime,
    profile: ConnectionProfile,
    hasLocalTransport: Boolean,
    cooldowns: EndpointCooldowns,
    sdkInt: Int = Build.VERSION.SDK_INT,
): ResolvedDirectTransport {
    val deviceId = requireNotNull(profile.deviceId) { "Missing LAN deviceId" }
    val fingerprint = requireNotNull(profile.spkiFingerprint) { "Missing LAN SPKI fingerprint" }

    fun buildResolved(matched: EndpointProbeOutcome.Matched): ResolvedDirectTransport {
        val target = matched.target
        if (target.serviceName != null) {
            // Keep profile's primary LAN endpoint fresh when mDNS resolves a changed DHCP address.
            target.address?.let { addr ->
                runtime.recordDiscoveredLanService(
                    profile.profileId,
                    LanService(deviceId, profile.displayName, target.serviceName, target.endpoint, target.network, addr),
                )
            }
        }
        val pinned = LanPinningClient(
            profileId = profile.profileId,
            deviceId = deviceId,
            fingerprint = fingerprint,
            endpoint = matched.endpoint,
            network = target.network,
            resolvedAddress = target.address,
        )
        runtime.directRoutes.setActive(profile.profileId, matched.candidate.kind, matched.endpoint)
        return ResolvedDirectTransport(
            endpoint = matched.endpoint,
            pinned = pinned,
            serviceName = target.serviceName,
            candidate = matched.candidate,
            usedNsdGrant = sdkInt >= 37 && target.serviceName != null && matched.candidate.isLan,
            network = target.network,
            resolvedAddress = target.address,
        )
    }

    runtime.directRoutes.consumePreferredUpgrade(profile.profileId)?.let { preselected ->
        if (!cooldowns.isCooling(preselected.candidate)) return buildResolved(preselected)
    }

    if (sdkInt >= 37) {
        val race = raceApprovedDirectTargets(profile, hasLocalTransport, cooldowns, { runtime.lanDiscovery.rediscover(it) }) { target ->
            probeEndpointIdentity(profile.profileId, deviceId, fingerprint, target)
        }
        return when (race) {
            is EndpointRaceResult.Winner -> {
                if (race.suppressedPrivateMismatch) {
                    runtime.record("已忽略私网地址身份冲突，切换至 ${race.candidate.channelLabel}")
                }
                buildResolved(race.matched)
            }
            is EndpointRaceResult.AllFailed -> {
                runtime.directRoutes.clearForProfile(profile.profileId)
                if (race.isTerminalIdentityFailure) throw IOException(LanIdentityException())
                throw IOException("Approved direct desktop endpoints are not reachable")
            }
        }
    }

    val staticTargets = profile.buildDirectProbeTargets(discovered = null, requireNsdForLan = false)
    val initialRace = EndpointRacer.raceTargets(staticTargets, cooldowns = cooldowns) { target ->
        probeEndpointIdentity(profile.profileId, deviceId, fingerprint, target)
    }
    if (initialRace is EndpointRaceResult.Winner) {
        if (initialRace.suppressedPrivateMismatch) {
            runtime.record("已忽略当前网络私网地址身份冲突，切换至 ${initialRace.candidate.channelLabel}")
        }
        return buildResolved(initialRace.matched)
    }

    if (hasLocalTransport) {
        val discovered = runtime.lanDiscovery.rediscoverOptional(profile)
        if (discovered != null) {
            val mdnsTarget = DirectProbeTarget(
                candidate = EndpointCandidate(EndpointCandidate.KIND_LAN, discovered.endpoint.host, discovered.endpoint.port),
                endpoint = discovered.endpoint,
                network = discovered.network,
                address = discovered.address,
                serviceName = discovered.serviceName,
            )
            val mdnsOutcome = probeEndpointIdentity(profile.profileId, deviceId, fingerprint, mdnsTarget)
            if (mdnsOutcome is EndpointProbeOutcome.Matched) {
                return buildResolved(mdnsOutcome)
            }
        }
    }

    runtime.directRoutes.clearForProfile(profile.profileId)
    val failed = initialRace as EndpointRaceResult.AllFailed
    if (failed.isTerminalIdentityFailure) throw IOException(LanIdentityException())
    if (failed.classification == EndpointFailureClassification.PRIVATE_ADDRESS_MISMATCH) {
        runtime.record("私网地址响应非目标电脑证书，且备用通道暂不可达，按离线重试处理")
    }
    throw IOException("All direct endpoint candidates are unreachable")
}

// Verify the other route before tearing down a working stream. On API 37 the
// resolved, approved NSD target is the only LAN address eligible for this probe.
internal suspend fun probeDirectAlternate(
    profile: ConnectionProfile,
    selected: EndpointCandidate,
    hasLocalTransport: Boolean,
    cooldowns: EndpointCooldowns,
    sdkInt: Int,
    rediscover: suspend (ConnectionProfile) -> LanService?,
    probe: suspend (DirectProbeTarget) -> EndpointProbeOutcome,
): EndpointProbeOutcome.Matched? {
    if (selected.isLan) {
        val ready = profile.buildDirectProbeTargets(requireNsdForLan = true)
            .filter { it.candidate.isTailscale && !cooldowns.isCooling(it.candidate) }
        return (EndpointRacer.raceTargets(ready, probe = probe) as? EndpointRaceResult.Winner)?.matched
    }
    if (!selected.isTailscale || !hasLocalTransport || !profile.hasLanCandidate) return null
    if (sdkInt >= 37) {
        val targets = approvedDirectTargets(profile, true, rediscover)
        return EndpointRacer.probeLanUpgrade(targets, cooldowns, probe)
    }
    val static = profile.lanOnlyProbeTargets()
    EndpointRacer.probeLanUpgrade(static, cooldowns, probe)?.let { return it }
    val service = try {
        rediscover(profile)
    } catch (_: IOException) {
        null
    } ?: return null
    val discovered = profile.lanOnlyProbeTargets(service, requireNsdForLan = true)
    return EndpointRacer.probeLanUpgrade(discovered, cooldowns, probe)
}
