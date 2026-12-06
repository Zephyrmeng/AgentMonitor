package dev.agentmonitor

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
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
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import java.io.IOException
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

@Stable
internal class SettingsDraftState {
    var baseUrl by mutableStateOf("")
    var token by mutableStateOf("")
    var pairingInput by mutableStateOf("")
    var pairingExpanded by mutableStateOf(false)
    var pendingPairing by mutableStateOf<PairingDraft?>(null)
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
                baseUrl = parsed.draft.config.origin.toString()
                token = parsed.draft.config.viewerToken
                pendingPairing = parsed.draft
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
    onSaveAndStart: (RelayConfig) -> Unit,
    onStop: () -> Unit,
    onOpenDiagnostics: () -> Unit,
    onOpenPreview: () -> Unit,
    onScrollCompactChange: (Boolean) -> Unit = {},
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val appearance = runtime.appearance
    var savedConfig by remember(runtime) { mutableStateOf(runtime.config()) }
    var connectionTestResult by remember(runtime) { mutableStateOf("") }
    var testingConnection by remember(runtime) { mutableStateOf(false) }
    LaunchedEffect(runtime, draft) {
        val config = runtime.config()
        savedConfig = config
        draft.initialize { config }
    }
    var promotionSettingsUnavailable by remember { mutableStateOf(false) }
    var notificationSettingsUnavailable by remember { mutableStateOf(false) }
    var moreStatusExpanded by rememberSaveable { mutableStateOf(false) }
    var materialExpanded by rememberSaveable { mutableStateOf(false) }
    val listState = rememberLazyListState()
    ReportScrollCompact(listState, active = settingsActive && !previewBlocked, onScrollCompactChange = onScrollCompactChange)
    LazyColumn(
        Modifier.fillMaxSize().statusBarFeather(listState),
        state = listState,
        contentPadding = contentPadding,
        verticalArrangement = Arrangement.spacedBy(SoftGlassSpacing.itemGap),
    ) {
        item("heading", contentType = "page-heading") {
            MonitorPageHeading("设置") { V3MetaChip("V1 只读") }
        }
        if (sampleActive) item("sample-active", contentType = "sample-notice") { ActiveSampleNotice(onOpenPreview) }
        item("connection-heading", contentType = "group-heading") { SettingsGroupHeading("连接与诊断") }
        item("diagnostics", contentType = "diagnostics-card") {
            val hostDisplay = remember(draft.baseUrl, savedConfig) { settingsRelayHostDisplay(draft.baseUrl, savedConfig) }
            V3GroupedCard(elevated = true) {
                SettingsDiagnosticsSummaryRow(runtime, onOpenDiagnostics)
                SettingsGroupDivider()
                SettingsInfoRow("中继服务主机", "HTTPS / WSS 只读连接", hostDisplay, monospaceValue = true)
                SettingsGroupDivider()
                SettingsInfoRow("监控模式", "三端无控制执行通路", "V1 严格只读")
            }
        }
        item("monitor", contentType = "monitor-form") {
            SettingsRelayConnectionCard(
                runtime = runtime,
                draft = draft,
                active = active,
                testing = testingConnection,
                result = connectionTestResult,
                onResultChange = { connectionTestResult = it },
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
                onSaveAndStart = { typed -> onSaveAndStart(typed); savedConfig = runtime.config() },
                onStop = onStop,
            )
        }
        item("alerts-heading", contentType = "group-heading") { SettingsGroupHeading("提醒分级", "哪些事情需要提醒我？") }
        item("alerts", contentType = "alert-settings") { SettingsAlertSection(appearance) }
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
        item("appearance-heading", contentType = "group-heading") { SettingsGroupHeading("外观与演练", "主题、柔光玻璃与样张") }
        item("appearance", contentType = "appearance-card") { SettingsAppearanceCard(appearance, sampleActive) }
        item("material", contentType = "system-material") {
            SystemMaterialSettings(signals, materialExpanded, { materialExpanded = !materialExpanded }, onOpenPreview)
        }
    }
}

@Composable
private fun SettingsDiagnosticsSummaryRow(runtime: MonitorRuntime, onOpenDiagnostics: () -> Unit) {
    val connection by runtime.connection.collectAsStateWithLifecycle()
    val snapshotVersion by remember(runtime) {
        runtime.store.current.map { it?.snapshot?.snapshotVersion }.distinctUntilChanged()
    }.collectAsStateWithLifecycle(initialValue = runtime.store.current.value?.snapshot?.snapshotVersion)
    val promotionAccess by remember(runtime) {
        runtime.liveUpdateDiagnostics.map { it.apiSupported to it.canPostPromoted }.distinctUntilChanged()
    }.collectAsStateWithLifecycle(initialValue = runtime.liveUpdateDiagnostics.value.let { it.apiSupported to it.canPostPromoted })
    val summaryDiagnostics = remember(promotionAccess) {
        LiveUpdateDiagnostics(apiSupported = promotionAccess.first, canPostPromoted = promotionAccess.second)
    }
    DiagnosticsSummary(connection, summaryDiagnostics, onOpenDiagnostics, snapshotVersion = snapshotVersion, embedded = true)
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
    val widgetBackdrop by appearance.widgetBackdropStyle.collectAsStateWithLifecycle()
    V3GroupedCard {
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("超级岛触发时机", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
            SegmentedChoiceTrack(LiveUpdateTrigger.entries, trigger, LiveUpdateTrigger::label, appearance::setLiveUpdateTrigger)
        }
        SettingsGroupDivider()
        SettingsLiveUpdatePermissionRow(runtime, settingsUnavailable, onOpenPermission)
        SettingsGroupDivider()
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 11.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            WidgetDisplaySettings(widgetShowCounts, widgetBackdrop, appearance)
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
