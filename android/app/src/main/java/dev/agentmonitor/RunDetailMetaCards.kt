package dev.agentmonitor

import android.content.ClipData
import android.content.ClipboardManager
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.calculateEndPadding
import androidx.compose.foundation.layout.calculateStartPadding
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay

@Composable
internal fun RunDetailStickyTopBar(
    run: MonitorRun?,
    contentPadding: PaddingValues,
    scrolled: Boolean,
    onBack: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    val direction = LocalLayoutDirection.current
    val startPad = contentPadding.calculateStartPadding(direction)
    val endPad = contentPadding.calculateEndPadding(direction)
    val topPad = contentPadding.calculateTopPadding()

    Column(Modifier.fillMaxWidth().background(colors.canvasBase.copy(alpha = if (scrolled) 0.94f else 0f))) {
        Row(
            Modifier.fillMaxWidth()
                .padding(start = startPad, top = topPad, end = endPad, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            MonitorBackButton(onBack)
            Text(
                "实例详情",
                Modifier.weight(1f).semantics { heading() },
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Bold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (run != null) {
                MonitorHeaderCapsule {
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        AgentBrandHaloIcon(WidgetAgentBrand.from(run.source), visualSize = 15.dp)
                        Text(
                            DisplayMapper.source(run.source),
                            color = colors.textSecondary,
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 1,
                        )
                    }
                }
            }
            Row(
                Modifier.background(
                    if (LocalResolvedEffect.current.useLightSurfaceTint) colors.textPrimary.copy(alpha = 0.055f) else colors.staleSoft,
                    SoftGlassShapes.capsule,
                ).padding(horizontal = 8.dp, vertical = 5.dp),
                horizontalArrangement = Arrangement.spacedBy(4.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                V3LockIcon(colors.textTertiary, size = 11.dp)
                Text(
                    "V1 只读",
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                )
            }
        }
        if (scrolled) {
            HorizontalDivider(thickness = 0.75.dp, color = colors.dividerSubtle)
        }
    }
}

@Composable
internal fun RunMetadataSingleColumnCard(
    run: MonitorRun,
    projectLabel: String,
    optionalTiles: List<DetailMetaTile>,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val colors = LocalSoftGlassColors.current
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    var copyGeneration by remember(run.sessionId) { mutableIntStateOf(0) }
    val copied = copyGeneration > 0
    LaunchedEffect(run.sessionId, copyGeneration) {
        if (copyGeneration > 0) {
            delay(COPY_FEEDBACK_DURATION_MS)
            copyGeneration = 0
        }
    }
    val copySession: () -> Unit = {
        val clipboard = context.getSystemService(ClipboardManager::class.java)
        if (clipboard != null) {
            clipboard.setPrimaryClip(ClipData.newPlainText("AgentMonitor 会话 ID", run.sessionId))
            copyGeneration++
        }
    }
    val displayProject = remember(projectLabel) { formatBreakableProjectTitle(projectLabel) }
    val fullWorktree = remember(run.worktreeId) { formatBreakableProjectTitle(detailFullWorktreeDisplay(run)) }
    val displaySession = remember(run.sessionId) { formatBreakableProjectTitle(run.sessionId) }

    V3GroupedCard(modifier = modifier) {
        SingleColumnMetaRow(
            label = "归属项目",
            value = displayProject,
            monospace = false,
        )
        SettingsGroupDivider()
        SingleColumnMetaRow(
            label = "Git 工作树",
            value = fullWorktree,
            monospace = true,
        )
        SettingsGroupDivider()
        Row(
            Modifier.fillMaxWidth()
                .springPress(onClick = copySession)
                .padding(horizontal = 15.dp, vertical = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Text(
                    if (copied) "会话 ID · 已复制" else "会话 ID",
                    Modifier.semantics {
                        if (copied) liveRegion = LiveRegionMode.Polite
                    },
                    color = if (copied) colors.ended else colors.textSecondary,
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    displaySession,
                    color = colors.textPrimary,
                    style = MaterialTheme.typography.bodyMedium.copy(
                        fontFamily = FontFamily.Monospace,
                        fontSize = 13.sp,
                    ).withFriendlyHyphenBreak(),
                    fontWeight = FontWeight.Medium,
                )
            }
            AnimateCopyButton(
                textToCopy = run.sessionId,
                contentDescription = "复制完整会话 ID ${run.sessionId}",
                reducedMotion = reduceMotion,
                copiedOverride = copied,
            )
        }
        for (tile in optionalTiles) {
            SettingsGroupDivider()
            SingleColumnMetaRow(
                label = tile.label,
                value = remember(tile.value) { formatBreakableProjectTitle(tile.value) },
                monospace = tile.monospace,
            )
        }
    }
}

@Composable
private fun SingleColumnMetaRow(
    label: String,
    value: String,
    monospace: Boolean,
) {
    val colors = LocalSoftGlassColors.current
    Column(
        Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(3.dp),
    ) {
        Text(
            label,
            color = colors.textSecondary,
            style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.SemiBold,
        )
        val baseStyle = if (monospace) {
            MaterialTheme.typography.bodyMedium.copy(fontFamily = FontFamily.Monospace, fontSize = 13.sp)
        } else {
            MaterialTheme.typography.bodyMedium
        }
        Text(
            value,
            color = colors.textPrimary,
            style = baseStyle.withFriendlyHyphenBreak(),
            fontWeight = FontWeight.SemiBold,
        )
    }
}
