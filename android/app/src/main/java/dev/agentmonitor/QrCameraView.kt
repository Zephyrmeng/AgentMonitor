package dev.agentmonitor

import android.util.Size
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.graphics.ClipOp
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipPath
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

@Composable
internal fun QrCameraPreview(
    onCandidateCode: (String) -> Boolean,
    onCameraError: (String) -> Unit,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val latestOnCandidate by rememberUpdatedState(onCandidateCode)
    val latestOnError by rememberUpdatedState(onCameraError)
    val previewView = remember {
        PreviewView(context).apply {
            scaleType = PreviewView.ScaleType.FILL_CENTER
            implementationMode = PreviewView.ImplementationMode.COMPATIBLE
        }
    }
    val handled = remember { AtomicBoolean(false) }

    DisposableEffect(lifecycleOwner, previewView) {
        val analyzerExecutor = Executors.newSingleThreadExecutor()
        val mainExecutor = ContextCompat.getMainExecutor(context)
        val decoder = QrCodeFrameDecoder()
        val providerFuture = ProcessCameraProvider.getInstance(context)
        var boundProvider: ProcessCameraProvider? = null
        var disposed = false

        providerFuture.addListener(
            {
                if (disposed) return@addListener
                try {
                    val provider = providerFuture.get()
                    boundProvider = provider
                    val preview = Preview.Builder().build().apply {
                        surfaceProvider = previewView.surfaceProvider
                    }
                    val resolutionSelector = ResolutionSelector.Builder()
                        .setResolutionStrategy(
                            ResolutionStrategy(Size(1280, 720), ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER),
                        )
                        .build()
                    val analysis = ImageAnalysis.Builder()
                        .setResolutionSelector(resolutionSelector)
                        .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                        .build()
                    analysis.setAnalyzer(analyzerExecutor) { proxy ->
                        try {
                            if (handled.get()) return@setAnalyzer
                            val plane = proxy.planes.firstOrNull() ?: return@setAnalyzer
                            val luminance = extractLuminancePlane(
                                plane.buffer,
                                proxy.width,
                                proxy.height,
                                plane.rowStride,
                                plane.pixelStride,
                            ) ?: return@setAnalyzer
                            val decoded = decoder.decodeLuminance(luminance, proxy.width, proxy.height) ?: return@setAnalyzer
                            mainExecutor.execute {
                                if (!disposed && !handled.get() && latestOnCandidate(decoded)) {
                                    handled.set(true)
                                }
                            }
                        } catch (_: RuntimeException) {
                            return@setAnalyzer
                        } finally {
                            proxy.close()
                        }
                    }
                    provider.unbindAll()
                    provider.bindToLifecycle(lifecycleOwner, CameraSelector.DEFAULT_BACK_CAMERA, preview, analysis)
                } catch (_: Exception) {
                    latestOnError("相机初始化失败，请关闭占用相机的应用后重试，或点击底部小字手动输入配对链接。")
                }
            },
            mainExecutor,
        )

        onDispose {
            disposed = true
            try {
                boundProvider?.unbindAll()
            } catch (_: RuntimeException) {
            }
            analyzerExecutor.shutdown()
        }
    }

    AndroidView(factory = { previewView }, modifier = Modifier.fillMaxSize())
}

@Composable
internal fun QrViewfinderScrim(modifier: Modifier, accent: Color) {
    val accentState = rememberUpdatedState(accent)
    Box(modifier.drawWithCache {
        val boxSize = (minOf(size.width, size.height) * 0.68f).coerceIn(190.dp.toPx(), 280.dp.toPx())
        val left = (size.width - boxSize) / 2f
        val top = (size.height - boxSize) * 0.44f
        val frame = Rect(left, top, left + boxSize, top + boxSize)
        val radius = 24.dp.toPx()
        val cutout = Path().apply {
            addRoundRect(RoundRect(frame, CornerRadius(radius, radius)))
        }
        val cornerLen = 28.dp.toPx()
        val cornerStroke = Stroke(width = 3.2.dp.toPx(), cap = StrokeCap.Round, join = StrokeJoin.Round)
        val outlineStroke = Stroke(width = 1.dp.toPx())
        val corners = Path().apply {
            moveTo(frame.left, frame.top + radius + cornerLen)
            lineTo(frame.left, frame.top + radius)
            arcTo(Rect(frame.left, frame.top, frame.left + 2 * radius, frame.top + 2 * radius), 180f, 90f, false)
            lineTo(frame.left + radius + cornerLen, frame.top)

            moveTo(frame.right - radius - cornerLen, frame.top)
            lineTo(frame.right - radius, frame.top)
            arcTo(Rect(frame.right - 2 * radius, frame.top, frame.right, frame.top + 2 * radius), 270f, 90f, false)
            lineTo(frame.right, frame.top + radius + cornerLen)

            moveTo(frame.right, frame.bottom - radius - cornerLen)
            lineTo(frame.right, frame.bottom - radius)
            arcTo(Rect(frame.right - 2 * radius, frame.bottom - 2 * radius, frame.right, frame.bottom), 0f, 90f, false)
            lineTo(frame.right - radius - cornerLen, frame.bottom)

            moveTo(frame.left + radius + cornerLen, frame.bottom)
            lineTo(frame.left + radius, frame.bottom)
            arcTo(Rect(frame.left, frame.bottom - 2 * radius, frame.left + 2 * radius, frame.bottom), 90f, 90f, false)
            lineTo(frame.left, frame.bottom - radius - cornerLen)
        }
        onDrawBehind {
            clipPath(cutout, ClipOp.Difference) {
                drawRect(Color(0xA60B1018))
            }
            drawPath(cutout, Color.White.copy(alpha = 0.24f), style = outlineStroke)
            drawPath(corners, accentState.value, style = cornerStroke)
        }
    })
}
