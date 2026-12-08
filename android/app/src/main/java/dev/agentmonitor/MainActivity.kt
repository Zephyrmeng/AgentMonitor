package dev.agentmonitor

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.AnimatedVisibilityScope
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.core.MutableTransitionState
import androidx.compose.animation.core.updateTransition
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import top.yukonga.miuix.kmp.blur.LayerBackdrop
import top.yukonga.miuix.kmp.blur.layerBackdrop
import top.yukonga.miuix.kmp.blur.rememberLayerBackdrop
import top.yukonga.miuix.kmp.material.isRuntimeShaderSupported
import top.yukonga.miuix.kmp.theme.MiuixTheme
import top.yukonga.miuix.kmp.theme.darkColorScheme
import top.yukonga.miuix.kmp.theme.lightColorScheme

open class MainActivity : ComponentActivity() {
    private var deliveryId = 0L
    private var pendingRoute by mutableStateOf<RouteDelivery?>(null)
    private var pendingPairing by mutableStateOf<PairingDelivery?>(null)
    private val connectSheet by lazy { androidx.lifecycle.ViewModelProvider(this)[ConnectSheetState::class.java] }
    private var resumeRequested = false
    private var lastAppliedDark: Boolean? = null

    private fun deliver(route: MonitorRoute?) {
        if (route != null) pendingRoute = RouteDelivery(++deliveryId, route)
    }

    private fun deliverIntent(intent: Intent?) {
        val pairing = PairingUriParser.extractFromIntent(intent)
        if (pairing != null) pendingPairing = PairingDelivery(++deliveryId, pairing) else deliver(MonitorRoute.parse(intent))
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        deliverIntent(intent)
        armResume(intent)
        if (hasWindowFocus()) resumeMonitoringIfRequested()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        pendingRoute?.route?.let { route ->
            outState.putString("pendingRouteAction", route.action)
            outState.putString("pendingRouteRun", (route as? MonitorRoute.RunDetail)?.runId)
        }
    }
    private val notificationPermission = registerForActivityResult(ActivityResultContracts.RequestPermission()) { startMonitor() }

    override fun onCreate(savedInstanceState: Bundle?) {
        val systemDark = (resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES
        val initialMode = (applicationContext as? MonitorApplication)?.monitor?.appearance?.effectiveThemeMode?.value
            ?: ThemeMode.SYSTEM
        val initialDark = resolveDarkTheme(initialMode, systemDark)
        lastAppliedDark = initialDark
        applyImmersiveSystemBars(initialDark)
        super.onCreate(savedInstanceState)
        window.setSoftInputMode(android.view.WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
        if (savedInstanceState == null) deliverIntent(intent) else {
            deliver(MonitorRoute.parse(savedInstanceState.getString("pendingRouteAction"), savedInstanceState.getString("pendingRouteRun")))
        }
        if (savedInstanceState == null) armResume(intent)
        val runtime = monitor
        setContent {
            val themeMode by runtime.appearance.effectiveThemeMode.collectAsStateWithLifecycle()
            val effectMode by runtime.appearance.effectiveEffectMode.collectAsStateWithLifecycle()
            val dark = resolveDarkTheme(themeMode, isSystemInDarkTheme())
            val signals = rememberSystemEffectSignals()
            val shaderSupported = isRuntimeShaderSupported() && LocalView.current.isHardwareAccelerated
            val resolvedEffect = resolveActivityEffect(effectMode, signals, shaderSupported)
            DisposableEffect(dark) {
                lastAppliedDark = dark
                applyImmersiveSystemBars(dark)
                onDispose {}
            }
            val owner = remember { Any() }
            DisposableEffect(runtime, owner) { onDispose { runtime.updateActivitySignals(owner, null) } }
            LaunchedEffect(signals) { runtime.updateActivitySignals(owner, signals) }
            LaunchedEffect(dark) { withContext(Dispatchers.IO) { AgentHaloBitmapCache.prewarm(applicationContext, dark) } }
            val colors = remember(dark) { if (dark) darkColorScheme() else lightColorScheme() }
            MiuixTheme(colors = colors) {
                AgentMonitorTheme(dark, resolvedEffect) {
                    MonitorShell(runtime, dark, themeMode, effectMode, signals)
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        monitor.refreshLiveUpdateDiagnostics()
        monitor.directRoutes.notifyAppForegrounded()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) {
            lastAppliedDark?.let(::applyImmersiveSystemBars)
            resumeMonitoringIfRequested()
        }
    }

    private fun armResume(intent: Intent?) {
        resumeRequested = this is ResumeMonitoringActivity && intent?.action == MonitorRoute.ResumeMonitoring.action
    }

    private fun resumeMonitoringIfRequested() {
        if (!resumeRequested) return
        resumeRequested = false
        if (monitor.phase.value == ConnectionPhase.STOPPED_TIMEOUT) requestMonitoring()
    }

    @Composable
    private fun MonitorShell(
        runtime: MonitorRuntime,
        dark: Boolean,
        themeMode: ThemeMode,
        effectMode: EffectMode,
        signals: SystemEffectSignals,
    ) {
        var tab by rememberSaveable { mutableStateOf(Tab.OVERVIEW.name) }
        var livePath by rememberSaveable { mutableStateOf(arrayListOf<DetailVisit>()) }
        val sampleState = runtime.appearance.sampleBundle.collectAsStateWithLifecycle()
        val sample = sampleState.value
        val sampleActive = sample != null
        var samplePath by rememberSaveable(sample?.scenario) { mutableStateOf(arrayListOf<DetailVisit>()) }
        val path = if (sampleActive) samplePath else livePath
        fun setPath(visits: List<DetailVisit>) {
            if (sampleActive) samplePath = ArrayList(visits) else livePath = ArrayList(visits)
        }
        val current by runtime.store.current.collectAsStateWithLifecycle()
        val failureAcks by runtime.failureAcks.collectAsStateWithLifecycle()
        val connection by runtime.connection.collectAsStateWithLifecycle()
        val active by runtime.appearance.active.collectAsStateWithLifecycle()
        val profiles by runtime.profiles.collectAsStateWithLifecycle()
        val phase by runtime.phase.collectAsStateWithLifecycle()
        val controlState by runtime.control.state.collectAsStateWithLifecycle()
        val controlInFlight by runtime.control.inFlightActionIds.collectAsStateWithLifecycle()
        val activeDirectRoute by runtime.directRoutes.activeRoute.collectAsStateWithLifecycle()
        val activeControlEndpoint by runtime.control.activeDirectEndpoint.collectAsStateWithLifecycle()
        val isDirectLanControl = !sampleActive && activeDirectRoute != null && activeControlEndpoint != null
        var selectedControlActionId by rememberSaveable { mutableStateOf<String?>(null) }
        val stopMonitoring = { stopService(Intent(this@MainActivity, MonitorForegroundService::class.java)); Unit }
        val openConnect = {
            connectSheet.discoverOnOpen = phase == ConnectionPhase.AWAITING_AUTHORIZATION
            connectSheet.open = true
        }
        val (received, transport) = sample.display(current, connection)

        val backdrop = if (LocalResolvedEffect.current.useBackdropBlur) rememberLayerBackdrop() else null
        val canvasBase = LocalSoftGlassColors.current.canvasBase
        val pageState = rememberSaveableStateHolder()
        val settingsDraft = remember(runtime) { SettingsDraftState() }
        var diagnosticsOpen by rememberSaveable { mutableStateOf(false) }
        var previewMode by rememberSaveable { mutableStateOf<PreviewPanelMode?>(null) }
        val page = resolveMonitorPage(path, diagnosticsOpen, tab)
        val visiblePreviewMode = previewMode?.forCurrentSample(sampleActive)
        val showPreview = page is MonitorPage.Primary && visiblePreviewMode != null
        val overlayVisibility = remember { MutableTransitionState(false) }
        overlayVisibility.targetState = showPreview
        val previewBlocked = previewBlocksBackground(showPreview, overlayVisibility.currentState, overlayVisibility.isIdle)
        LaunchedEffect(sampleActive, previewMode) {
            previewMode = previewMode?.forCurrentSample(runtime.appearance.sampleBundle.value != null)
        }
        fun canUsePreview() = showPreview && previewMode == visiblePreviewMode &&
            sampleActive == (runtime.appearance.sampleBundle.value != null)
        val backgroundSemantics = if (previewBlocked) Modifier.clearAndSetSemantics {} else Modifier
        val reduceMotion = LocalResolvedEffect.current.reduceMotion
        val density = LocalDensity.current
        var navHeight by remember(density) { mutableStateOf(BOTTOM_NAV_CAPSULE_MIN_HEIGHT) }
        val direction = LocalLayoutDirection.current
        val padding = rememberShellPadding(navHeight, navBottom = 6.dp)
        val scenario = sample?.scenario ?: SampleScenario.NONE
        val effectiveSnapshot = remember(received?.snapshot, failureAcks, profiles.activeProfileId, scenario) {
            received?.snapshot?.let { runtime.applyFailureAcks(it, failureAcks, scenario) }
        }
        val queue = remember(effectiveSnapshot) { buildAttentionQueue(effectiveSnapshot) }
        var overviewFilter by rememberSaveable(scenario) { mutableStateOf(RunFilter.ALL) }
        val compactNavState = remember { CompactNavState() }
        LaunchedEffect(page, showPreview, previewBlocked, sampleActive) { compactNavState.reset() }
        AcknowledgeDetailFailureEffect(runtime, page, received?.snapshot, scenario)
        val loadSample: () -> Unit = remember(runtime) { { runtime.setSampleScenario(SampleScenario.RUNNING_AND_PENDING) } }
        val exitSample: () -> Unit = remember(runtime) { { runtime.setSampleScenario(SampleScenario.NONE); previewMode = null } }
        fun openRun(id: String, request: String? = null) {
            runtime.acknowledgeFailureById(id, received?.snapshot, scenario)
            setPath(visitDetail(path, DetailVisit(id, request)))
        }
        val closeSecondary: () -> Unit = { setPath(path.dropLast(1)); diagnosticsOpen = false }
        val pairing = pendingPairing
        LaunchedEffect(pairing?.id) {
            if (pairing != null && pendingPairing == pairing) {
                if (sampleActive) exitSample()
                connectSheet.stage(pairing.uri)
                diagnosticsOpen = false; previewMode = null; livePath = arrayListOf(); tab = Tab.OVERVIEW.name
                pendingPairing = null
            }
        }
        val delivery = pendingRoute
        LaunchedEffect(delivery?.id) {
            if (delivery != null && pendingRoute == delivery) {
                val (openLive, destination) = delivery.route.consume(exitSample, runtime.activeAlertScope()) {
                    runtime.effectiveLiveSnapshot()
                }
                diagnosticsOpen = false; previewMode = null; tab = destination.tab.name
                val root = destination.runId?.let { arrayListOf(DetailVisit(it)) } ?: arrayListOf()
                if (openLive) livePath = root else setPath(root)
                pendingRoute = null
            }
        }

        BackHandler(page !is MonitorPage.Primary, onBack = closeSecondary)
        BackHandler(previewBlocked) { previewMode = null }

        Box(Modifier.fillMaxSize().background(canvasBase)) {
            val pageTransition = updateTransition(page, label = "页面")
            val captureBackdrop = shouldCaptureBackdrop(
                backdrop != null, pageTransition.currentState, pageTransition.targetState, previewBlocked,
            )
            val backdropMod = if (captureBackdrop && backdrop != null) Modifier.layerBackdrop(backdrop) else Modifier
            Box(Modifier.fillMaxSize().then(backdropMod)) {
                SoftGlassAmbientCanvas(Modifier.fillMaxSize())
                val fromSecondary = pageTransition.segment.initialState !is MonitorPage.Primary
                pageTransition.AnimatedContent(
                    modifier = Modifier.fillMaxSize().clipToBounds().then(backgroundSemantics),
                    contentKey = { destination ->
                        when (destination) {
                            is MonitorPage.Primary -> "primary"
                            is MonitorPage.Detail -> "detail:${destination.visit.id}"
                            MonitorPage.Diagnostics -> "diagnostics"
                        }
                    },
                    transitionSpec = {
                        val from = initialState; val to = targetState
                        val nested = from is MonitorPage.Detail && to is MonitorPage.Detail
                        val back = nested && to.depth < from.depth
                        val rtlSign = if (direction == LayoutDirection.Rtl) -1 else 1
                        val sign = if ((direction == LayoutDirection.Rtl) xor back) -1 else 1
                        val transform = when {
                            reduceMotion -> EnterTransition.None togetherWith ExitTransition.None
                            nested -> {
                                val slideSpec = if (back) AgentMotionSprings.dismissOutSpec<IntOffset>() else AgentMotionSprings.sheetInSpec()
                                (slideInHorizontally(slideSpec) { sign * it / 8 } + fadeIn(AgentMotionSprings.swapSpec())) togetherWith
                                    (slideOutHorizontally(slideSpec) { -sign * it / 8 } + fadeOut(AgentMotionSprings.dismissOutSpec()))
                            }
                            to !is MonitorPage.Primary ->
                                slideInHorizontally(AgentMotionSprings.sheetInSpec()) { rtlSign * it / 4 } togetherWith
                                    slideOutHorizontally(AgentMotionSprings.sheetInSpec()) { -rtlSign * it / 10 }
                            from !is MonitorPage.Primary ->
                                slideInHorizontally(AgentMotionSprings.dismissOutSpec()) { -rtlSign * it / 8 } togetherWith
                                    slideOutHorizontally(AgentMotionSprings.dismissOutSpec()) { rtlSign * it }
                            else -> EnterTransition.None togetherWith ExitTransition.None
                        }
                        transform.targetContentZIndex = when {
                            back -> -1f
                            to !is MonitorPage.Primary -> 1f
                            from !is MonitorPage.Primary -> -1f
                            else -> 0f
                        }
                        transform.using(null)
                    },
                ) { destination ->
                    val primary = destination is MonitorPage.Primary
                    Box(Modifier.fillMaxSize()) {
                        if (!primary) SoftGlassAmbientCanvas(Modifier.fillMaxSize())
                        val fade = if (reduceMotion || fromSecondary) Modifier else Modifier.animateEnterExit(
                            enter = fadeIn(AgentMotionSprings.sheetInSpec()),
                            exit = fadeOut(AgentMotionSprings.dismissOutSpec()),
                        )
                        Box(Modifier.fillMaxSize().then(fade)) {
                            when (destination) {
                                is MonitorPage.Detail -> RunDetailRoute(
                                    runtime, destination.visit, sample, received, transport, padding.detail,
                                    onToggleTech = {
                                        val topVisit = path.lastOrNull()
                                        if (topVisit != null && topVisit.id == destination.visit.id) setPath(toggleDetailTech(path))
                                    },
                                    onSelect = { openRun(it) }, onBack = closeSecondary,
                                    controlState = controlState, isDirectLan = isDirectLanControl,
                                    inFlightActionIds = controlInFlight, onOpenControlAction = { selectedControlActionId = it.actionId },
                                )
                                MonitorPage.Diagnostics -> DiagnosticsRoute(
                                    runtime, current, connection, profiles.active, padding.detail, closeSecondary,
                                )
                                is MonitorPage.Primary -> PrimaryTabContent(destination.tab, reduceMotion) {
                                    pageState.SaveableStateProvider(destination.tab.name) {
                                        when (destination.tab) {
                                            Tab.OVERVIEW -> OverviewRouteHost(
                                                runtime, received, effectiveSnapshot, transport, padding.primary, scenario, active,
                                                visible = page == destination && !previewBlocked, queue = queue,
                                                filter = overviewFilter, profiles = profiles, phase = phase,
                                                onFilter = { overviewFilter = it },
                                                onOpenPreview = { previewMode = PreviewPanelMode.SAMPLE },
                                                onExitSample = exitSample, onOpenAttention = { tab = Tab.ATTENTION.name },
                                                onOpenDiagnostics = { diagnosticsOpen = true }, onLoadSample = loadSample,
                                                onConnect = openConnect, onRetry = ::requestMonitoring, onStop = stopMonitoring,
                                                onRemoteActivated = { savedConfig ->
                                                    settingsDraft.reset(savedConfig)
                                                    if (!runtime.phase.value.requiresPairingAction) requestMonitoring()
                                                },
                                                onConfigureRemote = { settingsDraft.remoteExpanded = true; tab = Tab.SETTINGS.name },
                                                onProfileClick = { tab = Tab.SETTINGS.name },
                                                onRun = { openRun(it) },
                                                onScrollCompactChange = { if (page == destination && !previewBlocked) compactNavState.update(it) },
                                            )
                                            Tab.ATTENTION -> AttentionScreen(
                                                effectiveSnapshot, queue, scenario, padding.primary, active,
                                                visible = page == destination && !previewBlocked,
                                                onOpenPreview = { previewMode = PreviewPanelMode.SAMPLE }, onExitSample = exitSample,
                                                onLoadSample = loadSample, onConnect = openConnect,
                                                onDiagnostics = { diagnosticsOpen = true },
                                                onOverview = { overviewFilter = RunFilter.ALL; tab = Tab.OVERVIEW.name },
                                                onRun = ::openRun,
                                                onAcknowledgeAllFailures = {
                                                    runtime.acknowledgeAllFailures(queue.failures, received?.snapshot, scenario)
                                                },
                                                onScrollCompactChange = { if (page == destination && !previewBlocked) compactNavState.update(it) },
                                                controlState = controlState, isDirectLan = isDirectLanControl,
                                                inFlightActionIds = controlInFlight, onOpenControlAction = { selectedControlActionId = it.actionId },
                                            )
                                            Tab.SETTINGS -> SettingsScreen(
                                                runtime, settingsDraft, active, padding.primary, sampleActive, signals,
                                                settingsActive = page == MonitorPage.Primary(Tab.SETTINGS), previewBlocked = previewBlocked,
                                                onRemoteConnected = {
                                                    exitSample()
                                                    setPath(emptyList())
                                                    tab = Tab.OVERVIEW.name
                                                    requestMonitoring()
                                                },
                                                onConnect = openConnect,
                                                onStart = ::requestMonitoring,
                                                onStop = stopMonitoring,
                                                onOpenDiagnostics = { diagnosticsOpen = true },
                                                onOpenPreview = {
                                                    previewMode = PreviewPanelMode.forSample(runtime.appearance.sampleBundle.value != null)
                                                },
                                                onScrollCompactChange = {
                                                    if (page == MonitorPage.Primary(Tab.SETTINGS) && !previewBlocked) compactNavState.update(it)
                                                },
                                            )
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
            MonitorBottomNavigationHost(
                compactNavState, page is MonitorPage.Primary, reduceMotion, backgroundSemantics, backdrop, dark,
                tab, queue, padding.navBottomInset, enabled = page is MonitorPage.Primary && !previewBlocked,
                onHeight = { navHeight = with(density) { it.toDp() } },
                onSelect = {
                    if (page is MonitorPage.Primary && !previewBlocked) {
                        tab = it.name; previewMode = null; compactNavState.reset()
                    }
                },
                modifier = Modifier.align(Alignment.BottomCenter),
            )
            AnimatedVisibility(visibleState = overlayVisibility, enter = EnterTransition.None, exit = ExitTransition.None) {
                PreviewOverlayHost(
                    runtime, backdrop, dark, themeMode, effectMode, scenario, active, interactive = showPreview,
                    onThemeMode = { if (canUsePreview()) runtime.appearance.setOverviewThemeMode(it, sampleActive) },
                    onEffectMode = { if (canUsePreview()) runtime.appearance.setOverviewEffectMode(it, sampleActive) },
                    onSampleScenario = { chosen ->
                        if (canUsePreview()) {
                            if (sampleActive && chosen == SampleScenario.NONE) exitSample()
                            else if (runtime.setSampleScenario(chosen)) {
                                previewMode = PreviewPanelMode.forSample(chosen != SampleScenario.NONE)
                            }
                        }
                    },
                    onClose = { previewMode = null },
                )
            }
            OnboardingConnectSheet(
                connectSheet, runtime, profiles.active, active, stopMonitoring,
                onConnected = { savedConfig ->
                    settingsDraft.reset(savedConfig)
                    exitSample()
                    setPath(emptyList())
                    tab = Tab.OVERVIEW.name
                    requestMonitoring()
                },
                onRemoteSettings = {
                    connectSheet.close()
                    settingsDraft.remoteExpanded = true
                    setPath(emptyList())
                    diagnosticsOpen = false
                    tab = Tab.SETTINGS.name
                },
            )
            ControlSheetHost(
                control = runtime.control, selectedActionId = selectedControlActionId, isDirectLan = isDirectLanControl,
                onDismissSheet = { selectedControlActionId = null }, modifier = Modifier.fillMaxSize(),
            )
        }
    }

    private fun requestMonitoring() {
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS) else startMonitor()
    }

    private fun startMonitor() {
        try {
            ContextCompat.startForegroundService(this, Intent(this, MonitorForegroundService::class.java))
        } catch (_: RuntimeException) {
            monitor.record("系统拒绝启动监控，请在应用前台开启")
            android.widget.Toast.makeText(this, "无法启动监控，请查看诊断", android.widget.Toast.LENGTH_LONG).show()
        }
    }
}

class ResumeMonitoringActivity : MainActivity()

@Composable
private fun DiagnosticsRoute(
    runtime: MonitorRuntime, current: ReceivedSnapshot?, connection: TransportState,
    activeProfile: ConnectionProfile?, contentPadding: PaddingValues, onBack: () -> Unit,
) {
    val retries by runtime.reconnects.collectAsStateWithLifecycle()
    val logs by runtime.log.collectAsStateWithLifecycle()
    val diagnostics by runtime.liveUpdateDiagnostics.collectAsStateWithLifecycle()
    val directRoute by runtime.directRoutes.activeRoute.collectAsStateWithLifecycle()
    DiagnosticsScreen(current, connection, activeProfile, retries, logs, diagnostics, contentPadding, onBack, directRoute)
}

@Composable
private fun AnimatedVisibilityScope.PreviewOverlayHost(
    runtime: MonitorRuntime, backdrop: LayerBackdrop?, dark: Boolean, themeMode: ThemeMode, effectMode: EffectMode,
    scenario: SampleScenario, active: Boolean, interactive: Boolean,
    onThemeMode: (ThemeMode) -> Unit, onEffectMode: (EffectMode) -> Unit,
    onSampleScenario: (SampleScenario) -> Unit, onClose: () -> Unit,
) {
    val diagnostics = if (scenario != SampleScenario.NONE) {
        runtime.liveUpdateDiagnostics.collectAsStateWithLifecycle().value
    } else LiveUpdateDiagnostics(apiSupported = false, canPostPromoted = false)
    PreviewOverlay(
        backdrop, dark, themeMode, effectMode, scenario, active, interactive,
        onThemeMode, onEffectMode, onSampleScenario, runtime::refreshWidget,
        { runtime.sendSampleStatusNotification(ongoing = it) }, runtime::cancelSampleStatus,
        diagnostics, onClose,
    )
}
