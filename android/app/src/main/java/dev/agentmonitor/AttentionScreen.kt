package dev.agentmonitor

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp

private const val ATTENTION_READ_ONLY_NOTICE =
    "V1 严格只读监控：手机端仅展示状态与阻塞时长，审批确认或重试请在电脑端原会话中执行。"

@Composable
internal fun AttentionScreen(
    snapshot: MonitorSnapshot?,
    queue: AttentionQueue,
    scenario: SampleScenario,
    contentPadding: PaddingValues,
    active: Boolean,
    visible: Boolean,
    onOpenPreview: () -> Unit,
    onExitSample: () -> Unit,
    onLoadSample: () -> Unit,
    onConnect: () -> Unit,
    onOverview: () -> Unit,
    onDiagnostics: () -> Unit,
    onRun: (runId: String, requestKey: String?) -> Unit,
    onAcknowledgeAllFailures: (() -> Unit)? = null,
    onScrollCompactChange: (Boolean) -> Unit = {},
    controlState: ControlState = ControlState(),
    isDirectLan: Boolean = false,
    inFlightActionIds: Set<String> = emptySet(),
    onOpenControlAction: (PendingControlAction) -> Unit = {},
) {
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    val titles = remember(snapshot) { SnapshotTitles(snapshot?.runs.orEmpty(), snapshot?.projects.orEmpty()) }
    val entries = remember(queue) { queue.listEntries() }
    val latest = remember(entries) { buildAttentionRows(entries) }
    val highlights = rememberRunHighlights(snapshot, scenario, visible, entries)
    val controlActions = remember(scenario, controlState, isDirectLan) {
        if (scenario == SampleScenario.NONE) controlState.visibleActions(isDirectLan) else emptyList()
    }
    ReadingAnchorList(
        latest, ReadingContext(snapshot?.authorityId, scenario), contentPadding, AttentionRow::currentKey,
        retainOrder = { buildAttentionRows(entries, it) }, countInsertion = { it is AttentionRow.Entry },
        anchorKey = AttentionRow::anchorKey,
    ) { listState, presented ->
        ReportScrollCompact(listState, active = visible, onScrollCompactChange = onScrollCompactChange)
        val sectionCounts = remember(presented) { attentionSectionCounts(presented) }
        val reflowSpec = remember { AgentMotionSprings.reflow<IntOffset>() }
        LazyColumn(
            Modifier.fillMaxSize().statusBarScrollScrim(listState),
            state = listState,
            contentPadding = contentPadding,
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            item("heading", contentType = "page-heading") {
                Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    if (scenario != SampleScenario.NONE) {
                        SampleModeBanner(scenario, onOpenPreview, onExitSample)
                    }
                    MonitorPageHeading("关注事项") {
                        val (label, tone) = when {
                            snapshot == null -> "尚无快照" to V3Tone.MUTED
                            queue.totalBadgeCount == 0L -> "已清空" to V3Tone.ENDED
                            queue.hasFailure -> queue.countsLabel() to V3Tone.FAILED
                            else -> queue.countsLabel() to V3Tone.ATTENTION
                        }
                        V3ToneChip(label, tone)
                    }
                }
            }
            if (controlActions.isNotEmpty()) {
                item("control-actions-heading", contentType = "control-heading") {
                    Row(
                        Modifier.fillMaxWidth().padding(start = 4.dp, end = 4.dp, top = 8.dp, bottom = 2.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            "可执行远程控制",
                            Modifier.semantics { heading() },
                            color = LocalSoftGlassColors.current.textSecondary,
                            style = MaterialTheme.typography.titleSmall,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            "${controlActions.size} 项",
                            color = LocalSoftGlassColors.current.textTertiary,
                            style = tabularStyle(MaterialTheme.typography.labelMedium),
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                }
                items(controlActions, key = { "ctrl:${it.actionId}" }, contentType = { "control-action" }) { action ->
                    PendingControlActionCard(
                        action = action,
                        controllable = controlState.isActionControllable(action, isDirectLan),
                        submitting = action.actionId in inFlightActionIds,
                        onOpen = onOpenControlAction,
                    )
                }
            }
            items(presented, key = AttentionRow::renderKey, contentType = { it::class }) { row ->
                when (row) {
                    is AttentionRow.Header -> {
                        val count = sectionCounts[row.state] ?: 0
                        AttentionSectionHeader(
                            state = row.state,
                            title = row.title,
                            count = count,
                            onAcknowledgeAll = if (row.state == WorkState.FAILED && count >= 1) {
                                onAcknowledgeAllFailures
                            } else null,
                        )
                    }
                    is AttentionRow.Entry -> {
                        val entry = row.entry
                        val staleRef = snapshot?.generatedAt ?: snapshot?.dataAsOf
                        val urgentTime = remember(entry, snapshot?.dataAsOf, staleRef) {
                            attentionUrgentTimeLabel(entry, snapshot?.dataAsOf, referenceAt = staleRef)
                        }
                        val errorText = remember(entry.run) { attentionErrorBoxText(entry.run) }
                        val modifier = if (reduceMotion) Modifier else Modifier.animateItem(
                            placementSpec = reflowSpec,
                            fadeOutSpec = AgentMotionSprings.dismissOutSpec(),
                        )
                        AttentionCard(
                            run = entry.run,
                            state = entry.state,
                            urgentTime = urgentTime,
                            errorText = errorText,
                            titles = titles,
                            modifier = modifier
                                .springPress { onRun(entry.run.runId, entry.pending?.entryKey) }
                                .runHighlight(highlights[entry.key]),
                        )
                    }
                }
            }
            if (queue.unresolvedCount > 0) item("missing-details", contentType = "missing-details") {
                MonitorCard(cornerRadius = 18.dp) {
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            "当前快照报告有 ${queue.unresolvedCount} 项待关注，但实例明细暂缺，请稍后刷新或打开诊断查看。",
                            style = MaterialTheme.typography.bodyMedium,
                        )
                        MonitorActionButton("打开诊断", onClick = onDiagnostics, primary = false, modifier = Modifier.fillMaxWidth())
                    }
                }
            }
            if (queue.totalBadgeCount == 0L && controlActions.isEmpty()) item("empty", contentType = "empty-card") {
                AttentionEmptyCard(
                    snapshot = snapshot,
                    active = active,
                    onConnect = onConnect,
                    onLoadSample = onLoadSample,
                    onOverview = onOverview,
                )
            } else item("readonly-notice", contentType = "readonly-notice") {
                val directReady = isDirectLan && controlState.controlEnabled &&
                    controlState.deviceScope != ControlScope.READ_ONLY
                V3ReadOnlyNotice(
                    if (directReady) {
                        "在线直连轻量控制已就绪：可点击上方待决控制卡安全审批或回复，电脑本地操作随时优先。"
                    } else {
                        ATTENTION_READ_ONLY_NOTICE
                    },
                    Modifier.padding(top = 4.dp),
                )
            }
        }
    }
}

@Composable
private fun AttentionSectionHeader(
    state: WorkState,
    title: String,
    count: Int,
    onAcknowledgeAll: (() -> Unit)? = null,
) {
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val dotColor = if (state == WorkState.FAILED) colors.failed else colors.attention
    Row(
        Modifier.fillMaxWidth().padding(start = 4.dp, end = 4.dp, top = 8.dp, bottom = 2.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Row(
            horizontalArrangement = Arrangement.spacedBy(7.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(Modifier.size(7.dp).background(dotColor, CircleShape))
            Text(
                title,
                Modifier.semantics { heading() },
                color = colors.textSecondary,
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.Bold,
            )
        }
        Row(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "$count 项",
                color = colors.textTertiary,
                style = tabularStyle(MaterialTheme.typography.labelMedium),
                fontWeight = FontWeight.SemiBold,
            )
            if (onAcknowledgeAll != null) {
                val fill = if (tint) colors.textPrimary.copy(alpha = 0.06f) else colors.staleSoft
                val borderMod = if (tint) Modifier else Modifier.border(1.dp, colors.lowFxBorder, SoftGlassShapes.capsule)
                Box(
                    Modifier
                        .heightIn(min = 32.dp)
                        .springPress(onClick = onAcknowledgeAll)
                        .background(fill, SoftGlassShapes.capsule)
                        .then(borderMod)
                        .padding(horizontal = 10.dp, vertical = 4.dp)
                        .semantics { contentDescription = "将全部 $count 项失败标记为已读" },
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        "全部已读",
                        color = colors.accentPrimary,
                        style = MaterialTheme.typography.labelMedium,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                    )
                }
            }
        }
    }
}

@Composable
private fun AttentionCard(
    run: MonitorRun,
    state: WorkState,
    urgentTime: String,
    errorText: String?,
    titles: SnapshotTitles,
    modifier: Modifier,
) {
    val colors = LocalSoftGlassColors.current
    val railColor = if (state == WorkState.FAILED) colors.failed else colors.attention
    val primaryTitle = remember(run) { runPrimaryTitle(run) }
    val projectLabel = remember(run, titles) { titles.projectFor(run) }
    val disambiguation = remember(run, titles) { attentionDisambiguationTag(run, titles) }
    val errorMaxLines = if (LocalDensity.current.fontScale > 1.2f) 2 else 1
    MonitorCard(
        modifier = modifier,
        cornerRadius = 18.dp,
        insideMargin = PaddingValues(horizontal = 14.dp, vertical = 13.dp),
    ) {
        Row(
            Modifier.fillMaxWidth()
                .drawWithCache {
                    val stroke = 3.dp.toPx()
                    val x = stroke / 2f
                    val startOffset = Offset(x, x)
                    val endOffset = Offset(x, (size.height - x).coerceAtLeast(x))
                    onDrawBehind {
                        drawLine(railColor, startOffset, endOffset, stroke, StrokeCap.Round)
                    }
                }
                .padding(start = 13.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.Top,
                ) {
                    Text(
                        text = primaryTitle,
                        modifier = Modifier.weight(1f),
                        color = colors.textPrimary,
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 2,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        text = urgentTime,
                        color = railColor,
                        style = tabularStyle(MaterialTheme.typography.labelMedium),
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                    )
                }
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                    itemVerticalAlignment = Alignment.CenterVertically,
                ) {
                    V3StatusChip(state)
                    V3MetaChip(projectLabel)
                    V3MetaChip(DisplayMapper.source(run.source))
                    disambiguation?.let { V3MetaChip(it) }
                    run.worktreeId?.let { V3WorktreeTag(it) }
                }
                if (errorText != null) {
                    V3ErrorBannerBox(errorText, maxLines = errorMaxLines)
                } else if (state == WorkState.FAILED) {
                    Text(
                        "未上报具体失败原因",
                        color = colors.failed,
                        style = MaterialTheme.typography.bodySmall,
                        fontWeight = FontWeight.Medium,
                    )
                }
            }
            MonitorChevron()
        }
    }
}

@Composable
private fun AttentionEmptyCard(
    snapshot: MonitorSnapshot?,
    active: Boolean,
    onConnect: () -> Unit,
    onLoadSample: () -> Unit,
    onOverview: () -> Unit,
) {
    val colors = LocalSoftGlassColors.current
    MonitorCard(
        cornerRadius = 22.dp,
        insideMargin = PaddingValues(horizontal = 20.dp, vertical = 26.dp),
    ) {
        Column(
            Modifier.fillMaxWidth(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (snapshot == null) {
                Box(
                    Modifier.size(44.dp).background(colors.runningSoft, CircleShape),
                    contentAlignment = Alignment.Center,
                ) {
                    AttentionConnectPromptIcon(colors.running, size = 22.dp)
                }
                Text(
                    "尚无监控快照",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    textAlign = TextAlign.Center,
                )
                Text(
                    "连接电脑后，待审批、待答复与未读失败实例会按优先级实时汇总在这里（严格只读，不干预电脑端运行）。",
                    color = colors.textSecondary,
                    style = MaterialTheme.typography.bodySmall,
                    textAlign = TextAlign.Center,
                )
                Row(
                    Modifier.fillMaxWidth().padding(top = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    MonitorActionButton("连接电脑", onClick = onConnect, modifier = Modifier.weight(1f))
                    MonitorActionButton(
                        "体验演示",
                        onClick = onLoadSample,
                        modifier = Modifier.weight(1f),
                        primary = false,
                        enabled = !active,
                    )
                }
            } else {
                Box(
                    Modifier.size(44.dp).background(colors.endedSoft, CircleShape),
                    contentAlignment = Alignment.Center,
                ) {
                    V3CheckIcon(colors.ended, size = 22.dp)
                }
                Text(
                    "当前无待处理项或未读失败",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    textAlign = TextAlign.Center,
                )
                val subtitle = remember(snapshot) { attentionEmptySubtitle(snapshot) }
                Text(
                    subtitle,
                    color = colors.textSecondary,
                    style = tabularStyle(MaterialTheme.typography.bodySmall),
                    textAlign = TextAlign.Center,
                )
                MonitorActionButton(
                    "查看全部项目",
                    onClick = onOverview,
                    primary = false,
                    modifier = Modifier.padding(top = 4.dp),
                )
            }
        }
    }
}

@Composable
private fun AttentionConnectPromptIcon(color: Color, size: androidx.compose.ui.unit.Dp) {
    Spacer(
        Modifier.size(size).drawWithCache {
            val strokeW = 1.8.dp.toPx()
            val stroke = Stroke(strokeW, cap = StrokeCap.Round)
            val leftCenter = Offset(this.size.width * 0.27f, this.size.height * 0.62f)
            val rightCenter = Offset(this.size.width * 0.73f, this.size.height * 0.38f)
            val nodeR = this.size.minDimension * 0.14f
            onDrawBehind {
                drawCircle(color, radius = nodeR, center = leftCenter, style = stroke)
                drawCircle(color, radius = nodeR, center = rightCenter, style = stroke)
                drawLine(
                    color = color,
                    start = Offset(leftCenter.x + nodeR * 0.75f, leftCenter.y - nodeR * 0.55f),
                    end = Offset(rightCenter.x - nodeR * 0.75f, rightCenter.y + nodeR * 0.55f),
                    strokeWidth = strokeW,
                    cap = StrokeCap.Round,
                )
            }
        },
    )
}
