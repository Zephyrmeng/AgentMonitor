package dev.agentmonitor

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.EnterExitState
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.SizeTransform
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.BlurEffect
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.onVisibilityChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.text
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.compose.currentStateAsState
import androidx.lifecycle.repeatOnLifecycle
import java.time.Duration
import java.time.Instant
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlinx.coroutines.delay

private val previewSample by lazy {
    requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING))
}

private val ExpandedIslandShape = RoundedCornerShape(22.dp)
private val IslandPureBlackGradient = Brush.verticalGradient(listOf(Color(0xFF0A0C10), Color(0xFF141820)))
private val IslandPureBlackBorder = Color.White.copy(alpha = 0.14f)
private val ExpandedIslandFill = Color(0xFF282C34)
private val ExpandedIslandBorder = Color.White.copy(alpha = 0.10f)
private val ExpandedIslandTitleInk = Color(0xFFF8FAFC)
private val ExpandedIslandSubInk = Color(0xFF94A3B8)
private val ExpandedIslandBodyInk = Color(0xFFD6DCE8)

internal data class LiveUpdatePreviewState(
    val config: LiveUpdateConfig,
    val isSample: Boolean,
    val chips: List<String>,
    val reduceMotion: Boolean,
    val powerSave: Boolean,
    val dismissed: Boolean,
    val island: SuperIslandContent = buildSuperIslandContent(null, TransportState.DISCONNECTED),
    val online: Boolean = true,
    val referenceInstant: Instant? = null,
) {
    fun rotationKey(resumed: Boolean, pageVisible: Boolean, screenInteractive: Boolean) = LiveUpdatePreviewRotationKey(
        config, liveUpdateChipCategories(chips),
        rotating = !dismissed && shouldRunRotationTicker(
            config.trigger, config.mode, chips, promotedEligible = chips.isNotEmpty(),
            interactive = resumed && pageVisible && screenInteractive, powerSave = powerSave, reduceMotion = reduceMotion,
        ),
    )

    fun chipText(tickIndex: Int, rotating: Boolean): String? {
        if (dismissed || chips.isEmpty()) return null
        return selectChipText(chips, tickIndex, interactive = rotating, powerSave = powerSave)
    }

    fun caption(tickIndex: Int): String = when {
        dismissed -> "本次已划除"
        config.trigger == LiveUpdateTrigger.OFF -> "已关闭"
        chips.isEmpty() -> "当前状态不触发"
        else -> "${if (isSample) "示例" else "实时"} · ${tickIndex + 1}/${chips.size}"
    }
}

internal fun buildLiveUpdatePreviewState(
    snapshot: MonitorSnapshot?,
    transport: TransportState,
    session: LiveUpdateSessionState,
    reduceMotion: Boolean,
    powerSave: Boolean,
): LiveUpdatePreviewState {
    val config = session.config
    val isSample = snapshot == null
    val source = snapshot ?: previewSample.received.snapshot
    val sourceTransport = if (isSample) previewSample.transport else transport
    val chips = if (shouldPromoteLiveUpdate(config.trigger, source)) {
        buildLiveUpdateChips(source, sourceTransport, config.mode)
    } else emptyList()
    val island = buildSuperIslandContent(source, sourceTransport, isSamplePreview = false)
    val online = DisplayMapper.link(sourceTransport, source) == LinkHealth.ONLINE
    val reference = DisplayMapper.instant(source.dataAsOf) ?: DisplayMapper.instant(source.generatedAt)
    return LiveUpdatePreviewState(
        config, isSample, chips, reduceMotion, powerSave, session.dismissGeneration > 0, island, online, reference,
    )
}

internal fun formatPreviewStopwatch(stopwatchSince: Instant?, reference: Instant?): String {
    if (stopwatchSince == null || reference == null || reference < stopwatchSince) return "00:05"
    val totalSeconds = Duration.between(stopwatchSince, reference).seconds.coerceAtLeast(0L)
    val hours = totalSeconds / 3600
    val minutes = (totalSeconds % 3600) / 60
    val seconds = totalSeconds % 60
    return if (hours > 0) "%d:%02d:%02d".format(hours, minutes, seconds) else "%02d:%02d".format(minutes, seconds)
}

internal data class LiveUpdatePreviewRotationKey(
    val config: LiveUpdateConfig,
    val categories: List<String>,
    val rotating: Boolean,
)

internal suspend fun runLiveUpdatePreviewRotation(
    key: LiveUpdatePreviewRotationKey,
    waitForNextTick: suspend (Long) -> Unit = { delay(it) },
    onTick: (Int) -> Unit,
) {
    if (!key.rotating) return
    var tickIndex = 0
    while (true) {
        waitForNextTick(key.config.rotateInterval.intervalMs)
        tickIndex = (tickIndex + 1) % key.categories.size
        onTick(tickIndex)
    }
}

@Composable
internal fun LiveUpdatePreviewCard(
    runtime: MonitorRuntime, session: LiveUpdateSessionState, signals: SystemEffectSignals, pageVisible: Boolean,
) {
    val received by runtime.store.current.collectAsStateWithLifecycle()
    val transport by runtime.connection.collectAsStateWithLifecycle()
    val failureAcks by runtime.failureAcks.collectAsStateWithLifecycle()
    val styleMode by runtime.appearance.liveUpdateStyleMode.collectAsStateWithLifecycle()
    val effect = LocalResolvedEffect.current
    val effectiveSnapshot = remember(received, failureAcks) {
        received?.snapshot?.let { runtime.applyFailureAcks(it, failureAcks) }
    }
    val effectiveSession = remember(session, styleMode) {
        session.copy(config = session.config.copy(styleMode = styleMode))
    }
    val state = remember(effectiveSnapshot, transport, effectiveSession, effect.reduceMotion, signals.powerSaveMode) {
        buildLiveUpdatePreviewState(effectiveSnapshot, transport, effectiveSession, effect.reduceMotion, signals.powerSaveMode)
    }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val lifecycleState by lifecycle.currentStateAsState()
    var visible by remember { mutableStateOf(false) }
    val resumed = lifecycleState == Lifecycle.State.RESUMED
    val canRotate = state.rotationKey(resumed = resumed, pageVisible = pageVisible && visible, screenInteractive = true).rotating
    val screenInteractive = rememberPreviewScreenInteractive(active = canRotate)
    val rotationKey = state.rotationKey(resumed = resumed, pageVisible = pageVisible && visible, screenInteractive = screenInteractive)
    val tick = remember(lifecycle, rotationKey) { mutableIntStateOf(0) }
    LaunchedEffect(lifecycle, rotationKey) {
        if (rotationKey.rotating) lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            tick.intValue = 0
            runLiveUpdatePreviewRotation(rotationKey) { tick.intValue = it }
        }
    }

    val colors = LocalSoftGlassColors.current
    val slotShape = SoftGlassShapes.control
    Column(
        Modifier.onVisibilityChanged(minDurationMs = 0, minFractionVisible = .5f) { visible = it },
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Box(
            Modifier.fillMaxWidth()
                .background(colors.textPrimary.copy(alpha = .045f), slotShape)
                .border(1.dp, colors.dividerSubtle, slotShape)
                .padding(horizontal = 10.dp, vertical = 7.dp),
        ) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                PreviewCapsule {
                    RollingCapsuleText(state.chipText(tick.intValue, rotating = rotationKey.rotating), rotationKey.rotating && !state.reduceMotion)
                }
                Text(
                    state.caption(tick.intValue), modifier = Modifier.weight(1f), color = colors.textSecondary,
                    style = tabularStyle(MaterialTheme.typography.labelMedium), textAlign = TextAlign.End,
                    maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
            }
        }
        if (!state.dismissed && (state.reduceMotion || state.powerSave) && state.chips.size >= 2) {
            Text(
                "轮播顺序：${state.chips.joinToString(" → ")}", modifier = Modifier.padding(horizontal = 6.dp),
                color = colors.textSecondary, style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
        }
        PreviewExpandedIslandCard(state)
    }
}

@Composable
private fun PreviewExpandedIslandCard(state: LiveUpdatePreviewState) {
    val island = state.island
    val showMetric = state.config.styleMode == LiveUpdateStyleMode.METRIC_DASHBOARD && island.metric != null
    Box(
        Modifier.fillMaxWidth().background(ExpandedIslandFill, ExpandedIslandShape)
            .border(1.dp, ExpandedIslandBorder, ExpandedIslandShape).padding(horizontal = 14.dp, vertical = 12.dp),
    ) {
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.Top) {
            PreviewIslandBrandBadge(island.brandSource, island.tone, state.online)
            Column(Modifier.weight(1f).widthIn(max = 244.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                AnimatedContent(
                    targetState = showMetric,
                    transitionSpec = {
                        if (state.reduceMotion) EnterTransition.None togetherWith ExitTransition.None
                        else (fadeIn(AgentMotionSprings.swapSpec()) togetherWith fadeOut(AgentMotionSprings.swapSpec()))
                            .using(SizeTransform(clip = false) { _, _ -> AgentMotionSprings.selection() })
                    },
                    label = "超级岛展开模板切换",
                ) { metricMode ->
                    if (metricMode && island.metric != null) {
                        val metric = island.metric
                        val secVal = metric.secondaryStaticText ?: formatPreviewStopwatch(metric.stopwatchSince, state.referenceInstant)
                        Column(verticalArrangement = Arrangement.spacedBy(5.dp)) {
                            Text(island.metricTitle, color = ExpandedIslandTitleInk, style = MaterialTheme.typography.titleSmall,
                                fontWeight = FontWeight.Bold, maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis)
                            Text(island.subText, color = ExpandedIslandSubInk, style = tabularStyle(MaterialTheme.typography.labelSmall),
                                maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis)
                            Row(Modifier.fillMaxWidth().padding(top = 2.dp), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                                PreviewMetricColumn("${metric.primaryLabel} (${metric.primaryUnit})", metric.primaryCount.toString(), Modifier.weight(1f))
                                PreviewMetricColumn(metric.secondaryLabel, secVal, Modifier.weight(1.2f))
                            }
                        }
                    } else {
                        Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                            Text(island.title, color = ExpandedIslandTitleInk, style = MaterialTheme.typography.titleSmall,
                                fontWeight = FontWeight.Bold, maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis)
                            Text(island.subText, color = ExpandedIslandSubInk, style = tabularStyle(MaterialTheme.typography.labelSmall),
                                maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis)
                            Column(Modifier.padding(top = 2.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                                for (line in island.lines) {
                                    Text(line, color = ExpandedIslandBodyInk, style = tabularStyle(MaterialTheme.typography.bodySmall),
                                        maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun PreviewMetricColumn(label: String, value: String, modifier: Modifier = Modifier) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(1.dp)) {
        Text(label, color = ExpandedIslandSubInk, style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(value, color = ExpandedIslandTitleInk, style = tabularStyle(MaterialTheme.typography.headlineSmall), fontWeight = FontWeight.Bold, maxLines = 1)
    }
}

internal class DelayedRefCountedRegistration(
    private val register: () -> Unit,
    private val unregister: () -> Unit,
    private val scheduleUnregister: (Runnable) -> Unit,
    private val cancelScheduled: (Runnable) -> Unit,
) {
    private var activeCount = 0
    private var registered = false
    private val pendingUnregister = Runnable {
        if (activeCount == 0 && registered) { registered = false; unregister() }
    }
    val isRegistered: Boolean get() = registered

    fun acquire() {
        activeCount += 1; cancelScheduled(pendingUnregister)
        if (!registered) { registered = true; register() }
    }

    fun release() {
        if (activeCount == 0) return
        activeCount -= 1
        if (activeCount == 0 && registered) scheduleUnregister(pendingUnregister)
    }
}

private object PreviewScreenInteractiveHub {
    private const val UNREGISTER_GRACE_MS = 5_000L
    private val mainHandler = Handler(Looper.getMainLooper())
    private val interactiveState = mutableStateOf(true)
    private var appContext: Context? = null
    private var powerManager: PowerManager? = null
    private val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            interactiveState.value = when (intent.action) {
                Intent.ACTION_SCREEN_ON -> true
                Intent.ACTION_SCREEN_OFF -> false
                else -> powerManager?.isInteractive == true
            }
        }
    }
    private val registration = DelayedRefCountedRegistration(
        register = {
            val ctx = appContext ?: return@DelayedRefCountedRegistration
            interactiveState.value = powerManager?.isInteractive == true
            val filter = IntentFilter(Intent.ACTION_SCREEN_ON).apply { addAction(Intent.ACTION_SCREEN_OFF) }
            ctx.registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED)
        },
        unregister = {
            val ctx = appContext ?: return@DelayedRefCountedRegistration
            try { ctx.unregisterReceiver(receiver) } catch (_: IllegalArgumentException) {}
        },
        scheduleUnregister = { task -> mainHandler.postDelayed(task, UNREGISTER_GRACE_MS) },
        cancelScheduled = { task -> mainHandler.removeCallbacks(task) },
    )

    fun acquire(context: Context) {
        if (appContext == null) {
            val app = context.applicationContext ?: context
            appContext = app; powerManager = app.getSystemService(PowerManager::class.java)
        }
        registration.acquire()
    }

    fun release() = registration.release()
    val isInteractive: Boolean get() = interactiveState.value
}

@Composable
private fun rememberPreviewScreenInteractive(active: Boolean): Boolean {
    val context = LocalContext.current
    DisposableEffect(context, active) {
        if (active) {
            PreviewScreenInteractiveHub.acquire(context)
            onDispose { PreviewScreenInteractiveHub.release() }
        } else onDispose {}
    }
    return if (active) PreviewScreenInteractiveHub.isInteractive else true
}

@Composable
private fun PreviewCapsule(label: @Composable () -> Unit) {
    val shape = SoftGlassShapes.capsule
    Row(
        Modifier.background(IslandPureBlackGradient, shape).border(1.dp, IslandPureBlackBorder, shape)
            .heightIn(min = 28.dp).padding(horizontal = 10.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(painterResource(R.drawable.ic_agent_monitor), contentDescription = null, modifier = Modifier.size(14.dp), tint = Color.White)
        label()
    }
}

@Composable
private fun RollingCapsuleText(label: String?, animate: Boolean) {
    val style = MaterialTheme.typography.labelMedium
    val density = LocalDensity.current
    val labelWidth = with(density) { style.fontSize.toDp() * 5.8f }
    val labelHeight = with(density) { style.lineHeight.toDp() }
    Box(
        Modifier.width(labelWidth).height(labelHeight).clipToBounds().clearAndSetSemantics { text = AnnotatedString(label ?: "—") },
        contentAlignment = Alignment.CenterEnd,
    ) {
        if (!animate) CapsuleText(label) else {
            val travelPx = with(density) { 5.dp.toPx() }
            val blurStepPx = with(density) { 0.75.dp.toPx() }
            val blurSteps = remember(blurStepPx) { List(4) { step -> if (step == 0) null else BlurEffect(blurStepPx * step, blurStepPx * step) } }
            AnimatedContent(
                targetState = label,
                transitionSpec = { (EnterTransition.None togetherWith ExitTransition.None).using(null) },
                contentAlignment = Alignment.CenterEnd,
                label = "Capsule text",
            ) { currentLabel ->
                val progress = transition.animateFloat(transitionSpec = { AgentMotionSprings.swapSpec() }, label = "Capsule text offset") { state ->
                    when (state) { EnterExitState.PreEnter -> 1f; EnterExitState.Visible -> 0f; EnterExitState.PostExit -> -1f }
                }
                CapsuleText(currentLabel, Modifier.graphicsLayer {
                    val offset = progress.value; val magnitude = abs(offset)
                    translationY = travelPx * offset
                    alpha = (1f - magnitude).coerceIn(0f, 1f)
                    renderEffect = blurSteps[(magnitude * 3).roundToInt().coerceIn(0, 3)]
                })
            }
        }
    }
}

@Composable
private fun CapsuleText(text: String?, modifier: Modifier = Modifier) {
    val baseStyle = MaterialTheme.typography.labelMedium
    val style = remember(baseStyle) { tabularStyle(baseStyle).copy(fontWeight = FontWeight.SemiBold) }
    Text(text ?: "—", modifier = modifier, color = Color.White, style = style, maxLines = 1, softWrap = false, overflow = TextOverflow.Ellipsis)
}
