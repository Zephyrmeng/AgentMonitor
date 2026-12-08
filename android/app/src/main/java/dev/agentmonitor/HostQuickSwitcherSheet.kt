package dev.agentmonitor

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.border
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
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull

private val switcherItemShape = RoundedCornerShape(16.dp)

@Immutable
internal data class HostSwitcherItemModel(
    val profileId: String,
    val displayName: String,
    val mode: ConnectionMode,
    val modeLabel: String,
    val endpointSummary: String,
    val isActive: Boolean,
    val statusText: String,
    val statusTone: V3Tone,
)

internal fun summarizeProfileEndpoint(endpoint: String): String =
    endpoint.toHttpUrlOrNull()?.let(::displayEndpoint) ?: endpoint.removePrefix("https://").removePrefix("http://").trimEnd('/')

internal fun buildHostQuickSwitcherItems(
    profiles: ConnectionProfiles,
    activePhase: ConnectionPhase,
    activeLink: LinkHealth,
    activeDirectRoute: ActiveDirectRoute? = null,
): List<HostSwitcherItemModel> {
    if (profiles.profiles.isEmpty()) return emptyList()
    val activeId = profiles.activeProfileId
    val ordered = profiles.profiles.sortedByDescending { it.profileId == activeId }
    return ordered.map { profile ->
        val isActive = profile.profileId == activeId
        val matchedRoute = activeDirectRoute?.takeIf {
            isActive && profile.mode == ConnectionMode.LAN && it.profileId == profile.profileId
        }
        val (statusText, tone) = if (isActive) {
            when {
                activePhase == ConnectionPhase.CONNECTED && activeLink == LinkHealth.ONLINE -> "在线" to V3Tone.RUNNING
                activePhase == ConnectionPhase.CONNECTED && activeLink == LinkHealth.COLLECTOR_STALE -> "心跳过期" to V3Tone.ATTENTION
                activePhase == ConnectionPhase.CONNECTED && activeLink == LinkHealth.RELAY_DISCONNECTED -> "中继已断开" to V3Tone.FAILED
                activePhase == ConnectionPhase.SYNCING || activeLink == LinkHealth.UNSYNCED -> "同步中" to V3Tone.MUTED
                activePhase == ConnectionPhase.RECONNECTING -> "重连中" to V3Tone.ATTENTION
                activePhase == ConnectionPhase.STOPPED_TIMEOUT -> "已暂停" to V3Tone.MUTED
                activePhase.requiresPairingAction -> activePhase.badge to V3Tone.ATTENTION
                else -> activePhase.badge to V3Tone.FAILED
            }
        } else {
            val hold = profile.connectionHold
            if (hold != null && hold.requiresPairingAction) {
                hold.badge to V3Tone.ATTENTION
            } else {
                "点击切换" to V3Tone.MUTED
            }
        }
        HostSwitcherItemModel(
            profileId = profile.profileId,
            displayName = profile.displayName,
            mode = profile.mode,
            modeLabel = matchedRoute?.channelLabel ?: profile.mode.label,
            endpointSummary = summarizeProfileEndpoint(matchedRoute?.endpoint ?: profile.endpoint),
            isActive = isActive,
            statusText = statusText,
            statusTone = tone,
        )
    }
}

internal fun tryEnqueueManualRetrySignal(
    monitoringActive: Boolean,
    signal: kotlinx.coroutines.channels.SendChannel<Unit>,
): Boolean = monitoringActive && signal.trySend(Unit).isSuccess

internal fun drainManualRetryChannel(channel: kotlinx.coroutines.channels.ReceiveChannel<Unit>) {
    while (channel.tryReceive().isSuccess) {}
}

internal fun nextReconnectWaitMillis(currentWaitMillis: Long, interruptedEarly: Boolean): Long =
    if (interruptedEarly) 1_000L else (currentWaitMillis * 2).coerceAtMost(30_000L)

internal fun MonitorRuntime.requestImmediateReconnect() {
    val isActive = appearance.active.value
    record("用户手动请求立即重连")
    if (!isActive) return
    if (phase.value in setOf(
            ConnectionPhase.UNREACHABLE,
            ConnectionPhase.LEFT_LAN_NO_REMOTE,
            ConnectionPhase.STOPPED_TIMEOUT,
        )
    ) {
        setPhase(ConnectionPhase.RECONNECTING)
    }
    tryEnqueueManualRetrySignal(monitoringActive = true, signal = manualRetrySignal)
}

@Composable
internal fun HostQuickSwitcherSheet(
    open: Boolean,
    runtime: MonitorRuntime,
    profiles: ConnectionProfiles,
    activePhase: ConnectionPhase,
    activeLink: LinkHealth,
    onDismiss: () -> Unit,
    onStop: () -> Unit,
    onProfileSwitched: (RelayConfig?) -> Unit,
    onAddComputer: () -> Unit,
    onManageConnections: () -> Unit,
    activeDirectRoute: ActiveDirectRoute? = null,
) {
    if (!open) return
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val scope = rememberCoroutineScope()
    var sheetVisible by remember { mutableStateOf(false) }
    var switchingId by remember { mutableStateOf<String?>(null) }
    var errorText by remember { mutableStateOf<String?>(null) }
    val busy = switchingId != null

    LaunchedEffect(Unit) { sheetVisible = true }

    val items = remember(profiles, activePhase, activeLink, activeDirectRoute) {
        buildHostQuickSwitcherItems(profiles, activePhase, activeLink, activeDirectRoute)
    }

    fun switchTo(targetId: String) {
        if (busy) return
        if (targetId == profiles.activeProfileId) {
            onDismiss()
            return
        }
        switchingId = targetId
        errorText = null
        scope.launch {
            try {
                if (runtime.appearance.active.value) onStop()
                val stopped = withTimeoutOrNull(5_000L) { runtime.appearance.active.first { !it }; true } == true
                val (activated, refreshedConfig) = if (stopped) {
                    withContext(Dispatchers.IO) {
                        if (runtime.activateProfile(targetId)) true to runtime.config() else false to null
                    }
                } else false to null
                if (activated) {
                    onDismiss()
                    onProfileSwitched(refreshedConfig)
                } else {
                    errorText = "未能切换到所选电脑，请稍后重试。"
                }
            } finally {
                switchingId = null
            }
        }
    }

    Dialog(
        onDismissRequest = { if (!busy) onDismiss() },
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
    ) {
        val dark = LocalDarkTheme.current
        ConfigureDialogEdgeToEdge(lightStatusBars = !dark, lightNavigationBars = !dark, clearPlatformDim = true)
        Box(
            Modifier.fillMaxSize()
                .background(Color.Black.copy(alpha = 0.32f))
                .clickable(remember { MutableInteractionSource() }, null) { if (!busy) onDismiss() },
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
                        .padding(top = 48.dp)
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
                                    Text("切换电脑", style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                                    Text(
                                        "单活只读连接 · 点击另一台已保存电脑即可直接切换",
                                        color = colors.textSecondary,
                                        style = MaterialTheme.typography.bodySmall,
                                    )
                                }
                                Box(Modifier.springPress(enabled = !busy) { onDismiss() }) {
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
                            verticalArrangement = Arrangement.spacedBy(10.dp),
                        ) {
                            for (item in items) {
                                HostQuickSwitcherRow(
                                    item = item,
                                    switching = switchingId == item.profileId,
                                    enabled = !busy,
                                    tint = tint,
                                    onClick = { switchTo(item.profileId) },
                                )
                            }
                            errorText?.let { V3ErrorBannerBox(it, maxLines = 3) }
                            Row(
                                Modifier.fillMaxWidth().padding(top = 4.dp),
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                MonitorActionButton(
                                    "+ 连接新电脑",
                                    onClick = {
                                        onDismiss()
                                        onAddComputer()
                                    },
                                    modifier = Modifier.weight(1f),
                                    primary = true,
                                    enabled = !busy,
                                )
                                MonitorActionButton(
                                    "连接管理",
                                    onClick = {
                                        onDismiss()
                                        onManageConnections()
                                    },
                                    modifier = Modifier.weight(1f),
                                    primary = false,
                                    enabled = !busy,
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun HostQuickSwitcherRow(
    item: HostSwitcherItemModel,
    switching: Boolean,
    enabled: Boolean,
    tint: Boolean,
    onClick: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val (statusFg, statusBg) = v3ToneColors(item.statusTone)
    val rowFill = when {
        item.isActive -> if (tint) colors.runningSoft.copy(alpha = 0.55f) else colors.runningSoft
        tint -> colors.textPrimary.copy(alpha = 0.038f)
        else -> colors.cardFillLowFx
    }
    val borderColor = when {
        item.isActive -> colors.running.copy(alpha = if (tint) 0.35f else 0.75f)
        tint -> colors.dividerSubtle
        else -> colors.lowFxBorder
    }
    val modeBg = if (tint) colors.textPrimary.copy(alpha = 0.06f) else colors.staleSoft

    Row(
        Modifier.fillMaxWidth()
            .heightIn(min = 60.dp)
            .clip(switcherItemShape)
            .background(rowFill, switcherItemShape)
            .border(1.dp, borderColor, switcherItemShape)
            .clickable(enabled = enabled, role = Role.Button, onClick = onClick)
            .semantics {
                stateDescription = if (item.isActive) "当前活跃电脑" else "已保存电脑"
                contentDescription = "${item.displayName}，${item.modeLabel}，${item.statusText}"
            }
            .padding(horizontal = 14.dp, vertical = 11.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier.size(14.dp).background(statusBg, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            Box(Modifier.size(7.dp).background(statusFg, CircleShape))
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Row(
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    item.displayName,
                    Modifier.weight(1f, fill = false),
                    color = colors.textPrimary,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    item.modeLabel,
                    Modifier.background(modeBg, SoftGlassShapes.capsule).padding(horizontal = 7.dp, vertical = 2.dp),
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.labelSmall.copy(fontSize = 10.5.sp),
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    softWrap = false,
                )
            }
            Text(
                item.endpointSummary,
                color = colors.textTertiary,
                style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace, fontSize = 11.sp),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
        if (switching) {
            Text(
                "切换中…",
                color = colors.accentPrimary,
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
            )
        } else if (item.isActive) {
            Text(
                "当前 · ${item.statusText}",
                Modifier.background(statusBg, SoftGlassShapes.capsule).padding(horizontal = 8.dp, vertical = 3.dp),
                color = statusFg,
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.Bold,
                maxLines = 1,
                softWrap = false,
            )
        } else {
            Text(
                item.statusText,
                color = if (item.statusTone == V3Tone.MUTED) colors.accentPrimary else statusFg,
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                softWrap = false,
            )
        }
    }
}
