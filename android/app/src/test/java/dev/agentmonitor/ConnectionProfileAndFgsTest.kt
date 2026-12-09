package dev.agentmonitor

import java.io.IOException
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneOffset
import javax.crypto.spec.SecretKeySpec
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ConnectionProfileAndFgsTest {
    private val remoteToken = "fixture_viewer"
    private val lanToken = "amv_" + "A".repeat(43)
    private val time = Instant.parse("2026-12-06T03:04:05Z")
    private val cipher = AesGcmCredentialCipher { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
    private val remote = ConnectionProfile("remote", ConnectionMode.REMOTE, "Remote fixture", "https://relay.example.test/")
    private val lan = ConnectionProfile(
        "lan", ConnectionMode.LAN, "Desktop fixture", "https://192.0.2.2:8765/",
        deviceId = "12345678-1234-4abc-8def-123456789012", spkiFingerprint = "sha256:" + "A".repeat(43),
        phoneId = "phone_fixture", serviceName = "Desktop fixture",
    )

    @Test
    fun aesGcmUsesFreshIvRejectsTamperingAndBindsCiphertextToProfileCredential() {
        val storage = TestStorage()
        val secure = SecureCredentialStore(storage, cipher)
        assertTrue(secure.save("first", lanToken))
        val first = requireNotNull(storage.read("first"))
        assertTrue(secure.save("first", lanToken))
        val second = requireNotNull(storage.read("first"))
        assertNotEquals(first.substringBefore('.'), second.substringBefore('.'))
        assertFalse(second.contains(lanToken))
        assertEquals(lanToken, secure.read("first"))
        storage.write(mapOf("substitute" to second))
        assertNull(secure.read("substitute"))
        val tampered = second.replaceRange(second.indexOf('.') + 1, second.indexOf('.') + 2,
            if (second[second.indexOf('.') + 1] == 'A') "B" else "A")
        storage.write(mapOf("first" to tampered))
        assertNull(secure.read("first"))
        assertFalse(secure.save("bad", "AmC1-key_material"))
        assertNull(storage.read("bad"))
    }

    @Test
    fun obsoleteNsdHoldsAreClearedOnlyForProfilesWithATailscaleRoute() {
        val storage = TestStorage()
        val vault = TestStorage()
        val store = profiles(storage, vault)
        val single = lan.copy(connectionHold = ConnectionPhase.AWAITING_AUTHORIZATION)
        val dual = single.copy(profileId = "dual", altEndpoints = listOf(EndpointCandidate("ts", "100.64.0.2", 8765)))
        val revoked = dual.copy(profileId = "revoked", connectionHold = ConnectionPhase.CREDENTIAL_REVOKED)
        for (profile in listOf(single, dual, revoked)) assertTrue(store.saveAndActivate(profile, lanToken))
        store.releaseObsoleteNsdHolds()
        val restored = profiles(storage, vault).state.value.profiles.associateBy { it.profileId }
        assertEquals(ConnectionPhase.AWAITING_AUTHORIZATION, restored[single.profileId]?.connectionHold)
        assertNull(restored.getValue(dual.profileId).connectionHold)
        assertEquals(ConnectionPhase.CREDENTIAL_REVOKED, restored[revoked.profileId]?.connectionHold)
    }

    @Test
    fun legacyRemoteMigrationRetainsOriginSnapshotAndAlertIdsAfterVerifiedReadback() {
        val baseline = Raw.snapshot(3, 2, "authority.legacy")
        val storage = TestStorage(mutableMapOf(
            "viewer_token" to remoteToken,
            "relay_origin" to remote.endpoint,
            "snapshot" to baseline,
            "received_at" to time.toString(),
        ))
        val vault = TestStorage()
        val profiles = profiles(storage, vault)
        profiles.migrateLegacy(setOf("old.event"))
        val migrated = requireNotNull(profiles.state.value.active)
        assertEquals(ConnectionMode.REMOTE, migrated.mode)
        assertEquals(ConnectionProfileStore.LEGACY_REMOTE, migrated.profileId)
        assertEquals(remote.endpoint, storage.read("relay_origin"))
        assertEquals(remote.endpoint, migrated.endpoint)
        assertEquals(remoteToken, profiles.token(migrated))
        assertEquals(2L, migrated.cursorSeq)
        assertEquals(time.toString(), migrated.lastUpdatedAt)
        assertEquals(baseline, profiles.readCache(migrated.profileId).snapshot)
        assertNull(storage.read("viewer_token"))
        assertFalse(profiles.markFirstAlert("authority.legacy", "old.event"))
    }

    @Test
    fun migrationPreservesPlaintextUntilCiphertextCanActuallyBeReadAndCommitted() {
        val storage = TestStorage(mutableMapOf("viewer_token" to remoteToken, "relay_origin" to remote.endpoint))
        val vault = TestStorage().apply { readOverride = { "damaged" } }
        val profiles = profiles(storage, vault)
        profiles.migrateLegacy(emptySet())
        assertEquals(remoteToken, storage.read("viewer_token"))
        assertNull(profiles.state.value.active)
        vault.readOverride = null
        storage.failNextWrite = true
        profiles.migrateLegacy(emptySet())
        assertEquals(remoteToken, storage.read("viewer_token"))
        assertEquals(remote.endpoint, storage.read("relay_origin"))
        profiles.migrateLegacy(emptySet())
        assertNull(storage.read("viewer_token"))
        assertEquals(remoteToken, profiles.token(requireNotNull(profiles.state.value.active)))
    }

    @Test
    fun switchingProfilesKeepsTheirOwnSnapshotTimelineAndDurableAuthorityAlertDedup() {
        val storage = TestStorage()
        val vault = TestStorage()
        val profiles = profiles(storage, vault)
        assertTrue(profiles.saveAndActivate(remote, remoteToken))
        val remoteSnapshot = received("authority.remote", 2)
        val remoteTimeline = listOf(timeline("remote.event", 2))
        profiles.writeCache(remote.profileId, remoteSnapshot, remoteTimeline, durable = true)
        assertTrue(profiles.markFirstAlert("authority.remote", "shared.event"))

        assertTrue(profiles.saveAndActivate(lan, lanToken))
        profiles.writeCache(lan.profileId, received("authority.lan", 4), listOf(timeline("lan.event", 4)), durable = true)
        assertTrue(profiles.markFirstAlert("authority.lan", "shared.event"))
        assertEquals(lan.profileId, profiles.state.value.activeProfileId)
        assertEquals(lanToken, profiles.token(requireNotNull(profiles.state.value.active)))

        val restarted = profiles(storage, vault)
        assertTrue(restarted.activate(remote.profileId))
        val restored = restarted.readCache(remote.profileId)
        assertEquals(remoteTimeline, restored.timeline)
        assertEquals(remoteSnapshot.snapshot, WireProtocol.snapshot(requireNotNull(restored.snapshot)))
        assertEquals(remoteToken, restarted.token(requireNotNull(restarted.state.value.active)))
        assertFalse(restarted.markFirstAlert("authority.remote", "shared.event"))
        assertTrue(restarted.activate(lan.profileId))
        assertFalse(restarted.markFirstAlert("authority.lan", "shared.event"))
        assertEquals(4L, restarted.state.value.active?.cursorSeq)
        assertTrue(restarted.markFirstAlert("authority.new", "shared.event"))
    }

    @Test
    fun failedProfileReplacementKeepsPreviouslyCommittedTokenAndSelection() {
        val storage = TestStorage()
        val vault = TestStorage()
        val profiles = profiles(storage, vault)
        assertTrue(profiles.saveAndActivate(remote, remoteToken))
        storage.failNextWrite = true
        assertFalse(profiles.saveAndActivate(remote, "replacement_fixture"))
        assertEquals(remoteToken, profiles.token(requireNotNull(profiles.state.value.active)))
        val restarted = profiles(storage, vault)
        assertEquals(remoteToken, restarted.token(requireNotNull(restarted.state.value.active)))
    }

    @Test
    fun leftLanKeepsLastVerifiedTimeAndUsesExpiredStatusWithoutInventingAgentState() {
        val phase = unreachablePhase(ConnectionMode.LAN, hasRemote = false)
        val status = ConnectionStatus(phase, time)
        val notice = disconnectedStatusContent(status, ZoneOffset.UTC, LocalDate.of(2026, 12, 6))
        assertEquals(ConnectionPhase.LEFT_LAN_NO_REMOTE, phase)
        assertEquals(ConnectionPhase.UNREACHABLE, unreachablePhase(ConnectionMode.LAN, hasRemote = true))
        assertEquals(ConnectionPhase.UNREACHABLE, unreachablePhase(ConnectionMode.REMOTE, hasRemote = false))
        assertTrue(status.stale)
        assertEquals("数据已过期", notice.subText)
        assertEquals("最后更新 03:04", notice.secondaryLine?.text)
        assertTrue(notice.focusLine.text.contains("在外查看需要设置远程连接"))
    }

    @Test
    fun timeoutPersistsLastVerifiedSnapshotAndRestoresPausedStatusWithoutChangingAgentRuns() {
        val storage = TestStorage()
        val vault = TestStorage()
        val profiles = profiles(storage, vault)
        assertTrue(profiles.saveAndActivate(lan, lanToken))
        val latest = received("authority.lan", 7)
        profiles.writeCache(lan.profileId, latest, emptyList(), durable = true, phase = ConnectionPhase.STOPPED_TIMEOUT)
        val restarted = profiles(storage, vault)
        val phase = restoredPhase(restarted.state.value.active)
        val cached = restarted.readCache(lan.profileId)
        val warning = buildStatusNotificationContent(
            latest.snapshot, TransportState.CONNECTED,
            connectionStatus = ConnectionStatus(phase, Instant.parse(cached.receivedAt)),
        )
        assertEquals(ConnectionPhase.STOPPED_TIMEOUT, phase)
        assertEquals("监控已暂停", warning.title)
        assertEquals("数据已过期", warning.subText)
        assertFalse(warning.focusLine.text.contains("Agent"))
        assertEquals(latest.snapshot, WireProtocol.snapshot(requireNotNull(cached.snapshot)))
        assertEquals(lanToken, restarted.token(requireNotNull(restarted.state.value.active)))
    }

    @Test
    fun authorizationAndRevocationStayScopedWhileRetainingCredentialsAndHistory() {
        val storage = TestStorage()
        val vault = TestStorage()
        val profiles = profiles(storage, vault)
        assertTrue(profiles.saveAndActivate(remote, remoteToken))
        assertTrue(profiles.saveAndActivate(lan, lanToken))
        for (phase in listOf(ConnectionPhase.AWAITING_AUTHORIZATION, ConnectionPhase.CREDENTIAL_REVOKED,
            ConnectionPhase.IDENTITY_CHANGED)) {
            profiles.update(lan.profileId, durable = true) { it.copy(connectionHold = phase) }
            val restarted = profiles(storage, vault)
            assertEquals(phase, restoredPhase(restarted.state.value.active))
            assertEquals(lanToken, restarted.token(requireNotNull(restarted.state.value.active)))
            assertTrue(restarted.activate(remote.profileId))
            assertEquals(ConnectionPhase.UNREACHABLE, restoredPhase(restarted.state.value.active))
        }
    }

    @Test
    fun lanTransportOnlyStopsForRevocationPinFailureOrMissingAuthorization() {
        for (code in listOf(401, 403)) {
            assertEquals(ConnectionPhase.CREDENTIAL_REVOKED, lanTerminalFailure(HttpStatusException(code, null)))
        }
        assertEquals(ConnectionPhase.CREDENTIAL_REVOKED, lanTerminalFailure(LanCredentialRevoked()))
        assertEquals(ConnectionPhase.IDENTITY_CHANGED, lanTerminalFailure(IOException(LanIdentityException())))
        assertEquals(ConnectionPhase.AWAITING_AUTHORIZATION, lanTerminalFailure(LanAuthorizationRequired()))
        assertNull(lanTerminalFailure(HttpStatusException(503, null)))
        assertNull(lanTerminalFailure(IOException("offline fixture")))
    }

    @Test
    fun widgetShowsLastVerifiedTimeAndResumeActionForTimeout() {
        val stopped = offlineWidgetBanner(ConnectionStatus(ConnectionPhase.STOPPED_TIMEOUT, time))
        assertEquals("监控已暂停", stopped.health)
        assertTrue(stopped.badge.label.contains("已过期"))
        assertEquals(MonitorRoute.ResumeMonitoring, stopped.badge.route)
        assertTrue(stopped.times.together(false).startsWith("最后更新 "))
        assertNotEquals("—", stopped.times.data)
        val left = offlineWidgetBanner(ConnectionStatus(ConnectionPhase.LEFT_LAN_NO_REMOTE, time))
        assertEquals("数据已过期", left.badge.label)
        assertEquals(stopped.times, left.times)
        assertEquals(MonitorRoute.Overview, left.badge.route)
    }

    @Test
    fun reverifiedUnchangedSnapshotAdvancesReceiptWithoutChangingRunsOrCursor() {
        val latest = received("authority.lan", 7)
        val persisted = mutableListOf<ReceivedSnapshot>()
        val store = SnapshotStore { local, _, _ -> persisted += local }
        assertEquals(MergeOutcome.ACCEPTED, store.install(latest.snapshot, latest.receivedAt))
        store.confirmReceipt(latest.snapshot, time.plusSeconds(10))
        store.confirmReceipt(received("other.authority", 7).snapshot, time.plusSeconds(12))
        assertEquals(2, persisted.size)
        assertEquals(latest.copy(receivedAt = time.plusSeconds(10)), store.current.value)
    }

    @Test
    fun legacyNullAuthorityAlertsAreIsolatedPerProfileAndRoutesVerifySourceScope() {
        val store = profiles(TestStorage(), TestStorage())
        assertTrue(store.markFirstAlert(null, "ev-same", "profile-a"))
        assertFalse(store.markFirstAlert(null, "ev-same", "profile-a"))
        assertTrue(store.markFirstAlert(null, "ev-same", "profile-b"))

        val snap = received("auth.lan", 1).snapshot
        val runId = snap.runs.firstOrNull()?.runId ?: "run-1"
        val matchingRoute = MonitorRoute.RunDetail(runId, "auth:auth.lan")
        val mismatchedRoute = MonitorRoute.RunDetail(runId, "auth:auth.other")
        assertNull(mismatchedRoute.destination(snap, "auth:auth.lan").runId)
        assertEquals(Tab.ATTENTION, matchingRoute.destination(snap, "auth:auth.lan").tab)
        assertEquals(ConnectionPhase.UNREACHABLE, unreachablePhase(ConnectionMode.LAN, hasRemote = false, leftLan = false))
        assertEquals(ConnectionPhase.LEFT_LAN_NO_REMOTE, unreachablePhase(ConnectionMode.LAN, hasRemote = false, leftLan = true))
    }

    @Test
    fun credentialStoreDistinguishesMissingFromReadErrorAndMigrationKeepsPlaintextOnDiskFailure() {
        val vaultStorage = TestStorage()
        val credStore = SecureCredentialStore(vaultStorage, cipher)
        assertEquals(CredentialRead.Missing, credStore.readChecked("missing-ref"))
        vaultStorage.write(mapOf("corrupt-ref" to "not-valid-base64"))
        assertEquals(CredentialRead.ReadError, credStore.readChecked("corrupt-ref"))

        val storage = TestStorage(mutableMapOf(
            "relay_origin" to "https://relay.example.com/",
            "viewer_token" to "amv_legacy_token_12345",
        ))
        storage.failNextWrite = true
        val store = profiles(storage, TestStorage())
        store.migrateLegacy(emptySet())
        assertEquals("amv_legacy_token_12345", storage.read("viewer_token"))
        assertTrue(store.state.value.profiles.isEmpty())
    }

    @Test
    fun deleteProfileRemovesInactiveProfileCacheAndCredentialWhileProtectingActiveProfile() {
        val storage = TestStorage()
        val vault = TestStorage()
        val store = profiles(storage, vault)
        assertTrue(store.saveAndActivate(remote, remoteToken))
        store.writeCache(remote.profileId, received("authority.remote", 3), listOf(timeline("remote.ev", 3)), durable = true)
        val savedRemote = requireNotNull(store.state.value.active)
        val remoteRef = requireNotNull(savedRemote.credentialRef)
        assertNotEquals(CredentialRead.Missing, SecureCredentialStore(vault, cipher).readChecked(remoteRef))

        assertTrue(store.saveAndActivate(lan, lanToken))
        val savedLan = requireNotNull(store.state.value.active)
        val lanRef = requireNotNull(savedLan.credentialRef)

        // Active profile cannot be deleted; its credential and selection remain untouched.
        assertFalse(store.deleteProfile(lan.profileId))
        assertEquals(lan.profileId, store.state.value.activeProfileId)
        assertEquals(lanToken, store.token(savedLan))
        assertFalse(store.deleteProfile("non-existent"))

        // If persistence fails while deleting an inactive profile, credential is preserved.
        storage.failNextWrite = true
        assertFalse(store.deleteProfile(remote.profileId))
        assertEquals(remoteToken, store.token(savedRemote))

        // Deleting inactive remote profile removes profile, cache, and credential while keeping active LAN intact.
        assertTrue(store.deleteProfile(remote.profileId))
        assertEquals(listOf(lan.profileId), store.state.value.profiles.map { it.profileId })
        assertEquals(lan.profileId, store.state.value.activeProfileId)
        assertEquals(CredentialRead.Missing, SecureCredentialStore(vault, cipher).readChecked(remoteRef))
        assertNull(store.readCache(remote.profileId).snapshot)
        assertNull(store.readCache(remote.profileId).receivedAt)
        assertTrue(store.readCache(remote.profileId).timeline.isEmpty())
        assertEquals(lanToken, SecureCredentialStore(vault, cipher).read(lanRef))
    }

    @Test
    fun quickRemoteSwitchTargetMatchesDegradedLanPhasesOnlyWhenRemoteProfileExists() {
        val bothLanActive = ConnectionProfiles(profiles = listOf(lan, remote), activeProfileId = lan.profileId)
        val lanOnly = ConnectionProfiles(profiles = listOf(lan), activeProfileId = lan.profileId)
        val remoteActive = ConnectionProfiles(profiles = listOf(lan, remote), activeProfileId = remote.profileId)

        for (degraded in listOf(
            ConnectionPhase.LEFT_LAN_NO_REMOTE,
            ConnectionPhase.UNREACHABLE,
            ConnectionPhase.RECONNECTING,
            ConnectionPhase.AWAITING_AUTHORIZATION,
            ConnectionPhase.STOPPED_TIMEOUT,
        )) {
            assertEquals(remote, findQuickRemoteSwitchTarget(bothLanActive, degraded))
            assertNull(findQuickRemoteSwitchTarget(lanOnly, degraded))
            assertNull(findQuickRemoteSwitchTarget(remoteActive, degraded))
        }
        for (nonSwitchPhase in listOf(
            ConnectionPhase.CONNECTED,
            ConnectionPhase.SYNCING,
            ConnectionPhase.PAIRING,
            ConnectionPhase.IDENTITY_CHANGED,
            ConnectionPhase.CREDENTIAL_REVOKED,
        )) {
            assertNull(findQuickRemoteSwitchTarget(bothLanActive, nonSwitchPhase))
        }
    }

    @Test
    fun profileStorePersistsAltEndpointsAndReadsLegacyV11JsonWithoutAltEndpointsField() {
        val legacyIndexJson = """
            {
              "profiles": [
                {
                  "profileId": "legacy-lan-v11",
                  "mode": "LAN",
                  "displayName": "Legacy Mac v1.1",
                  "endpoint": "https://192.168.1.50:8765/",
                  "deviceId": "12345678-1234-4abc-8def-123456789012",
                  "spkiFingerprint": "${"sha256:" + "A".repeat(43)}",
                  "futureUnknownField": "ignored"
                }
              ],
              "activeProfileId": "legacy-lan-v11"
            }
        """.trimIndent()
        val storage = TestStorage(mutableMapOf("connection_profiles_v1" to legacyIndexJson))
        val vault = TestStorage()
        val restoredLegacy = profiles(storage, vault)
        val legacyActive = requireNotNull(restoredLegacy.state.value.active)
        assertEquals("legacy-lan-v11", legacyActive.profileId)
        assertEquals(emptyList<EndpointCandidate>(), legacyActive.altEndpoints)
        assertFalse(legacyActive.hasTailscaleCandidate)

        val alts = listOf(
            EndpointCandidate("lan", "192.168.50.8", 8765),
            EndpointCandidate("ts", "100.64.0.8", 8765),
        )
        val multiEndpointProfile = lan.copy(profileId = "dual-lan-ts", altEndpoints = alts)
        assertTrue(restoredLegacy.saveAndActivate(multiEndpointProfile, lanToken))

        val reloadedStore = profiles(storage, vault)
        val reloaded = requireNotNull(reloadedStore.state.value.active)
        assertEquals("dual-lan-ts", reloaded.profileId)
        assertEquals(alts, reloaded.altEndpoints)
        assertTrue(reloaded.hasTailscaleCandidate)
        assertEquals(
            listOf(
                EndpointCandidate("lan", "192.0.2.2", 8765),
                EndpointCandidate("lan", "192.168.50.8", 8765),
                EndpointCandidate("ts", "100.64.0.8", 8765),
            ),
            reloaded.buildDirectProbeTargets().map { it.candidate },
        )
    }

    private fun profiles(storage: TestStorage, vault: TestStorage) =
        ConnectionProfileStore(storage, SecureCredentialStore(vault, cipher))

    private fun received(authority: String, cursor: Int) =
        ReceivedSnapshot(WireProtocol.snapshot(Raw.snapshot(cursor + 1, cursor, authority)), time)

    private fun timeline(eventId: String, cursor: Long) = TimelineEntry(
        cursor,
        WireProtocol.json.decodeFromString<MonitorEvent>(Raw.event(cursor.toInt(), eventId)),
        time.toString(), isReplay = true, shouldAlert = false,
    )
}

private class TestStorage(private val strings: MutableMap<String, String> = mutableMapOf()) : StringStorage {
    var failNextWrite = false
    var readOverride: ((String) -> String?)? = null

    override fun read(key: String): String? = readOverride?.invoke(key) ?: strings[key]

    override fun write(changes: Map<String, String?>, durable: Boolean): Boolean {
        if (failNextWrite) {
            failNextWrite = false
            return false
        }
        changes.forEach { (key, value) -> if (value == null) strings.remove(key) else strings[key] = value }
        return true
    }
}
