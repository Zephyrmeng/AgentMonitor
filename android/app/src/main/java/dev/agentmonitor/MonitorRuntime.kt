package dev.agentmonitor

import android.app.Application
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Process
import java.time.Duration
import java.time.Instant
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex

@OptIn(ExperimentalCoroutinesApi::class)
internal class MonitorRuntime(private val app: Application) {
    private val preferences = app.getSharedPreferences("monitor", Context.MODE_PRIVATE)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val sampleScope = CoroutineScope(SupervisorJob() + Dispatchers.IO.limitedParallelism(1))
    private val prefsWriteLock = Any()
    val notices by lazy { MonitorNotificationManager(app) }
    private val widgetRefresh = Mutex()
    @Volatile private var sampleTickerInitialized = false
    private val sampleTicker by lazy {
        sampleTickerInitialized = true
        LiveUpdateTicker(app, sampleScope, notices, appearance.effectiveEffectMode)
    }
    @Volatile private var sampleDismissReceiver: BroadcastReceiver? = null
    @Volatile private var sampleGeneration = 0L
    private val ongoingSample get() = sampleDismissReceiver != null

    private fun observeSampleDismissal() {
        if (ongoingSample) return
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                if (intent.action == MonitorNotificationManager.ACTION_DISMISS_SAMPLE_STATUS) {
                    cancelSampleStatusOnDismiss(this, intent.getLongExtra(MonitorNotificationManager.EXTRA_SAMPLE_GENERATION, -1L))
                }
            }
        }
        app.registerReceiver(receiver, IntentFilter(MonitorNotificationManager.ACTION_DISMISS_SAMPLE_STATUS), Context.RECEIVER_NOT_EXPORTED)
        sampleDismissReceiver = receiver
    }

    @Synchronized
    private fun cancelSampleStatusOnDismiss(receiver: BroadcastReceiver, receivedGeneration: Long) {
        if (receiver === sampleDismissReceiver && shouldHandleSampleDismiss(receivedGeneration, sampleGeneration)) {
            cancelSampleStatus()
        }
    }

    private fun stopSampleTicker() {
        if (sampleTickerInitialized) sampleTicker.close()
        sampleDismissReceiver?.let(app::unregisterReceiver)
        sampleDismissReceiver = null
    }

    val liveUpdateDiagnostics get() = notices.liveUpdateDiagnostics
    val appearance: AppearanceController = AppearanceController(
        AppearancePreferences(preferences),
        refreshWidget = { scope.launch { refreshWidget() } },
        cancelSampleStatus = ::cancelSampleStatus,
        refreshStatusNotification = ::onLiveUpdatePreferencesChanged,
    )
    private fun currentLiveConfig() = LiveUpdateConfig(
        appearance.liveUpdateTrigger.value, appearance.liveUpdateTextMode.value,
        appearance.liveUpdateRotateInterval.value, appearance.liveUpdateStyleMode.value,
    )
    private val session = LiveUpdateSession(currentLiveConfig())
    val liveUpdateConfig = session.config
    val liveUpdateSessionState = session.sessionState

    fun dismissLiveUpdate() = session.dismiss()

    fun restoreLiveUpdate() { notices.invalidateStatusCache(); session.applyPreferences(currentLiveConfig(), resetDismissal = true) }

    private fun onLiveUpdatePreferencesChanged(triggerSelected: Boolean) {
        session.applyPreferences(currentLiveConfig(), resetDismissal = triggerSelected)
        // Controller setters hold the appearance lock. Post platform work off the lock.
        sampleScope.launch { refreshOngoingSample() }
    }

    private val blurTracker = CrossWindowBlurTracker()
    private val blurValue = MutableStateFlow<Boolean?>(null)
    val lastKnownCrossWindowBlur = blurValue.asStateFlow()
    internal val failureAckStore = FailureAckStore(
        sharedPrefsFailureAckPersistence(preferences),
        persistAsync = { task -> sampleScope.launch { task() } },
    )
    val failureAcks get() = failureAckStore.state
    internal val quotaLowAlertStore = QuotaLowAlertStore(PreferenceStrings(preferences))
    private val diagnostics = Diagnostics(preferences, scope)
    val log = diagnostics.records
    private val connectionValue = MutableStateFlow(TransportState.DISCONNECTED)
    val connection = connectionValue.asStateFlow()
    internal val manualRetrySignal = kotlinx.coroutines.channels.Channel<Unit>(kotlinx.coroutines.channels.Channel.CONFLATED)
    internal val directRoutes = DirectRouteTracker()
    private val reconnectValue = MutableStateFlow(0)
    val reconnects = reconnectValue.asStateFlow()
    private val timelineValue = MutableStateFlow<List<TimelineEntry>>(emptyList())
    val timeline = timelineValue.asStateFlow()
    internal val profileStore = ConnectionProfileStore(
        PreferenceStrings(preferences),
        SecureCredentialStore(PreferenceStrings(app.getSharedPreferences("encrypted_credentials", Context.MODE_PRIVATE))),
    ).apply {
        migrateLegacy(runCatching { preferences.getStringSet("alert_ids", emptySet()).orEmpty() }.getOrDefault(emptySet()))
    }
    val profiles = profileStore.state
    val lanDiscovery by lazy { LanDiscoveryManager(app) }
    private val phaseValue = MutableStateFlow(restoredPhase(profiles.value.active))
    val phase = phaseValue.asStateFlow()
    private var timedOut = false
    private var serviceStopping = false
    private var profileChangeInProgress = false

    private val snapshotPersister = SnapshotPersister(scope) { local, _, isCurrent ->
        synchronized(prefsWriteLock) {
            val timeline = timelineValue.value
            if (isCurrent() && store.current.value === local) profiles.value.activeProfileId?.let {
                profileStore.writeCache(it, local, timeline)
            }
        }
    }

    val store: SnapshotStore = SnapshotStore(::persistSnapshot)

    init {
        record("进程启动 PID ${Process.myPid()}")
        readCache(asyncTimeline = true)
        scope.launch(Dispatchers.IO) {
            notices.ensureChannels()
            cancelStaleSampleStatus()
            notices.refreshDiagnostics()
        }
    }

    fun runDeferredStartupIo(delayMs: Long = 1_500L, block: () -> Unit) {
        scope.launch(Dispatchers.IO) { if (delayMs > 0L) delay(delayMs); block() }
    }

    @Synchronized
    private fun cancelStaleSampleStatus() { if (sampleGeneration == 0L) notices.cancelSampleStatus() }

    fun config(): RelayConfig? {
        val index = profiles.value
        val remote = index.active?.takeIf { it.mode == ConnectionMode.REMOTE }
            ?: index.profiles.firstOrNull { it.profileId == ConnectionProfileStore.LEGACY_REMOTE }
            ?: index.profiles.firstOrNull { it.mode == ConnectionMode.REMOTE }
        return remote?.let { profileStore.token(it)?.let { token -> RelayConfig.parse(it.endpoint, token) } }
    }

    @Synchronized
    fun monitoringTarget(): Pair<ConnectionProfile, String>? {
        if (appearance.active.value || profileChangeInProgress) return null
        val profile = profiles.value.active ?: return null
        if (profile.connectionHold?.requiresPairingAction == true) return null
        val token = when (val read = profileStore.tokenRead(profile)) {
            is CredentialRead.Value -> read.token
            CredentialRead.Missing -> {
                if (profile.mode == ConnectionMode.LAN) setPhase(ConnectionPhase.CREDENTIAL_REVOKED)
                return null
            }
            CredentialRead.ReadError -> {
                record("本地安全凭据读取失败，请重试连接")
                setPhase(ConnectionPhase.UNREACHABLE)
                return null
            }
        }
        // Reserve the active profile before returning the endpoint and token to the service.
        appearance.setActive(true)
        return profile to token
    }

    @Synchronized
    fun configure(value: RelayConfig, label: String? = null): Boolean {
        if (appearance.active.value || profileChangeInProgress) return false
        val existing = profiles.value.profiles.firstOrNull {
            it.mode == ConnectionMode.REMOTE && it.endpoint == value.origin.toString()
        }
        val profile = existing ?: ConnectionProfile(
            UUID.randomUUID().toString(), ConnectionMode.REMOTE, displayEndpoint(value.origin), value.origin.toString(),
        )
        val reset = existing != null && profileStore.token(existing) != value.viewerToken
        return changeProfile(reload = reset) {
            profileStore.saveAndActivate(profile.copy(displayName = label ?: profile.displayName), value.viewerToken, reset)
        }
    }

    @Synchronized
    fun beginPairing(): Boolean {
        if (appearance.active.value || profileChangeInProgress) return false
        profileChangeInProgress = true
        phaseValue.value = ConnectionPhase.PAIRING
        return true
    }

    @Synchronized
    fun endPairing() {
        profileChangeInProgress = false
        if (phaseValue.value == ConnectionPhase.PAIRING) phaseValue.value = restoredPhase(profiles.value.active)
    }

    @Synchronized
    fun saveLan(draft: PairingDraft.Lan, selection: LanService?, result: RedeemResult.Success, winningTarget: DirectProbeTarget? = null): Boolean {
        if (appearance.active.value || !profileChangeInProgress) return false
        val existing = profiles.value.profiles.firstOrNull {
            it.mode == ConnectionMode.LAN && it.deviceId == draft.deviceId && it.spkiFingerprint == draft.spkiFingerprint
        }
        val (savedEndpoint, savedAlts) = resolveSavedLanEndpoints(draft, selection, winningTarget)
        val profile = existing ?: ConnectionProfile(
            UUID.randomUUID().toString(), ConnectionMode.LAN, draft.name, savedEndpoint, draft.deviceId, draft.spkiFingerprint,
        )
        return changeProfile {
            profileStore.saveAndActivate(profile.copy(
                displayName = draft.name, phoneId = result.phoneId, serviceName = selection?.serviceName ?: profile.serviceName,
                endpoint = savedEndpoint, altEndpoints = savedAlts, connectionHold = null,
            ), result.viewerToken)
        }
    }

    @Synchronized
    fun activateProfile(profileId: String): Boolean =
        !appearance.active.value && !profileChangeInProgress && changeProfile { profileStore.activate(profileId) }

    @Synchronized
    fun deleteProfile(profileId: String): Boolean =
        !profileChangeInProgress && profileId != profiles.value.activeProfileId &&
            synchronized(prefsWriteLock) { profileStore.deleteProfile(profileId) }

    @Synchronized
    fun authorizeLan(selection: LanService): Boolean {
        if (appearance.active.value || profileChangeInProgress) return false
        val profile = profiles.value.active ?: return false
        if (profile.deviceId != selection.deviceId || profile.mode != ConnectionMode.LAN ||
            profile.connectionHold != ConnectionPhase.AWAITING_AUTHORIZATION
        ) return false
        profileStore.update(profile.profileId, durable = true) {
            it.copy(serviceName = selection.serviceName, endpoint = selection.endpoint.toString(), connectionHold = null)
        }
        if (profiles.value.active?.connectionHold != null) return false
        phaseValue.value = ConnectionPhase.UNREACHABLE
        return true
    }

    @Synchronized
    fun notePairingAuthorizationRequired() {
        if (profiles.value.active == null && !profileChangeInProgress) {
            phaseValue.value = ConnectionPhase.AWAITING_AUTHORIZATION
        }
    }

    private fun changeProfile(reload: Boolean = false, change: () -> Boolean): Boolean {
        synchronized(prefsWriteLock) {
            val old = profiles.value.activeProfileId
            snapshotPersister.clearPending()
            persistCurrent(durable = true)
            if (!change()) return false
            if (reload || profiles.value.activeProfileId != old) {
                store.reset()
                timelineValue.value = emptyList()
                readCache()
            }
        }
        directRoutes.clearExcept(profiles.value.activeProfileId)
        phaseValue.value = restoredPhase(profiles.value.active)
        notices.cancelPausedStatus()
        scope.launch { refreshWidget() }
        return true
    }

    @Synchronized
    fun setActive(active: Boolean) {
        appearance.setActive(active)
        if (active) {
            serviceStopping = false
            timedOut = false
            val id = profiles.value.activeProfileId
            if (id != null) profileStore.update(id) {
                if (it.connectionHold == ConnectionPhase.STOPPED_TIMEOUT) it.copy(connectionHold = null) else it
            }
            setPhase(ConnectionPhase.SYNCING)
            notices.cancelPausedStatus()
        } else session.applyPreferences(currentLiveConfig(), resetDismissal = true)
    }

    @Synchronized
    fun setPhase(next: ConnectionPhase) {
        if (serviceStopping) return
        if (phaseValue.value == next) return
        phaseValue.value = next
        if (next.requiresPairingAction || next == ConnectionPhase.CONNECTED) {
            profiles.value.activeProfileId?.let { id ->
                profileStore.update(id, durable = next.requiresPairingAction) {
                    if (next == ConnectionPhase.CONNECTED) it.copy(lastConnectedAt = Instant.now().toString())
                    else it.copy(connectionHold = next)
                }
            }
        }
    }

    @Synchronized
    fun beginServiceStop(timeout: Boolean) {
        serviceStopping = true
        timedOut = timeout || timedOut
        if (timedOut) {
            if (phaseValue.value != ConnectionPhase.STOPPED_TIMEOUT) record("系统后台同步时限已到，监控已暂停")
            phaseValue.value = ConnectionPhase.STOPPED_TIMEOUT
            profiles.value.activeProfileId?.let { id ->
                profileStore.update(id, durable = true) { it.copy(connectionHold = ConnectionPhase.STOPPED_TIMEOUT) }
            }
        } else if (phaseValue.value in setOf(ConnectionPhase.CONNECTED, ConnectionPhase.SYNCING, ConnectionPhase.RECONNECTING)) {
            phaseValue.value = ConnectionPhase.UNREACHABLE
        }
        setConnection(TransportState.DISCONNECTED)
    }

    @Synchronized
    private fun finishServiceStop() {
        synchronized(prefsWriteLock) {
            snapshotPersister.clearPending()
            persistCurrent(durable = true, phase = ConnectionPhase.STOPPED_TIMEOUT.takeIf { timedOut })
        }
        if (phase.value.requiresPairingAction || timedOut) notices.publishPausedStatus(status())
        directRoutes.clearForProfile(null)
        setActive(false)
        serviceStopping = false
        record("监控服务结束")
        diagnostics.requestFlush()
    }

    fun status() = ConnectionStatus(phase.value, store.current.value?.receivedAt)

    private fun persistCurrent(durable: Boolean, phase: ConnectionPhase? = null) {
        val id = profiles.value.activeProfileId ?: return
        val local = store.current.value
        if (local != null) profileStore.writeCache(id, local, timelineValue.value, durable, phase)
        else if (phase != null) profileStore.update(id, durable = durable) { it.copy(connectionHold = phase) }
    }

    @Synchronized
    fun setSampleScenario(scenario: SampleScenario): Boolean {
        if (scenario == SampleScenario.NONE || scenario != appearance.sampleBundle.value?.scenario) {
            failureAckStore.clearSampleScopes()
        }
        return appearance.setSampleScenario(scenario)
    }

    internal fun onFailuresAcknowledged(runIds: List<String>, scenario: SampleScenario) {
        if (scenario == SampleScenario.NONE) {
            scope.launch(Dispatchers.IO) {
                if (runIds.size == 1) notices.cancelRunAlert(runIds.first()) else notices.cancelAllFailureAlerts(runIds)
            }
        } else sampleScope.launch { refreshOngoingSample() }
        scope.launch { refreshWidget() }
    }

    @Synchronized
    fun sendSampleStatusNotification(ongoing: Boolean = false): Boolean {
        val sample = appearance.sampleBundle.value ?: return false
        val generation = ++sampleGeneration
        val config = liveUpdateConfig.value
        val snapshot = applyFailureAcks(sample.received.snapshot, failureAcks.value, sample.scenario)
        val chips = buildLiveUpdateChips(snapshot, sample.transport, config.mode)
        if (!ongoing) {
            stopSampleTicker()
            return notices.publishSampleStatus(
                snapshot, sample.transport, liveUpdateConfig = config, generation = generation, precomputedChips = chips,
            )
        }
        observeSampleDismissal()
        val initialCall = AtomicBoolean(true)
        val postedNow = sampleTicker.update(config, chips) { chip ->
            val isInitial = initialCall.getAndSet(false)
            // A user-dismissed sample must stay dismissed on later ticks or power broadcasts.
            val mayPost = isInitial || notices.samplePosted()
            val posted = mayPost && notices.publishSampleStatus(
                snapshot, sample.transport, true, config, chip, generation, precomputedChips = chips,
            )
            // Never acquire MonitorRuntime lock synchronously inside sampleTicker's lock.
            if (!posted && !isInitial) sampleScope.launch { cancelSampleStatusIfCurrent(generation) }
            posted
        }
        if (!postedNow) cancelSampleStatus()
        return postedNow
    }

    @Synchronized private fun ongoingSampleGeneration(): Long? = if (ongoingSample) sampleGeneration else null

    @Synchronized private fun cancelSampleStatusIfCurrent(generation: Long) { if (ongoingSample && sampleGeneration == generation) cancelSampleStatus() }

    private fun refreshOngoingSample() {
        val generation = ongoingSampleGeneration() ?: return
        val posted = notices.samplePosted()
        synchronized(this) {
            if (!ongoingSample || sampleGeneration != generation) return
            if (posted) sendSampleStatusNotification(ongoing = true) else cancelSampleStatus()
        }
    }

    fun refreshLiveUpdateDiagnostics() {
        sampleScope.launch {
            val wasAllowed = liveUpdateDiagnostics.value.canPostPromoted
            notices.refreshDiagnostics()
            if (wasAllowed != liveUpdateDiagnostics.value.canPostPromoted) refreshOngoingSample()
        }
    }

    @Synchronized fun cancelSampleStatus() { stopSampleTicker(); notices.cancelSampleStatus() }

    fun activeAlertScope(): String? =
        store.current.value?.snapshot?.authorityId?.let { "auth:$it" } ?: profiles.value.activeProfileId?.let { "profile:$it" }

    @Synchronized fun alert(event: MonitorEvent): Boolean = !serviceStopping && notices.alert(
        event, appearance.turnEndedAlertLevel.value, appearance.taskCompletedAlertLevel.value,
        store.current.value?.snapshot, activeAlertScope(),
    )

    @Synchronized fun latency(surface: String, observedAt: String?) {
        val source = DisplayMapper.instant(observedAt) ?: return
        val delay = Duration.between(source, Instant.now())
        record(if (delay.isNegative) "$surface · 设备与源时钟有偏差" else "$surface · ${delay.toMillis()} ms")
    }

    // An Activity may be recreated or another window may still have a valid observation.
    @Synchronized fun updateActivitySignals(owner: Any, signals: SystemEffectSignals?) {
        val (activeBlur, shouldRefresh) = blurTracker.update(owner, signals)
        blurValue.value = activeBlur
        if (shouldRefresh) scope.launch { refreshWidget() }
    }

    @Synchronized fun setConnection(state: TransportState) {
        if ((!serviceStopping || state == TransportState.DISCONNECTED) && connectionValue.value != state) {
            connectionValue.value = state; record(state.label)
        }
    }

    @Synchronized fun addReconnect() { reconnectValue.value += 1; record("重连 #${reconnectValue.value}") }

    private fun persistSnapshot(local: ReceivedSnapshot, outcome: MergeOutcome, changedAuthority: Boolean) {
        if (outcome == MergeOutcome.RESET_ACCEPTED) {
            timelineValue.value = emptyList(); snapshotPersister.clearPending()
        }
        snapshotPersister.enqueue(local, clearAlerts = false, immediate = changedAuthority)
    }

    @Synchronized
    fun mergeTimeline(entries: List<TimelineEntry>) {
        if (entries.isEmpty()) return
        timelineValue.value = mergeTimelineEntries(timelineValue.value, entries)
        store.current.value?.let { snapshotPersister.enqueue(it, clearAlerts = false, immediate = false) }
    }

    fun markFirstAlert(eventId: String): Boolean =
        profileStore.markFirstAlert(store.current.value?.snapshot?.authorityId, eventId, profiles.value.activeProfileId)

    fun record(message: String) = diagnostics.record(message)

    suspend fun refreshWidget(): Boolean =
        refreshAllMonitorWidgets(app, widgetRefresh, onFailure = ::record)

    fun completeServiceStop(job: Job?) {
        scope.launch(Dispatchers.IO) { job?.join(); finishServiceStop(); refreshWidget() }
    }

    private fun readCache(asyncTimeline: Boolean = false) {
        val id = profiles.value.activeProfileId ?: return
        val (snapshotRaw, receivedAt) = profileStore.readSnapshotCache(id)
        if (snapshotRaw == null && receivedAt == null) return
        if (store.restoreCache(snapshotRaw, receivedAt, persist = false) != MergeOutcome.ACCEPTED) {
            record("本地快照无法恢复"); return
        }
        val expectedAuthority = store.current.value?.snapshot?.authorityId
        if (!asyncTimeline) { timelineValue.value = profileStore.readTimelineCache(id); return }
        scope.launch(Dispatchers.IO) {
            val cached = profileStore.readTimelineCache(id).takeIf { it.isNotEmpty() } ?: return@launch
            synchronized(this@MonitorRuntime) {
                if (profiles.value.activeProfileId == id && store.current.value?.snapshot?.authorityId == expectedAuthority) {
                    timelineValue.value = mergeTimelineEntries(cached, timelineValue.value)
                }
            }
        }
    }
}
