package dev.agentmonitor

import java.io.IOException

internal sealed interface AttemptExit {
    data object DISCONNECTED : AttemptExit
    data object OVERSIZED : AttemptExit
    data object RETRY_ALTERNATE : AttemptExit
    data object NETWORK_CHANGE : AttemptExit
    data object MANUAL_RETRY : AttemptExit
    data object RESET : AttemptExit
    data object CATCHING_UP : AttemptExit
    data object ROUTE_UPGRADE : AttemptExit
    data object TERMINAL : AttemptExit

    data class ServerBackoff(val retryAfterSeconds: Long?) : AttemptExit {
        fun waitMillis(reconnectMillis: Long): Long =
            maxOf(reconnectMillis, retryAfterMillis(retryAfterSeconds))
    }
}

internal class LanCredentialRevoked : IOException()

internal fun lanTerminalFailure(failure: IOException, hasTailscale: Boolean = false): ConnectionPhase? = when {
    failure.isLanIdentityFailure() -> ConnectionPhase.IDENTITY_CHANGED
    failure is LanCredentialRevoked || (failure is HttpStatusException && failure.code in setOf(401, 403)) ->
        ConnectionPhase.CREDENTIAL_REVOKED
    failure is LanAuthorizationRequired && !hasTailscale -> ConnectionPhase.AWAITING_AUTHORIZATION
    else -> null
}

// Older versions persisted a profile-wide hold when only the LAN grant was lost.
internal fun ConnectionProfileStore.releaseObsoleteNsdHolds() {
    for (profile in state.value.profiles) {
        if (profile.connectionHold == ConnectionPhase.AWAITING_AUTHORIZATION && profile.hasTailscaleCandidate) {
            update(profile.profileId) { it.copy(connectionHold = null) }
        }
    }
}

internal suspend fun directAttemptFailure(
    failure: IOException,
    profile: ConnectionProfile,
    selected: EndpointCandidate?,
    cooldowns: EndpointCooldowns,
    setPhase: (ConnectionPhase) -> Unit,
    hasReadyAlternate: suspend () -> Boolean,
    checkAuthorization: suspend () -> Boolean,
): AttemptExit {
    val hasTs = profile.hasTailscaleCandidate
    val terminal = lanTerminalFailure(failure, hasTs)
    if (terminal != null) {
        setPhase(terminal)
        return AttemptExit.TERMINAL
    }
    if (failure is HttpStatusException && failure.requiresServerBackoff) {
        return AttemptExit.ServerBackoff(failure.retryAfterSeconds)
    }
    if (!hasTs) {
        try {
            if (!checkAuthorization()) {
                setPhase(ConnectionPhase.AWAITING_AUTHORIZATION)
                return AttemptExit.TERMINAL
            }
        } catch (_: DiscoveryUnavailable) {
            // A lookup timeout does not establish that the user revoked permission.
        }
    }
    if (selected != null && (failure !is HttpStatusException || failure.isRetryable)) {
        cooldowns.markFailed(selected)
        if (hasReadyAlternate()) return AttemptExit.RETRY_ALTERNATE
    }
    return if (failure is OversizedObservationException) AttemptExit.OVERSIZED else AttemptExit.DISCONNECTED
}
