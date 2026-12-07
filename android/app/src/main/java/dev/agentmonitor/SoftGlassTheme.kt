package dev.agentmonitor

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.dp

@Immutable
data class SoftGlassColors(
    val canvasBase: Color,
    val canvasGlowPrimary: Color,
    val canvasGlowWarm: Color,
    val glassNavFillLowFx: Color,
    val cardFill: Color,
    val cardFillLowFx: Color,
    val cardElevatedFill: Color,
    val healthPillFill: Color,
    val cardBorder: Color,
    val lowFxBorder: Color,
    val dividerSubtle: Color,
    val textPrimary: Color,
    val textSecondary: Color,
    val textTertiary: Color,
    val running: Color,
    val runningSoft: Color,
    val attention: Color,
    val attentionSoft: Color,
    val failed: Color,
    val failedSoft: Color,
    val ended: Color,
    val endedSoft: Color,
    val stale: Color,
    val staleSoft: Color,
) {
    val accentPrimary get() = running
    val accentPrimarySoft get() = runningSoft
}

internal val lightColors = SoftGlassColors(
    canvasBase = Color(0xFFEEF3FA),
    canvasGlowPrimary = Color(0xFFCBDFFC).copy(alpha = .70f),
    canvasGlowWarm = Color(0xFFF5DCC6).copy(alpha = .56f),
    glassNavFillLowFx = Color(0xFFF7FAFF).copy(alpha = .96f),
    cardFill = Color.White.copy(alpha = .80f),
    cardFillLowFx = Color.White.copy(alpha = .98f),
    cardElevatedFill = Color.White.copy(alpha = .88f),
    healthPillFill = Color.White.copy(alpha = .82f),
    cardBorder = Color(0xFFA7B9D0).copy(alpha = .24f),
    lowFxBorder = Color(0xFFB5C2D4),
    dividerSubtle = Color(0xFF16243A).copy(alpha = .10f),
    textPrimary = Color(0xFF121C2D),
    textSecondary = Color(0xFF46566E),
    textTertiary = Color(0xFF516178),
    running = Color(0xFF1455C8), runningSoft = Color(0xFFE4EEFF),
    attention = Color(0xFF934900), attentionSoft = Color(0xFFFFF0DC),
    failed = Color(0xFFB52828), failedSoft = Color(0xFFFFE6E6),
    ended = Color(0xFF166844), endedSoft = Color(0xFFE2F6EC),
    stale = Color(0xFF5B687A), staleSoft = Color(0xFFEAEFF5),
)

internal val darkColors = SoftGlassColors(
    canvasBase = Color(0xFF0B1018),
    canvasGlowPrimary = Color(0xFF1D3559).copy(alpha = .68f),
    canvasGlowWarm = Color(0xFF3D281A).copy(alpha = .48f),
    glassNavFillLowFx = Color(0xFF18202D).copy(alpha = .96f),
    cardFill = Color(0xFF182130).copy(alpha = .78f),
    cardFillLowFx = Color(0xFF161E2B).copy(alpha = .98f),
    cardElevatedFill = Color(0xFF1D2738).copy(alpha = .86f),
    healthPillFill = Color(0xFF182130).copy(alpha = .84f),
    cardBorder = Color(0xFF9DB3D0).copy(alpha = .20f),
    lowFxBorder = Color(0xFF46566E),
    dividerSubtle = Color(0xFFE8F0FF).copy(alpha = .10f),
    textPrimary = Color(0xFFF1F5FC),
    textSecondary = Color(0xFFC0CDE0),
    textTertiary = Color(0xFF9EADC3),
    running = Color(0xFF6EA8FF), runningSoft = Color(0xFF1B3154),
    attention = Color(0xFFFFB35C), attentionSoft = Color(0xFF422A12),
    failed = Color(0xFFFF7D7D), failedSoft = Color(0xFF471C20),
    ended = Color(0xFF5ED39F), endedSoft = Color(0xFF15392A),
    stale = Color(0xFFA5B2C4), staleSoft = Color(0xFF242D3B),
)

object SoftGlassShapes {
    val capsule = RoundedCornerShape(999.dp)
    val control = RoundedCornerShape(14.dp)
    val container = RoundedCornerShape(24.dp)
    val card = RoundedCornerShape(18.dp)
    val badge = RoundedCornerShape(12.dp)
}

object SoftGlassSpacing {
    val screenHorizontal = 16.dp
    val cardPadding = 16.dp
    val sectionGap = 12.dp
    val itemGap = 10.dp
}

val LocalSoftGlassColors = staticCompositionLocalOf { lightColors }
val LocalDarkTheme = staticCompositionLocalOf { false }
val LocalResolvedEffect = staticCompositionLocalOf { ResolvedEffect(false, false, true, "已开启低效果样式") }

private val lightScheme = with(lightColors) {
    lightColorScheme(
        primary = accentPrimary, onPrimary = Color.White,
        primaryContainer = accentPrimarySoft, onPrimaryContainer = textPrimary,
        background = canvasBase, onBackground = textPrimary,
        surface = cardFill.copy(alpha = 1f), onSurface = textPrimary,
        surfaceVariant = staleSoft, onSurfaceVariant = textSecondary,
        outline = lowFxBorder, outlineVariant = dividerSubtle,
        error = failed, errorContainer = failedSoft, onErrorContainer = textPrimary,
    )
}

private val darkScheme = with(darkColors) {
    darkColorScheme(
        primary = accentPrimary, onPrimary = canvasBase,
        primaryContainer = accentPrimarySoft, onPrimaryContainer = textPrimary,
        background = canvasBase, onBackground = textPrimary,
        surface = cardFill.copy(alpha = 1f), onSurface = textPrimary,
        surfaceVariant = staleSoft, onSurfaceVariant = textSecondary,
        outline = lowFxBorder, outlineVariant = dividerSubtle,
        error = failed, errorContainer = failedSoft, onErrorContainer = textPrimary,
    )
}

@Composable
fun AgentMonitorTheme(darkTheme: Boolean, resolvedEffect: ResolvedEffect, content: @Composable () -> Unit) {
    val colors = if (darkTheme) darkColors else lightColors
    MaterialTheme(colorScheme = if (darkTheme) darkScheme else lightScheme) {
        CompositionLocalProvider(
            LocalSoftGlassColors provides colors,
            LocalDarkTheme provides darkTheme,
            LocalResolvedEffect provides resolvedEffect,
            LocalContentColor provides colors.textPrimary,
            content = content,
        )
    }
}

fun tabularStyle(base: TextStyle): TextStyle = base.copy(fontFeatureSettings = "tnum")
