package dev.agentmonitor

import androidx.compose.runtime.Immutable
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

internal enum class QuotaStateBadge(val label: String, val tone: V3Tone) {
    CACHED("缓存", V3Tone.MUTED),
    AUTH_EXPIRED("登录过期", V3Tone.ATTENTION),
    PROBE_ERROR("查询失败", V3Tone.FAILED);

    companion object {
        fun fromQuotaState(quotaState: String?): QuotaStateBadge? = when (quotaState) {
            "stale" -> CACHED
            "auth_expired" -> AUTH_EXPIRED
            "probe_error" -> PROBE_ERROR
            else -> null
        }
    }
}

enum class QuotaLowAlertThreshold(val pct: Int, val storageKey: String, val label: String) {
    PCT_10(10, "10", "10%"),
    PCT_20(20, "20", "20%"),
    PCT_30(30, "30", "30%");

    companion object {
        fun fromStorage(raw: String?): QuotaLowAlertThreshold =
            entries.firstOrNull { it.storageKey == raw } ?: PCT_20
    }
}

@Immutable
internal data class QuotaLowAlertCandidate(
    val profileScope: String,
    val source: Source,
    val displayName: String,
    val poolKey: String,
    val poolLabel: String,
    val remainingPct: Int,
    val resetAtKey: String,
    val resetDisplay: String?,
) {
    val notificationTag: String get() = "quota_low:$profileScope:${source.wireName}:$poolKey"
}

@Serializable
internal data class StoredLowQuotaRecord(
    val resetAtKey: String,
    val thresholdPct: Int,
)

internal const val QUOTA_LOW_ALERT_HYSTERESIS_PCT = 5
private const val QUOTA_LOW_ALERT_STORAGE_KEY = "quota_low_alert_dedup_v1"
private const val MAX_STORED_QUOTA_ALERT_RECORDS = 128

internal class QuotaLowAlertStore(
    private val storage: StringStorage,
) {
    private val records = LinkedHashMap<String, StoredLowQuotaRecord>().apply {
        val raw = storage.read(QUOTA_LOW_ALERT_STORAGE_KEY)
        if (!raw.isNullOrBlank()) {
            runCatching { Json.decodeFromString<Map<String, StoredLowQuotaRecord>>(raw) }
                .getOrNull()
                ?.forEach { (k, v) -> put(k, v) }
        }
    }

    @Synchronized
    fun evaluate(
        profileScope: String,
        usage: UsageSummary?,
        enabled: Boolean,
        threshold: QuotaLowAlertThreshold,
        referenceNow: Instant?,
        zone: ZoneId = ZoneId.systemDefault(),
        today: LocalDate = LocalDate.now(zone),
    ): List<QuotaLowAlertCandidate> {
        if (!enabled || usage == null || profileScope.isBlank()) return emptyList()
        val dedupedSources = deduplicateQuotaSources(usage.sources)
        if (dedupedSources.isEmpty()) return emptyList()

        var dirty = false
        val triggered = mutableListOf<QuotaLowAlertCandidate>()
        val recoveryFloor = (threshold.pct + QUOTA_LOW_ALERT_HYSTERESIS_PCT).coerceAtMost(100)

        for (src in dedupedSources) {
            if (!isEligibleRealtimeQuotaSource(src)) continue
            val windows = extractQuotaWindows(src, referenceNow, zone, today)
            if (windows.isEmpty()) continue
            val sourceName = quotaSourceDisplayName(src.source)
            for (win in windows) {
                val mapKey = "$profileScope|${src.source.wireName}|${win.id}"
                val resetKey = win.resetAt?.takeIf { it.isNotBlank() } ?: "no_reset"
                val existing = records[mapKey]

                if (win.wasExpiredReset || win.remainingPct >= recoveryFloor) {
                    if (records.remove(mapKey) != null) dirty = true
                    continue
                }
                if (win.remainingPct > threshold.pct) {
                    // Window rotated into a fresh cycle above threshold: clear old cycle lock so future drops alert.
                    if (existing != null && existing.resetAtKey != resetKey) {
                        records.remove(mapKey)
                        dirty = true
                    }
                    continue
                }
                if (existing != null && existing.resetAtKey == resetKey) {
                    continue
                }
                records[mapKey] = StoredLowQuotaRecord(resetAtKey = resetKey, thresholdPct = threshold.pct)
                dirty = true
                val resetLabel = win.resetAt?.let { DisplayMapper.displayMinutes(it, zone, today) }?.takeIf { it != "—" }
                triggered += QuotaLowAlertCandidate(
                    profileScope = profileScope,
                    source = src.source,
                    displayName = sourceName,
                    poolKey = win.id,
                    poolLabel = win.label,
                    remainingPct = win.remainingPct,
                    resetAtKey = resetKey,
                    resetDisplay = resetLabel,
                )
            }
        }

        if (dirty) {
            while (records.size > MAX_STORED_QUOTA_ALERT_RECORDS) {
                val oldestKey = records.keys.firstOrNull() ?: break
                records.remove(oldestKey)
            }
            storage.write(mapOf(QUOTA_LOW_ALERT_STORAGE_KEY to Json.encodeToString<Map<String, StoredLowQuotaRecord>>(records)))
        }
        return triggered
    }

    @Synchronized
    fun snapshotRecords(): Map<String, StoredLowQuotaRecord> = LinkedHashMap(records)
}

internal fun isEligibleRealtimeQuotaSource(source: UsageSourceSummary): Boolean {
    if (source.quotaKind == "local_usage_only" || source.quotaKind == "balance_only") return false
    val state = source.quotaState
    return state == null || state == "fresh"
}

internal fun formatQuotaLowAlertNotification(
    candidate: QuotaLowAlertCandidate,
    threshold: QuotaLowAlertThreshold,
): Pair<String, String> {
    val title = "${candidate.displayName} 配额低余量（剩 ${candidate.remainingPct}%）"
    val resetSuffix = candidate.resetDisplay?.let { " · 预计 $it 重置" }.orEmpty()
    val body = "${candidate.poolLabel}当前剩 ${candidate.remainingPct}%（提醒线 ${threshold.label}）$resetSuffix"
    return title to body
}

internal fun MonitorRuntime.evaluateAndNotifyQuotaLowAlerts(snapshot: MonitorSnapshot?) {
    if (snapshot == null || appearance.sampleBundle.value != null) return
    val enabled = appearance.quotaLowAlertEnabled.value
    if (!enabled) return
    val scopeKey = activeAlertScope() ?: return
    val threshold = appearance.quotaLowAlertThreshold.value
    val refNow = resolveQuotaReferenceNow(snapshot, snapshot.usageSummary, Instant.now())
    val candidates = quotaLowAlertStore.evaluate(
        profileScope = scopeKey,
        usage = snapshot.usageSummary,
        enabled = true,
        threshold = threshold,
        referenceNow = refNow,
    )
    for (candidate in candidates) {
        val (title, body) = formatQuotaLowAlertNotification(candidate, threshold)
        if (notices.publishQuotaLowAlert(candidate.notificationTag, title, body)) {
            record("配额低余量提醒已发送 · ${candidate.displayName} ${candidate.poolLabel} 剩 ${candidate.remainingPct}%")
        }
    }
}
