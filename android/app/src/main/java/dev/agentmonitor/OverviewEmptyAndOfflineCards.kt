package dev.agentmonitor

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

private val offlineBannerShape = RoundedCornerShape(10.dp)
private val offlineStripShape = RoundedCornerShape(13.dp)
private val stepRowShape = RoundedCornerShape(12.dp)

@Composable
internal fun DeckOfflineBanner(
    link: LinkHealth,
    snapshot: MonitorSnapshot?,
    onOpenDiagnostics: () -> Unit,
    onRetry: (() -> Unit)? = null,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val fg = if (link == LinkHealth.COLLECTOR_STALE) colors.attention else colors.textPrimary
    val fill = if (link == LinkHealth.COLLECTOR_STALE) colors.attentionSoft else colors.staleSoft
    val label = remember(link, snapshot?.dataAsOf, snapshot?.generatedAt) { offlineBannerLabel(link, snapshot) }
    val actionChipBg = if (tint) colors.textPrimary.copy(alpha = 0.065f) else colors.cardFillLowFx

    Row(
        Modifier.fillMaxWidth()
            .padding(horizontal = 10.dp, vertical = 2.dp)
            .clip(offlineBannerShape)
            .background(fill, offlineBannerShape)
            .then(if (!tint) Modifier.border(0.75.dp, colors.lowFxBorder, offlineBannerShape) else Modifier)
            .padding(start = 10.dp, end = 6.dp, top = 4.dp, bottom = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            label,
            Modifier.weight(1f),
            color = fg,
            fontWeight = FontWeight.SemiBold,
            style = tabularStyle(MaterialTheme.typography.labelSmall).copy(fontSize = 11.sp),
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        if (onRetry != null) {
            Box(
                Modifier.heightIn(min = 40.dp)
                    .choicePressScale(onClick = onRetry)
                    .semantics { contentDescription = "立即重试重连电脑" }
                    .padding(horizontal = 2.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    "立即重试",
                    Modifier.background(actionChipBg, SoftGlassShapes.capsule)
                        .padding(horizontal = 8.dp, vertical = 4.dp),
                    color = colors.accentPrimary,
                    fontWeight = FontWeight.Bold,
                    style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
                    maxLines = 1,
                    softWrap = false,
                )
            }
        }
        Box(
            Modifier.heightIn(min = 40.dp)
                .choicePressScale(onClick = onOpenDiagnostics)
                .semantics { contentDescription = "打开连接与实时诊断" }
                .padding(horizontal = 4.dp),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                "诊断 →",
                color = colors.accentPrimary,
                fontWeight = FontWeight.Bold,
                style = MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp),
                maxLines = 1,
                softWrap = false,
            )
        }
    }
}

@Composable
internal fun DeckAttentionStrip(queue: AttentionQueue, onOpenAttention: () -> Unit) {
    val text = remember(queue) { attentionStripText(queue) } ?: return
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val foreground = if (queue.hasFailure) colors.failed else colors.attention
    val background = if (queue.hasFailure) colors.failedSoft else colors.attentionSoft
    Row(
        Modifier.fillMaxWidth()
            .clip(offlineStripShape)
            .background(background, offlineStripShape)
            .border(1.dp, if (tint) foreground.copy(alpha = 0.28f) else foreground, offlineStripShape)
            .choicePressScale(onClick = onOpenAttention)
            .heightIn(min = 48.dp)
            .padding(horizontal = 12.dp, vertical = 9.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text,
            Modifier.weight(1f),
            color = foreground,
            style = tabularStyle(MaterialTheme.typography.labelMedium),
            fontWeight = FontWeight.SemiBold,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
        Text(
            "查看 →",
            color = foreground,
            style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
        )
    }
}

@Composable
internal fun OverviewFilterEmptyCard(
    message: String,
    canResetFilter: Boolean,
    onResetFilter: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    MonitorCard(
        cornerRadius = 22.dp,
        insideMargin = PaddingValues(horizontal = 18.dp, vertical = 22.dp),
    ) {
        Column(
            Modifier.fillMaxWidth(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                if (canResetFilter) "✓" else "○",
                color = if (canResetFilter) colors.ended else colors.textTertiary,
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
            )
            Text(
                message,
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodyMedium,
                textAlign = TextAlign.Center,
            )
            if (canResetFilter) {
                MonitorActionButton(
                    label = "显示全部会话",
                    onClick = onResetFilter,
                    modifier = Modifier.padding(top = 2.dp),
                    primary = false,
                )
            }
        }
    }
}

@Composable
internal fun OverviewLiveUpdateNoticeStrip(
    kind: LiveUpdateNoticeKind,
    onOpenPermission: () -> Unit,
    onRestore: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val (message, actionLabel, action) = when (kind) {
        LiveUpdateNoticeKind.PERMISSION_REQUIRED -> Triple(
            "未开启系统实时更新权限，锁屏与状态栏胶囊暂未显示。",
            "开启实时通知权限",
            onOpenPermission,
        )
        LiveUpdateNoticeKind.DISMISSED_SESSION -> Triple(
            "实时状态胶囊已在本次会话中收起。",
            "恢复实时胶囊",
            onRestore,
        )
    }
    V3GroupedCard {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                message,
                Modifier.weight(1f),
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
            )
            MonitorActionButton(
                label = actionLabel,
                onClick = action,
                primary = false,
            )
        }
    }
}

@Composable
internal fun OverviewConnectionCard(
    profile: ConnectionProfile?,
    status: ConnectionStatus,
    snapshot: MonitorSnapshot?,
    active: Boolean,
    canSwitchToRemote: Boolean,
    switchingRemote: Boolean,
    switchError: String?,
    onConnect: () -> Unit,
    onRetry: () -> Unit,
    onOpenDiagnostics: () -> Unit,
    onSwitchRemote: () -> Unit,
    onConfigureRemote: () -> Unit,
    onLoadSample: () -> Unit,
) {
    if (profile == null) {
        OverviewColdStartOnboardingCard(
            awaitingAuthorization = status.phase == ConnectionPhase.AWAITING_AUTHORIZATION,
            phaseLabel = status.phase.label,
            onConnect = onConnect,
            onLoadSample = onLoadSample,
        )
        return
    }
    if (status.phase == ConnectionPhase.CONNECTED) return

    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val requiresPairing = status.phase.requiresPairingAction
    val troubleshootHints = remember(profile, status.phase) {
        buildDisconnectTroubleshootingHints(profile, status.phase)
    }
    val modeHeaderLabel = if (profile.hasTailscaleCandidate) "局域网 / Tailscale" else profile.mode.label
    MonitorSection("${profile.displayName} · $modeHeaderLabel") {
        Text(status.phase.label, color = colors.textPrimary, fontWeight = FontWeight.SemiBold)
        Text(
            listOfNotNull("数据已过期".takeIf { status.stale }, status.snapshotAlignedUpdateLabel(snapshot)).joinToString(" · "),
            color = colors.textSecondary,
            style = tabularStyle(MaterialTheme.typography.bodySmall),
        )
        if (troubleshootHints.isNotEmpty()) {
            Column(
                Modifier.fillMaxWidth()
                    .clip(stepRowShape)
                    .background(if (tint) colors.textPrimary.copy(alpha = 0.036f) else colors.staleSoft, stepRowShape)
                    .padding(horizontal = 11.dp, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                for (hint in troubleshootHints) {
                    Text(
                        "• $hint",
                        color = colors.textSecondary,
                        style = MaterialTheme.typography.bodySmall.copy(fontSize = 11.5.sp),
                    )
                }
            }
        }
        if (canSwitchToRemote) {
            MonitorActionButton(
                if (switchingRemote) "正在切换…" else "切换到远程中继",
                onSwitchRemote,
                Modifier.fillMaxWidth(),
                enabled = !switchingRemote,
            )
            if (status.phase == ConnectionPhase.AWAITING_AUTHORIZATION) {
                MonitorActionButton(
                    "重新选择电脑", onConnect, Modifier.fillMaxWidth(),
                    primary = false, enabled = !switchingRemote,
                )
            }
        } else {
            when (status.phase) {
                ConnectionPhase.LEFT_LAN_NO_REMOTE ->
                    MonitorActionButton("配置远程中继", onConfigureRemote, Modifier.fillMaxWidth())
                ConnectionPhase.AWAITING_AUTHORIZATION ->
                    MonitorActionButton("重新选择电脑", onConnect, Modifier.fillMaxWidth())
                ConnectionPhase.IDENTITY_CHANGED, ConnectionPhase.CREDENTIAL_REVOKED ->
                    MonitorActionButton("重新配对", onConnect, Modifier.fillMaxWidth())
                else -> Unit
            }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (!requiresPairing) {
                val retryLabel = if (!active && status.phase == ConnectionPhase.STOPPED_TIMEOUT) "恢复并重试" else "立即重试"
                MonitorActionButton(
                    retryLabel,
                    onClick = onRetry,
                    modifier = Modifier.weight(1f),
                    primary = !canSwitchToRemote && status.phase != ConnectionPhase.LEFT_LAN_NO_REMOTE,
                    enabled = !switchingRemote,
                )
            }
            MonitorActionButton(
                "诊断 →",
                onClick = onOpenDiagnostics,
                modifier = Modifier.weight(1f),
                primary = false,
                enabled = !switchingRemote,
            )
        }
        switchError?.let { V3ErrorBannerBox(it, maxLines = 3) }
    }
}

@Composable
private fun OverviewColdStartOnboardingCard(
    awaitingAuthorization: Boolean,
    phaseLabel: String,
    onConnect: () -> Unit,
    onLoadSample: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val stepFill = if (tint) colors.textPrimary.copy(alpha = 0.038f) else colors.staleSoft
    MonitorCard(
        elevated = true,
        cornerRadius = 22.dp,
        insideMargin = PaddingValues(horizontal = 16.dp, vertical = 16.dp),
    ) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(11.dp)) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "连接你的电脑",
                    color = colors.textPrimary,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                )
                Row(
                    Modifier.background(colors.endedSoft, SoftGlassShapes.capsule)
                        .padding(horizontal = 8.dp, vertical = 3.dp),
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    V3LockIcon(colors.ended, size = 11.dp)
                    Text(
                        "V1 严格只读",
                        color = colors.ended,
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
            }
            Text(
                "实时同步电脑上 Antigravity、Codex、Claude Code 等多 Agent 任务进展、待审批阻塞与配额余量；手机端不开放任何远程执行通路，电脑会话安全可控。",
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
            )
            Column(
                Modifier.fillMaxWidth()
                    .clip(stepRowShape)
                    .background(stepFill, stepRowShape)
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                ColdStartStepLine(
                    step = "1",
                    title = "在电脑打开 AgentMonitor",
                    detail = "开启监控后，进入「手机与连接」生成一次性配对二维码。",
                )
                ColdStartStepLine(
                    step = "2",
                    title = "手机扫码完成配对",
                    detail = "点下方「连接电脑」扫码即可接入（支持同局域网直连或远程中继）。",
                )
            }
            if (awaitingAuthorization) {
                Text(
                    phaseLabel,
                    Modifier.fillMaxWidth()
                        .background(colors.runningSoft, SoftGlassShapes.badge)
                        .padding(horizontal = 10.dp, vertical = 7.dp),
                    color = colors.running,
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.Medium,
                )
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                MonitorActionButton("连接电脑", onConnect, Modifier.weight(1f))
                MonitorActionButton("体验演示", onLoadSample, Modifier.weight(1f), primary = false)
            }
        }
    }
}

@Composable
private fun ColdStartStepLine(step: String, title: String, detail: String) {
    val colors = LocalSoftGlassColors.current
    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.spacedBy(9.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Box(
            Modifier.padding(top = 1.dp).size(20.dp).background(colors.runningSoft, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            Text(
                step,
                color = colors.running,
                style = tabularStyle(MaterialTheme.typography.labelSmall),
                fontWeight = FontWeight.Bold,
            )
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
            Text(
                title,
                color = colors.textPrimary,
                style = MaterialTheme.typography.labelLarge,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                detail,
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall.copy(fontSize = 11.5.sp),
            )
        }
    }
}
