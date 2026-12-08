package dev.agentmonitor

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

internal fun shouldShowLanSelectionStep(needsSystemSelection: Boolean, draft: PairingDraft?): Boolean =
    needsSystemSelection && draft !is PairingDraft.Remote

internal fun shouldShowLegacyLanDisclosure(needsSystemSelection: Boolean, draft: PairingDraft?): Boolean =
    !needsSystemSelection && draft !is PairingDraft.Remote

internal const val LAN_MDNS_FIREWALL_TROUBLESHOOT_HINT =
    "若未发现电脑，请确认手机与电脑同处非访客 Wi-Fi，关闭路由器 AP/mDNS 隔离并放行电脑防火墙。"

@Composable
internal fun StepOneSelectMacCard(
    selected: LanService?,
    discovering: Boolean,
    busy: Boolean,
    reduceMotion: Boolean,
    onDiscover: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val done = selected != null
    V3GroupedCard(elevated = !done) {
        Column(
            Modifier.fillMaxWidth().padding(15.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            StepHeaderRow(
                stepLabel = if (done) "✓" else "1",
                title = "在系统中选中这台电脑",
                chipText = if (done) "已选中" else "第 1 步",
                tone = if (done) V3Tone.ENDED else V3Tone.RUNNING,
            )
            Text(
                "先在电脑端打开 AgentMonitor 并点「开启监控」，再点下方按钮从系统列表选中电脑。",
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
            )
            AnimatedContent(
                targetState = selected,
                transitionSpec = {
                    if (reduceMotion) EnterTransition.None togetherWith ExitTransition.None
                    else fadeIn(AgentMotionSprings.swapSpec()) togetherWith fadeOut(AgentMotionSprings.swapSpec())
                },
                label = "局域网选择状态",
            ) { computer ->
                if (computer == null) {
                    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        MonitorActionButton(
                            if (discovering) "正在寻找电脑…" else "从局域网选择电脑",
                            onClick = onDiscover,
                            modifier = Modifier.fillMaxWidth(),
                            primary = true,
                            enabled = !discovering && !busy,
                        )
                        if (discovering) {
                            LanInfoGuideBox("正在通过局域网搜索电脑，请在弹出的系统列表中选中目标电脑。")
                        }
                        Text(
                            LAN_MDNS_FIREWALL_TROUBLESHOOT_HINT,
                            color = colors.textTertiary,
                            style = MaterialTheme.typography.labelSmall,
                        )
                    }
                } else {
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(computer.name, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                            Text(
                                displayEndpoint(computer.endpoint),
                                color = colors.textSecondary,
                                style = MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace),
                            )
                        }
                        MonitorActionButton(
                            "重选",
                            onClick = onDiscover,
                            primary = false,
                            enabled = !discovering && !busy,
                        )
                    }
                }
            }
        }
    }
}

@Composable
internal fun StepTwoScanQrCard(
    stepOneDone: Boolean,
    hasDraft: Boolean,
    busy: Boolean,
    onOpenScanner: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tone = when {
        hasDraft -> V3Tone.ENDED
        stepOneDone -> V3Tone.RUNNING
        else -> V3Tone.MUTED
    }
    val chipText = when {
        hasDraft -> "已扫码"
        stepOneDone -> "第 2 步"
        else -> "待完成"
    }
    V3GroupedCard(elevated = stepOneDone && !hasDraft) {
        Column(
            Modifier.fillMaxWidth().padding(15.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            StepHeaderRow(
                stepLabel = if (hasDraft) "✓" else "2",
                title = "扫描电脑上的配对二维码",
                chipText = chipText,
                tone = tone,
            )
            Text(
                "在电脑端切到「手机与连接」→ 点「连接手机（添加设备）」，直接用手机扫描二维码。",
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
            )
            MonitorActionButton(
                if (hasDraft) "重新扫码" else "打开相机扫码",
                onClick = onOpenScanner,
                modifier = Modifier.fillMaxWidth(),
                primary = stepOneDone && !hasDraft,
                enabled = !busy,
            )
        }
    }
}

@Composable
internal fun DirectScanCard(
    hasDraft: Boolean,
    busy: Boolean,
    onOpenScanner: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    V3GroupedCard(elevated = !hasDraft) {
        Column(
            Modifier.fillMaxWidth().padding(15.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("扫描电脑二维码", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                V3ToneChip(if (hasDraft) "已扫码" else "扫码配对", if (hasDraft) V3Tone.ENDED else V3Tone.RUNNING)
            }
            Text(
                "在电脑端打开 AgentMonitor 点「开启监控」，再进入「手机与连接」→「连接手机（添加设备）」，用手机扫码即可。",
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
            )
            MonitorActionButton(
                if (hasDraft) "重新扫码" else "打开相机扫码",
                onClick = onOpenScanner,
                modifier = Modifier.fillMaxWidth(),
                primary = !hasDraft,
                enabled = !busy,
            )
        }
    }
}

@Composable
internal fun LegacyLanDiscoveryDisclosure(
    expanded: Boolean,
    discovering: Boolean,
    busy: Boolean,
    services: List<LanService>,
    selected: LanService?,
    hasDraft: Boolean,
    reduceMotion: Boolean,
    onToggle: () -> Unit,
    onDiscover: () -> Unit,
    onSelect: (LanService) -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val angle by animateFloatAsState(
        targetValue = if (expanded) 90f else 0f,
        animationSpec = if (reduceMotion) snap() else AgentMotionSprings.disclosureSpec(),
        label = "局域网列表展开",
    )
    V3GroupedCard {
        Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(
                Modifier.fillMaxWidth().springPress(onClick = onToggle),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    selected?.let { "已选局域网电脑 · ${it.name}" } ?: "从局域网列表选择电脑（可选）",
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.labelLarge,
                )
                MonitorChevron(Modifier.graphicsLayer { rotationZ = angle }, color = colors.textSecondary)
            }
            AnimateCollapsible(expanded = selected != null && !hasDraft, reducedMotion = reduceMotion) {
                val chosenName = selected?.name.orEmpty()
                Text(
                    "已指定目标电脑地址（$chosenName），请点击上方「打开相机扫码」核验一次性配对码。",
                    Modifier.fillMaxWidth()
                        .background(colors.runningSoft, SoftGlassShapes.badge)
                        .padding(horizontal = 11.dp, vertical = 8.dp),
                    color = colors.running,
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.Medium,
                )
            }
            AnimateCollapsible(expanded = expanded, reducedMotion = reduceMotion) {
                Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    MonitorActionButton(
                        if (discovering) "正在搜索局域网电脑…" else "刷新局域网电脑列表",
                        onClick = onDiscover,
                        modifier = Modifier.fillMaxWidth(),
                        primary = false,
                        enabled = !discovering && !busy,
                    )
                    services.forEach { computer ->
                        MonitorActionButton(
                            "${computer.name} · ${displayEndpoint(computer.endpoint)}",
                            onClick = { onSelect(computer) },
                            modifier = Modifier.fillMaxWidth(),
                            primary = selected?.deviceId == computer.deviceId,
                            enabled = !busy,
                        )
                    }
                    Text(
                        LAN_MDNS_FIREWALL_TROUBLESHOOT_HINT,
                        color = colors.textTertiary,
                        style = MaterialTheme.typography.labelSmall,
                    )
                }
            }
        }
    }
}

@Composable
internal fun ConfirmPairingCard(
    current: ConnectionProfile?,
    draft: PairingDraft?,
    selected: LanService?,
    needsSystemSelection: Boolean,
    invalidSelection: Boolean,
    canConfirm: Boolean,
    busy: Boolean,
    active: Boolean,
    onConfirm: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    if (draft == null && selected == null) return
    val endpointLabel = when (draft) {
        is PairingDraft.Lan -> if (invalidSelection) draft.hostDisplay else selected?.endpoint?.let(::displayEndpoint)
            ?: draft.hostDisplay
        is PairingDraft.Remote -> draft.hostDisplay
        null -> checkNotNull(selected).endpoint.let(::displayEndpoint)
    }
    val targetName = draft?.label ?: if (draft == null) selected?.name else null
    val targetModeChip = when {
        draft is PairingDraft.Remote -> ConnectionMode.REMOTE.label
        draft is PairingDraft.Lan && draft.hasTailscaleCandidate -> "局域网 / Tailscale"
        else -> ConnectionMode.LAN.label
    }

    V3GroupedCard(elevated = true) {
        Column(
            Modifier.fillMaxWidth().padding(15.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("核对连接目标", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                V3MetaChip(targetModeChip)
            }
            if (current != null) {
                Text(
                    "当前 · ${current.displayName}（${current.mode.label}）",
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            Text(
                "目标 · ${targetName?.let { "$it · " }.orEmpty()}$endpointLabel",
                style = MaterialTheme.typography.bodyMedium.copy(fontFamily = FontFamily.Monospace),
                fontWeight = FontWeight.SemiBold,
            )
            if (invalidSelection) {
                V3ErrorBannerBox("所选电脑与二维码不匹配，请在第 1 步重新选择电脑，或重新扫码。", maxLines = 3)
            }
            if (draft is PairingDraft.Lan && needsSystemSelection && selected == null) {
                LanInfoGuideBox(
                    if (draft.hasTailscaleCandidate) {
                        "配对码已含 Tailscale 跨网地址：若已开启 Tailscale 可直接点「确认连接」；若在同一 Wi-Fi 也可先在上方从局域网选择电脑。"
                    } else {
                        "已识别局域网配对码，请点击上方「从局域网选择电脑」完成系统授权。$LAN_MDNS_FIREWALL_TROUBLESHOOT_HINT"
                    },
                )
            }
            MonitorActionButton(
                when {
                    busy -> "正在验证连接…"
                    active -> "停止当前监控并连接"
                    else -> "确认连接"
                },
                onClick = onConfirm,
                modifier = Modifier.fillMaxWidth(),
                primary = true,
                enabled = canConfirm,
            )
        }
    }
}

@Composable
private fun StepHeaderRow(
    stepLabel: String,
    title: String,
    chipText: String,
    tone: V3Tone,
) {
    val (ink, fill) = v3ToneColors(tone)
    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier.size(22.dp).background(fill, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            Text(stepLabel, color = ink, style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.Bold)
        }
        Text(title, Modifier.weight(1f), style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
        V3ToneChip(chipText, tone)
    }
}

@Composable
internal fun LanInfoGuideBox(text: String, modifier: Modifier = Modifier) {
    val colors = LocalSoftGlassColors.current
    Text(
        text = text,
        modifier = modifier
            .fillMaxWidth()
            .background(colors.runningSoft, SoftGlassShapes.badge)
            .padding(horizontal = 11.dp, vertical = 8.dp),
        color = colors.running,
        style = MaterialTheme.typography.bodySmall,
        fontWeight = FontWeight.Medium,
    )
}
