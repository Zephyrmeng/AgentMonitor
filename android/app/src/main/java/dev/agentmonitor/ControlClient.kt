package dev.agentmonitor

import android.net.Network
import java.io.IOException
import java.net.InetAddress
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response

internal data class DirectControlEndpoint(
    val profileId: String,
    val endpoint: HttpUrl,
    val viewerToken: String,
    val deviceId: String,
    val spkiFingerprint: String,
    val network: Network? = null,
    val resolvedAddress: InetAddress? = null,
) {
    fun matchesIdentity(other: DirectControlEndpoint): Boolean =
        profileId == other.profileId &&
            endpoint == other.endpoint &&
            viewerToken == other.viewerToken &&
            deviceId == other.deviceId &&
            spkiFingerprint == other.spkiFingerprint
}

internal sealed interface ControlStateFetchResult {
    data class Success(val state: ControlState) : ControlStateFetchResult
    data class Forbidden(val errorCode: String, val message: String) : ControlStateFetchResult
    data object Unauthorized : ControlStateFetchResult
    data class Unavailable(val message: String) : ControlStateFetchResult
}

internal sealed interface ControlQueryResult {
    data class Found(val record: ControlCommandRecord) : ControlQueryResult
    data object NotFound : ControlQueryResult
    data class Forbidden(val errorCode: String, val message: String) : ControlQueryResult
    data class Unavailable(val message: String) : ControlQueryResult
}

internal interface ControlTransport {
    suspend fun fetchState(): ControlStateFetchResult
    suspend fun submitCommand(request: ControlCommandRequest): ControlSubmitResult
    suspend fun queryCommand(commandId: String): ControlQueryResult
    fun close() {}
}

internal class ControlClient internal constructor(
    private val endpoint: HttpUrl,
    private val viewerToken: String,
    rawClient: OkHttpClient,
    private val onClose: () -> Unit = {},
) : ControlTransport {
    internal val httpClient: OkHttpClient = rawClient.newBuilder()
        .retryOnConnectionFailure(false)
        .followRedirects(false)
        .followSslRedirects(false)
        .build()

    override suspend fun fetchState(): ControlStateFetchResult = withContext(Dispatchers.IO) {
        val request = Request.Builder()
            .url(endpoint.newBuilder().addPathSegments("api/v2/control/state").build())
            .header("Authorization", "Bearer $viewerToken")
            .header("X-Agent-Monitor-Features", LAN_NEGOTIATED_FEATURES)
            .get()
            .build()
        try {
            httpClient.newCall(request).awaitResponse { response ->
                val body = response.bodyText().orEmpty()
                when (response.code) {
                    200 -> try {
                        ControlStateFetchResult.Success(ControlWireProtocol.parseControlStateResponse(body))
                    } catch (_: Exception) {
                        ControlStateFetchResult.Unavailable("控制状态响应无法解析")
                    }
                    403 -> {
                        val payload = ControlWireProtocol.parseErrorPayload(body)
                        ControlStateFetchResult.Forbidden(
                            payload.error ?: "FORBIDDEN",
                            payload.message ?: "远程控制被拒绝",
                        )
                    }
                    401 -> ControlStateFetchResult.Unauthorized
                    else -> ControlStateFetchResult.Unavailable("控制状态请求失败（HTTP ${response.code}）")
                }
            }
        } catch (_: IOException) {
            ControlStateFetchResult.Unavailable("控制状态请求失败，请检查直连网络")
        }
    }

    override suspend fun submitCommand(request: ControlCommandRequest): ControlSubmitResult {
        val wire = try {
            request.toWireJson()
        } catch (failure: IllegalArgumentException) {
            return ControlSubmitResult.NotAllowed(failure.message ?: "控制命令不合法")
        }
        return withContext(Dispatchers.IO) {
            val httpRequest = Request.Builder()
                .url(endpoint.newBuilder().addPathSegments("api/v2/control/commands").build())
                .header("Authorization", "Bearer $viewerToken")
                .header("X-Agent-Monitor-Features", LAN_NEGOTIATED_FEATURES)
                .post(wire.toRequestBody(JSON_MEDIA))
                .build()
            try {
                httpClient.newCall(httpRequest).awaitResponse { response ->
                    mapSubmitResponse(request.commandId, response)
                }
            } catch (_: IOException) {
                reconcileAfterTimeout(request.commandId)
            }
        }
    }

    override suspend fun queryCommand(commandId: String): ControlQueryResult = withContext(Dispatchers.IO) {
        if (!ControlWireProtocol.isId(commandId)) {
            return@withContext ControlQueryResult.Unavailable("控制命令标识不合法")
        }
        val request = Request.Builder()
            .url(
                endpoint.newBuilder()
                    .addPathSegments("api/v2/control/commands")
                    .addPathSegment(commandId)
                    .build(),
            )
            .header("Authorization", "Bearer $viewerToken")
            .header("X-Agent-Monitor-Features", LAN_NEGOTIATED_FEATURES)
            .get()
            .build()
        try {
            httpClient.newCall(request).awaitResponse { response ->
                val body = response.bodyText().orEmpty()
                when (response.code) {
                    200 -> try {
                        ControlQueryResult.Found(ControlWireProtocol.parseCommandRecord(body))
                    } catch (_: Exception) {
                        ControlQueryResult.Unavailable("控制命令响应无法解析")
                    }
                    404 -> {
                        val payload = ControlWireProtocol.parseErrorPayload(body)
                        if (payload.error == "COMMAND_NOT_FOUND") {
                            ControlQueryResult.NotFound
                        } else {
                            ControlQueryResult.Unavailable(payload.message ?: "控制命令查询路径不可用（HTTP 404）")
                        }
                    }
                    403 -> {
                        val payload = ControlWireProtocol.parseErrorPayload(body)
                        ControlQueryResult.Forbidden(
                            payload.error ?: "FORBIDDEN",
                            payload.message ?: "无权查询控制命令",
                        )
                    }
                    else -> ControlQueryResult.Unavailable("控制命令查询失败（HTTP ${response.code}）")
                }
            }
        } catch (_: IOException) {
            ControlQueryResult.Unavailable("控制命令查询失败，请检查直连网络")
        }
    }

    override fun close() {
        httpClient.dispatcher.cancelAll()
        onClose()
    }

    private fun mapSubmitResponse(commandId: String, response: Response): ControlSubmitResult {
        val body = response.bodyText().orEmpty()
        val payload = if (response.code == 200) null else ControlWireProtocol.parseErrorPayload(body)
        return when (response.code) {
            200 -> {
                val record = try {
                    ControlWireProtocol.parseCommandRecord(body)
                } catch (_: Exception) {
                    return ControlSubmitResult.Uncertain(commandId, "控制命令响应无法解析")
                }
                terminalResult(record) ?: ControlSubmitResult.Uncertain(commandId, "控制命令仍在处理中", record)
            }
            403 -> ControlSubmitResult.Forbidden(
                errorCode = payload?.error ?: "CONTROL_DISABLED",
                message = payload?.message ?: "当前无法执行远程控制",
                controlDisabled = payload?.error == "CONTROL_DISABLED",
            )
            409 -> if (payload?.error == "ALREADY_RESOLVED") {
                ControlSubmitResult.AlreadyResolved(commandId, payload.message, payload.command)
            } else {
                ControlSubmitResult.Rejected(
                    commandId,
                    payload?.error ?: "COMMAND_CONFLICT",
                    payload?.message ?: "控制命令与当前动作冲突",
                    payload?.command,
                )
            }
            410 -> ControlSubmitResult.Expired(commandId, payload?.message, payload?.command)
            400 -> ControlSubmitResult.Rejected(
                commandId,
                payload?.error ?: "INVALID_COMMAND",
                payload?.message ?: "控制命令不合法",
                payload?.command,
            )
            503 -> ControlSubmitResult.Uncertain(
                commandId,
                payload?.message ?: "控制命令投递结果未知",
                payload?.command,
            )
            else -> ControlSubmitResult.Uncertain(commandId, "控制命令状态未知（HTTP ${response.code}）")
        }
    }

    private suspend fun reconcileAfterTimeout(commandId: String): ControlSubmitResult {
        val result = queryCommand(commandId)
        return when (result) {
            is ControlQueryResult.Found -> terminalResult(result.record)
                ?: ControlSubmitResult.Uncertain(commandId, "网络超时，已只读核验但结果尚未确认", result.record)
            else -> ControlSubmitResult.Uncertain(commandId, "网络超时，已只读核验但结果尚未确认")
        }
    }

    private fun terminalResult(record: ControlCommandRecord): ControlSubmitResult? = when (record.status) {
        ControlCommandStatus.APPLIED -> ControlSubmitResult.Applied(record.commandId, record)
        ControlCommandStatus.ALREADY_RESOLVED ->
            ControlSubmitResult.AlreadyResolved(record.commandId, record.reason, record)
        ControlCommandStatus.EXPIRED -> ControlSubmitResult.Expired(record.commandId, record.reason, record)
        ControlCommandStatus.REJECTED -> ControlSubmitResult.Rejected(
            record.commandId,
            "COMMAND_REJECTED",
            record.reason ?: "控制命令被拒绝",
            record,
        )
        else -> null
    }

    companion object {
        fun fromDirectEndpoint(
            target: DirectControlEndpoint,
            connectTimeoutMillis: Long = 8_000L,
            callTimeoutMillis: Long = 10_000L,
        ): ControlClient {
            val pinned = LanPinningClient(
                target.profileId,
                target.deviceId,
                target.spkiFingerprint,
                target.endpoint,
                target.network,
                target.resolvedAddress,
                connectTimeoutMillis,
                callTimeoutMillis,
            )
            val hardened = pinned.client.newBuilder()
                .retryOnConnectionFailure(false)
                .followRedirects(false)
                .followSslRedirects(false)
                .build()
            return ControlClient(target.endpoint, target.viewerToken, hardened) { pinned.close() }
        }
    }
}

private fun Response.bodyText(limit: Long = 64 * 1024): String? {
    val source = body?.source() ?: return null
    return if (source.request(limit)) null else source.readUtf8()
}

private val JSON_MEDIA = "application/json".toMediaType()
