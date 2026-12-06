package dev.agentmonitor

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.snap
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.asPaddingValues
import androidx.compose.foundation.layout.calculateEndPadding
import androidx.compose.foundation.layout.calculateStartPadding
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import top.yukonga.miuix.kmp.blur.LayerBackdrop

@Immutable
internal data class RouteDelivery(val id: Long, val route: MonitorRoute)

@Immutable
internal data class PairingDelivery(val id: Long, val uri: String)

@Immutable
internal data class DetailVisit(
    val id: String,
    val requestKey: String? = null,
    val techExpanded: Boolean = false,
) : java.io.Serializable

internal fun visitDetail(path: List<DetailVisit>, visit: DetailVisit): List<DetailVisit> {
    val previous = path.indexOfFirst { it.id == visit.id }
    return if (previous >= 0) path.take(previous + 1) else (path + visit).takeLast(8)
}

internal fun toggleDetailTech(path: List<DetailVisit>): List<DetailVisit> =
    if (path.isEmpty()) path else path.dropLast(1) + path.last().copy(techExpanded = !path.last().techExpanded)

internal fun primaryTabSlideDirection(fromIndex: Int, toIndex: Int, rtl: Boolean): Int =
    toIndex.compareTo(fromIndex) * if (rtl) -1 else 1

/** Isolates scroll-driven bottom-nav compact state so crossing thresholds never recomposes MonitorShell. */
@Stable
internal class CompactNavState(initial: Boolean = false) {
    var compact by mutableStateOf(initial)
        private set

    fun update(value: Boolean) {
        if (compact != value) compact = value
    }

    fun reset() {
        if (compact) compact = false
    }
}

internal sealed interface MonitorPage {
    data class Primary(val tab: Tab) : MonitorPage
    data class Detail(val visit: DetailVisit, val depth: Int) : MonitorPage
    data object Diagnostics : MonitorPage
}

@Immutable
internal data class ShellPadding(
    val primary: PaddingValues,
    val detail: PaddingValues,
    val navBottomInset: Dp,
)

@Composable
internal fun rememberShellPadding(navHeight: Dp, navBottom: Dp): ShellPadding {
    val safe = WindowInsets.safeDrawing.asPaddingValues()
    val direction = LocalLayoutDirection.current
    val horizontal = SoftGlassSpacing.screenHorizontal
    val start = horizontal + safe.calculateStartPadding(direction)
    val end = horizontal + safe.calculateEndPadding(direction)
    val top = safe.calculateTopPadding() + SoftGlassSpacing.sectionGap
    val bottom = safe.calculateBottomPadding()
    return ShellPadding(
        primary = PaddingValues(start, top, end, navHeight + navBottom + 24.dp + bottom),
        detail = PaddingValues(start, top, end, SoftGlassSpacing.sectionGap + bottom),
        navBottomInset = navBottom + bottom,
    )
}

@Composable
internal fun MonitorBottomNavigationHost(
    compactNavState: CompactNavState,
    visible: Boolean,
    reduceMotion: Boolean,
    backgroundSemantics: Modifier,
    backdrop: LayerBackdrop?,
    dark: Boolean,
    tab: String,
    queue: AttentionQueue,
    navBottom: Dp,
    enabled: Boolean,
    onHeight: (Int) -> Unit,
    onSelect: (Tab) -> Unit,
    modifier: Modifier = Modifier,
) {
    AnimatedVisibility(
        visible = visible,
        modifier = modifier.then(backgroundSemantics),
        enter = slideInVertically(if (reduceMotion) snap() else AgentMotionSprings.sheetInSpec()) { it } +
            fadeIn(if (reduceMotion) snap() else AgentMotionSprings.sheetInSpec()),
        exit = slideOutVertically(if (reduceMotion) snap() else AgentMotionSprings.dismissOutSpec()) { it / 3 } +
            fadeOut(if (reduceMotion) snap() else AgentMotionSprings.dismissOutSpec()),
    ) {
        MonitorBottomNavigationCompactSlot(
            compactNavState, backdrop, dark, tab, queue, navBottom, enabled, onHeight, onSelect,
        )
    }
}

@Composable
private fun MonitorBottomNavigationCompactSlot(
    compactNavState: CompactNavState,
    backdrop: LayerBackdrop?,
    dark: Boolean,
    tab: String,
    queue: AttentionQueue,
    navBottom: Dp,
    enabled: Boolean,
    onHeight: (Int) -> Unit,
    onSelect: (Tab) -> Unit,
) {
    MonitorBottomNavigation(
        backdrop, dark, tab, queue, navBottom,
        enabled = enabled, onHeight = onHeight, onSelect = onSelect,
        compact = compactNavState.compact && enabled,
    )
}

@Composable
internal fun PrimaryTabContent(tab: Tab, reduceMotion: Boolean, content: @Composable () -> Unit) {
    var previous by remember { mutableStateOf(tab) }
    val rtl = LocalLayoutDirection.current == LayoutDirection.Rtl
    val direction = remember(tab) { primaryTabSlideDirection(previous.ordinal, tab.ordinal, rtl) }
    SideEffect { previous = tab }
    key(tab) {
        val distance = direction * 12f
        val offset = remember { Animatable(if (reduceMotion) 0f else distance) }
        LaunchedEffect(reduceMotion) {
            if (reduceMotion) offset.snapTo(0f)
            else if (offset.value != 0f) offset.animateTo(0f, AgentMotionSprings.swapSpec())
        }
        Box(Modifier.fillMaxSize().graphicsLayer {
            val remaining = if (reduceMotion) 0f else offset.value
            translationX = remaining.dp.toPx()
            alpha = if (distance == 0f) 1f else 1f - .08f * (remaining / distance)
        }) { content() }
    }
}

@Composable
internal fun OverviewRouteHost(
    runtime: MonitorRuntime,
    received: ReceivedSnapshot?,
    transport: TransportState,
    contentPadding: PaddingValues,
    scenario: SampleScenario,
    active: Boolean,
    visible: Boolean,
    queue: AttentionQueue,
    filter: RunFilter,
    profiles: ConnectionProfiles,
    phase: ConnectionPhase,
    onFilter: (RunFilter) -> Unit,
    onOpenPreview: () -> Unit,
    onExitSample: () -> Unit,
    onOpenAttention: () -> Unit,
    onOpenDiagnostics: () -> Unit,
    onLoadSample: () -> Unit,
    onConnect: () -> Unit,
    onRetry: () -> Unit,
    onStop: () -> Unit,
    onRemoteActivated: (RelayConfig?) -> Unit,
    onConfigureRemote: () -> Unit,
    onProfileClick: () -> Unit,
    onRun: (String) -> Unit,
    onScrollCompactChange: (Boolean) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val liveTrigger by runtime.appearance.liveUpdateTrigger.collectAsStateWithLifecycle()
    val liveDiagnostics by runtime.liveUpdateDiagnostics.collectAsStateWithLifecycle()
    val liveSession by runtime.liveUpdateSessionState.collectAsStateWithLifecycle()
    val liveNotice = remember(active, scenario, liveTrigger, liveDiagnostics, liveSession) {
        resolveOverviewLiveUpdateNotice(active, scenario, liveTrigger, liveDiagnostics, liveSession)
    }
    val remoteTarget = remember(profiles, phase) { findQuickRemoteSwitchTarget(profiles, phase) }
    var switchingRemote by remember(runtime) { mutableStateOf(false) }
    var switchError by remember(runtime) { mutableStateOf<String?>(null) }
    LaunchedEffect(profiles.activeProfileId, phase) { switchError = null }

    OverviewScreen(
        received = received,
        transport = transport,
        contentPadding = contentPadding,
        sampleScenario = scenario,
        active = active,
        visible = visible,
        queue = queue,
        filter = filter,
        onFilter = onFilter,
        onOpenPreview = onOpenPreview,
        onExitSample = onExitSample,
        onOpenAttention = onOpenAttention,
        onOpenDiagnostics = onOpenDiagnostics,
        onLoadSample = onLoadSample,
        profile = profiles.active,
        phase = phase,
        onConnect = onConnect,
        onRetry = onRetry,
        onRun = onRun,
        canSwitchToRemote = remoteTarget != null,
        switchingRemote = switchingRemote,
        switchError = switchError,
        onSwitchRemote = {
            val target = remoteTarget ?: return@OverviewScreen
            if (switchingRemote) return@OverviewScreen
            switchingRemote = true
            switchError = null
            scope.launch {
                try {
                    if (runtime.appearance.active.value) onStop()
                    val stopped = withTimeoutOrNull(5_000L) { runtime.appearance.active.first { !it }; true } == true
                    val (activated, refreshedConfig) = if (stopped) {
                        withContext(Dispatchers.IO) {
                            if (runtime.activateProfile(target.profileId)) true to runtime.config() else false to null
                        }
                    } else false to null
                    if (activated) {
                        onRemoteActivated(refreshedConfig)
                    } else {
                        switchError = "未能切换到远程中继，请稍后重试。"
                    }
                } finally {
                    switchingRemote = false
                }
            }
        },
        onConfigureRemote = onConfigureRemote,
        onProfileClick = onProfileClick,
        liveUpdateNotice = liveNotice,
        onOpenLiveUpdatePermission = {
            openNotificationSettings(context, runtime.notices.promotionSettingsIntent())
        },
        onRestoreLiveUpdate = runtime::restoreLiveUpdate,
        onScrollCompactChange = onScrollCompactChange,
    )
}
