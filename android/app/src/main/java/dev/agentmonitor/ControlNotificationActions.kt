package dev.agentmonitor

import android.app.KeyguardManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.core.app.NotificationCompat
import java.net.URLEncoder
import java.nio.ByteBuffer
import java.security.MessageDigest
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay

internal object ControlNotificationActions {
    const val ACTION_NOTIFICATION_CONTROL = "dev.agentmonitor.action.NOTIFICATION_CONTROL"
    const val EXTRA_ACTION_ID = "dev.agentmonitor.extra.CONTROL_ACTION_ID"
    const val EXTRA_EXPECTED_CREATED_AT = "dev.agentmonitor.extra.CONTROL_EXPECTED_CREATED_AT"
    const val EXTRA_CONTROL_KIND = "dev.agentmonitor.extra.CONTROL_KIND"
    const val EXTRA_PROFILE_ID = "dev.agentmonitor.extra.CONTROL_PROFILE_ID"
    const val TERMINAL_DEBOUNCE_MS = 1_500L

    internal fun buildActions(context: Context, spec: QuickApprovalSpec?): List<NotificationCompat.Action> {
        if (spec == null) return emptyList()
        val actions = mutableListOf<NotificationCompat.Action>()
        if (spec.allowApprove) {
            actions += notificationAction(context, spec, ControlKind.APPROVE)
        }
        if (spec.allowDeny) {
            actions += notificationAction(context, spec, ControlKind.DENY)
        }
        return actions
    }

    private fun notificationAction(
        context: Context,
        spec: QuickApprovalSpec,
        kind: ControlKind,
    ): NotificationCompat.Action {
        val target = NotificationControlIntentData(spec.profileId, spec.actionId, spec.expectedCreatedAt, kind)
        val intent = Intent(context, MonitorForegroundService::class.java).apply {
            setAction(ACTION_NOTIFICATION_CONTROL)
            setPackage(context.packageName)
            putExtra(EXTRA_ACTION_ID, spec.actionId)
            putExtra(EXTRA_EXPECTED_CREATED_AT, spec.expectedCreatedAt)
            putExtra(EXTRA_CONTROL_KIND, kind.wireName)
            putExtra(EXTRA_PROFILE_ID, target.profileId)
            data = Uri.parse(target.dataUri)
        }
        val flags = PendingIntent.FLAG_IMMUTABLE
        val pendingIntent = PendingIntent.getService(context, target.requestCode, intent, flags)
        return NotificationCompat.Action.Builder(R.drawable.ic_agent_monitor, kind.label, pendingIntent)
            .setAuthenticationRequired(true)
            .build()
    }
}

internal data class QuickApprovalSpec(
    val profileId: String,
    val actionId: String,
    val expectedCreatedAt: String,
    val title: String,
    val allowApprove: Boolean,
    val allowDeny: Boolean,
)

internal fun selectQuickApprovalAction(
    controlState: ControlState,
    profileId: String?,
    quickApprovalEnabled: Boolean,
    snapshot: MonitorSnapshot?,
): QuickApprovalSpec? {
    if (!quickApprovalEnabled || profileId.isNullOrBlank() || snapshot == null) return null
    if (!controlState.controlEnabled || controlState.deviceScope != ControlScope.CONTROL) return null
    val action = controlState.pendingActions.singleOrNull { it.isQuickApproval() } ?: return null
    // The card puts observed approvals first in both the compact and metric layouts.
    val focus = effectiveSnapshotCounts(snapshot).pendingItems.singleOrNull {
        it.workState == WorkState.APPROVAL_REQUESTED
    } ?: return null
    if (focus.runId != action.runId) return null
    return QuickApprovalSpec(
        profileId = profileId,
        actionId = action.actionId,
        expectedCreatedAt = action.createdAt,
        title = action.title,
        allowApprove = ControlKind.APPROVE in action.allowedKinds,
        allowDeny = ControlKind.DENY in action.allowedKinds,
    )
}

private fun PendingControlAction.isQuickApproval(): Boolean =
    actionKind == ControlActionKind.APPROVAL && (ControlKind.APPROVE in allowedKinds || ControlKind.DENY in allowedKinds)

internal fun buildQuickApprovalNotificationActions(
    context: Context,
    spec: QuickApprovalSpec?,
): List<NotificationCompat.Action> = ControlNotificationActions.buildActions(context, spec)

internal data class NotificationControlIntentData(
    val profileId: String,
    val actionId: String,
    val expectedCreatedAt: String,
    val kind: ControlKind,
) {
    private fun encode(value: String): String = URLEncoder.encode(value, "UTF-8").replace("+", "%20")

    val dataUri: String = "agentmonitor-ctrl://${kind.wireName}/${encode(profileId)}/${encode(actionId)}" +
        "?created=${encode(expectedCreatedAt)}"
    // Android also compares the complete data URI, including when two 32-bit request codes collide.
    val requestCode: Int get() = ByteBuffer.wrap(MessageDigest.getInstance("SHA-256").digest(dataUri.toByteArray())).int
}

internal fun parseNotificationControlIntent(intent: Intent?): NotificationControlIntentData? {
    if (intent?.action != ControlNotificationActions.ACTION_NOTIFICATION_CONTROL) return null
    val profileId = intent.getStringExtra(ControlNotificationActions.EXTRA_PROFILE_ID)?.takeIf { it.isNotBlank() }
        ?: return null
    val actionId = intent.getStringExtra(ControlNotificationActions.EXTRA_ACTION_ID)
        ?.takeIf { ControlWireProtocol.isId(it) } ?: return null
    val expectedCreatedAt = intent.getStringExtra(ControlNotificationActions.EXTRA_EXPECTED_CREATED_AT)
        ?.takeIf { ControlWireProtocol.isUtc(it) } ?: return null
    val kind = ControlKind.fromWire(intent.getStringExtra(ControlNotificationActions.EXTRA_CONTROL_KIND))
        ?: return null
    if (kind != ControlKind.APPROVE && kind != ControlKind.DENY) return null
    return NotificationControlIntentData(profileId, actionId, expectedCreatedAt, kind).takeIf { it.dataUri == intent.dataString }
}

internal fun isDeviceKeyguardLocked(context: Context): Boolean {
    val keyguard = context.getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
    return isDeviceKeyguardLocked(keyguard)
}

internal fun isDeviceKeyguardLocked(keyguard: KeyguardManager?): Boolean = keyguard?.isKeyguardLocked ?: true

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
    private val currentProfileId: () -> String?,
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
        expectedProfileId: String,
    ): NotificationControlOutcome {
        blockedOutcome(expectedProfileId)?.let { return it }

        val entry = when (val claim = journal.claim(actionId, expectedCreatedAt, kind)) {
            is ControlClaimResult.InFlight -> return NotificationControlOutcome.BLOCKED_DUPLICATE
            is ControlClaimResult.AlreadySettled -> {
                debounceRefresh()
                return settledOutcome(claim.entry.status)
            }
            is ControlClaimResult.NeedsReconcile -> return reconcile(claim.entry)
            is ControlClaimResult.Claimed -> claim.entry
        }

        val fetched = try {
            fetchLatestState()
        } catch (cancelled: CancellationException) {
            journal.releaseUnissuedClaim(actionId, expectedCreatedAt, entry.commandId)
            throw cancelled
        }
        blockedOutcome(expectedProfileId, entry)?.let { return it }
        val freshState = when (fetched) {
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
            journal.recordOutcome(
                actionId,
                expectedCreatedAt,
                ControlJournalStatus.ALREADY_RESOLVED,
                "not_pending",
                expectedCommandId = entry.commandId,
            )
            onFeedback("该操作已被处理或已过期", false)
            debounceRefresh()
            return NotificationControlOutcome.BLOCKED_STALE_STATE
        }
        if (matched.createdAt != expectedCreatedAt || kind !in matched.allowedKinds) {
            journal.recordOutcome(
                actionId,
                expectedCreatedAt,
                ControlJournalStatus.REJECTED,
                "pin_mismatch",
                expectedCommandId = entry.commandId,
            )
            onFeedback("待决操作已变更，已拦截本次快捷操作", true)
            debounceRefresh()
            return NotificationControlOutcome.BLOCKED_PIN_MISMATCH
        }

        if (freshState.pendingActions.singleOrNull { it.isQuickApproval() } != matched) {
            journal.releaseUnissuedClaim(actionId, expectedCreatedAt, entry.commandId)
            onFeedback("待审批目标已变更，请进入应用选择", true)
            onRefreshNotifications()
            return NotificationControlOutcome.BLOCKED_STALE_STATE
        }
        val request = ControlCommandRequest(
            commandId = entry.commandId,
            actionId = actionId,
            kind = kind,
            expectedCreatedAt = expectedCreatedAt,
        )
        blockedOutcome(expectedProfileId, entry)?.let { return it }
        val submitted = try {
            submitCommand(request)
        } catch (cancelled: CancellationException) {
            journal.recordOutcome(
                actionId,
                expectedCreatedAt,
                ControlJournalStatus.UNKNOWN,
                "cancelled_before_response",
                expectedCommandId = entry.commandId,
            )
            throw cancelled
        }
        return finish(submitted, entry)
    }

    private fun blockedOutcome(expectedProfileId: String, unissued: ControlJournalEntry? = null): NotificationControlOutcome? {
        val (outcome, message) = when {
            currentProfileId() != expectedProfileId ->
                NotificationControlOutcome.BLOCKED_OFFLINE to "直连配置已变更，请进入应用核对"
            !isQuickApprovalEnabled() || !isLiveDirectOnline() ->
                NotificationControlOutcome.BLOCKED_OFFLINE to "仅在线直连且开启快捷审批时可用"
            isDeviceLocked() -> NotificationControlOutcome.BLOCKED_LOCKED to "设备已锁屏，请解锁后再审批"
            else -> return null
        }
        unissued?.let { journal.releaseUnissuedClaim(it.actionId, it.expectedCreatedAt, it.commandId) }
        onFeedback(message, true)
        if (outcome == NotificationControlOutcome.BLOCKED_OFFLINE) onRefreshNotifications()
        return outcome
    }

    private suspend fun finish(
        result: ControlSubmitResult,
        entry: ControlJournalEntry,
    ): NotificationControlOutcome = when (result) {
        is ControlSubmitResult.Applied ->
            settleNotification(entry, ControlJournalStatus.APPLIED, "applied", "已${entry.kind.label}", false, NotificationControlOutcome.APPLIED)
        is ControlSubmitResult.AlreadyResolved ->
            settleNotification(entry, ControlJournalStatus.ALREADY_RESOLVED, result.reason ?: "already_resolved", result.reason ?: "该操作已在别处处理", false, NotificationControlOutcome.ALREADY_RESOLVED)
        is ControlSubmitResult.Expired ->
            settleNotification(entry, ControlJournalStatus.EXPIRED, result.reason ?: "expired", result.reason ?: "该操作已过期", true, NotificationControlOutcome.EXPIRED)
        is ControlSubmitResult.Rejected ->
            settleNotification(entry, ControlJournalStatus.REJECTED, result.message, result.message, true, NotificationControlOutcome.REJECTED)
        is ControlSubmitResult.Forbidden -> {
            journal.releaseUnissuedClaim(entry.actionId, entry.expectedCreatedAt, entry.commandId)
            onFeedback("远程控制已关闭或权限不足", true)
            debounceRefresh()
            NotificationControlOutcome.FORBIDDEN
        }
        is ControlSubmitResult.Uncertain -> {
            if (record(entry, ControlJournalStatus.UNKNOWN, result.message)) onFeedback(result.message, true)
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

    private suspend fun settleNotification(
        entry: ControlJournalEntry,
        status: ControlJournalStatus,
        detail: String,
        feedback: String,
        isError: Boolean,
        outcome: NotificationControlOutcome,
    ): NotificationControlOutcome {
        if (record(entry, status, detail)) {
            onFeedback(feedback, isError)
            debounceRefresh()
        }
        return outcome
    }

    private suspend fun reconcile(entry: ControlJournalEntry): NotificationControlOutcome {
        val settled = when (val query = queryCommand(entry.commandId)) {
            is ControlQueryResult.Found -> terminalOutcome(query.record)
            is ControlQueryResult.NotFound -> {
                if (journal.releaseUnreceivedUnknown(entry.actionId, entry.expectedCreatedAt, entry.commandId)) {
                    onFeedback(ControlRuntimeCoordinator.UNRECEIVED_COMMAND_MESSAGE, true)
                }
                return NotificationControlOutcome.UNCERTAIN
            }
            is ControlQueryResult.Forbidden -> null
            is ControlQueryResult.Unavailable -> null
        } ?: run {
            val updated = journal.recordOutcome(
                entry.actionId,
                entry.expectedCreatedAt,
                ControlJournalStatus.UNKNOWN,
                "reconcile_uncertain",
                expectedCommandId = entry.commandId,
            )
            if (updated != null) {
                onFeedback("操作结果待确认，请进入应用查看", true)
            }
            return NotificationControlOutcome.UNCERTAIN
        }
        val updated = journal.recordOutcome(
            entry.actionId,
            entry.expectedCreatedAt,
            settled.journal,
            "query",
            expectedCommandId = entry.commandId,
        ) ?: return NotificationControlOutcome.UNCERTAIN
        val applied = updated.status == ControlJournalStatus.APPLIED
        onFeedback(if (applied) "已核验：操作已完成" else "已核验：操作未生效", !applied)
        debounceRefresh()
        return settled.outcome
    }

    private fun record(entry: ControlJournalEntry, status: ControlJournalStatus, detail: String): Boolean =
        journal.recordOutcome(
            entry.actionId,
            entry.expectedCreatedAt,
            status,
            detail,
            expectedCommandId = entry.commandId,
        ) != null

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
