package dev.agentmonitor

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.Hyphens
import androidx.compose.ui.text.style.LineBreak
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

@Immutable
internal data class DiagnosticLogItem(val timestamp: String?, val message: String, val tone: V3Tone)

@Immutable
internal data class KeyedDiagnosticLog(val id: Long, val raw: String, val item: DiagnosticLogItem)

/** Assigns monotonic IDs to newest-first logs so prepending never invalidates existing LazyColumn item keys. */
internal class StableLogKeyTracker {
    private var nextId = 1L
    private var previousEntries: List<String> = emptyList()
    private var previousKeyed: List<KeyedDiagnosticLog> = emptyList()

    fun update(entries: List<String>): List<KeyedDiagnosticLog> {
        if (entries.isEmpty()) {
            previousEntries = emptyList(); previousKeyed = emptyList()
            return emptyList()
        }
        if (entries === previousEntries || entries == previousEntries) return previousKeyed
        val shift = findPrependShift(previousEntries, entries)
        val result = if (shift >= 0) {
            val overlap = minOf(previousKeyed.size, entries.size - shift)
            val startId = nextId
            nextId += shift
            ArrayList<KeyedDiagnosticLog>(entries.size).apply {
                for (i in 0 until shift) {
                    val raw = entries[i]
                    add(KeyedDiagnosticLog(startId + (shift - 1 - i), raw, parseDiagnosticLogEntry(raw)))
                }
                for (i in 0 until overlap) add(previousKeyed[i])
                for (i in (shift + overlap) until entries.size) {
                    val raw = entries[i]
                    add(KeyedDiagnosticLog(nextId++, raw, parseDiagnosticLogEntry(raw)))
                }
            }
        } else {
            entries.map { raw -> KeyedDiagnosticLog(nextId++, raw, parseDiagnosticLogEntry(raw)) }
        }
        previousEntries = entries
        previousKeyed = result
        return result
    }

    private fun findPrependShift(prev: List<String>, next: List<String>): Int {
        if (prev.isEmpty()) return -1
        for (shift in 0 until next.size) {
            val overlap = minOf(prev.size, next.size - shift)
            if (overlap <= 0) break
            if ((0 until overlap).all { i -> next[shift + i] == prev[i] }) return shift
        }
        return -1
    }
}

internal fun parseDiagnosticLogEntry(raw: String): DiagnosticLogItem {
    val trimmed = raw.trim()
    val split = trimmed.indexOf("  ")
    val (stamp, message) = if (split in 8..32) {
        trimmed.substring(0, split).trim() to trimmed.substring(split + 2).trim()
    } else null to trimmed
    val compactTime = stamp?.let { s ->
        val parts = s.split(' ')
        if (parts.size >= 2 && parts[1].length >= 5) parts[1].take(5) else s
    }
    val tone = when {
        "未连接" in message || "失败" in message || "拒绝" in message || "损坏" in message -> V3Tone.FAILED
        "重连" in message || "偏差" in message || "同步" in message -> V3Tone.ATTENTION
        "已连接" in message || "ms" in message -> V3Tone.ENDED
        else -> V3Tone.RUNNING
    }
    return DiagnosticLogItem(compactTime, message.ifEmpty { trimmed }, tone)
}

internal fun diagnosticsLiveUpdateSummary(liveUpdate: LiveUpdateDiagnostics): Pair<String, V3Tone> = when {
    !liveUpdate.apiSupported -> "不支持" to V3Tone.MUTED
    liveUpdate.canPostPromoted -> "已授权" to V3Tone.ENDED
    else -> "未授权" to V3Tone.ATTENTION
}

@Immutable
internal data class ActiveConnectionDiagnosticSummary(
    val heroTitle: String,
    val computerName: String,
    val modeLabel: String,
    val endpointLabel: String,
)

internal fun formatDiagnosticsActiveProfile(
    profile: ConnectionProfile?,
    connection: TransportState,
    activeDirectRoute: ActiveDirectRoute? = null,
): ActiveConnectionDiagnosticSummary {
    if (profile == null) {
        return ActiveConnectionDiagnosticSummary(
            heroTitle = connection.label,
            computerName = "尚未连接",
            modeLabel = "未配置",
            endpointLabel = "—",
        )
    }
    val matchedRoute = activeDirectRoute?.takeIf {
        profile.mode == ConnectionMode.LAN && it.profileId == profile.profileId
    }
    val endpoint = displayEndpoint(matchedRoute?.endpoint ?: profile.endpoint)
    val name = profile.displayName.trim().ifEmpty { endpoint }
    val modeLabel = matchedRoute?.channelLabel ?: profile.mode.label
    return ActiveConnectionDiagnosticSummary(
        heroTitle = name,
        computerName = name,
        modeLabel = modeLabel,
        endpointLabel = endpoint,
    )
}

@Composable
internal fun DiagnosticsScreen(
    current: ReceivedSnapshot?,
    connection: TransportState,
    activeProfile: ConnectionProfile?,
    retries: Int,
    logs: List<String>,
    liveUpdate: LiveUpdateDiagnostics,
    contentPadding: PaddingValues,
    onBack: () -> Unit,
    activeDirectRoute: ActiveDirectRoute? = null,
) {
    val snapshot = current?.snapshot
    val link = DisplayMapper.link(connection, snapshot)
    val context = LocalContext.current
    val activeSummary = remember(activeProfile, connection, activeDirectRoute) {
        formatDiagnosticsActiveProfile(activeProfile, connection, activeDirectRoute)
    }
    var settingsUnavailable by remember { mutableStateOf(false) }
    val listState = rememberLazyListState()
    val gap = Modifier.padding(bottom = SoftGlassSpacing.sectionGap)
    val logTracker = remember { StableLogKeyTracker() }
    val keyedLogs = remember(logs) { logTracker.update(logs) }
    val connectionFields = remember(connection, link, retries, activeSummary) {
        listOf(
            DiagnosticField("应用版本", "v${BuildConfig.VERSION_NAME} (${BuildConfig.VERSION_CODE})"),
            DiagnosticField("当前电脑", activeSummary.computerName),
            DiagnosticField("连接模式", activeSummary.modeLabel),
            DiagnosticField("连接地址", activeSummary.endpointLabel),
            DiagnosticField("Android API", DeviceInfo.apiLevel.toString()),
            DiagnosticField("系统构建", DeviceInfo.display, fullWidth = true),
            DiagnosticField("HyperOS／MIUI 属性", DeviceInfo.hyperOs ?: "系统未公开"),
            DiagnosticField("中继连接", connection.label),
            DiagnosticField("链路状态", DisplayMapper.health(link)),
            DiagnosticField("本进程重连次数", retries.toString()),
        )
    }
    val snapshotFields = remember(
        snapshot?.snapshotVersion, snapshot?.cursorSeq, snapshot?.generatedAt,
        snapshot?.dataAsOf, snapshot?.macLastSeenAt, current?.receivedAt,
    ) {
        listOf(
            DiagnosticField("快照版本", snapshot?.snapshotVersion?.toString() ?: "—"),
            DiagnosticField("游标", snapshot?.cursorSeq?.toString() ?: "—"),
            DiagnosticField("中继生成", DisplayMapper.time(snapshot?.generatedAt)),
            DiagnosticField("数据截至", DisplayMapper.time(snapshot?.dataAsOf)),
            DiagnosticField("电脑最近连接", DisplayMapper.time(snapshot?.macLastSeenAt)),
            DiagnosticField("本机接收", DisplayMapper.time(current?.receivedAt)),
        )
    }
    val liveUpdateFields = remember(liveUpdate) {
        listOf(
            DiagnosticField("系统支持", "apiSupported", liveUpdate.apiSupported),
            DiagnosticField("系统权限", "canPostPromoted", liveUpdate.canPostPromoted),
            DiagnosticField("具备可晋升特征", "hasPromotableCharacteristics", liveUpdate.hasPromotableCharacteristics),
            DiagnosticField("已请求晋升", "requestedPromotion", liveUpdate.requestedPromotion),
            DiagnosticField("通知已标记晋升", "activePromotedFlag", liveUpdate.activePromotedFlag),
            DiagnosticField("当前短文本", liveUpdate.chipText ?: "—", "chipText"),
            DiagnosticField(
                "轮播段",
                liveUpdate.chips.ifEmpty { listOf("—") }.joinToString(" → ") { chip ->
                    // Keep the count and the individual Han characters together when wrapping.
                    chip.replace(' ', '\u00A0').asIterable().joinToString("\u2060")
                },
                "chips",
            ),
        )
    }

    LazyColumn(
        Modifier.fillMaxSize().statusBarScrollScrim(listState),
        state = listState,
        contentPadding = contentPadding,
    ) {
        item("header", contentType = "diag-header") {
            Row(
                Modifier.fillMaxWidth().then(gap),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                MonitorBackButton(onBack)
                Text(
                    "连接与实时诊断", Modifier.weight(1f).semantics { heading() },
                    style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold,
                    maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
            }
        }
        item("hero", contentType = "diag-hero") {
            DiagnosticsHeroCard(link, activeProfile != null, retries, activeSummary, snapshot, gap)
        }
        item("metrics", contentType = "diag-metrics") {
            DiagnosticsMetricsGrid(snapshot, liveUpdate, gap)
        }
        item("connection", contentType = "diag-table") {
            DiagnosticsTable("设备与连接明细", connectionFields, gap)
        }
        item("snapshot", contentType = "diag-table") {
            DiagnosticsTable("快照与时间观测", snapshotFields, gap)
        }
        item("live-updates", contentType = "diag-live-updates") {
            DiagnosticsTable("实时胶囊诊断（Live Updates）", liveUpdateFields, gap) {
                if (liveUpdate.apiSupported) {
                    MonitorActionButton(
                        "前往系统授权页",
                        modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
                        primary = false,
                        onClick = {
                            settingsUnavailable = !openNotificationSettings(
                                context, context.monitor.notices.promotionSettingsIntent(),
                            )
                        },
                    )
                }
                if (settingsUnavailable) {
                    Text(
                        "系统未提供可打开的应用通知设置。", Modifier.padding(top = 6.dp),
                        color = LocalSoftGlassColors.current.textSecondary, style = MaterialTheme.typography.bodySmall,
                    )
                }
            }
        }
        item("log-heading", contentType = "log-heading") {
            Column(Modifier.fillMaxWidth().padding(start = 4.dp, end = 4.dp, bottom = 8.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        "近期生命周期与延迟", Modifier.semantics { heading() },
                        color = LocalSoftGlassColors.current.textSecondary,
                        style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold,
                    )
                    Text(
                        "${keyedLogs.size} 条", color = LocalSoftGlassColors.current.textTertiary,
                        style = tabularStyle(MaterialTheme.typography.labelMedium), fontWeight = FontWeight.SemiBold,
                    )
                }
                Text(
                    "延迟记到通知提交或小组件更新请求。锁屏和桌面实际可见时间由真机录屏核对。",
                    color = LocalSoftGlassColors.current.textTertiary, style = MaterialTheme.typography.bodySmall,
                )
            }
        }
        if (keyedLogs.isEmpty()) {
            item("log-empty", contentType = "log-empty") {
                MonitorCard(cornerRadius = 18.dp) {
                    Text("暂无延迟与生命周期记录。", color = LocalSoftGlassColors.current.textSecondary, style = MaterialTheme.typography.bodySmall)
                }
            }
        } else {
            itemsIndexed(keyedLogs, key = { _, entry -> entry.id }, contentType = { _, _ -> "log-row" }) { index, entry ->
                val parsed = entry.item
                val dotColor = v3ToneColors(parsed.tone).first
                V3TimelineSegment(dotColor = dotColor, first = index == 0, last = index == keyedLogs.lastIndex) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            parsed.message, Modifier.weight(1f),
                            color = LocalSoftGlassColors.current.textPrimary,
                            style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.Medium,
                        )
                        parsed.timestamp?.let { stamp ->
                            Text(
                                stamp, color = LocalSoftGlassColors.current.textTertiary,
                                style = tabularStyle(MaterialTheme.typography.labelSmall), maxLines = 1,
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun DiagnosticsHeroCard(
    link: LinkHealth, hasProfile: Boolean, retries: Int,
    activeSummary: ActiveConnectionDiagnosticSummary, snapshot: MonitorSnapshot?, modifier: Modifier,
) {
    val colors = LocalSoftGlassColors.current
    val tone = when (link) {
        LinkHealth.ONLINE -> V3Tone.RUNNING
        LinkHealth.COLLECTOR_STALE -> V3Tone.ATTENTION
        LinkHealth.RELAY_DISCONNECTED -> V3Tone.FAILED
        LinkHealth.UNSYNCED -> V3Tone.MUTED
    }
    val meta = remember(hasProfile, activeSummary, snapshot?.authorityId) {
        buildList {
            if (hasProfile) {
                add(activeSummary.modeLabel)
                if (activeSummary.endpointLabel != activeSummary.heroTitle) add(activeSummary.endpointLabel)
            }
            snapshot?.authorityId?.let { add("authority_id: ${DisplayMapper.alias(it)}") }
            add("V1 严格只读监控")
        }.joinToString(" · ")
    }
    MonitorCard(modifier = modifier, elevated = true, cornerRadius = 20.dp, insideMargin = PaddingValues(16.dp)) {
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    V3ToneChip("${DisplayMapper.healthSymbol(link)} ${link.overviewLabel()}", tone, prominent = true)
                    if (hasProfile) V3MetaChip(activeSummary.modeLabel)
                }
                Text(
                    "重连 $retries 次", color = colors.textTertiary,
                    style = tabularStyle(MaterialTheme.typography.labelMedium), fontWeight = FontWeight.SemiBold,
                )
            }
            Text(
                activeSummary.heroTitle, color = colors.textPrimary,
                style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold,
                maxLines = 2, overflow = TextOverflow.Ellipsis,
            )
            Text(meta, color = colors.textSecondary, style = MaterialTheme.typography.bodySmall.copy(fontFamily = FontFamily.Monospace))
        }
    }
}

@Composable
private fun DiagnosticsMetricsGrid(snapshot: MonitorSnapshot?, liveUpdate: LiveUpdateDiagnostics, modifier: Modifier) {
    val (luLabel, luTone) = diagnosticsLiveUpdateSummary(liveUpdate)
    val luColor = v3ToneColors(luTone).first
    Column(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            V3MetaTile("同步游标", snapshot?.cursorSeq?.let { "seq $it" } ?: "—", Modifier.weight(1f).fillMaxHeight(), monospace = true, tabular = true)
            V3MetaTile("快照版本", snapshot?.snapshotVersion?.let { "v$it" } ?: "—", Modifier.weight(1f).fillMaxHeight(), tabular = true)
        }
        Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            V3MetaTile("Android API", "API ${DeviceInfo.apiLevel}", Modifier.weight(1f).fillMaxHeight(), tabular = true)
            V3MetaTile("Live Updates", luLabel, Modifier.weight(1f).fillMaxHeight(), valueColor = luColor)
        }
    }
}

@Immutable
private data class DiagnosticField(
    val label: String, val value: String, val key: String? = null,
    val flag: Boolean? = null, val fullWidth: Boolean = false,
) {
    constructor(label: String, key: String, flag: Boolean) : this(label, if (flag) "是" else "否", key, flag)
}

@Composable
private fun DiagnosticsTable(
    title: String, fields: List<DiagnosticField>, modifier: Modifier = Modifier, footer: @Composable () -> Unit = {},
) {
    val colors = LocalSoftGlassColors.current
    V3GroupedCard(modifier) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 15.dp, vertical = 13.dp)) {
            Text(title, Modifier.padding(bottom = 6.dp), style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            fields.forEachIndexed { index, field ->
                if (index > 0) HorizontalDivider(thickness = 1.dp, color = colors.dividerSubtle)
                DiagnosticsFieldRow(field)
            }
            footer()
        }
    }
}

@Composable
private fun DiagnosticsFieldRow(field: DiagnosticField) {
    val colors = LocalSoftGlassColors.current
    val valueStyle = tabularStyle(MaterialTheme.typography.bodySmall)
    if (field.fullWidth) {
        Column(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(field.label, color = colors.textSecondary, style = MaterialTheme.typography.bodyMedium)
            Text(
                field.value,
                Modifier.fillMaxWidth().background(colors.staleSoft, SoftGlassShapes.badge).padding(horizontal = 10.dp, vertical = 8.dp),
                color = colors.textPrimary,
                style = valueStyle.copy(fontFamily = FontFamily.Monospace, lineBreak = LineBreak.Paragraph, hyphens = Hyphens.None),
            )
        }
        return
    }
    Row(Modifier.fillMaxWidth().padding(vertical = 9.dp), horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(field.label, color = colors.textSecondary, style = MaterialTheme.typography.bodyMedium)
            field.key?.let { Text(it, color = colors.textTertiary, style = MaterialTheme.typography.labelSmall) }
        }
        if (field.flag == null) {
            Text(
                field.value, Modifier.weight(1.25f), color = colors.textPrimary,
                style = valueStyle, fontWeight = FontWeight.SemiBold, textAlign = TextAlign.End,
            )
        } else {
            Text(
                field.value,
                Modifier.background(if (field.flag) colors.endedSoft else colors.staleSoft, SoftGlassShapes.badge).padding(horizontal = 10.dp, vertical = 4.dp),
                color = if (field.flag) colors.ended else colors.textSecondary, style = valueStyle, fontWeight = FontWeight.SemiBold,
            )
        }
    }
}
