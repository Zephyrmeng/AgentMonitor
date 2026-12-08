package dev.agentmonitor

import java.util.concurrent.atomic.AtomicLong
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
    private var cleanupJob: Job? = null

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
        endpointValue.value = endpoint
    }

    fun onControlStateFrame(next: ControlState) {
        val previousIds = stateValue.value.pendingActions.mapTo(HashSet()) { it.actionId }
        stateValue.value = next
        val currentIds = next.pendingActions.mapTo(HashSet()) { it.actionId }
        if ((previousIds - currentIds).isNotEmpty()) scheduleTerminalCleanup()
    }

    fun onStreamDisconnected() {
        endpointValue.value = null
        stateValue.value = stateValue.value.copy(
            onlineControllableClients = 0,
            inResumeGrace = false,
            pendingActions = emptyList(),
        )
    }

    suspend fun refreshState(): ControlStateFetchResult {
        val endpoint = endpointValue.value
            ?: return ControlStateFetchResult.Unavailable("当前没有可用的局域网直连")
        val transport = transportFactory(endpoint)
        return try {
            when (val result = transport.fetchState()) {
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
        val endpoint = endpointValue.value
            ?: return ControlSubmitResult.NotAllowed("仅在局域网或 Tailscale 在线直连时可操作")
        val current = stateValue.value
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
            is ControlClaimResult.NeedsReconcile -> return reconcile(claim.entry, endpoint)
            is ControlClaimResult.Claimed -> claim.entry
        }
        val transport = try {
            transportFactory(endpoint)
        } catch (_: IllegalArgumentException) {
            journal.releaseUnissuedClaim(action.actionId, action.createdAt, claimed.commandId)
            return ControlSubmitResult.NotAllowed("直连端点不可用，未发送控制命令")
        }
        inFlightValue.value = inFlightValue.value + action.actionId
        return try {
            val request = ControlCommandRequest(
                commandId = claimed.commandId,
                actionId = action.actionId,
                kind = kind,
                expectedCreatedAt = action.createdAt,
                answerText = answerText.takeIf { kind == ControlKind.REPLY },
                reason = reason,
            )
            handleResult(transport.submitCommand(request), claimed)
        } catch (_: IllegalArgumentException) {
            journal.releaseUnissuedClaim(action.actionId, action.createdAt, claimed.commandId)
            ControlSubmitResult.NotAllowed("控制命令不合法，未发送")
        } finally {
            transport.close()
            inFlightValue.value = inFlightValue.value - action.actionId
        }
    }

    private fun handleResult(result: ControlSubmitResult, claimed: ControlJournalEntry): ControlSubmitResult =
        when (result) {
            is ControlSubmitResult.Applied ->
                settle(claimed, ControlJournalStatus.APPLIED, "操作已提交", false, result)
            is ControlSubmitResult.AlreadyResolved ->
                settle(claimed, ControlJournalStatus.ALREADY_RESOLVED, result.reason ?: "该操作已在别处处理", false, result)
            is ControlSubmitResult.Expired ->
                settle(claimed, ControlJournalStatus.EXPIRED, result.reason ?: "该操作已过期", true, result)
            is ControlSubmitResult.Rejected ->
                settle(claimed, ControlJournalStatus.REJECTED, result.message, true, result)
            is ControlSubmitResult.Uncertain -> {
                journal.recordOutcome(claimed.actionId, claimed.expectedCreatedAt, ControlJournalStatus.UNKNOWN, result.message)
                onRecord("远程控制结果待确认：${claimed.kind.label}")
                emitFeedback("操作结果待确认，请稍后刷新", isError = true)
                result
            }
            is ControlSubmitResult.Forbidden -> {
                journal.releaseUnissuedClaim(claimed.actionId, claimed.expectedCreatedAt, claimed.commandId)
                emitFeedback("仅提供只读权限或远程控制已关闭", isError = true)
                scope.launch { refreshState() }
                result
            }
            is ControlSubmitResult.DuplicateInFlight -> result
            is ControlSubmitResult.NotAllowed -> {
                journal.releaseUnissuedClaim(claimed.actionId, claimed.expectedCreatedAt, claimed.commandId)
                emitFeedback(result.message, isError = true)
                result
            }
        }

    private fun settle(
        claimed: ControlJournalEntry,
        status: ControlJournalStatus,
        message: String,
        isError: Boolean,
        result: ControlSubmitResult,
    ): ControlSubmitResult {
        journal.recordOutcome(claimed.actionId, claimed.expectedCreatedAt, status, message)
        onRecord("远程控制${claimed.kind.label}：${status.name.lowercase()}")
        removePending(claimed.actionId)
        emitFeedback(message, isError)
        scheduleTerminalCleanup()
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
        endpoint: DirectControlEndpoint,
    ): ControlSubmitResult {
        val transport = transportFactory(endpoint)
        inFlightValue.value = inFlightValue.value + entry.actionId
        return try {
            when (val query = transport.queryCommand(entry.commandId)) {
                is ControlQueryResult.Found -> reconcileFound(entry, query.record)
                is ControlQueryResult.NotFound -> uncertain(entry, "此前的操作未在桌面端找到")
                is ControlQueryResult.Forbidden -> uncertain(entry, "权限受限，无法核验此前的操作")
                is ControlQueryResult.Unavailable -> uncertain(entry, "无法核验此前的操作，请稍后重试")
            }
        } finally {
            transport.close()
            inFlightValue.value = inFlightValue.value - entry.actionId
        }
    }

    private fun reconcileFound(entry: ControlJournalEntry, record: ControlCommandRecord): ControlSubmitResult {
        val status = journalStatus(record.status)
            ?: return ControlSubmitResult.Uncertain(entry.commandId, "此前的操作结果尚未确认", record)
        journal.recordOutcome(entry.actionId, entry.expectedCreatedAt, status, record.reason)
        onRecord(entry.commandId)
        removePending(entry.actionId)
        val applied = status == ControlJournalStatus.APPLIED
        emitFeedback(if (applied) "已核验：操作已完成" else "已核验：操作未生效", isError = !applied)
        scheduleTerminalCleanup()
        return resultFromRecord(record)
    }

    private fun uncertain(entry: ControlJournalEntry, message: String): ControlSubmitResult {
        journal.recordOutcome(entry.actionId, entry.expectedCreatedAt, ControlJournalStatus.UNKNOWN, message)
        emitFeedback(message, isError = true)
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

    private fun removePending(actionId: String) {
        val current = stateValue.value
        stateValue.value = current.copy(pendingActions = current.pendingActions.filterNot { it.actionId == actionId })
    }

    private fun scheduleTerminalCleanup() {
        cleanupJob?.cancel()
        cleanupJob = scope.launch {
            delayFn(TERMINAL_CLEANUP_DELAY_MS)
            onTerminalCleanup()
        }
    }

    private companion object {
        const val QUICK_APPROVAL_KEY = "quick_approval_enabled"
        const val TERMINAL_CLEANUP_DELAY_MS = 1_500L
    }
}
