package dev.agentmonitor

import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

internal data class RelayConfig(val origin: HttpUrl, val viewerToken: String) {
    override fun toString() = "RelayConfig(${displayEndpoint(origin)})"

    companion object {
        fun parse(url: String, token: String): RelayConfig? {
            val origin = url.trim().toHttpUrlOrNull() ?: return null
            val debugLoopback = BuildConfig.DEBUG && origin.scheme == "http" &&
                origin.host == "127.0.0.1"
            if ((!origin.isHttps && !debugLoopback) || origin.encodedPath != "/" ||
                origin.query != null || origin.fragment != null || origin.username.isNotEmpty() ||
                origin.password.isNotEmpty() || token.isEmpty() || isCollectorToken(token) ||
                token.any { it.code !in 33..126 }
            ) return null
            return RelayConfig(origin, token)
        }
    }
}
