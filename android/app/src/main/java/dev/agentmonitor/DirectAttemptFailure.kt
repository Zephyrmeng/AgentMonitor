package dev.agentmonitor

import java.io.IOException

internal enum class AttemptExit {
    DISCONNECTED, RETRY_ALTERNATE, NETWORK_CHANGE, MANUAL_RETRY, RESET, CATCHING_UP, ROUTE_UPGRADE, TERMINAL,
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
    checkAuthorization: suspend () -> Boolean,
): AttemptExit {
    val hasTs = profile.hasTailscaleCandidate
    val terminal = lanTerminalFailure(failure, hasTs)
    if (terminal != null) {
        setPhase(terminal)
        return AttemptExit.TERMINAL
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
        val newlyCooling = !cooldowns.isCooling(selected)
        cooldowns.markFailed(selected)
        if (newlyCooling && hasTs && profile.hasLanCandidate) return AttemptExit.RETRY_ALTERNATE
    }
    return AttemptExit.DISCONNECTED
}
