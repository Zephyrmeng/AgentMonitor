package dev.agentmonitor

import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.AnimationVector1D
import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.Easing
import androidx.compose.animation.core.SpringSpec
import androidx.compose.animation.core.TweenSpec
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.IndicationNodeFactory
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.InteractionSource
import androidx.compose.foundation.interaction.PressInteraction
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.drawscope.ContentDrawScope
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.node.DelegatableNode
import androidx.compose.ui.node.DrawModifierNode
import androidx.compose.ui.node.ModifierNodeElement
import androidx.compose.ui.node.invalidateDraw
import androidx.compose.ui.platform.InspectorInfo
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

internal object AgentMotionSprings {
    const val SCALE_PRESS: Float = 0.97f
    const val SCALE_CHOICE: Float = 0.985f

    internal val easeSoft: Easing = CubicBezierEasing(0.215f, 0.61f, 0.355f, 1f)
    internal val easeAway: Easing = CubicBezierEasing(0.33f, 0.17f, 0.67f, 0.5f)
    internal val easeOut: Easing = CubicBezierEasing(0.23f, 1f, 0.32f, 1f)

    private val snapSpring: SpringSpec<Any> = spring(dampingRatio = 0.88f, stiffness = 503.6f)
    private val glideSpring: SpringSpec<Any> = spring(dampingRatio = 1.0f, stiffness = 223.8f)
    private val flowSpring: SpringSpec<Any> = spring(dampingRatio = 1.0f, stiffness = 157.9f)
    private val pressSpring: SpringSpec<Any> = spring(dampingRatio = 0.78f, stiffness = 550f)
    private val selectionSpring: SpringSpec<Any> = spring(dampingRatio = 0.87f, stiffness = 300f)
    private val reflowSpring: SpringSpec<Any> = spring(dampingRatio = 0.89f, stiffness = 500f)
    private val popSpring: SpringSpec<Any> = spring(dampingRatio = 0.74f, stiffness = 400f)
    private val disclosureTween: TweenSpec<Any> = tween(durationMillis = 350, easing = easeSoft)
    private val sheetInTween: TweenSpec<Any> = tween(durationMillis = 400, easing = easeSoft)
    private val dismissOutTween: TweenSpec<Any> = tween(durationMillis = 200, easing = easeAway)
    private val swapTween: TweenSpec<Any> = tween(durationMillis = 150, easing = easeOut)
    private val numberTween: TweenSpec<Any> = tween(durationMillis = 380, easing = easeSoft)

    // Existing calm springs retained for backward compatibility.
    @Suppress("UNCHECKED_CAST")
    fun <T> snap(): SpringSpec<T> = snapSpring as SpringSpec<T>
    @Suppress("UNCHECKED_CAST")
    fun <T> glide(): SpringSpec<T> = glideSpring as SpringSpec<T>
    @Suppress("UNCHECKED_CAST")
    fun <T> flow(): SpringSpec<T> = flowSpring as SpringSpec<T>

    // Animate UI v3 motion tokens tuned for composed HyperOS 4 feedback.
    @Suppress("UNCHECKED_CAST")
    fun <T> press(): SpringSpec<T> = pressSpring as SpringSpec<T>
    @Suppress("UNCHECKED_CAST")
    fun <T> selection(): SpringSpec<T> = selectionSpring as SpringSpec<T>
    @Suppress("UNCHECKED_CAST")
    fun <T> reflow(): SpringSpec<T> = reflowSpring as SpringSpec<T>
    @Suppress("UNCHECKED_CAST")
    fun <T> pop(): SpringSpec<T> = popSpring as SpringSpec<T>

    @Suppress("UNCHECKED_CAST")
    fun <T> disclosureSpec(): TweenSpec<T> = disclosureTween as TweenSpec<T>
    @Suppress("UNCHECKED_CAST")
    fun <T> sheetInSpec(): TweenSpec<T> = sheetInTween as TweenSpec<T>
    @Suppress("UNCHECKED_CAST")
    fun <T> dismissOutSpec(): TweenSpec<T> = dismissOutTween as TweenSpec<T>
    @Suppress("UNCHECKED_CAST")
    fun <T> swapSpec(): TweenSpec<T> = swapTween as TweenSpec<T>
    @Suppress("UNCHECKED_CAST")
    fun <T> numberSpec(): TweenSpec<T> = numberTween as TweenSpec<T>
}

internal class PressScaleIndication(private val pressedScale: Float) : IndicationNodeFactory {
    override fun create(interactionSource: InteractionSource): DelegatableNode =
        PressScaleNode(interactionSource, pressedScale, enabled = true)

    override fun equals(other: Any?): Boolean =
        other is PressScaleIndication && other.pressedScale == pressedScale

    override fun hashCode(): Int = pressedScale.hashCode()

    companion object {
        val Press = PressScaleIndication(AgentMotionSprings.SCALE_PRESS)
        val Choice = PressScaleIndication(AgentMotionSprings.SCALE_CHOICE)
    }
}

internal data class PressScaleElement(
    val interactionSource: InteractionSource,
    val pressedScale: Float,
    val enabled: Boolean,
) : ModifierNodeElement<PressScaleNode>() {
    override fun create(): PressScaleNode = PressScaleNode(interactionSource, pressedScale, enabled)

    override fun update(node: PressScaleNode) {
        node.update(interactionSource, pressedScale, enabled)
    }

    override fun InspectorInfo.inspectableProperties() {
        name = "pressScale"
        properties["pressedScale"] = pressedScale
        properties["enabled"] = enabled
    }
}

internal class PressScaleController(
    private var interactionSource: InteractionSource,
    private var pressedScale: Float,
    private var enabled: Boolean,
    private val scopeProvider: () -> CoroutineScope,
    private val isAttachedProvider: () -> Boolean,
    private val onInvalidate: () -> Unit,
    private val runAnimation: suspend (
        anim: Animatable<Float, AnimationVector1D>,
        target: Float,
        onFrame: (Float) -> Unit,
    ) -> Unit = { anim, target, onFrame ->
        anim.animateTo(targetValue = target, animationSpec = AgentMotionSprings.press()) { onFrame(value) }
    },
) {
    var currentScale: Float = 1f
        private set
    internal val hasAnimatable: Boolean get() = animatable != null
    internal val hasActiveAnimation: Boolean get() = animJob?.isActive == true
    private var pressCount: Int = 0
    private var animatable: Animatable<Float, AnimationVector1D>? = null
    private var collectJob: Job? = null
    private var animJob: Job? = null
    private var animGeneration: Long = 0L

    fun onAttach() {
        startCollecting()
    }

    fun onDetach() {
        collectJob?.cancel()
        collectJob = null
        cancelScaleAnimation()
        pressCount = 0
        currentScale = 1f
    }

    fun update(source: InteractionSource, targetScale: Float, isEnabled: Boolean) {
        val sourceChanged = interactionSource !== source
        val enabledChanged = enabled != isEnabled
        val scaleChanged = pressedScale != targetScale
        interactionSource = source
        pressedScale = targetScale
        enabled = isEnabled
        if (!isAttachedProvider()) return
        if (sourceChanged || enabledChanged) {
            pressCount = 0
            startCollecting()
            if (currentScale != 1f) {
                animateScaleTo(1f)
            } else {
                cancelScaleAnimation()
            }
        } else if (scaleChanged && pressCount > 0 && enabled) {
            animateScaleTo(pressedScale)
        }
    }

    private fun startCollecting() {
        collectJob?.cancel()
        collectJob = null
        if (!enabled || !isAttachedProvider()) return
        val source = interactionSource
        collectJob = scopeProvider().launch(start = CoroutineStart.UNDISPATCHED) {
            source.interactions.collect { interaction ->
                when (interaction) {
                    is PressInteraction.Press -> {
                        val wasPressed = pressCount > 0
                        pressCount++
                        if (!wasPressed) animateScaleTo(pressedScale)
                    }
                    is PressInteraction.Release, is PressInteraction.Cancel -> {
                        if (pressCount > 0) {
                            pressCount--
                            if (pressCount == 0) animateScaleTo(1f)
                        }
                    }
                }
            }
        }
    }

    private fun cancelScaleAnimation() {
        animGeneration++
        animJob?.cancel()
        animJob = null
        animatable = null
    }

    private fun animateScaleTo(target: Float) {
        if (!isAttachedProvider()) return
        if (target == 1f && currentScale == 1f) {
            cancelScaleAnimation()
            return
        }
        val gen = ++animGeneration
        animJob?.cancel()
        val anim = animatable ?: Animatable(currentScale).also { animatable = it }
        animJob = scopeProvider().launch {
            runAnimation(anim, target) { value ->
                if (isAttachedProvider() && animGeneration == gen && currentScale != value) {
                    currentScale = value
                    onInvalidate()
                }
            }
            if (isAttachedProvider() && animGeneration == gen) {
                animJob = null
                if (target == 1f && pressCount == 0 && animatable === anim) {
                    val changed = currentScale != 1f
                    currentScale = 1f
                    animatable = null
                    if (changed) onInvalidate()
                }
            }
        }
    }
}

internal class PressScaleNode(
    interactionSource: InteractionSource,
    pressedScale: Float,
    enabled: Boolean,
) : Modifier.Node(), DrawModifierNode {
    private val controller = PressScaleController(
        interactionSource = interactionSource,
        pressedScale = pressedScale,
        enabled = enabled,
        scopeProvider = { coroutineScope },
        isAttachedProvider = { isAttached },
        onInvalidate = { invalidateDraw() },
    )

    override fun onAttach() = controller.onAttach()

    override fun onDetach() = controller.onDetach()

    fun update(source: InteractionSource, targetScale: Float, isEnabled: Boolean) =
        controller.update(source, targetScale, isEnabled)

    override fun ContentDrawScope.draw() {
        val s = controller.currentScale
        if (s == 1f) {
            drawContent()
        } else {
            scale(scaleX = s, scaleY = s, pivot = center) {
                this@draw.drawContent()
            }
        }
    }
}

@Composable
internal fun Modifier.springPress(enabled: Boolean = true, onClick: () -> Unit): Modifier {
    val indication = if (!enabled || LocalResolvedEffect.current.reduceMotion) null else PressScaleIndication.Press
    return clickable(
        interactionSource = null,
        indication = indication,
        enabled = enabled,
        role = Role.Button,
        onClick = onClick,
    )
}

@Composable
internal fun SampleModeBanner(scenario: SampleScenario, onOpenPreview: () -> Unit, onExit: () -> Unit) {
    if (scenario == SampleScenario.NONE) return
    val colors = LocalSoftGlassColors.current
    Row(
        Modifier.fillMaxWidth().background(colors.staleSoft, SoftGlassShapes.capsule).padding(horizontal = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            "样张 · ${scenario.shortLabel}",
            Modifier.weight(1f),
            color = colors.textSecondary,
            style = MaterialTheme.typography.labelLarge,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        Text(
            "切换",
            Modifier.springPress(onClick = onOpenPreview).padding(horizontal = 12.dp, vertical = 8.dp),
            color = colors.accentPrimary,
            style = MaterialTheme.typography.labelLarge,
        )
        Text(
            "退出",
            Modifier.springPress(onClick = onExit).padding(horizontal = 12.dp, vertical = 8.dp),
            color = colors.textSecondary,
            style = MaterialTheme.typography.labelLarge,
        )
    }
}
