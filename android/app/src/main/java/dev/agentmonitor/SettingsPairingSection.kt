package dev.agentmonitor

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp

private val pairingConfirmShape = RoundedCornerShape(14.dp)

@Composable
internal fun SettingsRelayConnectionCard(
    draft: SettingsDraftState,
    active: Boolean,
    testing: Boolean,
    saving: Boolean,
    result: String,
    onResultChange: (String) -> Unit,
    onDiscardDraft: () -> Unit,
    onTestConnection: (RelayConfig) -> Unit,
    onSaveRemote: (RelayConfig, String?) -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val inputError = if (BuildConfig.DEBUG) {
        "请输入 HTTPS 中继地址或调试回环地址，并填写只读 Token。"
    } else "请输入 HTTPS 中继地址，并填写只读 Token。"
    val busy = testing || saving

    V3GroupedCard {
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("中继地址与只读凭据", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                V3MetaChip("远程自托管")
            }
            Text(
                "仅用于自建远程中继；局域网配对请直接点上方「连接电脑」扫码。",
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
            )
            PairingPendingDraftNotice(
                draft = draft,
                active = active,
                onDiscardDraft = onDiscardDraft,
            )
            SoftFilledField(
                draft.baseUrl, draft::updateBaseUrl, label = "中继地址", enabled = !saving,
                placeholder = "https://relay.example.com", keyboardType = KeyboardType.Uri,
            )
            SoftFilledField(
                draft.token, draft::updateToken, label = "只读 Token", password = true, enabled = !saving,
            )
            Row(
                Modifier.fillMaxWidth().height(IntrinsicSize.Min),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                MonitorActionButton(
                    "测试连接",
                    modifier = Modifier.weight(.42f).fillMaxHeight(),
                    primary = false,
                    enabled = !busy,
                    onClick = {
                        val typed = RelayConfig.parse(draft.baseUrl, draft.token)
                        if (typed == null) onResultChange(inputError)
                        else onTestConnection(typed)
                    },
                )
                MonitorActionButton(
                    when {
                        saving -> "正在连接…"
                        active -> "切换并连接远程中继"
                        else -> "保存并开启监控"
                    },
                    modifier = Modifier.weight(.58f).fillMaxHeight(),
                    enabled = !busy,
                    onClick = {
                        val typed = RelayConfig.parse(draft.baseUrl, draft.token)
                        if (typed == null) onResultChange(inputError)
                        else {
                            onResultChange("")
                            onSaveRemote(typed, draft.pendingPairing?.label)
                        }
                    },
                )
            }
            if (result.isNotEmpty()) {
                Text(
                    result,
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
        }
    }
}

@Composable
private fun PairingPendingDraftNotice(
    draft: SettingsDraftState,
    active: Boolean,
    onDiscardDraft: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val staged = draft.pendingPairing
    val error = draft.pairingError

    if (error != null) {
        V3ErrorBannerBox(text = error, maxLines = 3)
    }

    if (staged != null) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .background(colors.attentionSoft, pairingConfirmShape)
                .border(1.dp, colors.attention.copy(alpha = 0.28f), pairingConfirmShape)
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(
                text = buildString {
                    append("待确认配对目标 · ")
                    append(staged.hostDisplay)
                    staged.label?.let { append("（$it）") }
                },
                color = colors.attention,
                style = MaterialTheme.typography.labelLarge.copy(fontFamily = FontFamily.Monospace),
                fontWeight = FontWeight.Bold,
            )
            Text(
                text = if (active) {
                    "当前监控运行中，未覆盖已连接配置。核对目标域名无误后，点击下方「切换并连接远程中继」即可切换。"
                } else {
                    "已填入下方草稿（尚未保存生效）。请核对上述目标域名无误后，点击下方「保存并开启监控」确认连接。"
                },
                color = colors.textPrimary,
                style = MaterialTheme.typography.bodySmall,
            )
            MonitorActionButton(
                label = "放弃待确认草稿",
                onClick = onDiscardDraft,
                modifier = Modifier.fillMaxWidth(),
                primary = false,
            )
        }
    }
}
