package dev.agentmonitor

import android.net.nsd.NsdManager
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class LanDiscoveryPolicyTest {
    @Test
    fun selectsLegacyNsdOnApi33Through36() {
        for (sdk in listOf(33, 34, 35, 36)) {
            assertEquals(LanDiscoveryBranch.LEGACY_NSD, lanDiscoveryBranch(sdk, interactive = true))
            assertEquals(LanDiscoveryBranch.LEGACY_NSD, lanDiscoveryBranch(sdk, interactive = false))
        }
    }

    @Test
    fun selectsSystemPickerOrApprovedOnlyOnApi37() {
        assertEquals(LanDiscoveryBranch.API37_PICKER, lanDiscoveryBranch(37, interactive = true))
        assertEquals(LanDiscoveryBranch.API37_APPROVED_ONLY, lanDiscoveryBranch(37, interactive = false))
    }

    @Test
    fun mapsPermissionDeniedAndPickerCancelToAuthorizationRequiredOnApi37Only() {
        assertTrue(
            mapDiscoveryFailure(37, NsdManager.FAILURE_PERMISSION_DENIED, picker = false) is LanAuthorizationRequired,
        )
        assertTrue(
            mapDiscoveryFailure(37, NsdManager.FAILURE_INTERNAL_ERROR, picker = true) is LanAuthorizationRequired,
        )
        assertTrue(
            mapDiscoveryFailure(37, NsdManager.FAILURE_INTERNAL_ERROR, picker = false) is DiscoveryUnavailable,
        )
        assertTrue(
            mapDiscoveryFailure(36, NsdManager.FAILURE_INTERNAL_ERROR, picker = true) is DiscoveryUnavailable,
        )
    }
}
