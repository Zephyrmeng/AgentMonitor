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
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.tween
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
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.compose.currentStateAsState
import androidx.lifecycle.repeatOnLifecycle
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlinx.coroutines.delay

private val previewSample by lazy {
    requireNotNull(SampleScenarios.build(SampleScenario.RUNNING_AND_PENDING))
}

internal data class LiveUpdatePreviewState(
    val config: LiveUpdateConfig,
    val isSample: Boolean,
    val chips: List<String>,
    val reduceMotion: Boolean,
    val powerSave: Boolean,
    val dismissed: Boolean,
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
    val source = snapshot ?: previewSample.received.snapshot
    val sourceTransport = if (snapshot == null) previewSample.transport else transport
    val chips = if (shouldPromoteLiveUpdate(config.trigger, source)) {
        buildLiveUpdateChips(source, sourceTransport, config.mode)
    } else emptyList()
    return LiveUpdatePreviewState(config, snapshot == null, chips, reduceMotion, powerSave, session.dismissGeneration > 0)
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
    val effect = LocalResolvedEffect.current
    val state = remember(received, transport, session, effect.reduceMotion, signals.powerSaveMode) {
        buildLiveUpdatePreviewState(received?.snapshot, transport, session, effect.reduceMotion, signals.powerSaveMode)
    }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val lifecycleState by lifecycle.currentStateAsState()
    var visible by remember { mutableStateOf(false) }
    val resumed = lifecycleState == Lifecycle.State.RESUMED
    val canRotate = state.rotationKey(resumed = resumed, pageVisible = pageVisible && visible, screenInteractive = true).rotating
    val screenInteractive = rememberPreviewScreenInteractive(active = canRotate)
    val rotationKey = state.rotationKey(
        resumed = resumed,
        pageVisible = pageVisible && visible,
        screenInteractive = screenInteractive,
    )
    val tick = remember(lifecycle, rotationKey) { mutableIntStateOf(0) }
    LaunchedEffect(lifecycle, rotationKey) {
        if (rotationKey.rotating) lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            tick.intValue = 0
            runLiveUpdatePreviewRotation(rotationKey) { tick.intValue = it }
        }
    }

    val colors = LocalSoftGlassColors.current
    val slotShape = SoftGlassShapes.control
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Box(
            Modifier.fillMaxWidth()
                .onVisibilityChanged(minDurationMs = 0, minFractionVisible = .5f) { visible = it }
                .background(colors.textPrimary.copy(alpha = .045f), slotShape)
                .border(1.dp, colors.dividerSubtle, slotShape)
                .padding(horizontal = 8.dp, vertical = 6.dp),
        ) {
            Row(
                Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                PreviewCapsule(effect.useLightSurfaceTint) {
                    val text = state.chipText(tick.intValue, rotating = rotationKey.rotating)
                    RollingCapsuleText(text, animate = rotationKey.rotating)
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
                "轮播顺序：${state.chips.joinToString(" → ")}",
                modifier = Modifier.padding(horizontal = 8.dp), color = colors.textSecondary,
                style = MaterialTheme.typography.labelSmall, maxLines = 1, overflow = TextOverflow.Ellipsis,
            )
        }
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
        if (activeCount == 0 && registered) {
            registered = false
            unregister()
        }
    }

    val isRegistered: Boolean
        get() = registered

    fun acquire() {
        activeCount += 1
        cancelScheduled(pendingUnregister)
        if (!registered) {
            registered = true
            register()
        }
    }

    fun release() {
        if (activeCount == 0) return
        activeCount -= 1
        if (activeCount == 0 && registered) {
            scheduleUnregister(pendingUnregister)
        }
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
            try {
                ctx.unregisterReceiver(receiver)
            } catch (_: IllegalArgumentException) {
            }
        },
        scheduleUnregister = { task -> mainHandler.postDelayed(task, UNREGISTER_GRACE_MS) },
        cancelScheduled = { task -> mainHandler.removeCallbacks(task) },
    )

    fun acquire(context: Context) {
        if (appContext == null) {
            val app = context.applicationContext ?: context
            appContext = app
            powerManager = app.getSystemService(PowerManager::class.java)
        }
        registration.acquire()
    }

    fun release() {
        registration.release()
    }

    val isInteractive: Boolean
        get() = interactiveState.value
}

@Composable
private fun rememberPreviewScreenInteractive(active: Boolean): Boolean {
    val context = LocalContext.current
    DisposableEffect(context, active) {
        if (active) {
            PreviewScreenInteractiveHub.acquire(context)
            onDispose { PreviewScreenInteractiveHub.release() }
        } else {
            onDispose {}
        }
    }
    return if (active) PreviewScreenInteractiveHub.isInteractive else true
}

@Composable
private fun PreviewCapsule(lightTint: Boolean, label: @Composable () -> Unit) {
    val colors = LocalSoftGlassColors.current
    val shape = SoftGlassShapes.capsule
    val dark = colors == darkColors
    val top = if (dark) Color(0xFF20232A) else Color(0xFFFFFEFC)
    val bottom = if (dark) Color(0xFF101216) else Color(0xFFF1F0ED)
    val surface = if (lightTint) {
        Modifier.background(remember(top, bottom) { Brush.verticalGradient(listOf(top, bottom)) }, shape)
    } else Modifier.background(top, shape)
    Row(
        surface.border(1.dp, colors.lowFxBorder, shape).heightIn(min = 28.dp)
            .padding(horizontal = 9.dp, vertical = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(
            painterResource(R.drawable.ic_agent_monitor), contentDescription = null,
            modifier = Modifier.size(13.dp), tint = colors.textSecondary,
        )
        label()
    }
}

@Composable
private fun RollingCapsuleText(label: String?, animate: Boolean) {
    val style = MaterialTheme.typography.labelMedium
    val density = LocalDensity.current
    val labelWidth = with(density) { style.fontSize.toDp() * 6.5f }
    val labelHeight = with(density) { style.lineHeight.toDp() }
    Box(
        Modifier.width(labelWidth).height(labelHeight).clipToBounds()
            .clearAndSetSemantics { text = AnnotatedString(label ?: "—") },
        contentAlignment = Alignment.CenterStart,
    ) {
        if (!animate) {
            CapsuleText(label)
        } else {
            val travelPx = with(density) { 5.dp.toPx() }
            val blurStepPx = with(density) { 0.75.dp.toPx() }
            val blurSteps = remember(blurStepPx) {
                List(4) { step ->
                    val radius = blurStepPx * step
                    if (step == 0) null else BlurEffect(radius, radius)
                }
            }
            AnimatedContent(
                targetState = label,
                transitionSpec = { (EnterTransition.None togetherWith ExitTransition.None).using(null) },
                contentAlignment = Alignment.CenterStart,
                label = "Capsule text",
            ) { currentLabel ->
                val progress = transition.animateFloat(
                    transitionSpec = { tween(180, easing = FastOutSlowInEasing) }, label = "Capsule text offset",
                ) { state ->
                    when (state) {
                        EnterExitState.PreEnter -> 1f
                        EnterExitState.Visible -> 0f
                        EnterExitState.PostExit -> -1f
                    }
                }
                CapsuleText(currentLabel, Modifier.graphicsLayer {
                    val offset = progress.value
                    val magnitude = abs(offset)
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
    val colors = LocalSoftGlassColors.current
    val baseStyle = MaterialTheme.typography.labelMedium
    val style = remember(baseStyle) { tabularStyle(baseStyle) }
    val annotated = remember(text, colors) {
        val symbol = when {
            text == null -> null
            "待" in text -> "▲" to colors.attention
            "失败" in text -> "✕" to colors.failed
            "运行" in text -> "●" to colors.running
            else -> null
        }
        buildAnnotatedString {
            if (symbol != null) withStyle(SpanStyle(color = symbol.second)) { append(symbol.first + " ") }
            append(text ?: "—")
        }
    }
    Text(
        annotated,
        modifier = modifier,
        color = colors.textPrimary,
        style = style,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
    )
}
