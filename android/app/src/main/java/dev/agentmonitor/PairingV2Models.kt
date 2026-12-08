package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.Instant
import java.util.Locale
import kotlinx.serialization.Serializable
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

@Serializable
@Immutable
internal data class EndpointCandidate(
    val kind: String,
    val host: String,
    val port: Int,
) {
    val isLan: Boolean get() = kind == KIND_LAN
    val isTailscale: Boolean get() = kind == KIND_TS
    val channelLabel: String get() = if (isTailscale) "Tailscale" else "局域网"

    fun toHttpUrl(): HttpUrl? = lanEndpoint(host, port)

    companion object {
        const val KIND_LAN = "lan"
        const val KIND_TS = "ts"
        const val MAX_ALT_ENDPOINTS = 6
        val VALID_KINDS = setOf(KIND_LAN, KIND_TS)
    }
}

@Immutable
internal sealed interface PairingDraft {
    val hostDisplay: String
    val label: String?

    @Immutable
    data class Remote(
        val config: RelayConfig,
        override val hostDisplay: String,
        override val label: String?,
    ) : PairingDraft {
        override fun toString() = "Remote pairing for $hostDisplay"
    }

    @Immutable
    data class Lan(
        val deviceId: String,
        val name: String,
        val endpoint: HttpUrl,
        val spkiFingerprint: String,
        val secret: String,
        val expiresAt: Long,
        val altEndpoints: List<EndpointCandidate> = emptyList(),
    ) : PairingDraft {
        override val label get() = name
        override val hostDisplay get() = displayEndpoint(endpoint)
        val hasTailscaleCandidate: Boolean
            get() = altEndpoints.any { it.isTailscale } || isTailscaleHostLiteral(endpoint.host)

        fun isExpired(now: Instant = Instant.now()) = now.epochSecond >= expiresAt

        fun allCandidates(): List<EndpointCandidate> {
            val primaryKind = inferPrimaryEndpointKind(endpoint, altEndpoints)
            val primary = EndpointCandidate(primaryKind, endpoint.host, endpoint.port)
            return mergeDistinctCandidates(listOf(primary) + altEndpoints)
        }

        override fun toString() = "LAN pairing for $hostDisplay"
    }
}

internal val deviceUuid = Regex("[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")
internal val spkiFingerprint = Regex("sha256:[A-Za-z0-9_-]{43}")
internal val lanViewerToken = Regex("amv_[A-Za-z0-9_-]{43}")
private val offerSecret = Regex("[A-Za-z0-9_-]{43}")
private val decimal = Regex("[0-9]+")
private val lanRequiredKeys = setOf("v", "mode", "device_id", "name", "host", "port", "fp", "secret", "exp")

internal fun isCollectorToken(token: String) =
    token.startsWith("amc_", ignoreCase = true) || token.startsWith("amc1-", ignoreCase = true)

internal fun displayEndpoint(endpoint: HttpUrl) = endpoint.host.let { host ->
    val address = if (':' in host) "[$host]" else host
    if (endpoint.port == HttpUrl.defaultPort(endpoint.scheme)) address else "$address:${endpoint.port}"
}

internal fun displayEndpoint(rawEndpoint: String): String =
    rawEndpoint.toHttpUrlOrNull()?.let(::displayEndpoint) ?: rawEndpoint.trim().trimEnd('/').ifEmpty { "—" }

internal fun lanEndpoint(host: String, port: Int): HttpUrl? {
    if (host.isEmpty() || host.any {
            it.isWhitespace() || it.isISOControl() || it in "/\\@?#%"
        } || port !in 1..65535
    ) return null
    return try {
        HttpUrl.Builder().scheme("https").host(host).port(port).build()
    } catch (_: IllegalArgumentException) {
        null
    }
}

internal fun validComputerName(name: String): Boolean =
    name.isNotBlank() && name.codePointCount(0, name.length) in 1..40 &&
        name.codePoints().noneMatch {
            Character.isISOControl(it) || it in 0xD800..0xDFFF || it in 0x2028..0x202E ||
                it in 0x2066..0x2069
        }

internal fun isTailscaleHostLiteral(host: String): Boolean {
    val clean = host.trim().removePrefix("[").removeSuffix("]").lowercase(Locale.ROOT)
    if (clean.startsWith("fd7a:115c:a1e0:")) return true
    val parts = clean.split('.')
    if (parts.size == 4 && parts.all(decimal::matches)) {
        val o0 = parts[0].toIntOrNull() ?: return false
        val o1 = parts[1].toIntOrNull() ?: return false
        val o2 = parts[2].toIntOrNull() ?: return false
        val o3 = parts[3].toIntOrNull() ?: return false
        return o0 == 100 && o1 in 64..127 && o2 in 0..255 && o3 in 0..255
    }
    return clean.endsWith(".ts.net")
}

internal fun inferPrimaryEndpointKind(
    primaryEndpoint: HttpUrl,
    altEndpoints: List<EndpointCandidate>,
): String {
    val primaryHost = primaryEndpoint.host.lowercase(Locale.ROOT)
    val explicitMatch = altEndpoints.firstOrNull {
        it.host.lowercase(Locale.ROOT) == primaryHost && it.port == primaryEndpoint.port
    }
    if (explicitMatch != null) return explicitMatch.kind
    return if (isTailscaleHostLiteral(primaryHost)) EndpointCandidate.KIND_TS else EndpointCandidate.KIND_LAN
}

internal fun mergeDistinctCandidates(candidates: List<EndpointCandidate>): List<EndpointCandidate> {
    if (candidates.isEmpty()) return emptyList()
    val byAddress = LinkedHashMap<Pair<String, Int>, EndpointCandidate>(candidates.size)
    for (candidate in candidates) {
        val key = candidate.host.lowercase(Locale.ROOT) to candidate.port
        val existing = byAddress[key]
        if (existing == null) {
            byAddress[key] = candidate
        } else if (existing.isLan && candidate.isTailscale && isTailscaleHostLiteral(candidate.host)) {
            byAddress[key] = candidate
        }
    }
    val lanFirst = byAddress.values.filter { it.isLan }
    val others = byAddress.values.filterNot { it.isLan }
    return lanFirst + others
}

internal fun parseAltEndpoints(
    rawAlt: String?,
    defaultPort: Int,
    primaryEndpoint: HttpUrl,
): List<EndpointCandidate>? {
    if (rawAlt == null) return emptyList()
    if (rawAlt.isEmpty() || rawAlt.any { it.isWhitespace() || it.isISOControl() }) return null
    val segments = rawAlt.split(',')
    if (segments.size > EndpointCandidate.MAX_ALT_ENDPOINTS || segments.any { it.isEmpty() }) return null
    val primaryKey = primaryEndpoint.host.lowercase(Locale.ROOT) to primaryEndpoint.port
    val primaryDefaultKind = if (isTailscaleHostLiteral(primaryEndpoint.host)) {
        EndpointCandidate.KIND_TS
    } else {
        EndpointCandidate.KIND_LAN
    }
    val seenAddresses = mutableSetOf<Pair<String, Int>>()
    val parsed = ArrayList<EndpointCandidate>(segments.size)
    for (segment in segments) {
        val candidate = parseSingleAltEndpoint(segment, defaultPort) ?: return null
        val key = candidate.host.lowercase(Locale.ROOT) to candidate.port
        if (key == primaryKey && candidate.kind == primaryDefaultKind) continue
        if (seenAddresses.add(key)) {
            parsed += candidate
        }
    }
    return parsed
}

private fun parseSingleAltEndpoint(segment: String, defaultPort: Int): EndpointCandidate? {
    val kindSep = segment.indexOf(':')
    if (kindSep <= 0) return null
    val kind = segment.substring(0, kindSep)
    if (kind !in EndpointCandidate.VALID_KINDS) return null
    val target = segment.substring(kindSep + 1)
    if (target.isEmpty()) return null
    val (rawHost, port) = if (target.startsWith('[')) {
        val closeIdx = target.indexOf(']')
        if (closeIdx <= 1) return null
        val ipv6Host = target.substring(1, closeIdx)
        if (':' !in ipv6Host || '[' in ipv6Host || ']' in ipv6Host) return null
        val tail = target.substring(closeIdx + 1)
        val parsedPort = when {
            tail.isEmpty() -> defaultPort
            tail.startsWith(':') -> tail.substring(1).takeIf(decimal::matches)?.toIntOrNull()
                ?.takeIf { it in 1..65535 } ?: return null
            else -> return null
        }
        ipv6Host to parsedPort
    } else {
        if ('[' in target || ']' in target) return null
        val colonCount = target.count { it == ':' }
        if (colonCount > 1) return null
        if (colonCount == 0) {
            target to defaultPort
        } else {
            val hostPart = target.substringBefore(':')
            val portPart = target.substringAfter(':')
            if (hostPart.isEmpty()) return null
            val parsedPort = portPart.takeIf(decimal::matches)?.toIntOrNull()
                ?.takeIf { it in 1..65535 } ?: return null
            hostPart to parsedPort
        }
    }
    val validated = lanEndpoint(rawHost, port) ?: return null
    return EndpointCandidate(kind = kind, host = validated.host, port = validated.port)
}

internal fun parseLanPairing(params: Map<String, String>, raw: String, now: Instant): PairingParseResult {
    fun invalid() = PairingParseResult.Failure("局域网配对码无效，请在电脑上重新生成。")
    if ((params.keys - "alt") != lanRequiredKeys || params["mode"] != "lan" || raw.any { it.isISOControl() } ||
        params.values.any { value -> value.any(Char::isISOControl) }
    ) return invalid()
    val deviceId = params.getValue("device_id").takeIf(deviceUuid::matches) ?: return invalid()
    val name = params.getValue("name").takeIf(::validComputerName) ?: return invalid()
    val fp = params.getValue("fp").takeIf(spkiFingerprint::matches) ?: return invalid()
    val secret = params.getValue("secret").takeIf { offerSecret.matches(it) && !isCollectorToken(it) } ?: return invalid()
    val port = params.getValue("port").takeIf(decimal::matches)?.toIntOrNull()?.takeIf { it in 1..65535 } ?: return invalid()
    val endpoint = lanEndpoint(params.getValue("host"), port) ?: return invalid()
    val altEndpoints = parseAltEndpoints(params["alt"], port, endpoint) ?: return invalid()
    val expires = params.getValue("exp").takeIf(decimal::matches)?.toLongOrNull() ?: return invalid()
    val draft = PairingDraft.Lan(deviceId, name, endpoint, fp, secret, expires, altEndpoints)
    return if (draft.isExpired(now)) PairingParseResult.Failure("配对码已过期，请在电脑上重新生成。")
    else PairingParseResult.Success(draft)
}
