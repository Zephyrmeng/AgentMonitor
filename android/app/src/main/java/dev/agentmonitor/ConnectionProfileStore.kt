package dev.agentmonitor

import java.time.Instant
import java.util.UUID
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

@Serializable
internal enum class ConnectionMode(val label: String) { LAN("局域网"), REMOTE("远程中继") }

@Serializable
internal data class ConnectionProfile(
    val profileId: String,
    val mode: ConnectionMode,
    val displayName: String,
    val endpoint: String,
    val deviceId: String? = null,
    val spkiFingerprint: String? = null,
    val phoneId: String? = null,
    val serviceName: String? = null,
    val authorityId: String? = null,
    val cursorSeq: Long = 0,
    val lastConnectedAt: String? = null,
    val lastUpdatedAt: String? = null,
    val connectionHold: ConnectionPhase? = null,
    val credentialRef: String? = null,
    val altEndpoints: List<EndpointCandidate> = emptyList(),
)

internal typealias HostConnectionProfile = ConnectionProfile

@Serializable
internal data class ConnectionProfiles(
    val profiles: List<ConnectionProfile> = emptyList(),
    val activeProfileId: String? = null,
) {
    val active get() = profiles.firstOrNull { it.profileId == activeProfileId }
}

internal data class ProfileCache(val snapshot: String?, val receivedAt: String?, val timeline: List<TimelineEntry>)

internal class ConnectionProfileStore(
    private val storage: StringStorage,
    private val credentials: SecureCredentialStore,
) {
    private val value = MutableStateFlow(decode<ConnectionProfiles>(storage.read(INDEX)) ?: ConnectionProfiles())
    val state = value.asStateFlow()

    @Synchronized
    fun activate(profileId: String): Boolean =
        value.value.profiles.any { it.profileId == profileId } && persist(value.value.copy(activeProfileId = profileId))

    @Synchronized
    fun saveAndActivate(profile: ConnectionProfile, token: String, resetCache: Boolean = false): Boolean {
        if (profile.mode == ConnectionMode.LAN && !lanViewerToken.matches(token)) return false
        val reference = UUID.randomUUID().toString()
        if (!credentials.save(reference, token)) return false
        val old = value.value.profiles.firstOrNull { it.profileId == profile.profileId }
        val updated = if (resetCache) profile.copy(
            authorityId = null, cursorSeq = 0, lastConnectedAt = null, lastUpdatedAt = null, connectionHold = null,
        ) else profile
        val saved = updated.copy(credentialRef = reference)
        val cacheChanges = if (resetCache) {
            listOf("snapshot", "received_at", "timeline").associate { cacheKey(saved.profileId, it) to null }
        } else emptyMap()
        if (!persist(value.value.upsert(saved).copy(activeProfileId = saved.profileId), cacheChanges)) {
            // A failed commit may still update SharedPreferences in memory. Keep the referenced key.
            return false
        }
        old?.credentialRef?.let(credentials::remove)
        return true
    }

    @Synchronized
    fun update(profileId: String, durable: Boolean = false, transform: (ConnectionProfile) -> ConnectionProfile) {
        val previous = value.value.profiles.firstOrNull { it.profileId == profileId } ?: return
        val updated = transform(previous)
        if (updated != previous) persist(value.value.upsert(updated), durable = durable)
    }

    @Synchronized
    fun deleteProfile(profileId: String): Boolean {
        val current = value.value
        if (profileId == current.activeProfileId) return false
        val target = current.profiles.firstOrNull { it.profileId == profileId } ?: return false
        val next = current.copy(profiles = current.profiles.filterNot { it.profileId == profileId })
        val cacheRemovals = listOf("snapshot", "received_at", "timeline").associate { cacheKey(profileId, it) to null }
        if (!persist(next, cacheRemovals, durable = true)) return false
        target.credentialRef?.let(credentials::remove)
        return true
    }

    @Synchronized
    fun tokenRead(profile: ConnectionProfile): CredentialRead {
        val ref = profile.credentialRef ?: return CredentialRead.Missing
        val read = credentials.readChecked(ref)
        if (read is CredentialRead.Value && profile.mode == ConnectionMode.LAN && !lanViewerToken.matches(read.token)) {
            return CredentialRead.ReadError
        }
        return read
    }

    @Synchronized
    fun token(profile: ConnectionProfile): String? = (tokenRead(profile) as? CredentialRead.Value)?.token

    @Synchronized
    fun migrateLegacy(legacyAlertIds: Set<String>) {
        val plaintext = storage.read("viewer_token") ?: return
        val config = RelayConfig.parse(storage.read("relay_origin").orEmpty(), plaintext) ?: return
        val index = value.value
        val existing = index.profiles.firstOrNull { it.profileId == LEGACY_REMOTE }
        if (existing != null) {
            if (token(existing) == plaintext) storage.write(mapOf("viewer_token" to null))
            return
        }
        val reference = UUID.randomUUID().toString()
        if (!credentials.save(reference, plaintext)) return
        val raw = storage.read("snapshot")
        val receivedAt = storage.read("received_at")
        val snapshot = raw?.let { runCatching { WireProtocol.snapshot(it) }.getOrNull() }
        val profile = ConnectionProfile(
            LEGACY_REMOTE, ConnectionMode.REMOTE, displayEndpoint(config.origin), config.origin.toString(),
            authorityId = snapshot?.authorityId, cursorSeq = snapshot?.cursorSeq ?: 0,
            lastUpdatedAt = receivedAt, credentialRef = reference,
        )
        val changes = mutableMapOf(
            cacheKey(LEGACY_REMOTE, "snapshot") to raw,
            cacheKey(LEGACY_REMOTE, "received_at") to receivedAt,
        )
        if (snapshot != null) {
            legacyAlertIds.forEach { changes[alertKey(LEGACY_REMOTE, snapshot.authorityId, it)] = "1" }
        }
        val next = index.upsert(profile).copy(activeProfileId = index.activeProfileId ?: LEGACY_REMOTE)
        if (persist(next, changes, durable = true)) {
            storage.write(mapOf("viewer_token" to null), durable = true)
        }
    }

    @Synchronized
    fun readSnapshotCache(profileId: String): Pair<String?, String?> =
        storage.read(cacheKey(profileId, "snapshot")) to storage.read(cacheKey(profileId, "received_at"))

    @Synchronized
    fun readTimelineCache(profileId: String): List<TimelineEntry> =
        decode<List<TimelineEntry>>(storage.read(cacheKey(profileId, "timeline"))).orEmpty()

    @Synchronized
    fun readCache(profileId: String): ProfileCache {
        val (snapshot, receivedAt) = readSnapshotCache(profileId)
        return ProfileCache(snapshot, receivedAt, readTimelineCache(profileId))
    }

    @Synchronized
    fun writeCache(
        profileId: String,
        local: ReceivedSnapshot,
        timeline: List<TimelineEntry>,
        durable: Boolean = false,
        phase: ConnectionPhase? = null,
    ) {
        val profile = value.value.profiles.firstOrNull { it.profileId == profileId } ?: return
        val updated = profile.copy(
            authorityId = local.snapshot.authorityId, cursorSeq = local.snapshot.cursorSeq,
            lastUpdatedAt = local.receivedAt.toString(), connectionHold = phase ?: profile.connectionHold,
        )
        persist(
            value.value.upsert(updated),
            mapOf(
                cacheKey(profileId, "snapshot") to WireProtocol.encodeSnapshot(local.snapshot),
                cacheKey(profileId, "received_at") to updated.lastUpdatedAt,
                cacheKey(profileId, "timeline") to Json.encodeToString(timeline),
            ),
            durable,
        )
    }

    @Synchronized
    fun markFirstAlert(authorityId: String?, eventId: String, profileId: String? = null): Boolean {
        val key = alertKey(profileId, authorityId, eventId)
        return storage.read(key) == null && storage.write(mapOf(key to "1"))
    }

    private fun persist(
        next: ConnectionProfiles,
        extra: Map<String, String?> = emptyMap(),
        durable: Boolean = true,
    ): Boolean {
        if (!storage.write(extra + (INDEX to Json.encodeToString(next)), durable)) return false
        value.value = next
        return true
    }

    private fun ConnectionProfiles.upsert(profile: ConnectionProfile): ConnectionProfiles {
        val updated = profiles.map { if (it.profileId == profile.profileId) profile else it }
        return copy(profiles = if (updated.any { it.profileId == profile.profileId }) updated else updated + profile)
    }

    private inline fun <reified T> decode(raw: String?): T? =
        raw?.let { runCatching { profileStorageJson.decodeFromString<T>(it) }.getOrNull() }

    private fun cacheKey(profileId: String, field: String) = "profile/$profileId/$field"
    private fun alertKey(profileId: String?, authorityId: String?, eventId: String) =
        if (authorityId != null) "alert/auth/${authorityId.length}/$authorityId/$eventId"
        else "alert/profile/${profileId?.length ?: -1}/${profileId.orEmpty()}/$eventId"

    companion object {
        private const val INDEX = "connection_profiles_v1"
        const val LEGACY_REMOTE = "default-remote"
        private val profileStorageJson = Json { ignoreUnknownKeys = true }
    }
}

internal fun restoredPhase(profile: ConnectionProfile?): ConnectionPhase =
    if (profile == null) ConnectionPhase.UNCONFIGURED else profile.connectionHold ?: ConnectionPhase.UNREACHABLE

internal fun unreachablePhase(
    mode: ConnectionMode,
    hasRemote: Boolean,
    leftLan: Boolean = true,
    hasTailscale: Boolean = false,
): ConnectionPhase =
    if (mode == ConnectionMode.LAN && !hasRemote && !hasTailscale && leftLan) {
        ConnectionPhase.LEFT_LAN_NO_REMOTE
    } else {
        ConnectionPhase.UNREACHABLE
    }

private val REMOTE_SWITCH_ELIGIBLE_PHASES = setOf(
    ConnectionPhase.LEFT_LAN_NO_REMOTE,
    ConnectionPhase.UNREACHABLE,
    ConnectionPhase.RECONNECTING,
    ConnectionPhase.AWAITING_AUTHORIZATION,
    ConnectionPhase.STOPPED_TIMEOUT,
)

internal fun findQuickRemoteSwitchTarget(
    profiles: ConnectionProfiles,
    phase: ConnectionPhase,
): ConnectionProfile? {
    val active = profiles.active ?: return null
    if (active.mode != ConnectionMode.LAN || phase !in REMOTE_SWITCH_ELIGIBLE_PHASES) return null
    return profiles.profiles.firstOrNull { it.mode == ConnectionMode.REMOTE }
}

internal fun resolveConnectionSnapshotInstant(received: ReceivedSnapshot?): Instant? =
    DisplayMapper.instant(received?.snapshot?.dataAsOf ?: received?.snapshot?.generatedAt) ?: received?.receivedAt

internal data class ConnectionStatus(val phase: ConnectionPhase, val lastVerifiedAt: Instant?) {
    val stale get() = phase != ConnectionPhase.CONNECTED && lastVerifiedAt != null
    fun lastUpdateLabel() = lastVerifiedAt?.let { "最后更新 ${DisplayMapper.displayMinutes(it.toString())}" } ?: "尚未同步"
    fun snapshotAlignedUpdateLabel(snapshot: MonitorSnapshot?): String = when {
        snapshot?.dataAsOf != null -> "截至 ${compactObservedTime(snapshot.dataAsOf)}"
        snapshot != null -> "快照 ${compactObservedTime(snapshot.generatedAt)}"
        else -> lastUpdateLabel()
    }
}
