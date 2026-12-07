package dev.agentmonitor

import android.os.SystemClock
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawWithCache
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState
import kotlinx.coroutines.launch
import top.yukonga.miuix.kmp.squircle.addSquircleRect
import top.yukonga.miuix.kmp.squircle.isSquircleEnabled

// SideEffect publishes only to these plain holders after a successful composition.
internal class CommittedValue<T>(initial: T) {
    var value: T = initial
        private set

    fun commit(next: T) { value = next }
}

@Composable
private fun <T> CommittedValue<T>.commitAfterApply(next: T) {
    SideEffect { commit(next) }
}

@Immutable
internal data class SavedAnchor(val contextKey: String? = null, val keys: List<String>? = null) {
    fun isEmptyAnchorFor(context: ReadingContext) = keys?.isEmpty() == true && contextKey == context.saveKey()
}

internal fun <T> ReadingList<T>.savedAnchor(anchored: Boolean, anchorKey: (T) -> String): SavedAnchor {
    val persist = anchored && (items.isNotEmpty() || pending != null)
    return if (persist) SavedAnchor(context.saveKey(), items.map(anchorKey)) else SavedAnchor()
}

internal val savedAnchorSaver = Saver<CommittedValue<SavedAnchor>, ArrayList<String>>(
    save = { holder ->
        val (ctx, keys) = holder.value
        if (ctx != null && keys != null) arrayListOf(ctx).apply { addAll(keys) } else arrayListOf()
    },
    restore = { CommittedValue(if (it.isEmpty()) SavedAnchor() else SavedAnchor(it.first(), it.drop(1))) },
)

@Composable
internal fun <T> ReadingAnchorList(
    latest: List<T>,
    context: ReadingContext,
    contentPadding: PaddingValues,
    itemKey: (T) -> String,
    retainOrder: ((Map<String, Int>) -> List<T>)? = null,
    countInsertion: (T) -> Boolean = { true },
    anchorKey: (T) -> String = itemKey,
    content: @Composable (LazyListState, List<T>) -> Unit,
) {
    val list = rememberLazyListState()
    val threshold = with(LocalDensity.current) { 24.dp.roundToPx() }
    var releasing by remember { mutableStateOf(false) }
    val scrolled by remember(list, threshold) {
        derivedStateOf {
            list.firstVisibleItemIndex > 0 || list.firstVisibleItemScrollOffset > threshold
        }
    }
    var release by remember { mutableIntStateOf(0) }
    val savedAnchor = rememberSaveable(saver = savedAnchorSaver) { CommittedValue(SavedAnchor()) }
    val committed = remember {
        val initialAnchored = isReadingAnchored(scrolled, releasing = false, savedAnchor.value.isEmptyAnchorFor(context))
        CommittedValue(
            restoreReadingList(
                savedAnchor.value.keys, savedAnchor.value.contextKey, latest, context, initialAnchored,
                itemKey, retainOrder, countInsertion, anchorKey,
            ),
        )
    }
    val (anchored, next) = remember(latest, context, scrolled, releasing, release) {
        val anchored = isReadingAnchored(scrolled, releasing, committed.value.holdsEmptyReplacementFor(context))
        anchored to committed.value.update(
            latest, context.copy(releaseGeneration = release), anchored, itemKey, retainOrder, countInsertion, anchorKey,
        )
    }
    committed.commitAfterApply(next)
    savedAnchor.commitAfterApply(remember(anchored, next) {
        next.savedAnchor(anchored, anchorKey)
    })
    val scope = rememberCoroutineScope()
    val reduceMotion = LocalResolvedEffect.current.reduceMotion
    Box(Modifier.fillMaxSize()) {
        content(list, next.items)
        next.pending?.let { change ->
            val colors = LocalSoftGlassColors.current
            val border = remember(colors.lowFxBorder) { BorderStroke(1.dp, colors.lowFxBorder) }
            Button(
                onClick = {
                    releasing = true
                    release++
                    scope.launch {
                        try {
                            if (reduceMotion) list.scrollToItem(0) else list.animateScrollToItem(0)
                        } finally {
                            releasing = false
                        }
                    }
                },
                modifier = Modifier.align(Alignment.TopCenter).padding(top = contentPadding.calculateTopPadding())
                    .heightIn(min = 48.dp),
                shape = SoftGlassShapes.capsule,
                colors = ButtonDefaults.buttonColors(containerColor = colors.cardFillLowFx, contentColor = colors.textPrimary),
                border = border,
            ) {
                Text(if (change.insertedCount > 0) "有 ${change.insertedCount} 项新变化 · 查看最新" else "列表排序已更新 · 查看最新")
            }
        }
    }
}

@Composable
internal fun rememberRunHighlights(
    snapshot: MonitorSnapshot?, scenario: SampleScenario, visible: Boolean,
    attentionEntries: List<AttentionListEntry>? = null,
): Map<String, RunHighlight> {
    val lifecycle by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    val effect = LocalResolvedEffect.current
    if (snapshot == null || !visible || !lifecycle.isAtLeast(Lifecycle.State.STARTED) ||
        effect.reduceMotion || !effect.useLightSurfaceTint) return emptyMap()

    return key(snapshot.authorityId, scenario) {
        val committed = remember { CommittedValue(RunHighlightTracker()) }
        val next = remember(snapshot.runs, attentionEntries) {
            val now = SystemClock.uptimeMillis()
            if (attentionEntries == null) committed.value.observe(snapshot.runs, now)
            else committed.value.observeAttention(attentionEntries, now)
        }
        committed.commitAfterApply(next)
        next.highlights
    }
}

@Composable
internal fun Modifier.runHighlight(pulse: RunHighlight?): Modifier {
    if (pulse == null) return this
    val colors = LocalSoftGlassColors.current
    val (accent, soft) = when (pulse.state) {
        WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY -> colors.attention to colors.attentionSoft
        WorkState.FAILED -> colors.failed to colors.failedSoft
        WorkState.RUNNING -> colors.running to colors.runningSoft
        else -> colors.ended to colors.endedSoft
    }
    val squircle = isSquircleEnabled()
    val strengthState = remember(pulse) { mutableFloatStateOf(pulse.intensity(SystemClock.uptimeMillis())) }
    LaunchedEffect(pulse) {
        val end = pulse.startedAtMs + HIGHLIGHT_DURATION_MS
        while (SystemClock.uptimeMillis() < end) {
            withFrameNanos { strengthState.floatValue = pulse.intensity(SystemClock.uptimeMillis()) }
        }
        strengthState.floatValue = 0f
    }
    return drawWithCache {
        val radius = 18.dp.toPx()
        val path = Path().apply {
            if (squircle) {
                addSquircleRect(size.width, size.height, radius)
            } else {
                addRoundRect(RoundRect(0f, 0f, size.width, size.height, CornerRadius(radius, radius)))
            }
        }
        val stroke = Stroke(2.dp.toPx())
        onDrawWithContent {
            drawContent()
            val strength = strengthState.floatValue
            if (strength > 0f) {
                drawPath(path, soft, alpha = strength * .28f)
                drawPath(path, accent, alpha = strength * .85f, style = stroke)
            }
        }
    }
}
