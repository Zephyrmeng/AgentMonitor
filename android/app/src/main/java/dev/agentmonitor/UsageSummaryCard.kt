package dev.agentmonitor

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import kotlin.math.abs
import kotlin.math.round

private val quotaTrackShape = RoundedCornerShape(999.dp)
private val tokenBadgeShape = RoundedCornerShape(7.dp)

internal fun shouldShowUsageSummary(snapshot: MonitorSnapshot?): Boolean =
    snapshot?.usageSummary?.sources?.isNotEmpty() == true

internal fun formatCompactTokens(tokens: Long?): String {
    if (tokens == null || tokens < 0L) return "—"
    return when {
        tokens < 1_000L -> tokens.toString()
        tokens < 999_950L -> String.format(Locale.US, "%.1fK", tokens / 1_000.0)
        tokens < 999_995_000L -> String.format(Locale.US, "%.2fM", tokens / 1_000_000.0)
        else -> String.format(Locale.US, "%.2fB", tokens / 1_000_000_000.0)
    }
}

internal fun formatQuotaPercent(pct: Double?): String {
    if (pct == null || !pct.isFinite()) return "—"
    val clamped = pct.coerceIn(0.0, 100.0)
    val rounded = round(clamped)
    return if (abs(clamped - rounded) < 0.05) {
        "${rounded.toInt()}%"
    } else {
        String.format(Locale.US, "%.1f%%", clamped)
    }
}

internal fun quotaProgressFraction(pct: Double?): Float =
    if (pct == null || !pct.isFinite()) 0f else (pct / 100.0).toFloat().coerceIn(0f, 1f)

internal fun formatUsageTokenBreakdown(source: UsageSourceSummary): String? {
    val parts = buildList {
        source.todayInputTokens?.let { add("输入 ${formatCompactTokens(it)}") }
        source.todayCachedInputTokens?.let { add("缓存 ${formatCompactTokens(it)}") }
        source.todayOutputTokens?.let { add("输出 ${formatCompactTokens(it)}") }
    }
    return parts.takeIf { it.isNotEmpty() }?.joinToString(" · ")
}

internal fun formatQuotaWindowMeta(
    pct: Double?,
    resetAt: String?,
    zone: ZoneId = ZoneId.systemDefault(),
    today: LocalDate = LocalDate.now(zone),
): String {
    val pctText = formatQuotaPercent(pct)
    val resetText = resetAt?.let { DisplayMapper.displayMinutes(it, zone, today) }?.takeIf { it != "—" }
    return if (resetText != null) "$pctText · 重置 $resetText" else pctText
}

@Composable
internal fun UsageSummaryCard(
    usage: UsageSummary,
    modifier: Modifier = Modifier,
) {
    if (usage.sources.isEmpty()) return
    val colors = LocalSoftGlassColors.current
    val tint = LocalResolvedEffect.current.useLightSurfaceTint
    val badgeFill = if (tint) colors.textPrimary.copy(alpha = 0.055f) else colors.staleSoft
    val capturedLabel = remember(usage.capturedAt) { "采样 ${DisplayMapper.displayMinutes(usage.capturedAt)}" }

    MonitorCard(
        modifier = modifier,
        cornerRadius = 22.dp,
        insideMargin = PaddingValues(horizontal = 14.dp, vertical = 12.dp),
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    text = "配额窗口与今日 Token",
                    color = colors.textPrimary,
                    style = MaterialTheme.typography.titleSmall.copy(fontSize = 14.5.sp),
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    text = capturedLabel,
                    color = colors.textTertiary,
                    style = tabularStyle(MaterialTheme.typography.labelSmall),
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                )
            }

            usage.sources.forEachIndexed { index, item ->
                if (index > 0) {
                    HorizontalDivider(thickness = 0.75.dp, color = colors.dividerSubtle)
                }
                UsageSourceSection(item = item, badgeFill = badgeFill)
            }
        }
    }
}

@Composable
private fun UsageSourceSection(
    item: UsageSourceSummary,
    badgeFill: androidx.compose.ui.graphics.Color,
) {
    val colors = LocalSoftGlassColors.current
    val breakdown = remember(item) { formatUsageTokenBreakdown(item) }
    val todayTokensLabel = remember(item.todayTotalTokens) {
        item.todayTotalTokens?.let { "今日 ${formatCompactTokens(it)}" }
    }

    Column(verticalArrangement = Arrangement.spacedBy(7.dp)) {
        FlowRow(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalArrangement = Arrangement.spacedBy(4.dp),
            itemVerticalAlignment = Alignment.CenterVertically,
        ) {
            V3MetaChip(DisplayMapper.source(item.source))
            if (todayTokensLabel != null) {
                Text(
                    text = todayTokensLabel,
                    modifier = Modifier
                        .background(badgeFill, tokenBadgeShape)
                        .padding(horizontal = 7.dp, vertical = 2.dp),
                    color = colors.textPrimary,
                    style = tabularStyle(MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace)),
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                )
            }
        }

        if (item.window5hUsedPct != null || item.window5hResetAt != null) {
            QuotaWindowBar(
                label = "5 小时配额",
                pct = item.window5hUsedPct,
                resetAt = item.window5hResetAt,
            )
        }
        if (item.window7dUsedPct != null || item.window7dResetAt != null) {
            QuotaWindowBar(
                label = "7 天配额",
                pct = item.window7dUsedPct,
                resetAt = item.window7dResetAt,
            )
        }

        if (breakdown != null) {
            Text(
                text = breakdown,
                color = colors.textTertiary,
                style = tabularStyle(MaterialTheme.typography.labelSmall.copy(fontSize = 11.sp)),
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun QuotaWindowBar(
    label: String,
    pct: Double?,
    resetAt: String?,
) {
    val colors = LocalSoftGlassColors.current
    val fraction = remember(pct) { quotaProgressFraction(pct) }
    val metaText = remember(pct, resetAt) { formatQuotaWindowMeta(pct, resetAt) }
    val barColor = when {
        pct == null -> colors.stale
        pct >= 90.0 -> colors.failed
        pct >= 75.0 -> colors.attention
        else -> colors.running
    }
    val trackBg = colors.textPrimary.copy(alpha = 0.08f)

    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = label,
                color = colors.textSecondary,
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.Medium,
                maxLines = 1,
            )
            Text(
                text = metaText,
                color = if (pct != null && pct >= 90.0) colors.failed else colors.textSecondary,
                style = tabularStyle(MaterialTheme.typography.labelSmall.copy(fontFamily = FontFamily.Monospace)),
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
            )
        }
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(6.dp)
                .clip(quotaTrackShape)
                .background(trackBg, quotaTrackShape),
        ) {
            if (fraction > 0f) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth(fraction)
                        .fillMaxHeight()
                        .background(barColor, quotaTrackShape),
                )
            }
        }
    }
}
