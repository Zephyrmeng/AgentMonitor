package dev.agentmonitor

import android.content.Context
import android.content.res.Configuration
import android.content.res.Resources
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RadialGradient
import android.graphics.RectF
import android.graphics.Shader
import android.util.LruCache
import androidx.annotation.DrawableRes
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.res.ResourcesCompat
import java.util.concurrent.ConcurrentHashMap
import kotlin.math.roundToInt
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

@Immutable
internal data class IslandIconSpec(
    val brand: WidgetAgentBrand?,
    @DrawableRes val haloDrawableRes: Int?,
    val ringColorArgb: Int,
    val online: Boolean,
)

internal fun nightUiModeBits(uiMode: Int): Int =
    (uiMode and Configuration.UI_MODE_NIGHT_MASK.inv()) or Configuration.UI_MODE_NIGHT_YES

internal fun resolveIslandIconSpec(
    brandSource: Source?,
    tone: StatusNotificationTone,
    online: Boolean,
): IslandIconSpec {
    if (!online) {
        return IslandIconSpec(null, R.drawable.ic_halo_agent_system_muted, StatusNotificationTone.MUTED.accentColor, false)
    }
    val mappedBrand = brandSource?.takeIf { it != Source.UNKNOWN }?.let(WidgetAgentBrand::from)
    return if (mappedBrand != null) {
        IslandIconSpec(mappedBrand, mappedBrand.iconRes, tone.accentColor, true)
    } else {
        IslandIconSpec(null, null, tone.accentColor, true)
    }
}

/** Synthesizes and caches dark-disc brand badges using forced night resources for Super Island large icons. */
internal class LiveUpdateIconFactory(maxEntries: Int = 16) {
    private val cache = object : LruCache<IslandIconSpec, Bitmap>(maxEntries) {}
    private val darkResourcesByDpi = ConcurrentHashMap<Int, Resources>()

    private fun darkResourcesFor(context: Context): Resources {
        val dpi = context.resources.configuration.densityDpi
        darkResourcesByDpi[dpi]?.let { return it }
        val appContext = context.applicationContext ?: context
        val appConfig = appContext.resources.configuration
        val resolved = if ((appConfig.uiMode and Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES &&
            appConfig.densityDpi == dpi
        ) {
            appContext.resources
        } else {
            val nightConfig = Configuration(context.resources.configuration).apply {
                uiMode = nightUiModeBits(uiMode)
            }
            appContext.createConfigurationContext(nightConfig).resources
        }
        return darkResourcesByDpi.putIfAbsent(dpi, resolved) ?: resolved
    }

    @Synchronized
    fun getOrCreate(context: Context, spec: IslandIconSpec, sizePx: Int = 96): Bitmap {
        cache.get(spec)?.takeIf { !it.isRecycled && it.width == sizePx }?.let { return it }
        return renderBadge(context, spec, sizePx).also { cache.put(spec, it) }
    }

    private fun renderBadge(context: Context, spec: IslandIconSpec, sizePx: Int): Bitmap {
        val bitmap = Bitmap.createBitmap(sizePx, sizePx, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        val center = sizePx / 2f
        val radius = center - 1f

        val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            shader = RadialGradient(
                center, center * 0.72f, radius * 1.15f,
                intArrayOf(0xFF232C3D.toInt(), 0xFF141923.toInt()), floatArrayOf(0f, 1f), Shader.TileMode.CLAMP,
            )
        }
        canvas.drawCircle(center, center, radius, bgPaint)

        val ringStroke = (sizePx * 0.032f).coerceAtLeast(2f)
        val ringPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE
            strokeWidth = ringStroke
            color = (spec.ringColorArgb and 0x00FFFFFF) or (0x8C shl 24)
        }
        canvas.drawCircle(center, center, radius - ringStroke * 0.5f, ringPaint)

        val resId = spec.haloDrawableRes
        if (resId != null) {
            val darkRes = darkResourcesFor(context)
            val inset = (sizePx * 0.14f).roundToInt()
            val dest = RectF(inset.toFloat(), inset.toFloat(), (sizePx - inset).toFloat(), (sizePx - inset).toFloat())
            val decoded = runCatching { BitmapFactory.decodeResource(darkRes, resId) }.getOrNull()
            if (decoded != null) {
                canvas.drawBitmap(decoded, null, dest, Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG))
            } else {
                val drawable = runCatching { ResourcesCompat.getDrawable(darkRes, resId, null)?.mutate() }.getOrNull()
                if (drawable != null) {
                    drawable.setBounds(inset, inset, sizePx - inset, sizePx - inset)
                    drawable.draw(canvas)
                } else {
                    drawAgentMonitorGlyph(canvas, sizePx)
                }
            }
        } else {
            drawAgentMonitorGlyph(canvas, sizePx)
        }
        return bitmap
    }

    private fun drawAgentMonitorGlyph(canvas: Canvas, sizePx: Int) {
        val scale = sizePx / 108f
        val arcRect = RectF(33.4f * scale, 33.4f * scale, 74.6f * scale, 74.6f * scale)
        val arcPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE; strokeWidth = 5.4f * scale; strokeCap = Paint.Cap.ROUND
        }
        arcPaint.color = 0xFF579DF8.toInt(); canvas.drawArc(arcRect, 205f, 32f, false, arcPaint)
        arcPaint.color = 0xFFF6A641.toInt(); canvas.drawArc(arcRect, 258f, 24f, false, arcPaint)
        arcPaint.color = 0xFF4BCE8B.toInt(); canvas.drawArc(arcRect, 303f, 32f, false, arcPaint)

        val pulse = Path().apply {
            moveTo(35.0f * scale, 55.3f * scale); lineTo(41.2f * scale, 55.3f * scale)
            quadTo(43.6f * scale, 55.3f * scale, 44.8f * scale, 53.1f * scale); lineTo(47.8f * scale, 47.1f * scale)
            quadTo(49.5f * scale, 43.7f * scale, 51.1f * scale, 47.2f * scale); lineTo(56.9f * scale, 63.4f * scale)
            quadTo(58.5f * scale, 66.9f * scale, 60.2f * scale, 63.5f * scale); lineTo(63.2f * scale, 57.5f * scale)
            quadTo(64.4f * scale, 55.3f * scale, 66.8f * scale, 55.3f * scale); lineTo(73.0f * scale, 55.3f * scale)
        }
        val pulsePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE; strokeWidth = 5.2f * scale
            strokeCap = Paint.Cap.ROUND; strokeJoin = Paint.Join.ROUND; color = 0xFFFFFFFF.toInt()
        }
        canvas.drawPath(pulse, pulsePaint)

        val basePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE; strokeWidth = 4.3f * scale
            strokeCap = Paint.Cap.ROUND; color = 0xFF8C96B5.toInt()
        }
        canvas.drawLine(49.6f * scale, 72.6f * scale, 58.4f * scale, 72.6f * scale, basePaint)
    }
}

@Composable
internal fun PreviewIslandBrandBadge(brandSource: Source?, tone: StatusNotificationTone, online: Boolean) {
    val context = LocalContext.current
    val spec = remember(brandSource, tone, online) { resolveIslandIconSpec(brandSource, tone, online) }
    val ringColor = remember(spec.ringColorArgb) { Color(spec.ringColorArgb).copy(alpha = 0.55f) }
    val resId = spec.haloDrawableRes
    val haloBitmap = if (resId != null) {
        AgentHaloBitmapCache.peek(context, dark = true, resId = resId) ?: produceState<ImageBitmap?>(null, resId) {
            val appCtx = context.applicationContext ?: context
            value = withContext(Dispatchers.IO) { AgentHaloBitmapCache.loadBlocking(appCtx, dark = true, resId = resId) }
        }.value
    } else null

    Box(
        Modifier.size(40.dp).clip(CircleShape)
            .background(Brush.radialGradient(listOf(Color(0xFF232C3D), Color(0xFF141923))), CircleShape)
            .border(1.5.dp, ringColor, CircleShape),
        contentAlignment = Alignment.Center,
    ) {
        if (resId != null) {
            if (haloBitmap != null) {
                Image(bitmap = haloBitmap, contentDescription = null, modifier = Modifier.size(30.dp), contentScale = ContentScale.Fit)
            }
        } else {
            androidx.compose.foundation.Canvas(Modifier.fillMaxSize()) {
                val s = size.minDimension / 108f
                val arcSize = Size(41.2f * s, 41.2f * s)
                val arcTopLeft = Offset(33.4f * s, 33.4f * s)
                val arcStroke = Stroke(width = 5.4f * s, cap = StrokeCap.Round)
                drawArc(Color(0xFF579DF8), 205f, 32f, false, arcTopLeft, arcSize, style = arcStroke)
                drawArc(Color(0xFFF6A641), 258f, 24f, false, arcTopLeft, arcSize, style = arcStroke)
                drawArc(Color(0xFF4BCE8B), 303f, 32f, false, arcTopLeft, arcSize, style = arcStroke)
                val pulse = androidx.compose.ui.graphics.Path().apply {
                    moveTo(35.0f * s, 55.3f * s); lineTo(41.2f * s, 55.3f * s)
                    quadraticTo(43.6f * s, 55.3f * s, 44.8f * s, 53.1f * s); lineTo(47.8f * s, 47.1f * s)
                    quadraticTo(49.5f * s, 43.7f * s, 51.1f * s, 47.2f * s); lineTo(56.9f * s, 63.4f * s)
                    quadraticTo(58.5f * s, 66.9f * s, 60.2f * s, 63.5f * s); lineTo(63.2f * s, 57.5f * s)
                    quadraticTo(64.4f * s, 55.3f * s, 66.8f * s, 55.3f * s); lineTo(73.0f * s, 55.3f * s)
                }
                drawPath(pulse, Color.White, style = Stroke(width = 5.2f * s, cap = StrokeCap.Round, join = StrokeJoin.Round))
            }
        }
    }
}
