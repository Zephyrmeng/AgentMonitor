package dev.agentmonitor

import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.ViewModel
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.onEach
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

internal class ConnectSheetState : ViewModel() {
    var open by mutableStateOf(false)
    var discoverOnOpen by mutableStateOf(false)
    var input by mutableStateOf("")
    var draft by mutableStateOf<PairingDraft?>(null)
    var error by mutableStateOf<String?>(null)
    var services by mutableStateOf<List<LanService>>(emptyList())
    var selection by mutableStateOf<LanService?>(null)
    var busy by mutableStateOf(false)
    var discovering by mutableStateOf(false)

    fun stage(raw: String) {
        when (val result = PairingUriParser.parse(raw)) {
            is PairingParseResult.Success -> {
                draft = result.draft
                input = ""
                error = null
            }
            is PairingParseResult.Failure -> {
                draft = null
                error = result.reason
            }
        }
        open = true
    }

    fun close() {
        open = false
        discoverOnOpen = false
        input = ""
        draft = null
        error = null
        services = emptyList()
        selection = null
    }
}

@Composable
internal fun OnboardingConnectSheet(
    state: ConnectSheetState,
    runtime: MonitorRuntime,
    current: ConnectionProfile?,
    active: Boolean,
    onStop: () -> Unit,
    onConnected: () -> Unit,
    onRemoteSettings: () -> Unit,
) {
    if (!state.open) return
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val needsSystemSelection = Build.VERSION.SDK_INT >= 37

    suspend fun stopCurrent(): Boolean {
        if (!runtime.appearance.active.value) return true
        onStop()
        return withTimeoutOrNull(5_000L) { runtime.appearance.active.first { !it }; true } == true
    }

    suspend fun discover() {
        state.discovering = true
        state.error = null
        state.services = emptyList()
        state.selection = null
        try {
            val selected = if (needsSystemSelection) {
                withTimeoutOrNull(120_000L) { runtime.lanDiscovery.discover(interactive = true).first() }
            } else {
                withTimeoutOrNull(8_000L) {
                    runtime.lanDiscovery.discover(interactive = true)
                        .onEach { computer ->
                            state.services = (state.services.filterNot { it.deviceId == computer.deviceId } + computer).take(12)
                        }.collect {}
                }
                null
            }
            if (selected != null) state.selection = selected
            else if (state.services.isEmpty()) {
                runtime.notePairingAuthorizationRequired()
                state.error = "未选到可用电脑。请确认手机与电脑在同一网络，然后重试。"
            }
        } catch (_: NoSuchElementException) {
            runtime.notePairingAuthorizationRequired()
            state.error = "未选到可用电脑，可重新选择。"
        } catch (_: IOException) {
            runtime.notePairingAuthorizationRequired()
            state.error = "无法访问电脑，请重新选择。"
        } finally {
            state.discovering = false
        }
    }

    androidx.compose.runtime.LaunchedEffect(state.discoverOnOpen) {
        if (state.discoverOnOpen) {
            try { discover() } finally { state.discoverOnOpen = false }
        }
    }
    val draft = state.draft
    val selected = state.selection
    val canAuthorize = draft == null && selected != null &&
        current?.connectionHold == ConnectionPhase.AWAITING_AUTHORIZATION && current.deviceId == selected.deviceId
    val invalidSelection = draft is PairingDraft.Lan && selected != null && selected.deviceId != draft.deviceId
    val canPair = draft is PairingDraft.Remote ||
        draft is PairingDraft.Lan && !invalidSelection && (!needsSystemSelection || selected != null)

    fun confirm() {
        if (state.busy || state.discovering) return
        state.busy = true
        scope.launch {
            try {
                if (!stopCurrent()) {
                    state.error = "当前监控仍在结束，请稍后重试。"
                    return@launch
                }
                val saved = when {
                    canAuthorize -> withContext(Dispatchers.IO) { runtime.authorizeLan(checkNotNull(selected)) }
                    canPair && draft is PairingDraft.Remote -> withContext(Dispatchers.IO) {
                        runtime.configure(draft.config, draft.label)
                    }
                    canPair && draft is PairingDraft.Lan -> {
                        if (!runtime.beginPairing()) return@launch
                        try {
                            val endpoint = selected?.endpoint ?: draft.endpoint
                            when (val result = redeemPairingOffer(
                                draft, endpoint.host, endpoint.port, selected?.network, selected?.address,
                            )) {
                                is RedeemResult.Success -> withContext(Dispatchers.IO + NonCancellable) {
                                    runtime.saveLan(draft, selected, result)
                                }
                                else -> {
                                    state.error = pairingFailureMessage(result)
                                    return@launch
                                }
                            }
                        } finally {
                            runtime.endPairing()
                        }
                    }
                    else -> false
                }
                if (saved) {
                    state.close()
                    onConnected()
                } else state.error = "保存连接失败，请重试。如已使用配对码，请在电脑上生成新的配对码。"
            } finally {
                state.busy = false
            }
        }
    }

    Dialog(
        onDismissRequest = { if (!state.busy) state.close() },
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Box(
            Modifier.fillMaxSize().background(Color.Black.copy(alpha = 0.36f))
                .clickable(remember { MutableInteractionSource() }, null) { if (!state.busy) state.close() },
            contentAlignment = Alignment.BottomCenter,
        ) {
            Surface(
                modifier = Modifier.fillMaxWidth().imePadding()
                    .clickable(remember { MutableInteractionSource() }, null) {},
                shape = RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp),
                color = MaterialTheme.colorScheme.surface,
                tonalElevation = 2.dp,
            ) {
                Column(
                    Modifier.fillMaxWidth().navigationBarsPadding().verticalScroll(rememberScrollState())
                        .padding(start = 20.dp, top = 20.dp, end = 20.dp, bottom = 24.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Text("连接电脑", style = MaterialTheme.typography.headlineSmall)
                    Text("请在电脑上生成配对码，再粘贴链接。也可以用手机相机扫码并打开链接。")
                    MonitorActionButton(
                        if (state.discovering) "正在寻找电脑…" else if (selected == null) "从局域网选择电脑" else "重新选择电脑",
                        { scope.launch { discover() } }, Modifier.fillMaxWidth(), primary = false,
                        enabled = !state.discovering && !state.busy,
                    )
                    if (!needsSystemSelection) state.services.forEach { computer ->
                        MonitorActionButton(
                            "${computer.name} · ${displayEndpoint(computer.endpoint)}", { state.selection = computer },
                            Modifier.fillMaxWidth(), primary = false, enabled = !state.busy,
                        )
                    }
                    selected?.let { Text("已选 ${it.name} · ${displayEndpoint(it.endpoint)}") }
                    SoftFilledField(
                        state.input, { state.input = it; state.draft = null; state.error = null },
                        label = "配对链接", enabled = !state.busy, password = true, keyboardType = KeyboardType.Uri,
                    )
                    MonitorActionButton("粘贴并检查配对码", {
                        val raw = if (state.input.isNotBlank()) state.input else clipboardPairingText(context)
                        state.stage(raw)
                    }, Modifier.fillMaxWidth(), primary = false, enabled = !state.busy)
                    if (draft != null || canAuthorize) {
                        if (current != null) Text("当前 · ${current.displayName}（${current.mode.label}）")
                        val endpointLabel = when (draft) {
                            is PairingDraft.Lan -> if (invalidSelection) draft.hostDisplay else selected?.endpoint?.let(::displayEndpoint)
                                ?: draft.hostDisplay
                            is PairingDraft.Remote -> draft.hostDisplay
                            null -> checkNotNull(selected).endpoint.let(::displayEndpoint)
                        }
                        val targetName = draft?.label ?: if (draft == null) selected?.name else null
                        val targetMode = if (draft is PairingDraft.Remote) ConnectionMode.REMOTE else ConnectionMode.LAN
                        Text("目标 · ${targetName?.let { "$it · " }.orEmpty()}$endpointLabel（${targetMode.label}）")
                        if (invalidSelection) V3ErrorBannerBox("所选电脑与配对码不匹配，请重新选择。", maxLines = 3)
                        if (draft is PairingDraft.Lan && needsSystemSelection && selected == null) {
                            Text("请先通过系统选择器授权这台电脑。")
                        }
                        MonitorActionButton(
                            when {
                                state.busy -> "正在验证连接…"
                                active -> "停止当前监控并连接"
                                else -> "确认连接"
                            },
                            ::confirm, Modifier.fillMaxWidth(),
                            enabled = !state.busy && !state.discovering && (canPair || canAuthorize),
                        )
                    }
                    state.error?.let { V3ErrorBannerBox(it, maxLines = 4) }
                    MonitorActionButton("远程中继设置", onRemoteSettings, Modifier.fillMaxWidth(), primary = false, enabled = !state.busy)
                }
            }
        }
    }
}

internal fun clipboardPairingText(context: Context): String =
    context.getSystemService(ClipboardManager::class.java)?.primaryClip?.takeIf { it.itemCount > 0 }
        ?.getItemAt(0)?.coerceToText(context)?.toString().orEmpty()

private fun pairingFailureMessage(result: RedeemResult): String = when (result) {
    RedeemResult.IdentityChanged -> "电脑身份校验失败。请在电脑上核对身份并重新生成配对码。"
    RedeemResult.ExpiredOrUsed -> "配对码已过期或已使用，请在电脑上重新生成。"
    is RedeemResult.RateLimited -> result.retryAfter?.let { "尝试过多，请在 $it 秒后重试。" } ?: "尝试过多，请稍后再试。"
    RedeemResult.Unreachable -> "无法连接电脑。请确认手机与电脑在同一网络。"
    RedeemResult.InvalidResponse -> "电脑返回的配对结果无效，请检查电脑端版本。"
    is RedeemResult.Success -> error("Pairing succeeded")
}
