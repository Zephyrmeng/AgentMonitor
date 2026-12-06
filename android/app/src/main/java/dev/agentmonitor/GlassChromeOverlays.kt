package dev.agentmonitor

import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Paint
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.ClipOp
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.addOutline
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.graphics.withSaveLayer
import androidx.compose.ui.unit.dp
import top.yukonga.miuix.kmp.material.GlassShape

internal val statusBarFeather = 12.dp
internal val navigationRadius = 36.dp
private val navigationGlassShape = GlassShape(navigationRadius)

internal fun statusFeatherFraction(index: Int, offset: Int, featherPx: Float) =
    if (index > 0) 1f else (offset / featherPx).coerceIn(0f, 1f)

internal class NavigationArcMaskCache<Field, Feather>(
    private val canvasWidth: Float,
    private val radiusPx: Float,
    private val featherPx: Float,
    private val buildField: (Rect) -> Field,
    private val rebuildPath: (Rect) -> Unit,
    private val buildFeather: (Float, Float) -> Feather,
) {
    private var hasScene = false
    private var cachedScene = Rect.Zero
    private var cachedField: Field? = null

    private var hasPanel = false
    private var cachedPanel = Rect.Zero

    private var hasFeather = false
    private var cachedSolidTop = 0f
    private var cachedStart = 0f

    var solidTop: Float = 0f
        private set
    var start: Float = 0f
        private set
    var band: Rect = Rect.Zero
        private set
    var feather: Feather? = null
        private set

    fun fieldFor(scene: Rect): Field {
        val existing = cachedField
        if (hasScene && existing != null && scene == cachedScene) return existing
        cachedScene = scene
        hasScene = true
        return buildField(scene).also { cachedField = it }
    }

    fun updatePanel(panel: Rect): Boolean {
        if (panel.isEmpty) {
            hasPanel = false
            cachedPanel = Rect.Zero
            return false
        }
        if (!hasPanel || panel != cachedPanel) {
            rebuildPath(panel)
            cachedPanel = panel
            hasPanel = true
        }
        val nextSolidTop = panel.bottom - minOf(radiusPx, panel.height / 2f)
        val nextStart = nextSolidTop - featherPx
        if (!hasFeather || nextSolidTop != cachedSolidTop || nextStart != cachedStart) {
            cachedSolidTop = nextSolidTop
            cachedStart = nextStart
            solidTop = nextSolidTop
            start = nextStart
            band = Rect(0f, nextStart, canvasWidth, nextSolidTop)
            feather = buildFeather(nextStart, nextSolidTop)
            hasFeather = true
        }
        return true
    }
}

@Composable
internal fun Modifier.statusBarFeather(state: LazyListState): Modifier {
    val canvas = LocalSoftGlassColors.current.canvasBase
    val inset = WindowInsets.statusBars
    return drawWithCache {
        val top = inset.getTop(this).toFloat()
        val feather = statusBarFeather.toPx()
        val brush = Brush.verticalGradient(listOf(canvas, canvas.copy(alpha = 0f)), top, top + feather)
        onDrawWithContent {
            drawContent()
            val alpha = statusFeatherFraction(state.firstVisibleItemIndex, state.firstVisibleItemScrollOffset, feather)
            if (alpha > 0f) drawRect(brush, Offset(0f, top), Size(size.width, feather), alpha)
        }
    }
}

internal fun Modifier.navigationArcMask(
    colors: SoftGlassColors, tint: Boolean, sceneBounds: () -> Rect, bounds: () -> Rect,
): Modifier = drawWithCache {
    val path = Path()
    val paint = Paint()
    val cache = NavigationArcMaskCache<DrawScope.() -> Unit, Brush>(
        canvasWidth = size.width,
        radiusPx = navigationRadius.toPx(),
        featherPx = 8.dp.toPx(),
        buildField = { scene -> ambientField(colors, tint, scene) },
        rebuildPath = { panel ->
            path.rewind()
            path.addOutline(navigationGlassShape.createOutline(panel.size, layoutDirection, this@drawWithCache))
            path.translate(panel.topLeft)
        },
        buildFeather = { start, solidTop ->
            Brush.verticalGradient(listOf(Color.Transparent, Color.Black), start, solidTop)
        },
    )
    onDrawBehind {
        val panel = bounds()
        if (cache.updatePanel(panel)) {
            val field = cache.fieldFor(sceneBounds())
            val feather = cache.feather ?: return@onDrawBehind
            val solidTop = cache.solidTop
            val start = cache.start
            val band = cache.band
            clipPath(path, ClipOp.Difference) {
                clipRect(top = solidTop) { field() }
                // Apply the fade to the field alone. Its destination is never the captured scrolling page.
                clipRect(top = start, bottom = solidTop) {
                    drawContext.canvas.withSaveLayer(band, paint) {
                        field()
                        drawRect(feather, blendMode = BlendMode.DstIn)
                    }
                }
            }
        }
    }
}
