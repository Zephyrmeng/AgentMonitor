package dev.agentmonitor

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.ExitTransition
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner

@Composable
internal fun QrScannerDialog(
    onScanned: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val resolvedEffect = LocalResolvedEffect.current
    val reduceMotion = resolvedEffect.reduceMotion

    var hasCameraPermission by remember { mutableStateOf(hasCameraAccess(context)) }
    var permissionRequested by remember { mutableStateOf(false) }
    var cameraError by remember { mutableStateOf<String?>(null) }
    var scanError by remember { mutableStateOf<String?>(null) }
    var manualExpanded by remember { mutableStateOf(false) }
    var manualInput by remember { mutableStateOf("") }
    var manualError by remember { mutableStateOf<String?>(null) }
    var entered by remember { mutableStateOf(false) }
    var delivered by remember { mutableStateOf(false) }

    val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        hasCameraPermission = granted
        permissionRequested = true
    }

    LaunchedEffect(Unit) {
        entered = true
        if (!hasCameraPermission) {
            permissionLauncher.launch(Manifest.permission.CAMERA)
        }
    }

    DisposableEffect(lifecycleOwner, context) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                hasCameraPermission = hasCameraAccess(context)
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }

    fun deliverOnce(raw: String) {
        if (delivered) return
        delivered = true
        onScanned(raw.trim())
    }

    fun submitManual(raw: String) {
        if (delivered) return
        when (val parsed = PairingUriParser.parse(raw)) {
            is PairingParseResult.Success -> {
                manualError = null
                deliverOnce(raw)
            }
            is PairingParseResult.Failure -> manualError = parsed.reason
        }
    }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false),
    ) {
        AgentMonitorTheme(darkTheme = true, resolvedEffect = resolvedEffect) {
            ConfigureDialogEdgeToEdge(lightStatusBars = false, lightNavigationBars = false, clearPlatformDim = true)
            val colors = LocalSoftGlassColors.current
            AnimatedVisibility(
                visible = entered,
                enter = if (reduceMotion) EnterTransition.None
                else fadeIn(AgentMotionSprings.sheetInSpec()) + slideInVertically(AgentMotionSprings.sheetInSpec()) { it / 16 },
                exit = if (reduceMotion) ExitTransition.None
                else fadeOut(AgentMotionSprings.dismissOutSpec()) + slideOutVertically(AgentMotionSprings.dismissOutSpec()) { it / 12 },
            ) {
                Box(Modifier.fillMaxSize().background(colors.canvasBase)) {
                    if (hasCameraPermission && cameraError == null) {
                        QrCameraPreview(
                            onCandidateCode = { raw ->
                                if (delivered) {
                                    true
                                } else if (manualExpanded) {
                                    false
                                } else {
                                    when (val parsed = PairingUriParser.parse(raw)) {
                                        is PairingParseResult.Success -> {
                                            scanError = null
                                            deliverOnce(raw)
                                            true
                                        }
                                        is PairingParseResult.Failure -> {
                                            scanError = if (raw.trimStart().startsWith("agentmonitor://", ignoreCase = true)) {
                                                parsed.reason
                                            } else {
                                                "这不是 AgentMonitor 配对二维码，请对准电脑屏幕上的配对码。"
                                            }
                                            false
                                        }
                                    }
                                }
                            },
                            onCameraError = { cameraError = it },
                        )
                        QrViewfinderScrim(Modifier.fillMaxSize(), colors.accentPrimary)
                    } else {
                        SoftGlassAmbientCanvas(Modifier.fillMaxSize())
                    }

                    val cameraUnavailable = !hasCameraPermission || cameraError != null
                    val scrollableMode = cameraUnavailable || manualExpanded
                    Column(
                        Modifier.fillMaxSize()
                            .safeDrawingPadding()
                            .imePadding()
                            .padding(horizontal = SoftGlassSpacing.screenHorizontal, vertical = 12.dp),
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        QrScannerHeader(onDismiss)

                        if (scrollableMode) {
                            Column(
                                Modifier.fillMaxWidth()
                                    .weight(1f)
                                    .verticalScroll(rememberScrollState()),
                                verticalArrangement = Arrangement.spacedBy(12.dp),
                            ) {
                                if (cameraUnavailable) {
                                    QrCameraUnavailableCard(
                                        permissionDenied = !hasCameraPermission,
                                        permissionRequested = permissionRequested,
                                        cameraError = cameraError,
                                        compact = manualExpanded,
                                        onRequestPermission = { permissionLauncher.launch(Manifest.permission.CAMERA) },
                                        onOpenSettings = { openAppCameraSettings(context) },
                                    )
                                }
                                QrManualFallbackArea(
                                    expanded = manualExpanded,
                                    input = manualInput,
                                    error = manualError,
                                    reduceMotion = reduceMotion,
                                    onToggle = {
                                        manualExpanded = !manualExpanded
                                        manualError = null
                                    },
                                    onInputChange = {
                                        manualInput = it
                                        manualError = null
                                    },
                                    onPaste = {
                                        val clip = clipboardPairingText(context)
                                        if (clip.isBlank()) {
                                            manualError = "剪贴板为空，请先在电脑端点击「复制完整配对串」。"
                                        } else {
                                            manualInput = clip
                                            submitManual(clip)
                                        }
                                    },
                                    onConfirm = { submitManual(manualInput) },
                                )
                            }
                        } else {
                            Spacer(Modifier.weight(1f))
                            Column(
                                Modifier.fillMaxWidth(),
                                horizontalAlignment = Alignment.CenterHorizontally,
                                verticalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                QrGuidanceBanner(scanError, reduceMotion)
                                QrManualFallbackArea(
                                    expanded = false,
                                    input = manualInput,
                                    error = manualError,
                                    reduceMotion = reduceMotion,
                                    onToggle = {
                                        manualExpanded = true
                                        manualError = null
                                    },
                                    onInputChange = {},
                                    onPaste = {},
                                    onConfirm = {},
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun QrScannerHeader(onDismiss: () -> Unit) {
    val colors = LocalSoftGlassColors.current
    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.springPress(onClick = onDismiss)) {
            MonitorHeaderCapsule {
                Text("关闭", color = colors.textPrimary, style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.SemiBold)
            }
        }
        Text("扫码连接电脑", color = colors.textPrimary, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
        V3MetaChip("本地离线")
    }
}

@Composable
private fun QrCameraUnavailableCard(
    permissionDenied: Boolean,
    permissionRequested: Boolean,
    cameraError: String?,
    compact: Boolean = false,
    onRequestPermission: () -> Unit,
    onOpenSettings: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    V3GroupedCard(elevated = true) {
        if (compact) {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    V3ToneChip(if (permissionDenied) "需要相机权限" else "相机不可用", V3Tone.ATTENTION)
                    Text(
                        if (permissionDenied) "仅本地离线扫码，也可在下方粘贴配对链接" else (cameraError ?: "无法启动后置相机"),
                        color = colors.textSecondary,
                        style = MaterialTheme.typography.labelSmall,
                    )
                }
                if (permissionDenied) {
                    MonitorActionButton("授权", onRequestPermission, primary = false)
                }
            }
            return@V3GroupedCard
        }
        Column(
            Modifier.fillMaxWidth().padding(SoftGlassSpacing.cardPadding),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            V3ToneChip(if (permissionDenied) "需要相机权限" else "相机不可用", V3Tone.ATTENTION)
            Text(
                if (permissionDenied) "仅用于本地离线扫描电脑配对二维码" else "无法启动后置相机",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                cameraError ?: if (permissionRequested) {
                    "尚未授予相机权限。画面仅在手机本地识别二维码，不会保存或上传。你也可以点击底部小字直接输入配对链接。"
                } else {
                    "请在系统弹窗中允许访问相机，以扫描电脑屏幕上的配对二维码。"
                },
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
            )
            if (permissionDenied) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    MonitorActionButton("重新申请权限", onRequestPermission, Modifier.weight(1f), primary = true)
                    MonitorActionButton("系统设置", onOpenSettings, Modifier.weight(1f), primary = false)
                }
            }
        }
    }
}

@Composable
private fun QrGuidanceBanner(scanError: String?, reduceMotion: Boolean) {
    val colors = LocalSoftGlassColors.current
    AnimatedContent(
        targetState = scanError,
        transitionSpec = {
            if (reduceMotion) EnterTransition.None togetherWith ExitTransition.None
            else fadeIn(AgentMotionSprings.swapSpec()) togetherWith fadeOut(AgentMotionSprings.swapSpec())
        },
        label = "扫码提示切换",
    ) { err ->
        if (err != null) {
            V3ErrorBannerBox(err, maxLines = 3)
        } else {
            Text(
                "对准电脑端「手机与连接 → 连接手机（添加设备）」显示的二维码",
                modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp),
                color = colors.textSecondary,
                style = MaterialTheme.typography.bodySmall,
                textAlign = TextAlign.Center,
            )
        }
    }
}

@Composable
private fun QrManualFallbackArea(
    expanded: Boolean,
    input: String,
    error: String?,
    reduceMotion: Boolean,
    onToggle: () -> Unit,
    onInputChange: (String) -> Unit,
    onPaste: () -> Unit,
    onConfirm: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val chevronAngle by animateFloatAsState(
        targetValue = if (expanded) 90f else 0f,
        animationSpec = if (reduceMotion) snap() else AgentMotionSprings.disclosureSpec(),
        label = "手动输入展开方向",
    )
    Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            Modifier.springPress(onClick = onToggle).padding(horizontal = 12.dp, vertical = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(5.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                if (expanded) "收起手动输入" else "无法扫码？输入配对链接",
                color = colors.textSecondary,
                style = MaterialTheme.typography.labelMedium,
            )
            MonitorChevron(Modifier.graphicsLayer { rotationZ = chevronAngle }, color = colors.textSecondary)
        }
        AnimateCollapsible(expanded = expanded, reducedMotion = reduceMotion) {
            V3GroupedCard(elevated = true) {
                Column(
                    Modifier.fillMaxWidth().padding(14.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    SoftFilledField(
                        value = input,
                        onValueChange = onInputChange,
                        label = "配对链接（agentmonitor://pair?...）",
                        password = true,
                        keyboardType = KeyboardType.Uri,
                    )
                    error?.let { V3ErrorBannerBox(it, maxLines = 3) }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        MonitorActionButton("粘贴链接", onPaste, Modifier.weight(0.45f), primary = false)
                        MonitorActionButton("确认", onConfirm, Modifier.weight(0.55f), primary = true, enabled = input.isNotBlank())
                    }
                }
            }
        }
    }
}

private fun hasCameraAccess(context: Context): Boolean =
    ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED

private fun openAppCameraSettings(context: Context) {
    val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", context.packageName, null))
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    try {
        context.startActivity(intent)
    } catch (_: RuntimeException) {
    }
}
