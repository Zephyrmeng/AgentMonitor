package dev.agentmonitor

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibilityScope
import androidx.compose.animation.core.snap
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.paneTitle
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import kotlinx.coroutines.launch
import top.yukonga.miuix.kmp.blur.LayerBackdrop

internal fun previewBlocksBackground(showPreview: Boolean, currentlyVisible: Boolean, isIdle: Boolean) =
    showPreview || currentlyVisible || !isIdle

internal enum class PreviewPanelMode {
    LIVE, SAMPLE;

    fun forCurrentSample(sampleActive: Boolean): PreviewPanelMode? =
        takeIf { it == forSample(sampleActive) }

    companion object {
        fun forSample(sampleActive: Boolean) = if (sampleActive) SAMPLE else LIVE
    }
}

@Composable
internal fun AnimatedVisibilityScope.PreviewOverlay(
    backdrop: LayerBackdrop?,
    dark: Boolean,
    themeMode: ThemeMode,
    effectMode: EffectMode,
    scenario: SampleScenario,
    active: Boolean,
    interactive: Boolean,
    onThemeMode: (ThemeMode) -> Unit,
    onEffectMode: (EffectMode) -> Unit,
    onSampleScenario: (SampleScenario) -> Unit,
    onRefreshWidget: suspend () -> Boolean,
    onSendSampleStatus: (Boolean) -> Boolean,
    onCancelSampleStatus: () -> Unit,
    diagnostics: LiveUpdateDiagnostics,
    onClose: () -> Unit,
) {
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val fadeEnter = fadeIn(if (reduceMotion) snap() else AgentMotionSprings.glide())
    val fadeExit = fadeOut(if (reduceMotion) snap() else AgentMotionSprings.glide())
    Box(Modifier.fillMaxSize().semantics { paneTitle = "样张与预览" }) {
        Box(
            Modifier.matchParentSize().animateEnterExit(enter = fadeEnter, exit = fadeExit).background(Color.Black.copy(alpha = .32f))
                .clickable(interactionSource = null, indication = null, onClickLabel = "收起样张与预览",
                    role = Role.Button, enabled = interactive, onClick = { if (interactive) onClose() }),
        )
        BoxWithConstraints(Modifier.fillMaxSize().safeDrawingPadding()) {
            val horizontal = SoftGlassSpacing.screenHorizontal
            val panelHeight = maxHeight - minOf(88.dp, maxHeight * .5f)
            FloatingGlassPanel(
                backdrop, dark, 24.dp,
                modifier = Modifier.align(Alignment.TopCenter)
                    .padding(start = horizontal, end = horizontal, top = minOf(56.dp, maxHeight * .08f))
                    .fillMaxWidth().heightIn(max = panelHeight)
                    .animateEnterExit(
                        enter = scaleIn(if (reduceMotion) snap() else AgentMotionSprings.flow(), initialScale = .96f) + fadeEnter,
                        exit = scaleOut(if (reduceMotion) snap() else AgentMotionSprings.glide(), targetScale = .96f) + fadeExit,
                    )
                    .pointerInput(Unit) {
                        // Blank space inside the panel belongs to the panel, not the scrim.
                        awaitPointerEventScope { while (true) awaitPointerEvent() }
                    },
            ) {
                SamplePanel(
                    themeMode, effectMode, scenario, active, interactive,
                    onThemeMode, onEffectMode, onSampleScenario, onRefreshWidget,
                    onSendSampleStatus, onCancelSampleStatus, diagnostics, onClose,
                )
            }
        }
    }
}

@Composable
private fun PreviewDiagnosticsCaption(diagnostics: LiveUpdateDiagnostics) {
    val promotion = when {
        !diagnostics.apiSupported -> "系统不支持实时更新"
        !diagnostics.canPostPromoted -> "系统实时更新权限未开启"
        diagnostics.activePromotedFlag -> "系统已晋升"
        diagnostics.requestedPromotion -> "已请求晋升，尚未观察到系统标记"
        else -> "尚未请求晋升"
    }
    Text("胶囊短文本 ${diagnostics.chipText ?: "—"} · $promotion", style = MaterialTheme.typography.bodySmall)
}

@Composable
private fun SamplePanel(
    themeMode: ThemeMode,
    effectMode: EffectMode,
    scenario: SampleScenario,
    active: Boolean,
    interactive: Boolean,
    onThemeMode: (ThemeMode) -> Unit,
    onEffectMode: (EffectMode) -> Unit,
    onSampleScenario: (SampleScenario) -> Unit,
    onRefreshWidget: suspend () -> Boolean,
    onSendSampleStatus: (Boolean) -> Boolean,
    onCancelSampleStatus: () -> Unit,
    diagnostics: LiveUpdateDiagnostics,
    onClose: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var feedback by remember(scenario) { mutableStateOf("") }
    var refreshing by remember(scenario) { mutableStateOf(false) }
    var requestedOngoing by rememberSaveable(scenario) { mutableStateOf<Boolean?>(null) }
    fun publishPreview(ongoing: Boolean) {
        if (!interactive) return
        feedback = if (onSendSampleStatus(ongoing)) "预览通知已提交给系统。"
        else "预览通知未发出，请检查系统通知与「$STATUS_CHANNEL_NAME」类别。"
    }
    val requestPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val ongoing = requestedOngoing
        requestedOngoing = null
        if (!interactive) return@rememberLauncherForActivityResult
        if (ongoing != null) {
            if (granted) publishPreview(ongoing) else feedback = "系统通知权限未开启。"
        }
    }
    fun requestPreview(ongoing: Boolean) {
        if (!interactive) return
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) ==
            PackageManager.PERMISSION_GRANTED
        ) publishPreview(ongoing) else {
            requestedOngoing = ongoing
            requestPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp)) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text("样张与预览", Modifier.weight(1f), style = MaterialTheme.typography.titleMedium)
            TextButton(enabled = interactive, onClick = {
                if (!interactive) return@TextButton
                onClose()
            }) { Text("收起") }
        }
        Column(
            Modifier.fillMaxWidth().weight(1f, fill = false).padding(bottom = 12.dp).verticalScroll(rememberScrollState(), enabled = interactive),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            AppearanceChoices(themeMode, effectMode, { if (interactive) onThemeMode(it) },
                { if (interactive) onEffectMode(it) }, enabled = interactive)
            Text("数据场景", style = MaterialTheme.typography.labelLarge)
            ChoiceStrip(
                SampleScenario.entries, scenario, SampleScenario::shortLabel,
                enabled = { interactive && (it == SampleScenario.NONE || !active) },
                onSelect = { if (interactive) onSampleScenario(it) },
            )
            if (active) Text("停止监控后可加载脱敏样张。", style = MaterialTheme.typography.bodySmall)
            if (scenario != SampleScenario.NONE) {
                Text("样张中的外观调整仅在本次演练生效，退出后恢复实时偏好。", style = MaterialTheme.typography.bodySmall)
                Column(Modifier.fillMaxWidth()) {
                    OutlinedButton(
                        modifier = Modifier.fillMaxWidth(),
                        enabled = interactive && !refreshing,
                        onClick = {
                            if (!interactive) return@OutlinedButton
                            refreshing = true
                            scope.launch {
                                try {
                                    feedback = if (onRefreshWidget()) "已请求同步桌面上的小组件。"
                                    else "小组件未同步，请确认已添加到桌面。"
                                } finally {
                                    refreshing = false
                                }
                            }
                        },
                    ) { Text("同步桌面小组件") }
                    OutlinedButton(enabled = interactive, onClick = {
                        if (!interactive) return@OutlinedButton
                        requestPreview(true)
                    }, modifier = Modifier.fillMaxWidth()) {
                        Text("发常驻锁屏+胶囊预览")
                    }
                    OutlinedButton(enabled = interactive, onClick = {
                        if (!interactive) return@OutlinedButton
                        requestPreview(false)
                    }, modifier = Modifier.fillMaxWidth()) {
                        Text("发普通通知预览")
                    }
                    TextButton(enabled = interactive, onClick = {
                        if (!interactive) return@TextButton
                        onCancelSampleStatus()
                        feedback = "已清除预览通知。"
                    }) { Text("清除预览通知") }
                }
                PreviewDiagnosticsCaption(diagnostics)
                if (feedback.isNotEmpty()) {
                    Text(feedback, Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                        style = MaterialTheme.typography.bodySmall)
                }
            }
        }
    }
}

@Composable
private fun <T> ChoiceStrip(
    choices: List<T>,
    selected: T,
    label: (T) -> String,
    enabled: (T) -> Boolean = { true },
    onSelect: (T) -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    SharedCapsuleTrack(choices, selected, label, onSelect,
        trackColor = colors.textPrimary.copy(alpha = .065f),
        twoColumns = choices.size == 4, enabled = enabled)
}
