package dev.agentmonitor

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

/** One in-memory sample session spans scenario changes and ends on exit or monitoring start. */
internal class AppearanceController(
    private val preferences: AppearancePreferences,
    private val refreshWidget: () -> Unit,
    private val cancelSampleStatus: () -> Unit,
    private val refreshStatusNotification: (triggerSelected: Boolean) -> Unit = {},
) {
    private val savedTheme = MutableStateFlow(preferences.themeMode)
    private val savedEffect = MutableStateFlow(preferences.effectMode)
    val persistedThemeMode = savedTheme.asStateFlow()
    val persistedEffectMode = savedEffect.asStateFlow()

    private val savedWidgetBackdropStyle = MutableStateFlow(preferences.widgetBackdropStyle)
    val widgetBackdropStyle = savedWidgetBackdropStyle.asStateFlow()
    private val savedWidgetShowCounts = MutableStateFlow(preferences.widgetShowCounts)
    val widgetShowCounts = savedWidgetShowCounts.asStateFlow()
    private val savedTurnEndedAlertLevel = MutableStateFlow(preferences.turnEndedAlertLevel)
    val turnEndedAlertLevel = savedTurnEndedAlertLevel.asStateFlow()
    private val savedTaskCompletedAlertLevel = MutableStateFlow(preferences.taskCompletedAlertLevel)
    val taskCompletedAlertLevel = savedTaskCompletedAlertLevel.asStateFlow()
    private val savedLiveUpdateTrigger = MutableStateFlow(preferences.liveUpdateTrigger)
    val liveUpdateTrigger = savedLiveUpdateTrigger.asStateFlow()
    private val savedLiveUpdateTextMode = MutableStateFlow(preferences.liveUpdateTextMode)
    val liveUpdateTextMode = savedLiveUpdateTextMode.asStateFlow()
    private val savedLiveUpdateRotateInterval = MutableStateFlow(preferences.liveUpdateRotateInterval)
    val liveUpdateRotateInterval = savedLiveUpdateRotateInterval.asStateFlow()
    private val savedLiveUpdateStyleMode = MutableStateFlow(preferences.liveUpdateStyleMode)
    val liveUpdateStyleMode = savedLiveUpdateStyleMode.asStateFlow()
    private val savedQuotaLowAlertEnabled = MutableStateFlow(preferences.quotaLowAlertEnabled)
    val quotaLowAlertEnabled = savedQuotaLowAlertEnabled.asStateFlow()
    private val savedQuotaLowAlertThreshold = MutableStateFlow(preferences.quotaLowAlertThreshold)
    val quotaLowAlertThreshold = savedQuotaLowAlertThreshold.asStateFlow()

    private val previewThemeOverride = MutableStateFlow<ThemeMode?>(null)
    private val previewEffectOverride = MutableStateFlow<EffectMode?>(null)
    private val theme = MutableStateFlow(savedTheme.value)
    private val effect = MutableStateFlow(savedEffect.value)
    val effectiveThemeMode = theme.asStateFlow()
    val effectiveEffectMode = effect.asStateFlow()

    private val sample = MutableStateFlow<SampleBundle?>(null)
    val sampleBundle = sample.asStateFlow()
    private val monitoring = MutableStateFlow(false)
    val active = monitoring.asStateFlow()

    @Synchronized
    fun setPersistedThemeMode(mode: ThemeMode) {
        preferences.themeMode = mode
        savedTheme.value = mode
        theme.value = previewThemeOverride.value ?: savedTheme.value
        refreshWidget()
    }

    @Synchronized
    fun setPersistedEffectMode(mode: EffectMode) {
        preferences.effectMode = mode
        savedEffect.value = mode
        effect.value = previewEffectOverride.value ?: savedEffect.value
        refreshWidget()
    }

    @Synchronized
    fun setOverviewThemeMode(mode: ThemeMode, expectedSampleActive: Boolean) {
        val activeSample = sample.value != null
        if (activeSample != expectedSampleActive) return
        if (!activeSample) return setPersistedThemeMode(mode)
        previewThemeOverride.value = mode
        theme.value = mode
        refreshWidget()
    }

    @Synchronized
    fun setOverviewEffectMode(mode: EffectMode, expectedSampleActive: Boolean) {
        val activeSample = sample.value != null
        if (activeSample != expectedSampleActive) return
        if (!activeSample) return setPersistedEffectMode(mode)
        previewEffectOverride.value = mode
        effect.value = mode
        refreshWidget()
    }

    @Synchronized
    fun setWidgetBackdropStyle(value: WidgetBackdropStyle) {
        preferences.widgetBackdropStyle = value
        savedWidgetBackdropStyle.value = value
        refreshWidget()
    }

    @Synchronized
    fun setWidgetShowCounts(value: Boolean) {
        preferences.widgetShowCounts = value
        savedWidgetShowCounts.value = value
        refreshWidget()
    }

    @Synchronized
    fun setTurnEndedAlertLevel(value: OutcomeAlertLevel) {
        preferences.turnEndedAlertLevel = value
        savedTurnEndedAlertLevel.value = value
    }

    @Synchronized
    fun setTaskCompletedAlertLevel(value: OutcomeAlertLevel) {
        preferences.taskCompletedAlertLevel = value
        savedTaskCompletedAlertLevel.value = value
    }

    @Synchronized
    fun setLiveUpdateTrigger(value: LiveUpdateTrigger) {
        preferences.liveUpdateTrigger = value
        savedLiveUpdateTrigger.value = value
        refreshStatusNotification(true)
    }

    @Synchronized
    fun setLiveUpdateTextMode(value: LiveUpdateTextMode) {
        preferences.liveUpdateTextMode = value
        savedLiveUpdateTextMode.value = value
        refreshStatusNotification(false)
    }

    @Synchronized
    fun setLiveUpdateRotateInterval(value: LiveUpdateRotateInterval) {
        preferences.liveUpdateRotateInterval = value
        savedLiveUpdateRotateInterval.value = value
        refreshStatusNotification(false)
    }

    @Synchronized
    fun setLiveUpdateStyleMode(value: LiveUpdateStyleMode) {
        preferences.liveUpdateStyleMode = value
        savedLiveUpdateStyleMode.value = value
        refreshStatusNotification(false)
    }

    @Synchronized
    fun setQuotaLowAlertEnabled(value: Boolean) {
        preferences.quotaLowAlertEnabled = value
        savedQuotaLowAlertEnabled.value = value
    }

    @Synchronized
    fun setQuotaLowAlertThreshold(value: QuotaLowAlertThreshold) {
        preferences.quotaLowAlertThreshold = value
        savedQuotaLowAlertThreshold.value = value
    }

    @Synchronized
    fun setSampleScenario(scenario: SampleScenario): Boolean {
        if (monitoring.value && scenario != SampleScenario.NONE) return false
        if (scenario == (sample.value?.scenario ?: SampleScenario.NONE)) return true
        val next = SampleScenarios.build(scenario)
        cancelSampleStatus()
        if (next == null) {
            previewThemeOverride.value = null
            previewEffectOverride.value = null
            theme.value = savedTheme.value
            effect.value = savedEffect.value
        }
        sample.value = next
        refreshWidget()
        return true
    }

    @Synchronized
    fun setActive(active: Boolean) {
        if (active) setSampleScenario(SampleScenario.NONE)
        monitoring.value = active
    }
}

/** Both surfaces select the same source. Run details also receive that source's timeline. */
internal data class MonitorDisplay(
    val received: ReceivedSnapshot?,
    val transport: TransportState,
    val timeline: List<TimelineEntry>,
)

internal fun SampleBundle?.display(
    current: ReceivedSnapshot?,
    connection: TransportState,
    liveTimeline: List<TimelineEntry> = emptyList(),
): MonitorDisplay = if (this == null) MonitorDisplay(current, connection, liveTimeline)
    else MonitorDisplay(received, transport, timeline)
