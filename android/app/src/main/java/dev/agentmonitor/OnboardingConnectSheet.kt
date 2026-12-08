package dev.agentmonitor

import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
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
    var scannerOpen by mutableStateOf(false)
    var lanListExpanded by mutableStateOf(false)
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
        scannerOpen = false
        lanListExpanded = false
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
    onConnected: (RelayConfig?) -> Unit,
    onRemoteSettings: () -> Unit,
) {
    if (!state.open) return
    val scope = rememberCoroutineScope()
    val colors = LocalSoftGlassColors.current
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val needsSystemSelection = Build.VERSION.SDK_INT >= 37
    var sheetVisible by remember { mutableStateOf(false) }

    LaunchedEffect(Unit) { sheetVisible = true }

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
                state.error = "未选到可用电脑。请确认电脑端已点「开启监控」。$LAN_MDNS_FIREWALL_TROUBLESHOOT_HINT"
            }
        } catch (_: NoSuchElementException) {
            runtime.notePairingAuthorizationRequired()
            state.error = "未选到可用电脑，可重新选择。"
        } catch (_: IOException) {
            runtime.notePairingAuthorizationRequired()
            state.error = "无法访问电脑，请确认局域网连接后重试。"
        } finally {
            state.discovering = false
        }
    }

    LaunchedEffect(state.discoverOnOpen) {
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
        draft is PairingDraft.Lan && !invalidSelection &&
            (!needsSystemSelection || selected != null || draft.hasTailscaleCandidate)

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
                            val session = raceRedeemPairingOffer(
                                draft = draft,
                                selection = selected,
                                requireNsdForLan = needsSystemSelection && selected == null,
                            )
                            when (val result = session.result) {
                                is RedeemResult.Success -> withContext(Dispatchers.IO + NonCancellable) {
                                    runtime.saveLan(draft, selected, result, session.winningTarget)
                                }
                                else -> {
                                    state.error = pairingFailureMessage(result, draft.hasTailscaleCandidate)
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
                    val refreshed = withContext(Dispatchers.IO) { runtime.config() }
                    state.close()
                    onConnected(refreshed)
                } else state.error = "保存连接失败，请重试。如已使用配对码，请在电脑上重新生成。"
            } finally {
                state.busy = false
            }
        }
    }

    Dialog(
        onDismissRequest = { if (!state.busy) state.close() },
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
    ) {
        val dark = LocalDarkTheme.current
        ConfigureDialogEdgeToEdge(lightStatusBars = !dark, lightNavigationBars = !dark, clearPlatformDim = true)
        Box(
            Modifier.fillMaxSize().background(Color.Black.copy(alpha = 0.32f))
                .clickable(remember { MutableInteractionSource() }, null) { if (!state.busy) state.close() },
            contentAlignment = Alignment.BottomCenter,
        ) {
            AnimatedVisibility(
                visible = sheetVisible,
                enter = if (reduceMotion) EnterTransition.None
                else slideInVertically(AgentMotionSprings.sheetInSpec()) { it / 3 } + fadeIn(AgentMotionSprings.sheetInSpec()),
                exit = if (reduceMotion) ExitTransition.None
                else slideOutVertically(AgentMotionSprings.dismissOutSpec()) { it / 3 } + fadeOut(AgentMotionSprings.dismissOutSpec()),
            ) {
                val scrollState = rememberScrollState()
                Surface(
                    modifier = Modifier.fillMaxWidth()
                        .windowInsetsPadding(WindowInsets.statusBars.union(WindowInsets.displayCutout).only(WindowInsetsSides.Top))
                        .padding(top = 28.dp)
                        .clickable(remember { MutableInteractionSource() }, null) {},
                    shape = RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp),
                    color = colors.canvasBase,
                    tonalElevation = 0.dp,
                ) {
                    Column(
                        Modifier.fillMaxWidth()
                            .windowInsetsPadding(WindowInsets.displayCutout.only(WindowInsetsSides.Horizontal)),
                    ) {
                        Column(
                            Modifier.fillMaxWidth().padding(start = 20.dp, top = 12.dp, end = 20.dp, bottom = 10.dp),
                            verticalArrangement = Arrangement.spacedBy(10.dp),
                        ) {
                            Box(
                                Modifier.align(Alignment.CenterHorizontally)
                                    .size(width = 36.dp, height = 4.dp)
                                    .background(colors.dividerSubtle, SoftGlassShapes.capsule),
                            )
                            Row(
                                Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                    Text("连接电脑", style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold)
                                    Text(
                                        if (needsSystemSelection) "电脑与手机同处局域网时，按以下两步完成配对。"
                                        else "电脑端生成二维码后，直接用手机扫码连接。",
                                        color = colors.textSecondary,
                                        style = MaterialTheme.typography.bodySmall,
                                    )
                                }
                                Box(Modifier.springPress(enabled = !state.busy) { state.close() }) {
                                    MonitorHeaderCapsule {
                                        Text("关闭", color = colors.textSecondary, style = MaterialTheme.typography.labelLarge)
                                    }
                                }
                            }
                        }
                        if (scrollState.canScrollBackward) {
                            HorizontalDivider(thickness = 0.75.dp, color = colors.dividerSubtle)
                        }
                        Column(
                            Modifier.fillMaxWidth()
                                .verticalScroll(scrollState)
                                .windowInsetsPadding(WindowInsets.navigationBars.union(WindowInsets.ime))
                                .padding(start = 16.dp, top = 4.dp, end = 16.dp, bottom = 24.dp),
                            verticalArrangement = Arrangement.spacedBy(12.dp),
                        ) {

                        if (needsSystemSelection) {
                            AnimateCollapsible(
                                expanded = shouldShowLanSelectionStep(needsSystemSelection, draft),
                                reducedMotion = reduceMotion,
                            ) {
                                StepOneSelectMacCard(
                                    selected = selected,
                                    discovering = state.discovering,
                                    busy = state.busy,
                                    reduceMotion = reduceMotion,
                                    onDiscover = { scope.launch { discover() } },
                                )
                            }
                            StepTwoScanQrCard(
                                stepOneDone = selected != null || draft is PairingDraft.Remote,
                                hasDraft = draft != null,
                                busy = state.busy,
                                onOpenScanner = { state.scannerOpen = true },
                            )
                        } else {
                            DirectScanCard(
                                hasDraft = draft != null,
                                busy = state.busy,
                                onOpenScanner = { state.scannerOpen = true },
                            )
                            AnimateCollapsible(
                                expanded = shouldShowLegacyLanDisclosure(needsSystemSelection, draft),
                                reducedMotion = reduceMotion,
                            ) {
                                LegacyLanDiscoveryDisclosure(
                                    expanded = state.lanListExpanded,
                                    discovering = state.discovering,
                                    busy = state.busy,
                                    services = state.services,
                                    selected = selected,
                                    hasDraft = draft != null,
                                    reduceMotion = reduceMotion,
                                    onToggle = {
                                        state.lanListExpanded = !state.lanListExpanded
                                        if (state.lanListExpanded && state.services.isEmpty() && !state.discovering) {
                                            scope.launch { discover() }
                                        }
                                    },
                                    onDiscover = { scope.launch { discover() } },
                                    onSelect = { state.selection = it },
                                )
                            }
                        }

                        AnimateCollapsible(expanded = draft != null || canAuthorize, reducedMotion = reduceMotion) {
                            ConfirmPairingCard(
                                current = current,
                                draft = draft,
                                selected = selected,
                                needsSystemSelection = needsSystemSelection,
                                invalidSelection = invalidSelection,
                                canConfirm = !state.busy && !state.discovering && (canPair || canAuthorize),
                                busy = state.busy,
                                active = active,
                                onConfirm = ::confirm,
                            )
                        }

                        AnimateCollapsible(expanded = state.error != null, reducedMotion = reduceMotion) {
                            state.error?.let { V3ErrorBannerBox(it, maxLines = 4) }
                        }

                        Box(
                            Modifier.fillMaxWidth()
                                .heightIn(min = 48.dp)
                                .springPress(enabled = !state.busy, onClick = onRemoteSettings),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                "连接远程中继（高级）",
                                modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp),
                                color = colors.textSecondary,
                                style = MaterialTheme.typography.labelLarge,
                                fontWeight = FontWeight.Medium,
                            )
                        }
                        }
                    }
                }
            }
        }
    }

    if (state.scannerOpen) {
        QrScannerDialog(
            onScanned = { raw ->
                state.scannerOpen = false
                state.stage(raw)
            },
            onDismiss = { state.scannerOpen = false },
        )
    }
}

internal fun clipboardPairingText(context: Context): String =
    context.getSystemService(ClipboardManager::class.java)?.primaryClip?.takeIf { it.itemCount > 0 }
        ?.getItemAt(0)?.coerceToText(context)?.toString().orEmpty()

private fun pairingFailureMessage(result: RedeemResult, hasTailscaleCandidate: Boolean = false): String = when (result) {
    RedeemResult.IdentityChanged -> "电脑身份校验失败。请在电脑上核对身份并重新生成配对码。"
    RedeemResult.ExpiredOrUsed -> "二维码已过期或已使用，请在电脑上重新生成。"
    is RedeemResult.RateLimited -> result.retryAfter?.let { "尝试过多，请在 $it 秒后重试。" } ?: "尝试过多，请稍后再试。"
    RedeemResult.Unreachable -> if (hasTailscaleCandidate) {
        "无法连接电脑。请确认电脑端已开启监控，且手机与电脑在同一 Wi-Fi（放行防火墙）或均已开启 Tailscale。"
    } else {
        "无法连接电脑。请确认电脑端已开启监控，且手机与电脑在同一 Wi-Fi（关闭 AP 隔离并放行电脑防火墙）。"
    }
    RedeemResult.InvalidResponse -> "电脑返回的配对结果无效，请检查电脑端版本。"
    is RedeemResult.Success -> error("Pairing succeeded")
}
