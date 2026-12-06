package dev.agentmonitor

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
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
        AlertDialog(
            onDismissRequest = { pending = null },
            title = { Text("切换连接") },
            text = {
                Text("当前 · ${current?.let { "${it.displayName}（${it.mode.label}）" } ?: "尚未连接"}\n" +
                    "目标 · ${target.displayName}（${target.mode.label}）")
            },
            dismissButton = { TextButton(onClick = { pending = null }) { Text("取消") } },
            confirmButton = {
                TextButton(onClick = {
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
                }) { Text(if (active) "停止并切换" else "确认切换") }
            },
        )
    }
}
