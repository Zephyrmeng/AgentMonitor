package dev.agentmonitor

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.ime
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private val FeedbackShape = RoundedCornerShape(14.dp)
private const val FEEDBACK_VISIBLE_MS = 3_000L

internal fun resolveActivityEffect(
    effectMode: EffectMode,
    signals: SystemEffectSignals,
    shaderSupported: Boolean,
): ResolvedEffect {
    val requested = resolveEffect(effectMode, signals)
    return when {
        !requested.useBackdropBlur -> requested
        signals.powerSaveMode -> ResolvedEffect(false, false, true, "系统省电模式已开启")
        !shaderSupported -> ResolvedEffect(false, false, requested.reduceMotion, "着色器不可用")
        else -> requested
    }
}

internal fun resolveMonitorPage(path: List<DetailVisit>, diagnosticsOpen: Boolean, tabName: String): MonitorPage =
    when {
        path.isNotEmpty() -> MonitorPage.Detail(path.last(), path.size)
        diagnosticsOpen -> MonitorPage.Diagnostics
        else -> MonitorPage.Primary(Tab.entries.firstOrNull { it.name == tabName } ?: Tab.OVERVIEW)
    }

internal fun resolveDarkTheme(mode: ThemeMode, systemDark: Boolean): Boolean = when (mode) {
    ThemeMode.SYSTEM -> systemDark
    ThemeMode.LIGHT -> false
    ThemeMode.DARK -> true
}

@Composable
internal fun PendingControlActionCard(
    action: PendingControlAction,
    controllable: Boolean,
    submitting: Boolean,
    onOpen: (PendingControlAction) -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = LocalSoftGlassColors.current
    MonitorCard(modifier = modifier) {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Row(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    V3ToneChip(
                        if (action.actionKind == ControlActionKind.APPROVAL) "待审批" else "待回复",
                        V3Tone.ATTENTION,
                    )
                    action.riskLevel?.let { risk ->
                        V3ToneChip(risk.label, controlRiskTone(risk) ?: V3Tone.MUTED)
                    }
                }
                Text(
                    action.title,
                    color = colors.textPrimary,
                    style = MaterialTheme.typography.titleSmall,
                    fontWeight = FontWeight.Bold,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    action.toolName?.takeIf { it.isNotBlank() }?.let { V3MetaChip(it) }
                    if (action.source.isNotBlank()) V3MetaChip(action.source)
                    action.projectName?.takeIf { it.isNotBlank() }?.let { V3MetaChip(it) }
                }
                action.summary?.takeIf { it.isNotBlank() }?.let { summary ->
                    Text(
                        summary,
                        color = colors.textSecondary,
                        style = MaterialTheme.typography.bodySmall,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            MonitorActionButton(
                if (submitting) "提交中…" else if (controllable) "去处理" else "查看详情",
                { onOpen(action) },
                primary = controllable,
                enabled = !submitting,
            )
        }
    }
}

internal fun shouldDismissControlSheetAfterSubmit(
    result: ControlSubmitResult,
    submittedGeneration: Long,
    currentGeneration: Long,
    submittedActionId: String,
    submittedCreatedAt: String,
    currentSelectedActionId: String?,
    currentPendingActions: List<PendingControlAction>,
): Boolean {
    val terminal = result is ControlSubmitResult.Applied ||
        result is ControlSubmitResult.AlreadyResolved ||
        result is ControlSubmitResult.Expired
    if (!terminal || submittedGeneration != currentGeneration) return false
    if (currentSelectedActionId != submittedActionId) return false
    val currentSelected = currentPendingActions.firstOrNull { it.actionId == currentSelectedActionId }
    return currentSelected == null || currentSelected.createdAt == submittedCreatedAt
}

@Composable
internal fun ControlSheetHost(
    control: ControlRuntimeCoordinator,
    selectedActionId: String?,
    isDirectLan: Boolean,
    onDismissSheet: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val colors = LocalSoftGlassColors.current
    val controlState by control.state.collectAsState()
    val inFlight by control.inFlightActionIds.collectAsState()
    val feedback by control.feedback.collectAsState()
    val scope = rememberCoroutineScope()
    val latestSelectedId by rememberUpdatedState(selectedActionId)
    val latestDismiss by rememberUpdatedState(onDismissSheet)
    val selected = selectedActionId?.let { id -> controlState.pendingActions.firstOrNull { it.actionId == id } }

    LaunchedEffect(selectedActionId, controlState.pendingActions) {
        if (selectedActionId != null && controlState.pendingActions.none { it.actionId == selectedActionId }) {
            onDismissSheet()
        }
    }
    LaunchedEffect(feedback?.id) {
        val current = feedback ?: return@LaunchedEffect
        delay(FEEDBACK_VISIBLE_MS)
        if (control.feedback.value?.id == current.id) control.clearFeedback()
    }

    Box(modifier = modifier) {
        selected?.let { action ->
            ControlActionSheet(
                action = action,
                controlState = controlState,
                isDirectLan = isDirectLan,
                submitting = action.actionId in inFlight,
                onSubmit = { kind, answerText, reason ->
                    val submittedGeneration = control.currentConnectionGeneration()
                    val submittedActionId = action.actionId
                    val submittedCreatedAt = action.createdAt
                    scope.launch {
                        val result = control.submitAction(action, kind, answerText, reason)
                        if (shouldDismissControlSheetAfterSubmit(
                                result = result,
                                submittedGeneration = submittedGeneration,
                                currentGeneration = control.currentConnectionGeneration(),
                                submittedActionId = submittedActionId,
                                submittedCreatedAt = submittedCreatedAt,
                                currentSelectedActionId = latestSelectedId,
                                currentPendingActions = control.state.value.pendingActions,
                            )
                        ) {
                            latestDismiss()
                        }
                    }
                },
                onDismiss = onDismissSheet,
            )
        }
        feedback?.let { item ->
            Row(
                Modifier.align(Alignment.BottomCenter)
                    .fillMaxWidth()
                    .windowInsetsPadding(WindowInsets.navigationBars.union(WindowInsets.ime))
                    .padding(horizontal = 16.dp, vertical = 12.dp)
                    .background(
                        if (item.isError) colors.failedSoft else colors.cardElevatedFill,
                        FeedbackShape,
                    )
                    .border(
                        1.dp,
                        if (item.isError) colors.failed.copy(alpha = 0.3f) else colors.cardBorder,
                        FeedbackShape,
                    )
                    .clickable { control.clearFeedback() }
                    .padding(horizontal = 14.dp, vertical = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    item.message,
                    Modifier.weight(1f),
                    color = if (item.isError) colors.failed else colors.textPrimary,
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.SemiBold,
                )
                Text("关闭", color = colors.textSecondary, style = MaterialTheme.typography.labelMedium)
            }
        }
    }
}
