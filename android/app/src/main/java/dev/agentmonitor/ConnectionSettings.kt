package dev.agentmonitor

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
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
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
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
    val scope = rememberCoroutineScope()
    var pending by remember { mutableStateOf<ConnectionProfile?>(null) }
    var switching by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    val current = profiles.active
    V3GroupedCard {
        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            current?.let { Text("${it.displayName} · ${it.mode.label}") }
            Text(phase.label)
            MonitorActionButton("连接电脑", onConnect, Modifier.fillMaxWidth(), enabled = !switching)
            if (active || current != null && !phase.requiresPairingAction) {
                MonitorActionButton(if (active) "停止监控" else "开启监控", if (active) onStop else onStart,
                    Modifier.fillMaxWidth(), primary = false, enabled = !switching)
            }
            profiles.profiles.filterNot { it.profileId == profiles.activeProfileId }.forEach { profile ->
                MonitorActionButton("${profile.displayName} · ${profile.mode.label}", { pending = profile },
                    Modifier.fillMaxWidth(), primary = false, enabled = !switching)
            }
            error?.let { V3ErrorBannerBox(it, maxLines = 3) }
        }
    }
    pending?.let { target ->
        Dialog(onDismissRequest = { pending = null }) {
            Surface(shape = RoundedCornerShape(24.dp), color = MaterialTheme.colorScheme.surface) {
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
    }
}
