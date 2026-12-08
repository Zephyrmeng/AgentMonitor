package dev.agentmonitor

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.provider.Settings
import androidx.compose.foundation.background
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import top.yukonga.miuix.kmp.basic.Switch

private val HYPER_OS_CHECKS = listOf(
    "在系统应用设置中核对后台活动、自启动与电池策略；为保持后台连接稳定，建议将电池策略设为「无限制」。",
    "允许通知和锁屏显示，核对「$STATUS_CHANNEL_NAME」和「关键提醒」，再把 Agent 状态小组件添加到桌面。",
    "从本页开启监控。Android 15 及以上版本的后台同步额度用完后，可回到本页重新开启。",
)

private val EFFECT_MODE_CHOICES = listOf(EffectMode.SOFT_GLASS, EffectMode.AUTO, EffectMode.LOW_EFFECT)

internal fun settingsConnectionSubtitle(
    connection: TransportState,
    snapshotVersion: Long?,
    diagnostics: LiveUpdateDiagnostics,
): String {
    val access = when {
        !diagnostics.apiSupported -> "Live Updates 不支持"
        diagnostics.canPostPromoted -> "Live Updates 已就绪"
        else -> "Live Updates 未授权"
    }
    return buildList {
        add(connection.label)
        snapshotVersion?.let { add("快照 v$it") }
        add(access)
    }.joinToString(" · ")
}

internal fun settingsRelayHostDisplay(baseUrl: String, config: RelayConfig?): String =
    config?.origin?.host
        ?: RelayConfig.parse(baseUrl, "placeholder")?.origin?.host
        ?: "尚未配置"

@Composable
internal fun SettingsGroupDivider() {
    HorizontalDivider(thickness = 1.dp, color = LocalSoftGlassColors.current.dividerSubtle)
}

@Composable
internal fun SettingsGroupHeading(title: String, question: String? = null) {
    Column(Modifier.padding(start = 4.dp, top = 8.dp, bottom = 2.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(
            title,
            Modifier.semantics { heading() },
            color = LocalSoftGlassColors.current.textSecondary,
            style = MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.Bold,
        )
        if (question != null) {
            Text(question, color = LocalSoftGlassColors.current.textTertiary, style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
internal fun SettingsInfoRow(
    title: String,
    subtitle: String? = null,
    value: String,
    monospaceValue: Boolean = false,
    valueColor: Color = LocalSoftGlassColors.current.textSecondary,
) {
    val colors = LocalSoftGlassColors.current
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp),
        horizontalArrangement = Arrangement.spacedBy(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(title, color = colors.textPrimary, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            if (subtitle != null) {
                Text(subtitle, color = colors.textTertiary, style = MaterialTheme.typography.bodySmall)
            }
        }
        val baseStyle = MaterialTheme.typography.labelLarge
        Text(
            value,
            color = valueColor,
            style = if (monospaceValue) baseStyle.copy(fontFamily = FontFamily.Monospace) else tabularStyle(baseStyle),
            fontWeight = FontWeight.SemiBold,
            textAlign = TextAlign.End,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
internal fun ActiveSampleNotice(onOpenPreview: () -> Unit) {
    V3GroupedCard {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp),
            horizontalArrangement = Arrangement.spacedBy(12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text("样张演练进行中", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                Text(
                    "实时配置仍可查看，可随时切换场景或退出样张。",
                    color = LocalSoftGlassColors.current.textSecondary,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            MonitorActionButton("切换样张", onClick = onOpenPreview, primary = false)
        }
    }
}

@Composable
internal fun AlertSettings(appearance: AppearanceController, turnEnded: OutcomeAlertLevel, taskCompleted: OutcomeAlertLevel) {
    val colors = LocalSoftGlassColors.current
    V3GroupedCard {
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Text("关键事件提醒分级", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            Text(
                "待审批、待答复、明确失败始终走高优先级强提醒渠道。",
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
            )
        }
        SettingsGroupDivider()
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("本轮结束", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
            SegmentedChoiceTrack(
                OutcomeAlertLevel.entries, turnEnded, OutcomeAlertLevel::label,
                appearance::setTurnEndedAlertLevel,
            )
        }
        SettingsGroupDivider()
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("任务完成", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
            SegmentedChoiceTrack(
                OutcomeAlertLevel.entries, taskCompleted, OutcomeAlertLevel::label,
                appearance::setTaskCompletedAlertLevel,
            )
        }
    }
}

@Composable
internal fun StatusDisplaySettings(
    appearance: AppearanceController,
    trigger: LiveUpdateTrigger,
    diagnostics: LiveUpdateDiagnostics,
    widgetShowCounts: Boolean,
    settingsUnavailable: Boolean,
    onOpenPermission: () -> Unit,
) {
    V3GroupedCard {
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("超级岛触发时机", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
            SegmentedChoiceTrack(LiveUpdateTrigger.entries, trigger, LiveUpdateTrigger::label, appearance::setLiveUpdateTrigger)
        }
        SettingsGroupDivider()
        LiveUpdatePermissionSection(
            apiSupported = diagnostics.apiSupported,
            canPostPromoted = diagnostics.canPostPromoted,
            settingsUnavailable = settingsUnavailable,
            onOpenPermission = onOpenPermission,
        )
        SettingsGroupDivider()
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 11.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            WidgetDisplaySettings(widgetShowCounts, appearance)
        }
    }
}

@Composable
internal fun LiveUpdatePermissionSection(
    apiSupported: Boolean,
    canPostPromoted: Boolean,
    settingsUnavailable: Boolean,
    onOpenPermission: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val (accessText, accessColor) = when {
        !apiSupported -> "系统版本不支持" to colors.textTertiary
        canPostPromoted -> "已允许" to colors.ended
        else -> "未开启" to colors.attention
    }
    Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
            Text("系统实时更新权限", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            Text(accessText, color = accessColor, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
        }
        if (apiSupported) {
            NotificationSettingsButton("前往系统「实时动态」权限设置", settingsUnavailable, onOpenPermission)
        }
    }
}

@Composable
internal fun WidgetDisplaySettings(showCounts: Boolean, appearance: AppearanceController) {
    val toggle = if (LocalResolvedEffect.current.reduceMotion) {
        Modifier.toggleable(
            value = showCounts, interactionSource = remember { MutableInteractionSource() },
            indication = null, role = Role.Switch, onValueChange = appearance::setWidgetShowCounts,
        )
    } else {
        Modifier.toggleable(value = showCounts, role = Role.Switch, onValueChange = appearance::setWidgetShowCounts)
    }
    Row(
        Modifier.fillMaxWidth().then(toggle).heightIn(min = 48.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text("桌面小组件 · 概览计数", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            Text(
                "显示运行 / 失败 / 结束概览",
                color = LocalSoftGlassColors.current.textTertiary,
                style = MaterialTheme.typography.bodySmall,
            )
        }
        WidgetCountsSwitch(showCounts)
    }
    Text(
        "桌面小组件统一采用纯白瓷感卡片（深色模式自动切为碳墨实底），省电或低动效模式自动适配。",
        color = LocalSoftGlassColors.current.textTertiary,
        style = MaterialTheme.typography.bodySmall,
    )
}

@Composable
internal fun ControlQuickApprovalSettings(
    enabled: Boolean, controlState: ControlState, isDirectLan: Boolean, onToggle: (Boolean) -> Unit,
) {
    val colors = LocalSoftGlassColors.current; val (status, tone) = when {
        !controlState.controlEnabled -> "电脑端未开启远程控制" to colors.textTertiary
        controlState.deviceScope == ControlScope.READ_ONLY -> "当前为只读权限" to colors.textTertiary
        !isDirectLan -> "等待局域网 / Tailscale 直连" to colors.stale
        else -> "直连控制已就绪" to colors.ended
    }
    V3GroupedCard {
        Row(
            Modifier.fillMaxWidth().toggleable(enabled, role = Role.Switch, onValueChange = onToggle)
                .heightIn(min = 52.dp).padding(horizontal = 15.dp, vertical = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text("通知栏快捷审批", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                Text("默认关闭；仅在局域网/Tailscale 在线直连且屏幕解锁时生效", color = colors.textSecondary, style = MaterialTheme.typography.bodySmall)
            }
            WidgetCountsSwitch(enabled)
        }
        SettingsGroupDivider(); Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text("当前控制权限：$status", color = tone, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
            Text("锁屏自动拦截，执行前实时向电脑核验待决动作；远程中继不开放控制。", color = colors.textTertiary, style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
internal fun MoreStatusDisplaySettings(
    appearance: AppearanceController,
    trigger: LiveUpdateTrigger,
    mode: LiveUpdateTextMode,
    interval: LiveUpdateRotateInterval,
    expanded: Boolean,
    onToggle: () -> Unit,
    settingsUnavailable: Boolean,
    onOpenPermission: () -> Unit,
) {
    val styleMode by appearance.liveUpdateStyleMode.collectAsStateWithLifecycle()
    val rotationSelected = statusRotationSelected(trigger, mode)
    MonitorDisclosure("更多状态显示设置", statusDisplaySummary(trigger, mode, interval, styleMode), expanded, onToggle) {
        Text("展开卡样式", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
        SegmentedChoiceTrack(
            LiveUpdateStyleMode.entries,
            styleMode,
            LiveUpdateStyleMode::label,
            appearance::setLiveUpdateStyleMode,
        )
        Text(
            "数字仪表盘在 Android 17+ 呈现大号指标与系统原生跳秒，低版本自动回退紧凑明细。",
            color = LocalSoftGlassColors.current.textSecondary,
            style = MaterialTheme.typography.bodySmall,
        )
        Text("胶囊文案", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
        SegmentedChoiceTrack(LiveUpdateTextMode.entries, mode, LiveUpdateTextMode::label, appearance::setLiveUpdateTextMode)
        Text(
            if (rotationSelected) "胶囊轮播间隔" else "胶囊轮播间隔（预设）",
            style = MaterialTheme.typography.labelLarge,
            fontWeight = FontWeight.SemiBold,
        )
        SegmentedChoiceTrack(
            LiveUpdateRotateInterval.entries, interval, LiveUpdateRotateInterval::label,
            appearance::setLiveUpdateRotateInterval,
        )
        Text(
            "3 秒 / 5 秒更省电稳定；1 秒高频切换可能受系统节流。",
            color = LocalSoftGlassColors.current.textSecondary,
            style = MaterialTheme.typography.bodySmall,
        )
        HyperOsChecklist()
        NotificationSettingsButton("打开应用通知设置", settingsUnavailable, onOpenPermission)
    }
}

@Composable
private fun HyperOsChecklist() {
    Text("HyperOS 4 后台核对", Modifier.padding(top = 4.dp), style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
    HYPER_OS_CHECKS.forEachIndexed { index, check ->
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(
                "${index + 1}.",
                style = tabularStyle(MaterialTheme.typography.bodyMedium),
                color = LocalSoftGlassColors.current.textSecondary,
            )
            Text(check, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium)
        }
    }
}

@Composable
private fun NotificationSettingsButton(label: String, unavailable: Boolean, onClick: () -> Unit) {
    MonitorActionButton(label, modifier = Modifier.fillMaxWidth(), primary = false, onClick = onClick)
    if (unavailable) Text("系统未提供可打开的通知设置。", style = MaterialTheme.typography.bodySmall)
}

@Composable
internal fun SystemMaterialSettings(
    signals: SystemEffectSignals, expanded: Boolean, onToggle: () -> Unit,
) {
    val effect = LocalResolvedEffect.current
    MonitorDisclosure("系统材质环境参数", "当前：${resolvedEffectSummary(effect)}", expanded, onToggle) {
        val power = if (signals.powerSaveMode) "开启" else "关闭"
        val blur = when (signals.crossWindowBlurEnabled) {
            true -> "开启"
            false -> "关闭"
            null -> "未知"
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            V3MetaChip("Android API ${signals.apiLevel}")
            V3MetaChip("系统省电 $power")
            V3MetaChip("跨窗口模糊 $blur")
            V3MetaChip("系统动画 ×${signals.animatorDurationScale}")
        }
        Text(
            "App 内柔光玻璃采用社区开源库 compose-miuix-ui/miuix 0.9.5-rc04（Apache-2.0），非小米官方 SDK。",
            color = LocalSoftGlassColors.current.textSecondary,
            style = MaterialTheme.typography.bodySmall,
        )
    }
}

@Composable
internal fun WidgetCountsSwitch(checked: Boolean) {
    // Miuix emits Switch semantics even with a null callback. The surrounding row owns the control.
    Box(Modifier.clearAndSetSemantics {}) {
        if (LocalResolvedEffect.current.reduceMotion) {
            val colors = LocalSoftGlassColors.current
            Box(
                Modifier.size(49.dp, 28.dp)
                    .background(if (checked) colors.accentPrimary else colors.textTertiary, CircleShape)
                    .padding(horizontal = 4.dp),
                contentAlignment = if (checked) Alignment.CenterEnd else Alignment.CenterStart,
            ) {
                Box(Modifier.size(20.dp).background(Color.White, CircleShape))
            }
        } else {
            Switch(checked = checked, onCheckedChange = null)
        }
    }
}

@Composable
internal fun DiagnosticsSummary(
    connection: TransportState,
    diagnostics: LiveUpdateDiagnostics,
    onOpenDiagnostics: () -> Unit,
    snapshotVersion: Long? = null,
    embedded: Boolean = false,
) {
    val colors = LocalSoftGlassColors.current
    val statusColor = when (connection) {
        TransportState.CONNECTED -> colors.running
        TransportState.UNSYNCED -> colors.stale
        TransportState.DISCONNECTED -> colors.failed
    }
    val subtitle = settingsConnectionSubtitle(connection, snapshotVersion, diagnostics)
    val rowContent: @Composable () -> Unit = {
        Row(
            Modifier.fillMaxWidth().heightIn(min = 52.dp)
                .springPress(onClick = onOpenDiagnostics)
                .padding(horizontal = if (embedded) 15.dp else 0.dp, vertical = if (embedded) 13.dp else 0.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("连接与实时诊断", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    LinkStatusDot(statusColor)
                    Text(
                        subtitle,
                        color = colors.textSecondary,
                        style = tabularStyle(MaterialTheme.typography.bodySmall),
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
            MonitorChevron()
        }
    }
    if (embedded) rowContent() else MonitorCard(elevated = true, cornerRadius = 20.dp) { rowContent() }
}

internal fun openNotificationSettings(context: Context, promotionIntent: Intent? = null): Boolean {
    if (promotionIntent != null) {
        try {
            context.startActivity(promotionIntent)
            return true
        } catch (_: ActivityNotFoundException) {
            // Some API 36+ systems only expose the general app notifications page.
        }
    }
    val appSettings = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
        .putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
    return try {
        context.startActivity(appSettings)
        true
    } catch (_: ActivityNotFoundException) {
        false
    }
}

@Composable
internal fun AppearanceChoices(
    themeMode: ThemeMode,
    effectMode: EffectMode,
    onThemeMode: (ThemeMode) -> Unit,
    onEffectMode: (EffectMode) -> Unit,
    enabled: Boolean = true,
    effectTitle: String = "材质效果",
    showResolvedSummary: Boolean = true,
) {
    Text("主题", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
    SegmentedChoiceTrack(ThemeMode.entries, themeMode, ThemeMode::label, onThemeMode, enabled = enabled)
    Text(effectTitle, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
    SegmentedChoiceTrack(
        EFFECT_MODE_CHOICES, effectMode,
        { if (it == EffectMode.LOW_EFFECT) "低效果兜底" else it.label }, onEffectMode, enabled = enabled,
    )
    if (showResolvedSummary) {
        Text(
            "当前生效 ${resolvedEffectSummary(LocalResolvedEffect.current)}",
            color = LocalSoftGlassColors.current.textSecondary,
            style = MaterialTheme.typography.bodySmall,
        )
    }
}
