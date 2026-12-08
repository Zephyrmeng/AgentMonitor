package dev.agentmonitor

import android.app.KeyguardManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import androidx.core.app.NotificationCompat
import kotlinx.coroutines.delay

internal object ControlNotificationActions {
    const val ACTION_NOTIFICATION_CONTROL = "dev.agentmonitor.action.NOTIFICATION_CONTROL"
    const val EXTRA_ACTION_ID = "dev.agentmonitor.extra.CONTROL_ACTION_ID"
    const val EXTRA_EXPECTED_CREATED_AT = "dev.agentmonitor.extra.CONTROL_EXPECTED_CREATED_AT"
    const val EXTRA_CONTROL_KIND = "dev.agentmonitor.extra.CONTROL_KIND"
    const val EXTRA_ACTION_TITLE = "dev.agentmonitor.extra.CONTROL_ACTION_TITLE"
    const val TERMINAL_DEBOUNCE_MS = 1_500L
    private const val APPROVE_REQUEST_CODE = 1701
    private const val DENY_REQUEST_CODE = 1702

    internal fun buildActions(context: Context, spec: QuickApprovalSpec?): List<NotificationCompat.Action> {
        if (spec == null) return emptyList()
        val actions = mutableListOf<NotificationCompat.Action>()
        if (spec.allowApprove) {
            actions += notificationAction(context, spec, ControlKind.APPROVE, APPROVE_REQUEST_CODE)
        }
        if (spec.allowDeny) {
            actions += notificationAction(context, spec, ControlKind.DENY, DENY_REQUEST_CODE)
        }
        return actions
    }

    private fun notificationAction(
        context: Context,
        spec: QuickApprovalSpec,
        kind: ControlKind,
        requestCode: Int,
    ): NotificationCompat.Action {
        val intent = Intent(context, MonitorForegroundService::class.java).apply {
            setAction(ACTION_NOTIFICATION_CONTROL)
            setPackage(context.packageName)
            putExtra(EXTRA_ACTION_ID, spec.actionId)
            putExtra(EXTRA_EXPECTED_CREATED_AT, spec.expectedCreatedAt)
            putExtra(EXTRA_CONTROL_KIND, kind.wireName)
            putExtra(EXTRA_ACTION_TITLE, spec.title)
        }
        val flags = PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        val pendingIntent = PendingIntent.getService(context, requestCode, intent, flags)
        return NotificationCompat.Action.Builder(R.drawable.ic_agent_monitor, kind.label, pendingIntent).build()
    }
}

internal data class QuickApprovalSpec(
    val actionId: String,
    val expectedCreatedAt: String,
    val title: String,
    val allowApprove: Boolean,
    val allowDeny: Boolean,
) {
    val signatureKey: String get() = "$actionId|$expectedCreatedAt|$allowApprove|$allowDeny"
}

internal fun selectQuickApprovalAction(
    controlState: ControlState,
    isDirectLan: Boolean,
    quickApprovalEnabled: Boolean,
): QuickApprovalSpec? {
    if (!quickApprovalEnabled || !isDirectLan) return null
    if (!controlState.controlEnabled || controlState.deviceScope != ControlScope.CONTROL) return null
    val action = controlState.pendingActions.firstOrNull {
        it.actionKind == ControlActionKind.APPROVAL &&
            (ControlKind.APPROVE in it.allowedKinds || ControlKind.DENY in it.allowedKinds)
    } ?: return null
    return QuickApprovalSpec(
        actionId = action.actionId,
        expectedCreatedAt = action.createdAt,
        title = action.title,
        allowApprove = ControlKind.APPROVE in action.allowedKinds,
        allowDeny = ControlKind.DENY in action.allowedKinds,
    )
}

internal fun buildQuickApprovalNotificationActions(
    context: Context,
    spec: QuickApprovalSpec?,
): List<NotificationCompat.Action> = ControlNotificationActions.buildActions(context, spec)

internal data class NotificationControlIntentData(
    val actionId: String,
    val expectedCreatedAt: String,
    val kind: ControlKind,
    val title: String?,
)

internal fun parseNotificationControlIntent(intent: Intent?): NotificationControlIntentData? {
    if (intent?.action != ControlNotificationActions.ACTION_NOTIFICATION_CONTROL) return null
    val actionId = intent.getStringExtra(ControlNotificationActions.EXTRA_ACTION_ID)
        ?.takeIf { ControlWireProtocol.isId(it) } ?: return null
    val expectedCreatedAt = intent.getStringExtra(ControlNotificationActions.EXTRA_EXPECTED_CREATED_AT)
        ?.takeIf { ControlWireProtocol.isUtc(it) } ?: return null
    val kind = ControlKind.fromWire(intent.getStringExtra(ControlNotificationActions.EXTRA_CONTROL_KIND))
        ?: return null
    val title = intent.getStringExtra(ControlNotificationActions.EXTRA_ACTION_TITLE)
        ?.takeIf { it.isNotBlank() }
    return NotificationControlIntentData(actionId, expectedCreatedAt, kind, title)
}

internal fun isDeviceKeyguardLocked(context: Context): Boolean {
    val keyguard = context.getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
    return keyguard?.isKeyguardLocked == true
}

internal enum class NotificationControlOutcome {
    APPLIED,
    ALREADY_RESOLVED,
    EXPIRED,
    REJECTED,
    FORBIDDEN,
    UNCERTAIN,
    BLOCKED_OFFLINE,
    BLOCKED_LOCKED,
    BLOCKED_DUPLICATE,
    BLOCKED_STALE_STATE,
    BLOCKED_PIN_MISMATCH,
}

internal class ControlNotificationActionHandler(
    private val isQuickApprovalEnabled: () -> Boolean,
    private val isLiveDirectOnline: () -> Boolean,
    private val isDeviceLocked: () -> Boolean,
    private val journal: ControlJournalStore,
    private val fetchLatestState: suspend () -> ControlStateFetchResult,
    private val submitCommand: suspend (ControlCommandRequest) -> ControlSubmitResult,
    private val queryCommand: suspend (String) -> ControlQueryResult,
    private val onStateSynced: (ControlState) -> Unit = {},
    private val onFeedback: (String, Boolean) -> Unit = { _, _ -> },
    private val onRefreshNotifications: () -> Unit = {},
    private val delayFn: suspend (Long) -> Unit = { delay(it) },
) {
    suspend fun execute(
        actionId: String,
        expectedCreatedAt: String,
        kind: ControlKind,
    ): NotificationControlOutcome {
        if (!isQuickApprovalEnabled() || !isLiveDirectOnline()) {
            onFeedback("仅在线直连且开启快捷审批时可用", true)
            onRefreshNotifications()
            return NotificationControlOutcome.BLOCKED_OFFLINE
        }
        if (isDeviceLocked()) {
            onFeedback("设备已锁屏，请解锁后再审批", true)
            return NotificationControlOutcome.BLOCKED_LOCKED
        }

        val entry = when (val claim = journal.claim(actionId, expectedCreatedAt, kind)) {
            is ControlClaimResult.InFlight -> return NotificationControlOutcome.BLOCKED_DUPLICATE
            is ControlClaimResult.AlreadySettled -> {
                debounceRefresh()
                return settledOutcome(claim.entry.status)
            }
            is ControlClaimResult.NeedsReconcile -> return reconcile(claim.entry)
            is ControlClaimResult.Claimed -> claim.entry
        }

        val freshState = when (val fetched = fetchLatestState()) {
            is ControlStateFetchResult.Forbidden -> {
                journal.releaseUnissuedClaim(actionId, expectedCreatedAt, entry.commandId)
                onFeedback("远程控制已关闭或权限不足", true)
                debounceRefresh()
                return NotificationControlOutcome.FORBIDDEN
            }
            is ControlStateFetchResult.Success -> fetched.state
            else -> {
                journal.releaseUnissuedClaim(actionId, expectedCreatedAt, entry.commandId)
                onFeedback("核验待决状态失败，请进入应用操作", true)
                return NotificationControlOutcome.BLOCKED_STALE_STATE
            }
        }

        onStateSynced(freshState)
        if (!freshState.controlEnabled || !freshState.deviceScope.allows(kind)) {
            journal.releaseUnissuedClaim(actionId, expectedCreatedAt, entry.commandId)
            debounceRefresh()
            return NotificationControlOutcome.FORBIDDEN
        }
        val matched = freshState.pendingActions.firstOrNull { it.actionId == actionId }
        if (matched == null) {
            journal.recordOutcome(actionId, expectedCreatedAt, ControlJournalStatus.ALREADY_RESOLVED, "not_pending")
            onFeedback("该操作已被处理或已过期", false)
            debounceRefresh()
            return NotificationControlOutcome.BLOCKED_STALE_STATE
        }
        if (matched.createdAt != expectedCreatedAt || kind !in matched.allowedKinds) {
            journal.recordOutcome(actionId, expectedCreatedAt, ControlJournalStatus.REJECTED, "pin_mismatch")
            onFeedback("待决操作已变更，已拦截本次快捷操作", true)
            debounceRefresh()
            return NotificationControlOutcome.BLOCKED_PIN_MISMATCH
        }

        val request = ControlCommandRequest(
            commandId = entry.commandId,
            actionId = actionId,
            kind = kind,
            expectedCreatedAt = expectedCreatedAt,
        )
        return finish(submitCommand(request), entry)
    }

    private suspend fun finish(
        result: ControlSubmitResult,
        entry: ControlJournalEntry,
    ): NotificationControlOutcome = when (result) {
        is ControlSubmitResult.Applied -> {
            record(entry, ControlJournalStatus.APPLIED, "applied")
            onFeedback("已${entry.kind.label}", false)
            debounceRefresh()
            NotificationControlOutcome.APPLIED
        }
        is ControlSubmitResult.AlreadyResolved -> {
            record(entry, ControlJournalStatus.ALREADY_RESOLVED, result.reason ?: "already_resolved")
            onFeedback(result.reason ?: "该操作已在别处处理", false)
            debounceRefresh()
            NotificationControlOutcome.ALREADY_RESOLVED
        }
        is ControlSubmitResult.Expired -> {
            record(entry, ControlJournalStatus.EXPIRED, result.reason ?: "expired")
            onFeedback(result.reason ?: "该操作已过期", true)
            debounceRefresh()
            NotificationControlOutcome.EXPIRED
        }
        is ControlSubmitResult.Rejected -> {
            record(entry, ControlJournalStatus.REJECTED, result.message)
            onFeedback(result.message, true)
            debounceRefresh()
            NotificationControlOutcome.REJECTED
        }
        is ControlSubmitResult.Forbidden -> {
            journal.releaseUnissuedClaim(entry.actionId, entry.expectedCreatedAt, entry.commandId)
            onFeedback("远程控制已关闭或权限不足", true)
            debounceRefresh()
            NotificationControlOutcome.FORBIDDEN
        }
        is ControlSubmitResult.Uncertain -> {
            record(entry, ControlJournalStatus.UNKNOWN, result.message)
            onFeedback(result.message, true)
            NotificationControlOutcome.UNCERTAIN
        }
        is ControlSubmitResult.DuplicateInFlight -> {
            onFeedback("该操作正在提交，请勿重复点击", false)
            NotificationControlOutcome.BLOCKED_DUPLICATE
        }
        is ControlSubmitResult.NotAllowed -> {
            journal.releaseUnissuedClaim(entry.actionId, entry.expectedCreatedAt, entry.commandId)
            onFeedback(result.message, true)
            NotificationControlOutcome.REJECTED
        }
    }

    private suspend fun reconcile(entry: ControlJournalEntry): NotificationControlOutcome {
        val settled = when (val query = queryCommand(entry.commandId)) {
            is ControlQueryResult.Found -> terminalOutcome(query.record)
            is ControlQueryResult.NotFound -> null
            is ControlQueryResult.Forbidden -> null
            is ControlQueryResult.Unavailable -> null
        } ?: run {
            onFeedback("操作结果待确认，请进入应用查看", true)
            return NotificationControlOutcome.UNCERTAIN
        }
        journal.recordOutcome(entry.actionId, entry.expectedCreatedAt, settled.journal, "query")
        val applied = settled.outcome == NotificationControlOutcome.APPLIED
        onFeedback(if (applied) "已核验：操作已完成" else "已核验：操作未生效", !applied)
        debounceRefresh()
        return settled.outcome
    }

    private fun record(entry: ControlJournalEntry, status: ControlJournalStatus, detail: String) {
        journal.recordOutcome(entry.actionId, entry.expectedCreatedAt, status, detail)
    }

    private suspend fun debounceRefresh() {
        delayFn(ControlNotificationActions.TERMINAL_DEBOUNCE_MS)
        onRefreshNotifications()
    }

    private fun settledOutcome(status: ControlJournalStatus): NotificationControlOutcome = when (status) {
        ControlJournalStatus.APPLIED -> NotificationControlOutcome.APPLIED
        ControlJournalStatus.ALREADY_RESOLVED -> NotificationControlOutcome.ALREADY_RESOLVED
        ControlJournalStatus.EXPIRED -> NotificationControlOutcome.EXPIRED
        ControlJournalStatus.REJECTED -> NotificationControlOutcome.REJECTED
        ControlJournalStatus.CLAIMED, ControlJournalStatus.UNKNOWN -> NotificationControlOutcome.UNCERTAIN
    }

    private data class Settled(
        val outcome: NotificationControlOutcome,
        val journal: ControlJournalStatus,
    )

    private fun terminalOutcome(record: ControlCommandRecord): Settled? = when (record.status) {
        ControlCommandStatus.APPLIED ->
            Settled(NotificationControlOutcome.APPLIED, ControlJournalStatus.APPLIED)
        ControlCommandStatus.ALREADY_RESOLVED ->
            Settled(NotificationControlOutcome.ALREADY_RESOLVED, ControlJournalStatus.ALREADY_RESOLVED)
        ControlCommandStatus.EXPIRED ->
            Settled(NotificationControlOutcome.EXPIRED, ControlJournalStatus.EXPIRED)
        ControlCommandStatus.REJECTED ->
            Settled(NotificationControlOutcome.REJECTED, ControlJournalStatus.REJECTED)
        else -> null
    }
}
