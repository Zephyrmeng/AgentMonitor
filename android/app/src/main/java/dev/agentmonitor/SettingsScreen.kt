package dev.agentmonitor

import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import java.io.IOException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

@Stable
internal class SettingsDraftState {
    var baseUrl by mutableStateOf("")
    var token by mutableStateOf("")
    var pairingInput by mutableStateOf("")
    var pairingExpanded by mutableStateOf(false)
    var pendingPairing by mutableStateOf<PairingDraft.Remote?>(null)
    var remoteExpanded by mutableStateOf(false)
    var pairingError by mutableStateOf<String?>(null)
    var initialized = false
        private set

    fun initialize(config: () -> RelayConfig?) {
        if (!initialized) reset(config())
    }

    fun reset(config: RelayConfig?) {
        baseUrl = config?.origin?.toString().orEmpty()
        token = config?.viewerToken.orEmpty()
        pendingPairing = null
        pairingError = null
        initialized = true
    }

    fun updateBaseUrl(value: String) {
        baseUrl = value
        if (pendingPairing?.config?.origin?.toString() != value) pendingPairing = null
    }

    fun updateToken(value: String) {
        token = value
        if (pendingPairing?.config?.viewerToken != value) pendingPairing = null
    }

    fun stagePairingUri(rawUri: String, savedConfig: () -> RelayConfig?): PairingParseResult {
        initialize(savedConfig)
        return when (val parsed = PairingUriParser.parse(rawUri)) {
            is PairingParseResult.Success -> {
                val remote = parsed.draft as? PairingDraft.Remote
                if (remote != null) {
                    baseUrl = remote.config.origin.toString()
                    token = remote.config.viewerToken
                }
                pendingPairing = remote
                pairingError = null
                pairingInput = ""
                pairingExpanded = false
                parsed
            }
            is PairingParseResult.Failure -> {
                pendingPairing = null
                pairingError = parsed.reason
                pairingInput = rawUri.trim()
                pairingExpanded = true
                parsed
            }
        }
    }
}

@Composable
internal fun SettingsScreen(
    runtime: MonitorRuntime,
    draft: SettingsDraftState,
    active: Boolean,
    contentPadding: PaddingValues,
    sampleActive: Boolean,
    signals: SystemEffectSignals,
    settingsActive: Boolean,
    previewBlocked: Boolean,
    onRemoteConnected: () -> Unit,
    onConnect: () -> Unit,
    onStart: () -> Unit,
    onStop: () -> Unit,
    onOpenDiagnostics: () -> Unit,
    onOpenPreview: () -> Unit,
    onScrollCompactChange: (Boolean) -> Unit = {},
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val appearance = runtime.appearance
    val profiles by runtime.profiles.collectAsStateWithLifecycle()
    val phase by runtime.phase.collectAsStateWithLifecycle()
    val controlState by runtime.control.state.collectAsStateWithLifecycle()
    val quickApproval by runtime.control.quickApprovalEnabled.collectAsStateWithLifecycle()
    val activeDirectRoute by runtime.directRoutes.activeRoute.collectAsStateWithLifecycle()
    val activeControlEndpoint by runtime.control.activeDirectEndpoint.collectAsStateWithLifecycle()
    var connectionTestResult by remember(runtime) { mutableStateOf("") }
    var testingConnection by remember(runtime) { mutableStateOf(false) }
    var savingRemote by remember(runtime) { mutableStateOf(false) }
    LaunchedEffect(runtime, draft, profiles.activeProfileId, profiles.active?.credentialRef, profiles.profiles.size) {
        if (draft.pendingPairing == null && !savingRemote) {
            val saved = withContext(Dispatchers.IO) { runtime.config() }
            if (draft.pendingPairing == null && !savingRemote) draft.reset(saved)
        }
    }
    var promotionSettingsUnavailable by remember { mutableStateOf(false) }
    var notificationSettingsUnavailable by remember { mutableStateOf(false) }
    var moreStatusExpanded by rememberSaveable { mutableStateOf(false) }
    var materialExpanded by rememberSaveable { mutableStateOf(false) }
    val listState = rememberLazyListState()
    ReportScrollCompact(listState, active = settingsActive && !previewBlocked, onScrollCompactChange = onScrollCompactChange)
    LazyColumn(
        Modifier.fillMaxSize().statusBarScrollScrim(listState),
        state = listState,
        contentPadding = contentPadding,
        verticalArrangement = Arrangement.spacedBy(SoftGlassSpacing.itemGap),
    ) {
        item("heading", contentType = "page-heading") {
            MonitorPageHeading("设置") { V3MetaChip("V1 只读") }
        }
        if (sampleActive) item("sample-active", contentType = "sample-notice") { ActiveSampleNotice(onOpenPreview) }
        item("connection-heading", contentType = "group-heading") { SettingsGroupHeading("电脑连接") }
        item("profiles", contentType = "connection-profiles") {
            ConnectionSettings(runtime, profiles, phase, active, onConnect, onStart, onStop)
        }
        item("advanced") {
            MonitorSection("进阶") {
                MonitorActionButton(if (draft.remoteExpanded) "收起远程中继" else "远程中继",
                    { draft.remoteExpanded = !draft.remoteExpanded }, Modifier.fillMaxWidth(), primary = false)
                MonitorActionButton("查看诊断", onOpenDiagnostics, Modifier.fillMaxWidth(), primary = false)
            }
        }
        if (draft.remoteExpanded) item("monitor", contentType = "monitor-form") {
            SettingsRelayConnectionCard(
                draft = draft,
                active = active,
                testing = testingConnection,
                saving = savingRemote,
                result = connectionTestResult,
                onResultChange = { connectionTestResult = it },
                onDiscardDraft = {
                    connectionTestResult = ""
                    scope.launch {
                        draft.reset(withContext(Dispatchers.IO) { runtime.config() })
                    }
                },
                onTestConnection = { typed ->
                    testingConnection = true
                    connectionTestResult = "正在读取快照"
                    scope.launch {
                        try {
                            val snapshot = RelayStreamClient.fetchSnapshot(typed)
                            connectionTestResult = "连接通过 · 快照版本 ${snapshot.snapshotVersion}"
                        } catch (_: IOException) {
                            connectionTestResult = "无法读取快照，请检查地址、TLS 或只读 Token。"
                        } catch (_: IllegalArgumentException) {
                            connectionTestResult = "中继响应不符合 V1 快照格式。"
                        } finally {
                            testingConnection = false
                        }
                    }
                },
                onSaveRemote = { typed, label ->
                    savingRemote = true
                    connectionTestResult = ""
                    scope.launch {
                        try {
                            if (runtime.appearance.active.value) onStop()
                            val stopped = withTimeoutOrNull(5_000L) { runtime.appearance.active.first { !it }; true } == true
                            val savedConfig = if (stopped) {
                                withContext(Dispatchers.IO) {
                                    if (runtime.configure(typed, label)) runtime.config() else null
                                }
                            } else null
                            if (savedConfig != null) {
                                draft.reset(savedConfig)
                                draft.remoteExpanded = false
                                onRemoteConnected()
                            } else {
                                connectionTestResult = "未能保存并切换远程中继，请稍后重试。"
                            }
                        } finally {
                            savingRemote = false
                        }
                    }
                },
            )
        }
        item("alerts-heading", contentType = "group-heading") { SettingsGroupHeading("提醒分级", "哪些事情需要提醒我？") }
        item("alerts", contentType = "alert-settings") { SettingsAlertSection(appearance) }
        item("quota-low-alert", contentType = "quota-low-alert") { SettingsQuotaLowAlertCard(appearance) }
        item("control-heading", contentType = "group-heading") {
            SettingsGroupHeading("远程轻量控制", "通知栏快捷审批与直连控制权限")
        }
        item("control-quick-approval", contentType = "control-quick-approval") {
            ControlQuickApprovalSettings(
                enabled = quickApproval,
                controlState = controlState,
                isDirectLan = !sampleActive && activeDirectRoute != null && activeControlEndpoint != null,
                onToggle = runtime.control::setQuickApprovalEnabled,
            )
        }
        item("status-heading", contentType = "group-heading") { SettingsGroupHeading("状态显示", "锁屏持续卡、超级岛与桌面小组件") }
        item("live-preview", contentType = "live-preview") {
            V3GroupedCard {
                Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("实时胶囊预览", style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                    SettingsLiveUpdatePreviewSlot(runtime, signals, settingsActive && !previewBlocked)
                    Text(
                        "App 内动效示意；顶部系统状态栏转场以 HyperOS 实际表现为准。",
                        color = LocalSoftGlassColors.current.textSecondary, style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
        }
        item("status-controls", contentType = "status-controls") {
            SettingsStatusDisplayCard(runtime, appearance, promotionSettingsUnavailable) {
                promotionSettingsUnavailable = !openNotificationSettings(context, runtime.notices.promotionSettingsIntent())
            }
        }
        item("more-status", contentType = "more-status") {
            SettingsMoreStatusCard(appearance, moreStatusExpanded, { moreStatusExpanded = !moreStatusExpanded }, notificationSettingsUnavailable) {
                notificationSettingsUnavailable = !openNotificationSettings(context)
            }
        }
        item("appearance-heading", contentType = "group-heading") {
            SettingsGroupHeading("外观主题", "主题模式、柔光玻璃与系统材质状态")
        }
        item("appearance", contentType = "appearance-card") { SettingsAppearanceCard(appearance, sampleActive) }
        item("material", contentType = "system-material") {
            SystemMaterialSettings(signals, materialExpanded) { materialExpanded = !materialExpanded }
        }
        item("demo-heading", contentType = "group-heading") {
            SettingsGroupHeading("体验演示", "离线浏览多 Agent 运行、待审批与配额演示场景")
        }
        item("demo-card", contentType = "demo-card") {
            SettingsDemoExperienceCard(runtime, sampleActive, active, onOpenPreview)
        }
        item("version-footer", contentType = "version-footer") {
            Text(
                text = "AgentMonitor v${BuildConfig.VERSION_NAME} (${BuildConfig.VERSION_CODE}) · V1 严格只读",
                modifier = Modifier.fillMaxWidth().padding(top = 6.dp, bottom = 10.dp),
                color = LocalSoftGlassColors.current.textTertiary,
                style = tabularStyle(MaterialTheme.typography.labelMedium),
                textAlign = TextAlign.Center,
            )
        }
    }
}

@Composable
private fun SettingsLiveUpdatePreviewSlot(runtime: MonitorRuntime, signals: SystemEffectSignals, pageVisible: Boolean) {
    val session by runtime.liveUpdateSessionState.collectAsStateWithLifecycle()
    LiveUpdatePreviewCard(runtime, session, signals, pageVisible)
}

@Composable
private fun SettingsAlertSection(appearance: AppearanceController) {
    val turnEnded by appearance.turnEndedAlertLevel.collectAsStateWithLifecycle()
    val taskCompleted by appearance.taskCompletedAlertLevel.collectAsStateWithLifecycle()
    AlertSettings(appearance, turnEnded, taskCompleted)
}

@Composable
private fun SettingsStatusDisplayCard(
    runtime: MonitorRuntime, appearance: AppearanceController, settingsUnavailable: Boolean, onOpenPermission: () -> Unit,
) {
    val trigger by appearance.liveUpdateTrigger.collectAsStateWithLifecycle()
    val widgetShowCounts by appearance.widgetShowCounts.collectAsStateWithLifecycle()
    V3GroupedCard {
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("超级岛触发时机", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
            SegmentedChoiceTrack(LiveUpdateTrigger.entries, trigger, LiveUpdateTrigger::label, appearance::setLiveUpdateTrigger)
        }
        SettingsGroupDivider()
        SettingsLiveUpdatePermissionRow(runtime, settingsUnavailable, onOpenPermission)
        SettingsGroupDivider()
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 11.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            WidgetDisplaySettings(widgetShowCounts, appearance)
        }
    }
}

@Composable
private fun SettingsLiveUpdatePermissionRow(runtime: MonitorRuntime, settingsUnavailable: Boolean, onOpenPermission: () -> Unit) {
    val promotionAccess by remember(runtime) {
        runtime.liveUpdateDiagnostics.map { it.apiSupported to it.canPostPromoted }.distinctUntilChanged()
    }.collectAsStateWithLifecycle(initialValue = runtime.liveUpdateDiagnostics.value.let { it.apiSupported to it.canPostPromoted })
    LiveUpdatePermissionSection(promotionAccess.first, promotionAccess.second, settingsUnavailable, onOpenPermission)
}

@Composable
private fun SettingsMoreStatusCard(
    appearance: AppearanceController, expanded: Boolean, onToggle: () -> Unit,
    settingsUnavailable: Boolean, onOpenPermission: () -> Unit,
) {
    val trigger by appearance.liveUpdateTrigger.collectAsStateWithLifecycle()
    val mode by appearance.liveUpdateTextMode.collectAsStateWithLifecycle()
    val rotateInterval by appearance.liveUpdateRotateInterval.collectAsStateWithLifecycle()
    MoreStatusDisplaySettings(appearance, trigger, mode, rotateInterval, expanded, onToggle, settingsUnavailable, onOpenPermission)
}

@Composable
private fun SettingsAppearanceCard(appearance: AppearanceController, sampleActive: Boolean) {
    val theme by appearance.persistedThemeMode.collectAsStateWithLifecycle()
    val effect by appearance.persistedEffectMode.collectAsStateWithLifecycle()
    val resolved = LocalResolvedEffect.current
    V3GroupedCard {
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            if (sampleActive) {
                Text("这里修改实时外观偏好，退出样张演练后生效。", color = LocalSoftGlassColors.current.textSecondary, style = MaterialTheme.typography.bodySmall)
            }
            AppearanceChoices(
                theme, effect, appearance::setPersistedThemeMode, appearance::setPersistedEffectMode,
                effectTitle = "界面材质", showResolvedSummary = false,
            )
        }
        SettingsGroupDivider()
        SettingsInfoRow(
            "当前视觉与动效",
            if (resolved.reduceMotion) "已开启减弱动态效果" else "跟随系统动效节奏",
            resolvedEffectSummary(resolved),
        )
    }
}

@Composable
private fun SettingsQuotaLowAlertCard(appearance: AppearanceController) {
    val enabled by appearance.quotaLowAlertEnabled.collectAsStateWithLifecycle()
    val threshold by appearance.quotaLowAlertThreshold.collectAsStateWithLifecycle()
    val colors = LocalSoftGlassColors.current
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val toggleMod = if (reduceMotion) {
        Modifier.toggleable(
            value = enabled,
            interactionSource = remember { MutableInteractionSource() },
            indication = null,
            role = Role.Switch,
            onValueChange = appearance::setQuotaLowAlertEnabled,
        )
    } else {
        Modifier.toggleable(
            value = enabled,
            role = Role.Switch,
            onValueChange = appearance::setQuotaLowAlertEnabled,
        )
    }
    V3GroupedCard {
        Row(
            Modifier.fillMaxWidth().then(toggleMod).heightIn(min = 52.dp).padding(horizontal = 15.dp, vertical = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text("配额低余量提醒", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                Text(
                    "默认关闭；开启后任一有效额度池跌破阈值时本地提醒 1 次，窗口重置或回升后复位。",
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            WidgetCountsSwitch(enabled)
        }
        AnimateCollapsible(expanded = enabled, reducedMotion = reduceMotion) {
            Column(Modifier.fillMaxWidth()) {
                SettingsGroupDivider()
                Column(
                    Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Text("低余量提醒线", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
                    SegmentedChoiceTrack(
                        QuotaLowAlertThreshold.entries,
                        threshold,
                        QuotaLowAlertThreshold::label,
                        appearance::setQuotaLowAlertThreshold,
                    )
                }
            }
        }
    }
}

@Composable
private fun SettingsDemoExperienceCard(
    runtime: MonitorRuntime,
    sampleActive: Boolean,
    monitoringActive: Boolean,
    onOpenPreview: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val sampleBundle by runtime.appearance.sampleBundle.collectAsStateWithLifecycle()
    val currentLabel = sampleBundle?.scenario?.label ?: "未开启演示"
    V3GroupedCard {
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Text(
                if (sampleActive) "当前正在浏览 · $currentLabel" else "离线体验演示场景",
                color = colors.textPrimary,
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                "无需连接电脑即可预览多 Agent 并行运行、待审批阻塞、多池配额预警与超级岛样式，不会覆盖已保存的电脑连接。",
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
            )
            if (sampleActive) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    MonitorActionButton("切换演示场景", onClick = onOpenPreview, modifier = Modifier.weight(1f), primary = false)
                    MonitorActionButton(
                        "退出演示",
                        onClick = { runtime.setSampleScenario(SampleScenario.NONE) },
                        modifier = Modifier.weight(1f),
                        primary = false,
                    )
                }
            } else {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    MonitorActionButton(
                        "体验演示",
                        onClick = { runtime.setSampleScenario(SampleScenario.RUNNING_AND_PENDING) },
                        modifier = Modifier.weight(1f),
                        primary = false,
                        enabled = !monitoringActive,
                    )
                    MonitorActionButton("外观与场景面板", onClick = onOpenPreview, modifier = Modifier.weight(1f), primary = false)
                }
            }
        }
    }
}
