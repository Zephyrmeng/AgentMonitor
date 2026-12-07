package dev.agentmonitor

internal fun statusRotationSelected(trigger: LiveUpdateTrigger, mode: LiveUpdateTextMode): Boolean =
    trigger != LiveUpdateTrigger.OFF && mode == LiveUpdateTextMode.ROTATE_SUMMARY

internal fun statusDisplaySummary(
    trigger: LiveUpdateTrigger,
    mode: LiveUpdateTextMode,
    interval: LiveUpdateRotateInterval,
    styleMode: LiveUpdateStyleMode? = null,
): String {
    val rotation = if (statusRotationSelected(trigger, mode)) "轮播" else "轮播预设"
    val stylePrefix = styleMode?.let { "${it.label} · " }.orEmpty()
    return "当前：$stylePrefix${mode.label} · $rotation ${interval.label}"
}

internal fun resolvedEffectSummary(effect: ResolvedEffect): String {
    val path = when {
        effect.useBackdropBlur -> "柔光玻璃 · 背景柔化"
        effect.useLightSurfaceTint -> "静态柔光 · 半透明卡片"
        else -> "低效果 · 高不透明度底色"
    }
    return listOfNotNull(path, effect.lowEffectReason).joinToString(" · ")
}
