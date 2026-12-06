package dev.agentmonitor

import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.Easing
import androidx.compose.animation.core.SpringSpec
import androidx.compose.animation.core.TweenSpec
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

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

@Composable
internal fun Modifier.springPress(enabled: Boolean = true, onClick: () -> Unit): Modifier {
    val interaction = remember { MutableInteractionSource() }
    if (LocalResolvedEffect.current.reduceMotion) return clickable(
        interactionSource = interaction, indication = null, enabled = enabled, role = Role.Button, onClick = onClick,
    )
    val pressed by interaction.collectIsPressedAsState()
    val scale = animateFloatAsState(
        targetValue = if (enabled && pressed) AgentMotionSprings.SCALE_PRESS else 1f,
        animationSpec = AgentMotionSprings.press(),
        label = "按压",
    )
    return graphicsLayer {
        scaleX = scale.value
        scaleY = scale.value
    }.clickable(interaction, indication = null, enabled = enabled, role = Role.Button, onClick = onClick)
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
