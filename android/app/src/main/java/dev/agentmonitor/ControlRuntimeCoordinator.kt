package dev.agentmonitor

import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

internal data class ControlFeedback(val id: Long, val message: String, val isError: Boolean = false)

internal class ControlRuntimeCoordinator(
    private val scope: CoroutineScope,
    private val quickApprovalStorage: StringStorage? = null,
    val journal: ControlJournalStore = ControlJournalStore(),
    private val transportFactory: (DirectControlEndpoint) -> ControlTransport = {
        ControlClient.fromDirectEndpoint(it)
    },
    private val onRecord: (String) -> Unit = {},
    private val onTerminalCleanup: () -> Unit = {},
    private val delayFn: suspend (Long) -> Unit = { delay(it) },
    private val clock: () -> Long = System::currentTimeMillis,
) {
    private data class ControlSession(
        val generation: Long,
        val endpoint: DirectControlEndpoint,
    )

    private val stateLock = Any()
    private var connectionGeneration = 0L
    private var currentSession: ControlSession? = null
    private val inFlightTokens = LinkedHashSet<Pair<Long, String>>()
    private var refreshJob: Job? = null
    private var cleanupJob: Job? = null

    private val stateValue = MutableStateFlow(ControlState())
    val state: StateFlow<ControlState> = stateValue.asStateFlow()

    private val quickApprovalValue = MutableStateFlow(quickApprovalStorage?.read(QUICK_APPROVAL_KEY) == "true")
    val quickApprovalEnabled: StateFlow<Boolean> = quickApprovalValue.asStateFlow()

    private val endpointValue = MutableStateFlow<DirectControlEndpoint?>(null)
    val activeDirectEndpoint: StateFlow<DirectControlEndpoint?> = endpointValue.asStateFlow()

    private val inFlightValue = MutableStateFlow<Set<String>>(emptySet())
    val inFlightActionIds: StateFlow<Set<String>> = inFlightValue.asStateFlow()

    private val feedbackValue = MutableStateFlow<ControlFeedback?>(null)
    val feedback: StateFlow<ControlFeedback?> = feedbackValue.asStateFlow()

    private val feedbackSeq = AtomicLong(0)

    fun currentConnectionGeneration(): Long = synchronized(stateLock) { connectionGeneration }

    fun setQuickApprovalEnabled(enabled: Boolean) {
        quickApprovalValue.value = enabled
        quickApprovalStorage?.write(mapOf(QUICK_APPROVAL_KEY to if (enabled) "true" else "false"))
    }

    fun clearFeedback() {
        feedbackValue.value = null
    }

    fun emitFeedback(message: String, isError: Boolean = false) {
        feedbackValue.value = ControlFeedback(feedbackSeq.incrementAndGet(), message, isError)
    }

    fun onDirectStreamAttached(endpoint: DirectControlEndpoint) {
        val staleRefresh: Job?
        val staleCleanup: Job?
        synchronized(stateLock) {
            val nextGen = ++connectionGeneration
            currentSession = ControlSession(nextGen, endpoint)
            endpointValue.value = endpoint
            clearInFlightLocked()
            staleRefresh = refreshJob
            refreshJob = null
            staleCleanup = cleanupJob
            cleanupJob = null
        }
        staleRefresh?.cancel()
        staleCleanup?.cancel()
    }

    fun onControlStateFrame(next: ControlState) {
        var targetGen: Long? = null
        synchronized(stateLock) {
            if (connectionGeneration > 0L && currentSession == null) return
            if (applyControlStateLocked(next)) {
                targetGen = connectionGeneration
            }
        }
        targetGen?.let(::scheduleTerminalCleanup)
    }

    fun onControlStateSynced(expectedEndpoint: DirectControlEndpoint, next: ControlState): Boolean {
        var targetGen: Long? = null
        val applied = synchronized(stateLock) {
            val active = currentSession ?: return@synchronized false
            if (!active.endpoint.matchesIdentity(expectedEndpoint)) return@synchronized false
            if (applyControlStateLocked(next)) {
                targetGen = active.generation
            }
            true
        }
        targetGen?.let(::scheduleTerminalCleanup)
        return applied
    }

    fun onStreamDisconnected() {
        val staleRefresh: Job?
        val staleCleanup: Job?
        synchronized(stateLock) {
            ++connectionGeneration
            currentSession = null
            endpointValue.value = null
            clearInFlightLocked()
            stateValue.value = stateValue.value.copy(
                onlineControllableClients = 0,
                inResumeGrace = false,
                pendingActions = emptyList(),
            )
            staleRefresh = refreshJob
            refreshJob = null
            staleCleanup = cleanupJob
            cleanupJob = null
        }
        staleRefresh?.cancel()
        staleCleanup?.cancel()
    }

    suspend fun refreshState(): ControlStateFetchResult = refreshStateForSession(boundSession = null)

    private suspend fun refreshStateForSession(boundSession: ControlSession?): ControlStateFetchResult {
        val session = synchronized(stateLock) {
            val active = currentSession
                ?: return ControlStateFetchResult.Unavailable("当前没有可用的局域网直连")
            if (boundSession != null && !isCurrentSessionLocked(boundSession)) {
                return ControlStateFetchResult.Unavailable("直连控制会话已变更")
            }
            active
        }
        val transport = try {
            transportFactory(session.endpoint)
        } catch (_: IllegalArgumentException) {
            return ControlStateFetchResult.Unavailable("直连端点不可用")
        }
        return try {
            val result = transport.fetchState()
            synchronized(stateLock) {
                if (!isCurrentSessionLocked(session)) {
                    return ControlStateFetchResult.Unavailable("直连控制会话已变更")
                }
                when (result) {
                    is ControlStateFetchResult.Success -> {
                        stateValue.value = result.state
                        result
                    }
                    is ControlStateFetchResult.Forbidden -> {
                        stateValue.value = stateValue.value.copy(pendingActions = emptyList())
                        emitFeedback("远程控制权限受限，已切换为只读", isError = true)
                        result
                    }
                    is ControlStateFetchResult.Unauthorized -> {
                        emitFeedback("配对凭据已失效，请重新配对", isError = true)
                        result
                    }
                    is ControlStateFetchResult.Unavailable -> result
                }
            }
        } finally {
            transport.close()
        }
    }

    suspend fun submitAction(
        action: PendingControlAction,
        kind: ControlKind,
        answerText: String? = null,
        reason: String? = null,
    ): ControlSubmitResult {
        val (session, current) = synchronized(stateLock) {
            val active = currentSession
                ?: return ControlSubmitResult.NotAllowed("仅在局域网或 Tailscale 在线直连时可操作")
            active to stateValue.value
        }
        if (!current.isActionControllable(action, isDirectLan = true)) {
            return ControlSubmitResult.NotAllowed("当前设备不具备该操作的远程控制权限")
        }
        if (!current.deviceScope.allows(kind) || kind !in action.allowedKinds) {
            return ControlSubmitResult.NotAllowed("当前设备权限不允许该操作")
        }
        if (kind == ControlKind.REPLY && answerText.isNullOrBlank()) {
            return ControlSubmitResult.NotAllowed("请输入回复内容")
        }
        val claimed = when (val claim = journal.claim(action.actionId, action.createdAt, kind)) {
            is ControlClaimResult.InFlight -> {
                emitFeedback("该操作正在提交，请勿重复点击")
                return ControlSubmitResult.DuplicateInFlight(claim.entry.commandId)
            }
            is ControlClaimResult.AlreadySettled -> return settledResult(claim.entry)
            is ControlClaimResult.NeedsReconcile -> return reconcile(claim.entry, session)
            is ControlClaimResult.Claimed -> claim.entry
        }
        val request = try {
            ControlCommandRequest(
                commandId = claimed.commandId,
                actionId = action.actionId,
                kind = kind,
                expectedCreatedAt = action.createdAt,
                answerText = answerText.takeIf { kind == ControlKind.REPLY },
                reason = reason,
            ).also { it.toWireJson() }
        } catch (_: IllegalArgumentException) {
            journal.releaseUnissuedClaim(action.actionId, action.createdAt, claimed.commandId)
            return ControlSubmitResult.NotAllowed("控制命令不合法，未发送")
        }
        val transport = try {
            transportFactory(session.endpoint)
        } catch (_: IllegalArgumentException) {
            journal.releaseUnissuedClaim(action.actionId, action.createdAt, claimed.commandId)
            return ControlSubmitResult.NotAllowed("直连端点不可用，未发送控制命令")
        }
        markInFlight(session.generation, action.actionId, active = true)
        return try {
            val submitted = try {
                transport.submitCommand(request)
            } catch (cancelled: CancellationException) {
                journal.recordOutcome(
                    claimed.actionId,
                    claimed.expectedCreatedAt,
                    ControlJournalStatus.UNKNOWN,
                    "cancelled_before_response",
                    expectedCommandId = claimed.commandId,
                )
                throw cancelled
            }
            handleResult(submitted, claimed, session)
        } catch (_: IllegalArgumentException) {
            journal.releaseUnissuedClaim(action.actionId, action.createdAt, claimed.commandId)
            ControlSubmitResult.NotAllowed("控制命令不合法，未发送")
        } finally {
            transport.close()
            markInFlight(session.generation, action.actionId, active = false)
        }
    }

    private fun handleResult(
        result: ControlSubmitResult,
        claimed: ControlJournalEntry,
        session: ControlSession,
    ): ControlSubmitResult = when (result) {
        is ControlSubmitResult.Applied ->
            settle(claimed, ControlJournalStatus.APPLIED, "操作已提交", false, result, session)
        is ControlSubmitResult.AlreadyResolved ->
            settle(claimed, ControlJournalStatus.ALREADY_RESOLVED, result.reason ?: "该操作已在别处处理", false, result, session)
        is ControlSubmitResult.Expired ->
            settle(claimed, ControlJournalStatus.EXPIRED, result.reason ?: "该操作已过期", true, result, session)
        is ControlSubmitResult.Rejected ->
            settle(claimed, ControlJournalStatus.REJECTED, result.message, true, result, session)
        is ControlSubmitResult.Uncertain -> {
            val updated = journal.recordOutcome(
                claimed.actionId,
                claimed.expectedCreatedAt,
                ControlJournalStatus.UNKNOWN,
                result.message,
                expectedCommandId = claimed.commandId,
            )
            if (updated != null) {
                onRecord("远程控制结果待确认：${claimed.kind.label}")
                if (isCurrentSession(session)) emitFeedback("操作结果待确认，请稍后刷新", isError = true)
            }
            result
        }
        is ControlSubmitResult.Forbidden -> {
            journal.releaseUnissuedClaim(claimed.actionId, claimed.expectedCreatedAt, claimed.commandId)
            val stillActive = synchronized(stateLock) {
                if (!isCurrentSessionLocked(session)) return@synchronized false
                emitFeedback("仅提供只读权限或远程控制已关闭", isError = true)
                true
            }
            if (stillActive) launchSessionRefresh(session)
            result
        }
        is ControlSubmitResult.DuplicateInFlight -> result
        is ControlSubmitResult.NotAllowed -> {
            journal.releaseUnissuedClaim(claimed.actionId, claimed.expectedCreatedAt, claimed.commandId)
            if (isCurrentSession(session)) emitFeedback(result.message, isError = true)
            result
        }
    }

    private fun settle(
        claimed: ControlJournalEntry,
        status: ControlJournalStatus,
        message: String,
        isError: Boolean,
        result: ControlSubmitResult,
        session: ControlSession,
    ): ControlSubmitResult {
        val updated = journal.recordOutcome(
            claimed.actionId,
            claimed.expectedCreatedAt,
            status,
            message,
            expectedCommandId = claimed.commandId,
        ) ?: return result
        onRecord("远程控制${updated.kind.label}：${status.name.lowercase()}")
        val shouldCleanup = synchronized(stateLock) {
            if (!isCurrentSessionLocked(session)) return@synchronized false
            removePendingLocked(claimed.actionId)
            emitFeedback(message, isError)
            true
        }
        if (shouldCleanup) scheduleTerminalCleanup(session.generation)
        return result
    }

    private fun settledResult(entry: ControlJournalEntry): ControlSubmitResult = when (entry.status) {
        ControlJournalStatus.APPLIED -> ControlSubmitResult.Applied(entry.commandId)
        ControlJournalStatus.ALREADY_RESOLVED -> ControlSubmitResult.AlreadyResolved(entry.commandId, entry.detail)
        ControlJournalStatus.EXPIRED -> ControlSubmitResult.Expired(entry.commandId, entry.detail)
        ControlJournalStatus.REJECTED ->
            ControlSubmitResult.Rejected(entry.commandId, "COMMAND_REJECTED", entry.detail ?: "该操作已被拒绝")
        ControlJournalStatus.UNKNOWN, ControlJournalStatus.CLAIMED ->
            ControlSubmitResult.Uncertain(entry.commandId, entry.detail ?: "操作状态待确认")
    }

    private suspend fun reconcile(
        entry: ControlJournalEntry,
        session: ControlSession,
    ): ControlSubmitResult {
        val transport = try {
            transportFactory(session.endpoint)
        } catch (_: IllegalArgumentException) {
            return ControlSubmitResult.NotAllowed("直连端点不可用，无法核验控制命令")
        }
        markInFlight(session.generation, entry.actionId, active = true)
        return try {
            when (val query = transport.queryCommand(entry.commandId)) {
                is ControlQueryResult.Found -> reconcileFound(entry, query.record, session)
                is ControlQueryResult.NotFound -> releaseUnreceived(entry, session)
                is ControlQueryResult.Forbidden -> uncertain(entry, "权限受限，无法核验此前的操作", session)
                is ControlQueryResult.Unavailable -> uncertain(entry, "无法核验此前的操作，请稍后重试", session)
            }
        } finally {
            transport.close()
            markInFlight(session.generation, entry.actionId, active = false)
        }
    }

    private fun reconcileFound(
        entry: ControlJournalEntry,
        record: ControlCommandRecord,
        session: ControlSession,
    ): ControlSubmitResult {
        val status = journalStatus(record.status)
            ?: return ControlSubmitResult.Uncertain(entry.commandId, "此前的操作结果尚未确认", record)
        val updated = journal.recordOutcome(
            entry.actionId,
            entry.expectedCreatedAt,
            status,
            record.reason,
            expectedCommandId = entry.commandId,
        ) ?: return ControlSubmitResult.Uncertain(entry.commandId, "此前的操作已被新命令更新")
        onRecord(updated.commandId)
        val applied = status == ControlJournalStatus.APPLIED
        val shouldCleanup = synchronized(stateLock) {
            if (!isCurrentSessionLocked(session)) return@synchronized false
            removePendingLocked(entry.actionId)
            emitFeedback(if (applied) "已核验：操作已完成" else "已核验：操作未生效", isError = !applied)
            true
        }
        if (shouldCleanup) scheduleTerminalCleanup(session.generation)
        return resultFromRecord(record)
    }

    private fun releaseUnreceived(entry: ControlJournalEntry, session: ControlSession): ControlSubmitResult {
        val message = UNRECEIVED_COMMAND_MESSAGE
        val released = journal.releaseUnreceivedUnknown(entry.actionId, entry.expectedCreatedAt, entry.commandId)
        if (released) {
            onRecord("远程控制未查到记录已解锁：${entry.commandId}")
            if (isCurrentSession(session)) emitFeedback(message, isError = true)
        }
        return ControlSubmitResult.Uncertain(entry.commandId, message)
    }

    private fun uncertain(entry: ControlJournalEntry, message: String, session: ControlSession): ControlSubmitResult {
        val updated = journal.recordOutcome(
            entry.actionId,
            entry.expectedCreatedAt,
            ControlJournalStatus.UNKNOWN,
            message,
            expectedCommandId = entry.commandId,
        )
        if (updated != null && isCurrentSession(session)) {
            emitFeedback(message, isError = true)
        }
        return ControlSubmitResult.Uncertain(entry.commandId, message)
    }

    private fun journalStatus(status: ControlCommandStatus): ControlJournalStatus? = when (status) {
        ControlCommandStatus.APPLIED -> ControlJournalStatus.APPLIED
        ControlCommandStatus.REJECTED -> ControlJournalStatus.REJECTED
        ControlCommandStatus.EXPIRED -> ControlJournalStatus.EXPIRED
        ControlCommandStatus.ALREADY_RESOLVED -> ControlJournalStatus.ALREADY_RESOLVED
        else -> null
    }

    private fun resultFromRecord(record: ControlCommandRecord): ControlSubmitResult = when (record.status) {
        ControlCommandStatus.APPLIED -> ControlSubmitResult.Applied(record.commandId, record)
        ControlCommandStatus.ALREADY_RESOLVED ->
            ControlSubmitResult.AlreadyResolved(record.commandId, record.reason, record)
        ControlCommandStatus.EXPIRED -> ControlSubmitResult.Expired(record.commandId, record.reason, record)
        ControlCommandStatus.REJECTED ->
            ControlSubmitResult.Rejected(record.commandId, "COMMAND_REJECTED", record.reason ?: "控制命令被拒绝", record)
        else -> ControlSubmitResult.Uncertain(record.commandId, "操作结果尚未确认", record)
    }

    private fun applyControlStateLocked(next: ControlState): Boolean {
        val previousIds = stateValue.value.pendingActions.mapTo(HashSet()) { it.actionId }
        stateValue.value = next
        val currentIds = next.pendingActions.mapTo(HashSet()) { it.actionId }
        return (previousIds - currentIds).isNotEmpty()
    }

    private fun removePendingLocked(actionId: String) {
        val current = stateValue.value
        stateValue.value = current.copy(pendingActions = current.pendingActions.filterNot { it.actionId == actionId })
    }

    private fun isCurrentSessionLocked(session: ControlSession): Boolean =
        connectionGeneration == session.generation &&
            currentSession?.endpoint?.matchesIdentity(session.endpoint) == true

    private fun isCurrentSession(session: ControlSession): Boolean =
        synchronized(stateLock) { isCurrentSessionLocked(session) }

    private fun clearInFlightLocked() {
        inFlightTokens.clear()
        inFlightValue.value = emptySet()
    }

    private fun markInFlight(generation: Long, actionId: String, active: Boolean) {
        synchronized(stateLock) {
            if (active) {
                if (connectionGeneration != generation || currentSession == null) return
                inFlightTokens.add(generation to actionId)
            } else {
                if (!inFlightTokens.remove(generation to actionId)) return
            }
            inFlightValue.value = inFlightTokens.mapTo(LinkedHashSet()) { it.second }
        }
    }

    private fun launchSessionRefresh(session: ControlSession) {
        val nextJob = scope.launch { refreshStateForSession(session) }
        val previous = synchronized(stateLock) {
            if (!isCurrentSessionLocked(session)) {
                nextJob
            } else {
                val old = refreshJob
                refreshJob = nextJob
                old
            }
        }
        previous?.cancel()
    }

    private fun scheduleTerminalCleanup(expectedGeneration: Long) {
        val nextJob = scope.launch {
            delayFn(TERMINAL_CLEANUP_DELAY_MS)
            val stillValid = synchronized(stateLock) { connectionGeneration == expectedGeneration }
            if (stillValid) onTerminalCleanup()
        }
        val previous = synchronized(stateLock) {
            if (connectionGeneration != expectedGeneration) {
                nextJob
            } else {
                val old = cleanupJob
                cleanupJob = nextJob
                old
            }
        }
        previous?.cancel()
    }

    internal companion object {
        const val QUICK_APPROVAL_KEY = "quick_approval_enabled"
        const val TERMINAL_CLEANUP_DELAY_MS = 1_500L
        const val UNRECEIVED_COMMAND_MESSAGE = "桌面端未查到此前命令记录，请确认状态后重试"
    }
}
