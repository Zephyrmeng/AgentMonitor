package dev.agentmonitor

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import java.time.Duration
import java.time.Instant
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private const val HOLD_APPROVE_DURATION_MS = 600L
private val SheetTopShape = RoundedCornerShape(topStart = 24.dp, topEnd = 24.dp)
private val OptionChipShape = RoundedCornerShape(10.dp)

internal fun controlRiskTone(risk: ControlRiskLevel?): V3Tone? = when (risk) {
    ControlRiskLevel.HIGH -> V3Tone.FAILED
    ControlRiskLevel.MEDIUM -> V3Tone.ATTENTION
    ControlRiskLevel.LOW -> V3Tone.ENDED
    null -> null
}

@Composable
internal fun ControlActionSheet(
    action: PendingControlAction,
    controlState: ControlState,
    isDirectLan: Boolean,
    submitting: Boolean,
    onSubmit: (kind: ControlKind, answerText: String?, reason: String?) -> Unit,
    onDismiss: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    var countdown by remember(action.actionId, action.expiresAt) { mutableStateOf("剩余 --:--") }
    LaunchedEffect(action.actionId, action.expiresAt) {
        val expires = runCatching { Instant.parse(action.expiresAt) }.getOrNull()
        if (expires == null) {
            countdown = "有效期未知"
            return@LaunchedEffect
        }
        while (true) {
            val remaining = Duration.between(Instant.now(), expires).seconds
            countdown = formatCountdown(remaining)
            if (remaining <= 0L) break
            delay(1_000L)
        }
    }

    val controllable = controlState.isActionControllable(action, isDirectLan)
    val allowed = if (controllable) action.allowedKinds.filter { controlState.deviceScope.allows(it) } else emptyList()
    var detailExpanded by remember(action.actionId, action.createdAt) { mutableStateOf(false) }
    var denyReason by remember(action.actionId, action.createdAt) { mutableStateOf("") }
    var replyText by remember(action.actionId, action.createdAt) { mutableStateOf("") }
    var confirmCancel by remember(action.actionId, action.createdAt) { mutableStateOf(false) }
    val scrimInteraction = remember { MutableInteractionSource() }
    val sheetInteraction = remember { MutableInteractionSource() }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Box(
            Modifier.fillMaxSize()
                .background(Color.Black.copy(alpha = 0.32f))
                .clickable(scrimInteraction, null) { onDismiss() },
            contentAlignment = Alignment.BottomCenter,
        ) {
            Column(
                Modifier.fillMaxWidth()
                    .background(colors.canvasBase, SheetTopShape)
                    .windowInsetsPadding(WindowInsets.navigationBars.union(WindowInsets.ime))
                    .verticalScroll(rememberScrollState())
                    .clickable(sheetInteraction, null) {}
                    .padding(horizontal = 20.dp, vertical = 18.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    V3ToneChip(
                        if (action.actionKind == ControlActionKind.APPROVAL) "待审批" else "待回复",
                        V3Tone.ATTENTION,
                    )
                    action.riskLevel?.let { risk ->
                        V3ToneChip(risk.label, controlRiskTone(risk) ?: V3Tone.MUTED)
                    }
                    Spacer(Modifier.weight(1f))
                    Box(Modifier.springPress { onDismiss() }) {
                        MonitorHeaderCapsule {
                            Text("关闭", color = colors.textSecondary, style = MaterialTheme.typography.labelLarge)
                        }
                    }
                }
                Text(
                    countdown,
                    Modifier.background(colors.textPrimary.copy(alpha = 0.06f), SoftGlassShapes.capsule)
                        .padding(horizontal = 10.dp, vertical = 3.dp),
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.labelMedium.copy(fontFamily = FontFamily.Monospace),
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    action.title,
                    color = colors.textPrimary,
                    style = MaterialTheme.typography.titleLarge,
                    fontWeight = FontWeight.Bold,
                    maxLines = 3,
                    overflow = TextOverflow.Ellipsis,
                )
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    action.projectName?.takeIf { it.isNotBlank() }?.let { V3MetaChip(it) }
                    if (action.source.isNotBlank()) V3MetaChip(action.source)
                    action.toolName?.takeIf { it.isNotBlank() }?.let { V3MetaChip(it) }
                }
                action.summary?.takeIf { it.isNotBlank() }?.let { summary ->
                    Text(summary, color = colors.textSecondary, style = MaterialTheme.typography.bodyMedium)
                }
                action.detail?.takeIf { it.isNotBlank() }?.let { detail ->
                    Text(
                        if (detailExpanded) "收起详情" else "展开详情",
                        Modifier.clickable { detailExpanded = !detailExpanded }.padding(vertical = 4.dp),
                        color = colors.accentPrimary,
                        style = MaterialTheme.typography.labelLarge,
                        fontWeight = FontWeight.SemiBold,
                    )
                    if (detailExpanded) {
                        Text(detail, color = colors.textSecondary, style = MaterialTheme.typography.bodySmall)
                    }
                }
                V3ReadOnlyNotice("电脑本地随时优先处理；手机端操作仅在局域网或 Tailscale 在线直连时生效。")

                if (!controllable || allowed.isEmpty()) {
                    Text(
                        if (!isDirectLan) "当前未处于局域网或 Tailscale 在线直连，仅可查看详情。"
                        else "当前设备权限仅允许查看，请到电脑端处理该操作。",
                        color = colors.textSecondary,
                        style = MaterialTheme.typography.bodySmall,
                    )
                    MonitorActionButton("关闭", onDismiss, Modifier.fillMaxWidth(), primary = false)
                } else {
                    if (ControlKind.APPROVE in allowed) {
                        HoldToApproveButton(
                            actionKey = "${action.actionId}@${action.createdAt}",
                            enabled = !submitting,
                            submitting = submitting,
                            onComplete = { onSubmit(ControlKind.APPROVE, null, null) },
                        )
                    }
                    if (ControlKind.DENY in allowed) {
                        OutlinedTextField(
                            value = denyReason,
                            onValueChange = { denyReason = it.take(512) },
                            modifier = Modifier.fillMaxWidth(),
                            enabled = !submitting,
                            placeholder = { Text("可选：输入拒绝理由") },
                            maxLines = 2,
                            singleLine = false,
                        )
                        MonitorActionButton(
                            "拒绝",
                            { onSubmit(ControlKind.DENY, null, denyReason.trim().takeIf { it.isNotEmpty() }) },
                            Modifier.fillMaxWidth(),
                            primary = false,
                            enabled = !submitting,
                        )
                    }
                    if (ControlKind.REPLY in allowed) {
                        if (action.options.isNotEmpty()) {
                            FlowRow(
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp),
                            ) {
                                for (option in action.options) {
                                    Text(
                                        option,
                                        Modifier.background(colors.textPrimary.copy(alpha = 0.055f), OptionChipShape)
                                            .border(1.dp, colors.dividerSubtle, OptionChipShape)
                                            .clickable(enabled = !submitting) { replyText = option }
                                            .padding(horizontal = 10.dp, vertical = 6.dp),
                                        color = colors.textPrimary,
                                        style = MaterialTheme.typography.labelMedium,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                            }
                        }
                        OutlinedTextField(
                            value = replyText,
                            onValueChange = { replyText = it.take(4096) },
                            modifier = Modifier.fillMaxWidth(),
                            enabled = !submitting,
                            placeholder = { Text("输入回复内容") },
                            maxLines = 4,
                            singleLine = false,
                        )
                        MonitorActionButton(
                            if (submitting) "提交中…" else "发送回复",
                            { onSubmit(ControlKind.REPLY, replyText.trim(), null) },
                            Modifier.fillMaxWidth(),
                            enabled = !submitting && replyText.isNotBlank(),
                        )
                    }
                    if (ControlKind.CANCEL in allowed) {
                        MonitorActionButton(
                            "中止操作",
                            { confirmCancel = true },
                            Modifier.fillMaxWidth(),
                            primary = false,
                            enabled = !submitting,
                        )
                        if (confirmCancel) {
                            AlertDialog(
                                onDismissRequest = { confirmCancel = false },
                                title = { Text("确认中止当前操作？") },
                                text = {
                                    Text("中止请求发送后将通知电脑端取消本次待决步骤，且电脑本地操作仍优先。")
                                },
                                confirmButton = {
                                    TextButton(
                                        onClick = {
                                            confirmCancel = false
                                            onSubmit(ControlKind.CANCEL, null, null)
                                        },
                                    ) { Text("确认中止") }
                                },
                                dismissButton = {
                                    TextButton(onClick = { confirmCancel = false }) { Text("继续保留") }
                                },
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun HoldToApproveButton(
    actionKey: String,
    enabled: Boolean,
    submitting: Boolean,
    onComplete: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val shape = SoftGlassShapes.capsule
    var progress by remember { mutableFloatStateOf(0f) }
    var holding by remember { mutableStateOf(false) }
    var pressToken by remember { mutableStateOf(0) }
    var lastKey by remember { mutableStateOf(actionKey) }
    val currentEnabled by rememberUpdatedState(enabled)
    val currentOnComplete by rememberUpdatedState(onComplete)
    val scope = rememberCoroutineScope()
    val track = colors.textPrimary.copy(alpha = 0.16f)
    LaunchedEffect(actionKey, enabled) {
        if (!enabled || lastKey != actionKey) {
            lastKey = actionKey
            pressToken += 1
            holding = false
            progress = 0f
        }
    }

    Row(
        Modifier.fillMaxWidth()
            .background(if (enabled) colors.runningSoft else colors.staleSoft, shape)
            .border(1.dp, if (enabled) colors.running.copy(alpha = 0.4f) else colors.lowFxBorder, shape)
            .pointerInput(actionKey, enabled) {
                if (enabled) {
                    detectTapGestures(onPress = {
                        val token = pressToken + 1
                        pressToken = token
                        holding = true
                        progress = 0f
                        val startedAtNs = System.nanoTime()
                        val timerJob = scope.launch {
                            while (token == pressToken && currentEnabled) {
                                val elapsedMs = (System.nanoTime() - startedAtNs) / 1_000_000f
                                val next = (elapsedMs / HOLD_APPROVE_DURATION_MS).coerceIn(0f, 1f)
                                progress = next
                                if (next >= 1f) break
                                delay(16L)
                            }
                            if (token == pressToken && currentEnabled && progress >= 1f) {
                                pressToken = token + 1
                                holding = false
                                progress = 0f
                                currentOnComplete()
                            }
                        }
                        try {
                            tryAwaitRelease()
                        } finally {
                            timerJob.cancel()
                            if (token == pressToken) {
                                pressToken = token + 1
                                holding = false
                                progress = 0f
                            }
                        }
                    })
                }
            }
            .padding(horizontal = 16.dp, vertical = 12.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Canvas(Modifier.size(34.dp)) {
            val strokeWidth = 3.dp.toPx()
            val radius = (size.minDimension - strokeWidth) / 2f
            drawCircle(color = track, radius = radius, style = Stroke(width = strokeWidth))
            drawArc(
                color = colors.running,
                startAngle = -90f,
                sweepAngle = progress * 360f,
                useCenter = false,
                style = Stroke(width = strokeWidth, cap = StrokeCap.Round),
            )
        }
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(
                when {
                    submitting -> "提交中…"
                    holding -> "继续按住批准…"
                    else -> "长按 0.6 秒批准"
                },
                color = if (enabled) colors.running else colors.textTertiary,
                style = MaterialTheme.typography.labelLarge,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                if (enabled) "长按以确认批准，防误触" else "当前不可提交",
                color = colors.textSecondary,
                style = MaterialTheme.typography.labelSmall,
            )
        }
    }
}

private fun formatCountdown(seconds: Long): String {
    if (seconds <= 0L) return "已到期"
    val minutes = seconds / 60
    val rest = seconds % 60
    return "剩余 ${minutes.toString().padStart(2, '0')}:${rest.toString().padStart(2, '0')}"
}
