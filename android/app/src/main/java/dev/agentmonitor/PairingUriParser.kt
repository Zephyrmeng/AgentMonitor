package dev.agentmonitor

import android.content.Intent
import androidx.compose.runtime.Immutable
import java.io.ByteArrayOutputStream
import java.net.URI
import java.net.URISyntaxException
import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction
import java.nio.charset.StandardCharsets
import java.time.Instant
import java.util.Locale
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

@Immutable
internal sealed interface PairingParseResult {
    @Immutable
    data class Success(val draft: PairingDraft) : PairingParseResult
    @Immutable
    data class Failure(val reason: String) : PairingParseResult
}

internal object PairingUriParser {
    private const val MAX_URI_LENGTH = 2048
    private const val MIN_TOKEN_LENGTH = 8
    private const val MAX_TOKEN_LENGTH = 256
    private const val MAX_LABEL_CODE_POINTS = 40
    private val remoteKeys = setOf("v", "url", "token", "label")
    private val multiWhitespace = Regex("\\s+")

    fun extractFromIntent(intent: Intent?): String? {
        if (intent?.action != Intent.ACTION_VIEW) return null
        val raw = intent.dataString ?: return null
        return raw.takeIf { it.trimStart().startsWith("agentmonitor://", ignoreCase = true) }
    }

    fun parse(
        rawInput: String,
        allowDebugLoopback: Boolean = BuildConfig.DEBUG,
        now: Instant = Instant.now(),
    ): PairingParseResult {
        val trimmed = rawInput.trim()
        if (trimmed.isEmpty()) {
            return PairingParseResult.Failure("配对码为空，请粘贴 agentmonitor://pair?... 链接。")
        }
        if (trimmed.length > MAX_URI_LENGTH) {
            return PairingParseResult.Failure("配对码长度超出上限，请核对链接是否完整。")
        }
        if (trimmed.any { it.isISOControl() || it == '\n' || it == '\r' }) {
            return PairingParseResult.Failure("配对码包含换行或控制字符，请检查复制内容。")
        }

        val uri = try {
            URI(encodeQueryBrackets(trimmed))
        } catch (_: URISyntaxException) {
            return PairingParseResult.Failure("配对码格式无效，需为 agentmonitor://pair?... 链接。")
        }

        if (uri.scheme?.lowercase(Locale.ROOT) != "agentmonitor") {
            return PairingParseResult.Failure("配对码协议头无效，仅支持 agentmonitor://pair。")
        }
        if (uri.rawUserInfo != null) {
            return PairingParseResult.Failure("配对码不可包含账号密码信息。")
        }
        if (uri.rawFragment != null) {
            return PairingParseResult.Failure("配对码不可包含 # 片段参数。")
        }
        val path = uri.rawPath.orEmpty()
        if (uri.rawAuthority?.lowercase(Locale.ROOT) != "pair" ||
            uri.host?.lowercase(Locale.ROOT) != "pair" ||
            (path.isNotEmpty() && path != "/")
        ) {
            return PairingParseResult.Failure("配对码入口无效，仅支持 agentmonitor://pair。")
        }
        val rawQuery = uri.rawQuery?.takeIf { it.isNotEmpty() }
            ?: return PairingParseResult.Failure("配对码缺少参数。")

        val params = mutableMapOf<String, String>()
        for (segment in rawQuery.split('&')) {
            if (segment.isEmpty()) return PairingParseResult.Failure("配对码包含空查询参数片段。")
            val eq = segment.indexOf('=')
            if (eq <= 0) return PairingParseResult.Failure("配对码参数格式无效，缺少键值分隔符。")
            val key = decodePercent(segment.substring(0, eq), plusAsSpace = false)
                ?: return PairingParseResult.Failure("配对码参数名百分号编码损坏。")
            if (key in params) {
                return PairingParseResult.Failure("配对码包含重复参数，已拒绝导入。")
            }
            val value = decodePercent(segment.substring(eq + 1), plusAsSpace = key == "label")
                ?: return PairingParseResult.Failure("配对码参数的编码损坏。")
            params[key] = value
        }

        when (params["v"]) {
            "2" -> return parseLanPairing(params, rawInput, now)
            "1" -> if (!remoteKeys.containsAll(params.keys)) {
                return PairingParseResult.Failure("配对码包含不支持的参数，已拒绝导入。")
            }
            else -> return PairingParseResult.Failure("配对码版本无效，支持 v=1 和 v=2。")
        }

        val rawUrl = params["url"].orEmpty()
        if (rawUrl.isEmpty()) {
            return PairingParseResult.Failure("配对码缺少中继地址参数 url。")
        }
        if (rawUrl.any { it.isWhitespace() || it.isISOControl() || it == '\\' }) {
            return PairingParseResult.Failure("中继地址包含非法空白或控制字符。")
        }
        if ('@' in rawUrl) {
            return PairingParseResult.Failure("中继地址不可包含用户名或密码。")
        }
        val rawToken = params["token"].orEmpty()
        if (rawToken.isEmpty()) {
            return PairingParseResult.Failure("配对码缺少只读 Token 参数。")
        }
        if (rawToken.length < MIN_TOKEN_LENGTH) {
            return PairingParseResult.Failure("只读 Token 长度过短（至少 8 个字符）。")
        }
        if (rawToken.length > MAX_TOKEN_LENGTH) {
            return PairingParseResult.Failure("只读 Token 长度超出上限。")
        }
        if (rawToken.any { it.code !in 33..126 }) {
            return PairingParseResult.Failure("只读 Token 含非法字符，仅允许无空格可见 ASCII 字符。")
        }
        if (isCollectorToken(rawToken)
        ) {
            return PairingParseResult.Failure("不允许在只读配对码中使用采集器写密钥（amc_*），请改用只读查看密钥（amv_*）。")
        }

        val httpUrl = rawUrl.toHttpUrlOrNull()
            ?: return PairingParseResult.Failure("配对码中的中继地址不是合法的 HTTP/HTTPS URL。")
        if (httpUrl.username.isNotEmpty() || httpUrl.password.isNotEmpty()) {
            return PairingParseResult.Failure("中继地址不可包含用户名或密码。")
        }
        if (httpUrl.encodedPath != "/" || httpUrl.query != null || httpUrl.fragment != null) {
            return PairingParseResult.Failure("中继地址仅允许根域名（不可含子路径、查询参数或片段）。")
        }
        val isLoopback = allowDebugLoopback && httpUrl.scheme == "http" && httpUrl.host == "127.0.0.1"
        if (!httpUrl.isHttps && !isLoopback) {
            return PairingParseResult.Failure(
                if (allowDebugLoopback) "中继地址必须使用 HTTPS（调试构建仅允许 http://127.0.0.1）。"
                else "中继地址必须使用 HTTPS 加密连接。",
            )
        }

        val validatedConfig = if (allowDebugLoopback == BuildConfig.DEBUG) {
            RelayConfig.parse(rawUrl, rawToken)
                ?: return PairingParseResult.Failure("中继地址或只读 Token 未通过安全校验。")
        } else {
            RelayConfig(httpUrl, rawToken)
        }

        val rawLabel = params["label"]
        if (rawLabel != null && hasUnsafeLabelChar(rawLabel)) {
            return PairingParseResult.Failure("配对码备注标签包含非法控制字符。")
        }
        val cleanLabel = rawLabel?.let(::sanitizeLabel)
        val defaultPort = (validatedConfig.origin.isHttps && validatedConfig.origin.port == 443) ||
            (!validatedConfig.origin.isHttps && validatedConfig.origin.port == 80)
        val hostPart = if (':' in validatedConfig.origin.host) {
            "[${validatedConfig.origin.host}]"
        } else {
            validatedConfig.origin.host
        }
        val hostDisplay = if (defaultPort) {
            hostPart
        } else {
            "$hostPart:${validatedConfig.origin.port}"
        }

        return PairingParseResult.Success(
            PairingDraft.Remote(
                config = validatedConfig,
                hostDisplay = hostDisplay,
                label = cleanLabel,
            ),
        )
    }

    // RFC 3986 allows IPv6 literals in query values (e.g. alt=ts:[fd7a:115c:a1e0::1]:8765),
    // whereas java.net.URI follows RFC 2396 and rejects raw '[' / ']' in the query component.
    private fun encodeQueryBrackets(raw: String): String {
        val queryStart = raw.indexOf('?')
        if (queryStart < 0) return raw
        val queryEnd = raw.indexOf('#', queryStart + 1).let { if (it < 0) raw.length else it }
        var needsEncoding = false
        for (i in (queryStart + 1) until queryEnd) {
            if (raw[i] == '[' || raw[i] == ']') {
                needsEncoding = true
                break
            }
        }
        if (!needsEncoding) return raw
        return buildString(raw.length + 8) {
            append(raw, 0, queryStart + 1)
            for (i in (queryStart + 1) until queryEnd) {
                when (val ch = raw[i]) {
                    '[' -> append("%5B")
                    ']' -> append("%5D")
                    else -> append(ch)
                }
            }
            append(raw, queryEnd, raw.length)
        }
    }

    private fun hasUnsafeLabelChar(raw: String): Boolean =
        raw.codePoints().anyMatch { cp ->
            Character.isISOControl(cp) || cp == 0x2028 || cp == 0x2029 || cp in 0xD800..0xDFFF
        }

    private fun sanitizeLabel(raw: String): String? {
        val cleaned = raw.replace("\uFEFF", "").trim().replace(multiWhitespace, " ")
        if (cleaned.isEmpty()) return null
        val count = cleaned.codePointCount(0, cleaned.length)
        if (count <= MAX_LABEL_CODE_POINTS) return cleaned
        val endOffset = cleaned.offsetByCodePoints(0, MAX_LABEL_CODE_POINTS - 1)
        return cleaned.substring(0, endOffset).trimEnd() + "…"
    }

    private fun decodePercent(raw: String, plusAsSpace: Boolean): String? {
        val bytes = ByteArrayOutputStream(raw.length)
        var i = 0
        while (i < raw.length) {
            val ch = raw[i]
            when {
                ch == '%' -> {
                    if (i + 2 >= raw.length) return null
                    val hi = Character.digit(raw[i + 1], 16)
                    val lo = Character.digit(raw[i + 2], 16)
                    if (hi < 0 || lo < 0) return null
                    bytes.write((hi shl 4) or lo)
                    i += 3
                }
                ch == '+' && plusAsSpace -> {
                    bytes.write(' '.code)
                    i++
                }
                ch.code <= 0x7F -> {
                    bytes.write(ch.code)
                    i++
                }
                else -> {
                    val end = i + Character.charCount(raw.codePointAt(i))
                    val utf8 = raw.substring(i, end).toByteArray(StandardCharsets.UTF_8)
                    bytes.write(utf8, 0, utf8.size)
                    i = end
                }
            }
        }
        return try {
            StandardCharsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(ByteBuffer.wrap(bytes.toByteArray()))
                .toString()
        } catch (_: CharacterCodingException) {
            null
        }
    }
}
