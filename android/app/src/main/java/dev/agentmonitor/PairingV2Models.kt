package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.Instant
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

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
    ) : PairingDraft {
        override val label get() = name
        override val hostDisplay get() = displayEndpoint(endpoint)
        fun isExpired(now: Instant = Instant.now()) = now.epochSecond >= expiresAt
        override fun toString() = "LAN pairing for $hostDisplay"
    }
}

internal val deviceUuid = Regex("[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}")
internal val spkiFingerprint = Regex("sha256:[A-Za-z0-9_-]{43}")
internal val lanViewerToken = Regex("amv_[A-Za-z0-9_-]{43}")
private val offerSecret = Regex("[A-Za-z0-9_-]{43}")
private val decimal = Regex("[0-9]+")
private val lanKeys = setOf("v", "mode", "device_id", "name", "host", "port", "fp", "secret", "exp")
private val collectorMarker = Regex("amc_|amc1-", RegexOption.IGNORE_CASE)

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

internal fun parseLanPairing(params: Map<String, String>, raw: String, now: Instant): PairingParseResult {
    fun invalid() = PairingParseResult.Failure("局域网配对码无效，请在电脑上重新生成。")
    if (params.keys != lanKeys || params["mode"] != "lan" || raw.any { it.isISOControl() } ||
        params.values.any { value -> value.any(Char::isISOControl) }
    ) return invalid()
    val deviceId = params.getValue("device_id").takeIf(deviceUuid::matches) ?: return invalid()
    val name = params.getValue("name").takeIf(::validComputerName) ?: return invalid()
    val fp = params.getValue("fp").takeIf(spkiFingerprint::matches) ?: return invalid()
    val secret = params.getValue("secret").takeIf { offerSecret.matches(it) && !isCollectorToken(it) } ?: return invalid()
    val port = params.getValue("port").takeIf(decimal::matches)?.toIntOrNull() ?: return invalid()
    val endpoint = lanEndpoint(params.getValue("host"), port) ?: return invalid()
    val expires = params.getValue("exp").takeIf(decimal::matches)?.toLongOrNull() ?: return invalid()
    val draft = PairingDraft.Lan(deviceId, name, endpoint, fp, secret, expires)
    return if (draft.isExpired(now)) PairingParseResult.Failure("配对码已过期，请在电脑上重新生成。")
    else PairingParseResult.Success(draft)
}
