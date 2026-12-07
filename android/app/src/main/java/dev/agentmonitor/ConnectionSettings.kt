package dev.agentmonitor

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

@Composable
internal fun ConnectionSettings(
    runtime: MonitorRuntime,
    profiles: ConnectionProfiles,
    phase: ConnectionPhase,
    active: Boolean,
    onConnect: () -> Unit,
    onStart: () -> Unit,
    onStop: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val scope = rememberCoroutineScope()
    var pending by remember { mutableStateOf<ConnectionProfile?>(null) }
    var pendingDelete by remember { mutableStateOf<ConnectionProfile?>(null) }
    var switching by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val current = profiles.active
    V3GroupedCard {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            current?.let { Text("${it.displayName} · ${it.mode.label}") }
            Text(phase.label)
            MonitorActionButton("连接电脑", onConnect, Modifier.fillMaxWidth(), enabled = !switching)
            if (active || current != null && !phase.requiresPairingAction) {
                MonitorActionButton(
                    if (active) "停止监控" else "开启监控",
                    if (active) onStop else onStart,
                    Modifier.fillMaxWidth(), primary = false, enabled = !switching,
                )
            }
            profiles.profiles.filterNot { it.profileId == profiles.activeProfileId }.forEach { profile ->
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    MonitorActionButton(
                        "${profile.displayName} · ${profile.mode.label}",
                        { pending = profile },
                        Modifier.weight(1f), primary = false, enabled = !switching,
                    )
                    Box(
                        Modifier.heightIn(min = 48.dp)
                            .clip(SoftGlassShapes.capsule)
                            .background(colors.textPrimary.copy(alpha = 0.045f), SoftGlassShapes.capsule)
                            .border(1.dp, if (tint) colors.dividerSubtle else colors.lowFxBorder, SoftGlassShapes.capsule)
                            .springPress(enabled = !switching) { pendingDelete = profile }
                            .semantics { contentDescription = "移除 ${profile.displayName}" }
                            .padding(horizontal = 13.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            "移除",
                            color = colors.textSecondary,
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.Medium,
                        )
                    }
                }
            }
            error?.let { V3ErrorBannerBox(it, maxLines = 3) }
        }
    }
    pending?.let { target ->
        ImmersiveConfirmDialog(onDismiss = { pending = null }) {
            Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("切换连接", style = MaterialTheme.typography.titleLarge)
                Text("当前 · ${current?.let { "${it.displayName}（${it.mode.label}）" } ?: "尚未连接"}\n" +
                    "目标 · ${target.displayName}（${target.mode.label}）")
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    MonitorActionButton("取消", { pending = null }, Modifier.weight(1f), primary = false)
                    MonitorActionButton(if (active) "停止并切换" else "确认切换", {
                        pending = null
                        switching = true
                        error = null
                        scope.launch {
                            try {
                                if (runtime.appearance.active.value) onStop()
                                val stopped = withTimeoutOrNull(5_000L) { runtime.appearance.active.first { !it }; true } == true
                                if (stopped && withContext(Dispatchers.IO) { runtime.activateProfile(target.profileId) }) {
                                    if (!runtime.phase.value.requiresPairingAction) onStart()
                                } else error = "未能切换连接，请重试。"
                            } finally {
                                switching = false
                            }
                        }
                    }, Modifier.weight(1f))
                }
            }
        }
    }
    pendingDelete?.let { target ->
        ImmersiveConfirmDialog(onDismiss = { pendingDelete = null }) {
            Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text("移除已保存连接", style = MaterialTheme.typography.titleLarge)
                Text(
                    "确定移除「${target.displayName}（${target.mode.label}）」及其本地凭据吗？移除后若需再次连接需重新配对。",
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.bodyMedium,
                )
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    MonitorActionButton("取消", { pendingDelete = null }, Modifier.weight(1f), primary = false)
                    MonitorActionButton("确认移除", {
                        pendingDelete = null
                        switching = true
                        error = null
                        scope.launch {
                            try {
                                val removed = withContext(Dispatchers.IO) { runtime.deleteProfile(target.profileId) }
                                if (!removed) error = "无法移除当前正在使用的连接，请先切换到其他连接。"
                            } finally {
                                switching = false
                            }
                        }
                    }, Modifier.weight(1f))
                }
            }
        }
    }
}

@Composable
private fun ImmersiveConfirmDialog(onDismiss: () -> Unit, content: @Composable () -> Unit) {
    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
    ) {
        val dark = LocalDarkTheme.current
        ConfigureDialogEdgeToEdge(lightStatusBars = !dark, lightNavigationBars = !dark, clearPlatformDim = true)
        Box(
            Modifier.fillMaxSize()
                .background(Color.Black.copy(alpha = 0.32f))
                .clickable(remember { MutableInteractionSource() }, null, onClick = onDismiss)
                .safeDrawingPadding()
                .padding(horizontal = 24.dp),
            contentAlignment = Alignment.Center,
        ) {
            Surface(
                modifier = Modifier.fillMaxWidth()
                    .widthIn(max = 420.dp)
                    .clickable(remember { MutableInteractionSource() }, null) {},
                shape = RoundedCornerShape(24.dp),
                color = MaterialTheme.colorScheme.surface,
                content = content,
            )
        }
    }
}
