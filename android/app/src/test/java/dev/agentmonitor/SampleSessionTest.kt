package dev.agentmonitor

import java.time.Duration
import java.time.Instant
import java.time.ZoneOffset
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class SampleSessionTest {
    @Test
    fun sampleDismissalOnlyHandlesTheCurrentPublication() {
        assertFalse(shouldHandleSampleDismiss(receivedGeneration = 7L, currentGeneration = 8L))
        assertFalse(shouldHandleSampleDismiss(receivedGeneration = -1L, currentGeneration = 8L))
        assertTrue(shouldHandleSampleDismiss(receivedGeneration = 8L, currentGeneration = 8L))
    }

    private class MemoryPreferences : AppearanceKeyValueStore {
        val values = mutableMapOf("theme_mode" to "light", "effect_mode" to "soft_glass")
        var writes = 0
        override fun read(key: String) = values[key]
        override fun write(key: String, value: String) {
            values[key] = value
            writes++
        }
    }

    @Test
    fun sampleSessionRestoresLiveStoreTimelineAndPreferenceBytesOnBothExitPaths() {
        val storage = MemoryPreferences()
        val live = SnapshotStore { received, _, _ ->
            storage.write("snapshot", WireProtocol.encodeSnapshot(received.snapshot))
            storage.write("received_at", received.receivedAt.toString())
        }
        assertEquals(MergeOutcome.ACCEPTED, live.restoreCache(Raw.snapshot(9, 7), Raw.time))
        val original = requireNotNull(live.current.value)
        val timeline = mergeTimelineEntries(emptyList(), WireProtocol.page(Raw.page(1..7, 7)).events)
        fun timelineBytes() = Json.encodeToString(ListSerializer(TimelineEntry.serializer()), timeline).toByteArray()
        val originalTimeline = timelineBytes()
        val originalValues = storage.values.mapValues { it.value.toByteArray() }
        val initialWrites = storage.writes
        var refreshes = 0
        val controller = AppearanceController(AppearancePreferences(storage), { refreshes++ }, {})
        fun displayed() = controller.sampleBundle.value.display(live.current.value, TransportState.CONNECTED, timeline)
        fun verifyLiveData() {
            assertSame(original, live.current.value)
            assertArrayEquals(originalValues.getValue("snapshot"),
                WireProtocol.encodeSnapshot(requireNotNull(live.current.value).snapshot).toByteArray())
            assertArrayEquals(originalTimeline, timelineBytes())
            assertEquals(initialWrites, storage.writes)
            assertEquals(originalValues.keys, storage.values.keys)
            originalValues.forEach { (key, bytes) -> assertArrayEquals(bytes, storage.values.getValue(key).toByteArray()) }
            assertEquals(ThemeMode.LIGHT, controller.persistedThemeMode.value)
            assertEquals(EffectMode.SOFT_GLASS, controller.persistedEffectMode.value)
        }

        for (startMonitoring in listOf(false, true)) {
            assertTrue(controller.setSampleScenario(SampleScenario.RUNNING_AND_PENDING))
            assertEquals(ThemeMode.LIGHT, controller.effectiveThemeMode.value)
            assertEquals(EffectMode.SOFT_GLASS, controller.effectiveEffectMode.value)
            val beforeEdits = refreshes
            controller.setOverviewThemeMode(ThemeMode.DARK, expectedSampleActive = true)
            controller.setOverviewEffectMode(EffectMode.LOW_EFFECT, expectedSampleActive = true)
            assertEquals(beforeEdits + 2, refreshes)
            assertEquals(ThemeMode.DARK, controller.effectiveThemeMode.value)
            assertEquals(EffectMode.LOW_EFFECT, controller.effectiveEffectMode.value)
            verifyLiveData()

            assertTrue(controller.setSampleScenario(SampleScenario.STALE_OFFLINE))
            assertEquals(TransportState.DISCONNECTED, displayed().transport)
            val stale = requireNotNull(controller.sampleBundle.value)
            assertSame(stale.received, displayed().received)
            assertSame(stale.timeline, displayed().timeline)
            assertTrue(showsCachedSnapshot(displayed().transport, displayed().received?.snapshot))
            assertEquals(2L, buildAttentionQueue(displayed().received?.snapshot).totalCount)
            assertEquals(ThemeMode.DARK, controller.effectiveThemeMode.value)
            assertEquals(EffectMode.LOW_EFFECT, controller.effectiveEffectMode.value)
            verifyLiveData()

            if (startMonitoring) {
                controller.setActive(true)
                assertTrue(controller.active.value)
                assertFalse(controller.setSampleScenario(SampleScenario.RUNNING_ONLY))
            } else assertTrue(controller.setSampleScenario(SampleScenario.NONE))
            controller.setOverviewThemeMode(ThemeMode.DARK, expectedSampleActive = true)
            controller.setOverviewEffectMode(EffectMode.LOW_EFFECT, expectedSampleActive = true)
            assertNull(controller.sampleBundle.value)
            assertEquals(ThemeMode.LIGHT, controller.effectiveThemeMode.value)
            assertEquals(EffectMode.SOFT_GLASS, controller.effectiveEffectMode.value)
            assertSame(original, displayed().received)
            assertSame(timeline, displayed().timeline)
            assertFalse(showsCachedSnapshot(displayed().transport, displayed().received?.snapshot))
            assertEquals(1L, buildAttentionQueue(displayed().received?.snapshot).totalCount)
            verifyLiveData()
        }
    }

    @Test
    fun staleOverviewCallbacksAreIgnoredAcrossBothSampleTransitions() {
        val storage = MemoryPreferences()
        val initialValues = storage.values.toMap()
        var refreshes = 0
        val controller = AppearanceController(AppearancePreferences(storage), { refreshes++ }, {})
        fun verifyUnchanged(theme: ThemeMode, effect: EffectMode, expectedRefreshes: Int) {
            assertEquals(initialValues, storage.values)
            assertEquals(0, storage.writes)
            assertEquals(ThemeMode.LIGHT, controller.persistedThemeMode.value)
            assertEquals(EffectMode.SOFT_GLASS, controller.persistedEffectMode.value)
            assertEquals(theme, controller.effectiveThemeMode.value)
            assertEquals(effect, controller.effectiveEffectMode.value)
            assertEquals(expectedRefreshes, refreshes)
        }

        assertTrue(controller.setSampleScenario(SampleScenario.RUNNING_ONLY))
        controller.setOverviewThemeMode(ThemeMode.DARK, expectedSampleActive = true)
        controller.setOverviewEffectMode(EffectMode.LOW_EFFECT, expectedSampleActive = true)
        val beforeStaleLiveEdits = refreshes
        controller.setOverviewThemeMode(ThemeMode.SYSTEM, expectedSampleActive = false)
        controller.setOverviewEffectMode(EffectMode.AUTO, expectedSampleActive = false)
        verifyUnchanged(ThemeMode.DARK, EffectMode.LOW_EFFECT, beforeStaleLiveEdits)

        assertTrue(controller.setSampleScenario(SampleScenario.NONE))
        val beforeStaleSampleEdits = refreshes
        controller.setOverviewThemeMode(ThemeMode.SYSTEM, expectedSampleActive = true)
        controller.setOverviewEffectMode(EffectMode.AUTO, expectedSampleActive = true)
        verifyUnchanged(ThemeMode.LIGHT, EffectMode.SOFT_GLASS, beforeStaleSampleEdits)

        controller.setOverviewThemeMode(ThemeMode.DARK, expectedSampleActive = false)
        controller.setOverviewEffectMode(EffectMode.LOW_EFFECT, expectedSampleActive = false)
        assertEquals(2, storage.writes)
        assertEquals("dark", storage.read("theme_mode"))
        assertEquals("low_effect", storage.read("effect_mode"))
        assertEquals(ThemeMode.DARK, controller.effectiveThemeMode.value)
        assertEquals(EffectMode.LOW_EFFECT, controller.effectiveEffectMode.value)
        assertEquals(beforeStaleSampleEdits + 2, refreshes)
    }

    @Test
    fun previewOpenedInSampleClosesOnLiveDataSelectionAndRuntimeExit() {
        val controller = AppearanceController(AppearancePreferences(MemoryPreferences()), {}, {})
        fun sampleActive() = controller.sampleBundle.value != null
        fun openFromSettings() = PreviewPanelMode.forSample(sampleActive())
        for (startMonitoring in listOf(false, true)) {
            val livePanel = openFromSettings()
            assertEquals(PreviewPanelMode.LIVE, livePanel.forCurrentSample(sampleActive()))
            assertTrue(controller.setSampleScenario(SampleScenario.RUNNING_AND_PENDING))
            val samplePanel = openFromSettings()
            assertEquals(PreviewPanelMode.SAMPLE, samplePanel.forCurrentSample(sampleActive()))
            assertTrue(controller.setSampleScenario(SampleScenario.STALE_OFFLINE))
            assertEquals(samplePanel, samplePanel.forCurrentSample(sampleActive()))

            if (startMonitoring) controller.setActive(true)
            else assertTrue(controller.setSampleScenario(SampleScenario.NONE))
            assertNull(controller.sampleBundle.value)
            assertNull(samplePanel.forCurrentSample(sampleActive()))
            assertEquals(PreviewPanelMode.LIVE, openFromSettings().forCurrentSample(sampleActive()))
        }
    }

    @Test
    fun previewOnFirstLaunchLeavesTheLiveStoreEmpty() {
        val prefs = MemoryPreferences()
        val controller = AppearanceController(AppearancePreferences(prefs), {}, {})
        val store = SnapshotStore { _, _, _ -> error("First-launch preview wrote a live snapshot") }
        for (scenario in SampleScenario.entries) {
            assertTrue(controller.setSampleScenario(scenario))
            val displayed = controller.sampleBundle.value.display(store.current.value, TransportState.UNSYNCED)
            assertEquals(scenario != SampleScenario.NONE, displayed.received != null)
            assertNull(store.current.value)
        }
        controller.setActive(true)
        assertNull(controller.sampleBundle.value.display(store.current.value, TransportState.UNSYNCED).received)
        assertEquals(0, prefs.writes)
    }

    @Test
    fun persistedEditsFromSettingsDuringPreviewSurviveExitAndRecreation() {
        val storage = MemoryPreferences()
        val controller = AppearanceController(AppearancePreferences(storage), {}, {})
        controller.setPersistedEffectMode(EffectMode.AUTO)
        assertEquals("auto", storage.read("effect_mode"))
        controller.setSampleScenario(SampleScenario.RUNNING_ONLY)
        controller.setOverviewThemeMode(ThemeMode.DARK, expectedSampleActive = true)
        controller.setOverviewEffectMode(EffectMode.LOW_EFFECT, expectedSampleActive = true)
        controller.setPersistedThemeMode(ThemeMode.SYSTEM)
        controller.setPersistedEffectMode(EffectMode.SOFT_GLASS)
        assertEquals(ThemeMode.DARK, controller.effectiveThemeMode.value)
        assertEquals(EffectMode.LOW_EFFECT, controller.effectiveEffectMode.value)
        assertEquals(ThemeMode.SYSTEM, controller.persistedThemeMode.value)
        assertEquals(EffectMode.SOFT_GLASS, controller.persistedEffectMode.value)
        controller.setSampleScenario(SampleScenario.NONE)
        val restarted = AppearanceController(AppearancePreferences(storage), {}, {})
        for (session in listOf(controller, restarted)) {
            assertEquals(ThemeMode.SYSTEM, session.effectiveThemeMode.value)
            assertEquals(EffectMode.SOFT_GLASS, session.effectiveEffectMode.value)
            assertNull(session.sampleBundle.value)
        }
    }

    private fun sample(scenario: SampleScenario) = requireNotNull(SampleScenarios.build(scenario))

    @Test
    fun allSamplesValidateRoundTripAndAgreeWithTheirPendingItemsAndTimeline() {
        assertNull(SampleScenarios.build(SampleScenario.NONE))
        val states = mutableSetOf<WorkState>()
        for (scenario in SampleScenario.entries.filter { it != SampleScenario.NONE }) {
            val bundle = sample(scenario)
            val snapshot = bundle.received.snapshot
            assertEquals(scenario, bundle.scenario)
            SnapshotValidator.validate(snapshot)
            assertEquals(snapshot, WireProtocol.snapshot(WireProtocol.encodeSnapshot(snapshot)))
            val waiting = snapshot.runs.filter {
                it.workState == WorkState.APPROVAL_REQUESTED || it.workState == WorkState.AWAITING_REPLY
            }
            assertEquals(waiting.size, snapshot.pendingItems.size)
            for (run in waiting) {
                val item = snapshot.pendingItems.single { it.runId == run.runId }
                assertEquals(run.projectId, item.projectId)
                assertEquals(run.sessionId, item.sessionId)
                assertEquals(run.turnId, item.turnId)
                assertEquals(run.workState, item.workState)
                assertEquals(run.stateObservedAt, item.waitingSince)
            }
            assertEquals((1L..snapshot.cursorSeq).toList(), bundle.timeline.map { it.cursorSeq })
            for (entry in bundle.timeline) {
                SnapshotValidator.validate(entry.event)
                assertTrue(entry.isReplay)
                assertFalse(entry.shouldAlert)
                assertTrue(snapshot.runs.any { it.runId == entry.event.payload.runId })
            }
            states.addAll(snapshot.runs.map { it.workState })
        }
        assertEquals(setOf(WorkState.RUNNING, WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY,
            WorkState.FAILED, WorkState.TURN_ENDED, WorkState.COMPLETED), states)
    }

    @Test
    fun mixedSampleGroupsConfirmedParentAndChildAndThreeIndependentSessions() {
        val bundle = sample(SampleScenario.RUNNING_AND_PENDING)
        val view = bundle.received.snapshot
        assertEquals(LinkHealth.ONLINE, view.linkHealth)
        assertEquals(TransportState.CONNECTED, bundle.transport)
        assertEquals(MonitorSummary(2, 1, 1, 3, 6), view.summary)
        assertEquals(setOf("proj-agent-monitor", "proj-ops-check"), view.projects.map { it.projectId }.toSet())
        val task = view.projects.single { it.projectId == "proj-agent-monitor" }.tasks.single()
        assertEquals(TaskGroup("task-ui-soft-glass", listOf("run-ag-main", "run-codex-ui"), "柔光玻璃与状态监控优化"), task)
        val main = view.runs.single { it.runId == "run-ag-main" }
        val child = view.runs.single { it.runId == "run-codex-ui" }
        assertEquals(main.runId, child.parentRunId)
        assertEquals(WorkState.RUNNING, main.workState)
        assertEquals(WorkState.APPROVAL_REQUESTED, child.workState)
        assertEquals(3, view.projects.single { it.projectId == "proj-ops-check" }.independentSessions.size)
        val failed = view.runs.single { it.workState == WorkState.FAILED }
        val error = requireNotNull(failed.lastToolError)
        assertEquals(ToolErrorCode.TIMEOUT, error.errorCode)
        val event = bundle.timeline.single { it.event.eventId == error.eventId }.event
        assertEquals(EventType.TOOL_FAILED, event.eventType)
        assertEquals(error.errorCode, event.payload.errorCode)
        assertEquals(failed.runId, event.payload.runId)
        val today = Instant.parse(view.generatedAt).atOffset(ZoneOffset.UTC).toLocalDate()
        val failureTime = compactObservedTime(failed.stateObservedAt, today, ZoneOffset.UTC)
        val entry = buildAttentionQueue(view).failures.single()
        assertEquals("超时 · $failureTime", attentionFailureLine(entry, today, ZoneOffset.UTC))
    }

    @Test
    fun runningSampleIsConnectedAndStaleSampleKeepsItsLastKnownWorkAndTimes() {
        val running = sample(SampleScenario.RUNNING_ONLY)
        val live = running.received.snapshot
        assertEquals(TransportState.CONNECTED, running.transport)
        assertEquals(LinkHealth.ONLINE, live.linkHealth)
        assertEquals(MonitorSummary(0, 2, 0, 0, 2), live.summary)
        assertEquals(listOf(0, 2, 0, 0),
            listOf(RunFilter.PENDING, RunFilter.RUNNING, RunFilter.FAILED, RunFilter.ENDED).map { it.count(live.summary) })
        assertTrue(live.pendingItems.isEmpty())
        assertTrue(live.runs.all { it.workState == WorkState.RUNNING })

        val stale = sample(SampleScenario.STALE_OFFLINE)
        val cached = stale.received.snapshot
        assertEquals(TransportState.DISCONNECTED, stale.transport)
        assertEquals(LinkHealth.COLLECTOR_STALE, cached.linkHealth)
        assertEquals(MonitorSummary(1, 1, 1, 1, 3), cached.summary)
        assertEquals(WorkState.APPROVAL_REQUESTED, cached.pendingItems.single().workState)
        assertEquals(setOf(WorkState.APPROVAL_REQUESTED, WorkState.RUNNING, WorkState.FAILED),
            cached.runs.map { it.workState }.toSet())
        val generated = Instant.parse(cached.generatedAt)
        for (time in listOf(cached.dataAsOf, cached.macLastSeenAt)) {
            assertEquals(Duration.ofMinutes(25), Duration.between(Instant.parse(requireNotNull(time)), generated))
        }
        val asOf = Instant.parse(requireNotNull(cached.dataAsOf))
        assertTrue(cached.runs.all { Instant.parse(it.stateObservedAt) <= asOf })
    }
}
