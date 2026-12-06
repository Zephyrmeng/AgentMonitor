package dev.agentmonitor

import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

class ForwardCompatAndPairingTest {

    @Test
    fun forwardCompatibleLenientDecodingHandlesUnknownEnumsAndExtraFieldsWithoutCrashing() {
        val claudeRun = Raw.run
            .replace(""""source":"codex_cli"""", """"source":"claude_code","activity":"editing","activity_detail":"outbox.py","future_run_flag":true""")
        val futureRun = Raw.run
            .replace(""""run_id":"r"""", """"run_id":"r2"""")
            .replace(""""session_id":"s"""", """"session_id":"s2"""")
            .replace(""""source":"codex_cli"""", """"source":"future_agent_v2"""")
            .replace(""""work_state":"running"""", """"work_state":"synthesizing"""")
            .replace(""""approval_wait":"unknown"""", """"approval_wait":"partial"""")
            .replace(""""error_code":"timeout"""", """"error_code":"quota_exhausted"""")
            .replace(""""state_observed_at":"${Raw.time}"""", """"state_observed_at":"${Raw.time}","activity":"future_phase","activity_detail":"分析依赖图","future_nested":{"step":3,"tags":["a","b"]}""")

        val projectWithTwoSessions = """{"project_id":"p","tasks":[${Raw.task}],"independent_sessions":[${Raw.session},{"session_id":"s2","run_ids":["r2"]}],"future_proj_meta":null}"""
        val rawSnapshot = Raw.snapshot(7, 3)
            .replace(""""link_health":"online"""", """"link_health":"relay_degraded"""")
            .replace(Raw.project, projectWithTwoSessions)
            .replace(Raw.run, "$claudeRun,$futureRun")
            .dropLast(1) + ""","future_top_metric":42,"future_top_ratio":0.85}"""

        val snapshot = WireProtocol.snapshot(rawSnapshot, lenient = true)
        assertEquals(LinkHealth.UNSYNCED, snapshot.linkHealth)
        assertEquals(2, snapshot.runs.size)

        val first = snapshot.runs.first { it.runId == "r" }
        assertEquals(Source.CLAUDE_CODE, first.source)
        assertEquals("Claude Code", DisplayMapper.source(first.source))
        assertEquals(ActivityKind.EDITING, first.activity)
        assertEquals("outbox.py", first.activityDetail)
        assertEquals("编辑中 · outbox.py", DisplayMapper.activityLine(first))

        val second = snapshot.runs.first { it.runId == "r2" }
        assertEquals(Source.UNKNOWN, second.source)
        assertEquals("其他来源", DisplayMapper.source(second.source))
        assertEquals(WorkState.UNKNOWN, second.workState)
        assertEquals(Coverage.UNKNOWN, second.capabilities.approvalWait)
        assertEquals(ToolErrorCode.OTHER, second.lastToolError?.errorCode)
        assertNull(second.activity)
        assertEquals("分析依赖图", second.activityDetail)
        assertEquals("分析依赖图", DisplayMapper.activityLine(second))

        // Persist and restore through local SnapshotStore cache after lenient decode.
        val store = SnapshotStore()
        val encoded = WireProtocol.encodeSnapshot(snapshot)
        assertEquals(MergeOutcome.ACCEPTED, store.restoreCache(encoded, Instant.parse(Raw.time).toString()))
        assertEquals(snapshot, store.current.value?.snapshot)

        // Unknown event_type and extra fields in events page and stream frame.
        val futureEventPage = Raw.page(1..1, 1)
            .replace("approval.requested", "tool.progress.v2")
            .replace(""""request_id":null""", """"request_id":null,"activity":"testing","activity_detail":"运行 pytest","extra_num":7""")
        val page = WireProtocol.page(futureEventPage)
        val decodedEvent = page.events.single().event
        assertEquals(EventType.UNKNOWN, decodedEvent.eventType)
        assertFalse(decodedEvent.eventType.critical)
        val runPayload = decodedEvent.payload as RunPayload
        assertEquals(ActivityKind.TESTING, runPayload.activity)
        assertEquals("运行 pytest", runPayload.activityDetail)

        val frameRaw = """{"type":"snapshot_update","authority_id":"A","cursor_seq":3,"server_broadcast_at":"${Raw.time}","future_envelope":123,"snapshot":$rawSnapshot}"""
        val frame = WireProtocol.frame(frameRaw) as StreamFrame.Update
        assertEquals(LinkHealth.UNSYNCED, frame.snapshot.linkHealth)
    }

    @Test
    fun strictSecurityChecksRemainEnforcedUnderLenientDecoding() {
        val base = Raw.snapshot(5, 2)
        val invalidSnapshots = listOf(
            base.replace(""""protocol_version":1""", """"protocol_version":2"""),
            base.replace(""""protocol_version":1""", """"protocol_version":"1""""),
            base.replace(""""read_only":true""", """"read_only":false"""),
            base.replace(""""source":"codex_cli"""", """"source":123"""),
            base.replace(""""state_observed_at":"${Raw.time}"""", """"state_observed_at":"${Raw.time}","activity":123"""),
            base.replace(""""state_observed_at":"${Raw.time}"""", """"state_observed_at":"${Raw.time}","activity_detail":"bad\nline""""),
            base.replace(""""state_observed_at":"${Raw.time}"""", """"state_observed_at":"${Raw.time}","activity_detail":"${"x".repeat(81)}""""),
        )
        for (bad in invalidSnapshots) {
            assertThrows(IllegalArgumentException::class.java) {
                WireProtocol.snapshot(bad, lenient = true)
            }
        }

        // Deeply nested unknown JSON (> 24 levels) is rejected to prevent stack exhaustion.
        val deepNested = (1..26).fold("1") { acc, _ -> """{"a":$acc}""" }
        val deepSnapshot = base.dropLast(1) + ""","deep":$deepNested}"""
        assertThrows(IllegalArgumentException::class.java) {
            WireProtocol.snapshot(deepSnapshot, lenient = true)
        }
    }

    @Test
    fun activityKindLabelsAndActivityLineFormattingFollowZeroPlaceholderRules() {
        val expectedLabels = mapOf(
            "thinking" to (ActivityKind.THINKING to "思考中"),
            "reading" to (ActivityKind.READING to "阅读中"),
            "searching" to (ActivityKind.SEARCHING to "检索中"),
            "editing" to (ActivityKind.EDITING to "编辑中"),
            "executing" to (ActivityKind.EXECUTING to "执行中"),
            "testing" to (ActivityKind.TESTING to "测试中"),
            "browsing" to (ActivityKind.BROWSING to "浏览中"),
            "delegating" to (ActivityKind.DELEGATING to "委派中"),
        )
        assertEquals(expectedLabels.size, ActivityKind.entries.size)
        for ((wire, pair) in expectedLabels) {
            val (kind, label) = pair
            assertEquals(kind, ActivityKind.fromWireOrNull(wire))
            assertEquals(label, kind.label)
        }
        assertNull(ActivityKind.fromWireOrNull("unknown_future_kind"))

        val baseRun = WireProtocol.snapshot(Raw.snapshot(1, 1)).runs.single()
        assertNull(DisplayMapper.activityLine(baseRun))
        assertEquals(
            "思考中",
            DisplayMapper.activityLine(baseRun.copy(activity = ActivityKind.THINKING, activityDetail = null)),
        )
        assertEquals(
            "编辑中 · WireProtocol.kt",
            DisplayMapper.activityLine(baseRun.copy(activity = ActivityKind.EDITING, activityDetail = "WireProtocol.kt")),
        )
        assertEquals(
            "检索中",
            DisplayMapper.activityLine(baseRun.copy(activity = ActivityKind.SEARCHING, activityDetail = "检索中")),
        )
        for (inactive in listOf(WorkState.IDLE, WorkState.TURN_ENDED, WorkState.COMPLETED, WorkState.FAILED, WorkState.CANCELLED)) {
            assertNull(
                DisplayMapper.activityLine(
                    baseRun.copy(workState = inactive, activity = ActivityKind.EXECUTING, activityDetail = "pytest"),
                ),
            )
        }
    }

    @Test
    fun usageSummaryRoundTripsInSnapshotsAndHeartbeatsAndFormatsTokensAndQuotas() {
        val usageJson = """
            {"captured_at":"2026-12-05T15:00:00Z","sources":[
                {"source":"codex_cli","window_5h_used_pct":42.5,"window_5h_reset_at":"2026-12-05T18:30:00Z",
                 "window_7d_used_pct":18,"window_7d_reset_at":"2026-12-10T00:00:00Z",
                 "today_total_tokens":1280000,"today_input_tokens":920000,"today_output_tokens":360000,
                 "today_cached_input_tokens":640000,"future_source_field":"ignored"},
                {"source":"claude_code","window_5h_used_pct":null,"window_5h_reset_at":null,
                 "window_7d_used_pct":null,"window_7d_reset_at":null,"today_total_tokens":12400}
            ],"future_usage_field":true}
        """.trimIndent()

        val withoutUsage = WireProtocol.snapshot(Raw.snapshot(1, 1))
        assertFalse(shouldShowUsageSummary(withoutUsage))
        assertFalse(shouldShowUsageSummary(withoutUsage.copy(usageSummary = UsageSummary(Raw.time, emptyList()))))

        val withUsageRaw = Raw.snapshot(2, 2).dropLast(1) + ""","usage_summary":$usageJson}"""
        val decoded = WireProtocol.snapshot(withUsageRaw)
        assertTrue(shouldShowUsageSummary(decoded))
        val usage = requireNotNull(decoded.usageSummary)
        assertEquals(2, usage.sources.size)
        assertEquals(42.5, usage.sources[0].window5hUsedPct ?: -1.0, 0.001)
        assertEquals(18.0, usage.sources[0].window7dUsedPct ?: -1.0, 0.001)
        assertEquals(1_280_000L, usage.sources[0].todayTotalTokens)
        assertEquals(Source.CLAUDE_CODE, usage.sources[1].source)
        assertEquals(12_400L, usage.sources[1].todayTotalTokens)

        val roundTripped = WireProtocol.snapshot(WireProtocol.encodeSnapshot(decoded))
        assertEquals(decoded, roundTripped)

        // Heartbeat event carrying usage_summary.
        val beatPage = Raw.page(1..1, 1)
            .replace("approval.requested", "collector.heartbeat")
            .replace("""{${Raw.identity},"request_id":null}""", """{"status":"alive","usage_summary":$usageJson}""")
        val beatPayload = WireProtocol.page(beatPage).events.single().event.payload as HeartbeatPayload
        assertEquals(1_280_000L, beatPayload.usageSummary?.sources?.first()?.todayTotalTokens)

        // Reject out-of-range percentages or negative token counts.
        for (badUsage in listOf(
            usageJson.replace("42.5", "100.5"),
            usageJson.replace("42.5", "-1"),
            usageJson.replace("1280000", "-10"),
            usageJson.replace("2026-12-05T15:00:00Z", "bad-time"),
        )) {
            assertThrows(IllegalArgumentException::class.java) {
                WireProtocol.snapshot(Raw.snapshot(3, 3).dropLast(1) + ""","usage_summary":$badUsage}""")
            }
        }

        // Formatting helpers.
        assertEquals("—", formatCompactTokens(null))
        assertEquals("0", formatCompactTokens(0L))
        assertEquals("850", formatCompactTokens(850L))
        assertEquals("12.4K", formatCompactTokens(12_400L))
        assertEquals("1.00M", formatCompactTokens(999_990L))
        assertEquals("1.28M", formatCompactTokens(1_280_000L))
        assertEquals("2.50B", formatCompactTokens(2_500_000_000L))
        assertEquals("42.5%", formatQuotaPercent(42.5))
        assertEquals("18%", formatQuotaPercent(18.0))
        assertEquals("输入 920.0K · 缓存 640.0K · 输出 360.0K", formatUsageTokenBreakdown(usage.sources[0]))
        val shanghai = ZoneId.of("Asia/Shanghai")
        assertEquals(
            "42.5% · 重置 02:30",
            formatQuotaWindowMeta(42.5, "2026-12-05T18:30:00Z", shanghai, LocalDate.of(2026, 12, 6)),
        )
    }

    @Test
    fun pairingUriParserEnforcesSecurityWhitelistAndSettingsDraftRequiresExplicitConfirmation() {
        val httpsUri = "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=viewer_tok+123&label=Mac+Studio"
        val parsed = PairingUriParser.parse(httpsUri) as PairingParseResult.Success
        val remoteDraft = parsed.draft as PairingDraft.Remote
        assertEquals("https://relay.example.com/", remoteDraft.config.origin.toString())
        assertEquals("viewer_tok+123", remoteDraft.config.viewerToken)
        assertEquals("relay.example.com", parsed.draft.hostDisplay)
        assertEquals("Mac Studio", parsed.draft.label)

        val loopbackUri = "agentmonitor://pair?v=1&url=http%3A%2F%2F127.0.0.1%3A8765&token=local_viewer_token"
        val loopbackOk = PairingUriParser.parse(loopbackUri, allowDebugLoopback = true) as PairingParseResult.Success
        assertEquals("127.0.0.1:8765", loopbackOk.draft.hostDisplay)
        assertTrue(PairingUriParser.parse(loopbackUri, allowDebugLoopback = false) is PairingParseResult.Failure)

        val invalidUris = listOf(
            "",
            "https://relay.example.com?v=1&token=abc",
            "agentmonitor://other?v=1&url=https%3A%2F%2Frelay.example.com&token=abc12345",
            "agentmonitor://pair?url=https%3A%2F%2Frelay.example.com&token=abc12345",
            "agentmonitor://pair?v=2&url=https%3A%2F%2Frelay.example.com&token=abc12345",
            "agentmonitor://pair?v=1&url=http%3A%2F%2F192.168.1.10%3A8765&token=abc12345",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Fuser%3Apass%40relay.example.com&token=abc12345",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com%2Fsubpath&token=abc12345",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=abc12345#frag",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Fgood.example.com&url=https%3A%2F%2Fevil.example.com&token=abc12345",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=short7",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=bad%20space",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=%E4%B8%AD%E6%96%87",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=%ZZ",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=abc12345&label=bad%0Alabel",
        )
        for (bad in invalidUris) {
            val failure = PairingUriParser.parse(bad, allowDebugLoopback = true)
            assertTrue("Expected failure for: $bad", failure is PairingParseResult.Failure)
            assertTrue((failure as PairingParseResult.Failure).reason.isNotBlank())
        }

        // Verify SettingsDraftState stages draft with domain confirmation without overwriting saved config.
        val saved = requireNotNull(RelayConfig.parse("https://saved.example.com", "saved_token"))
        val draft = SettingsDraftState()
        val stagedResult = draft.stagePairingUri(httpsUri) { saved }
        assertTrue(stagedResult is PairingParseResult.Success)
        assertEquals("https://relay.example.com/", draft.baseUrl)
        assertEquals("viewer_tok+123", draft.token)
        assertNotNull(draft.pendingPairing)
        assertEquals("relay.example.com", draft.pendingPairing?.hostDisplay)

        // Subsequent initialize() on cold-start deep link must NOT wipe staged pairing draft.
        draft.initialize { saved }
        assertEquals("https://relay.example.com/", draft.baseUrl)
        assertNotNull(draft.pendingPairing)

        // Invalid URI keeps current draft intact and surfaces error message.
        val badStage = draft.stagePairingUri("agentmonitor://pair?v=99&url=https%3A%2F%2Fx.com&token=tok") { saved }
        assertTrue(badStage is PairingParseResult.Failure)
        assertNotNull(draft.pairingError)
        assertEquals("https://relay.example.com/", draft.baseUrl)

        // Discarding draft restores previously saved configuration.
        draft.reset(saved)
        assertEquals("https://saved.example.com/", draft.baseUrl)
        assertEquals("saved_token", draft.token)
        assertNull(draft.pendingPairing)
        assertNull(draft.pairingError)
    }

    @Test
    fun negotiatedFeatureHeaderIncludesDisplayTitlesAndLiveTelemetry() {
        assertEquals("display_titles,live_telemetry", RelayStreamClient.NEGOTIATED_FEATURES)
    }

    @Test
    fun relayExportedLiveTelemetrySnapshotContractDecodesLosslessly() {
        val relayExportedJson = """
            {
              "authority_id": "auth-relay-v10",
              "protocol_version": 1,
              "read_only": true,
              "snapshot_version": 4,
              "generated_at": "2026-12-05T15:25:00Z",
              "mac_last_seen_at": "2026-12-05T15:24:58Z",
              "data_as_of": "2026-12-05T15:24:55Z",
              "cursor_seq": 3,
              "link_health": "online",
              "usage_summary": {
                "captured_at": "2026-12-05T15:20:00Z",
                "sources": [
                  {
                    "source": "codex_cli",
                    "window_5h_used_pct": 42.5,
                    "window_5h_reset_at": "2026-12-05T18:30:00Z",
                    "window_7d_used_pct": 18,
                    "window_7d_reset_at": "2026-12-10T00:00:00Z",
                    "today_total_tokens": 1280000,
                    "today_input_tokens": 920000,
                    "today_output_tokens": 360000,
                    "today_cached_input_tokens": 640000
                  }
                ]
              },
              "summary": {
                "pending_attention_count": 0,
                "running_count": 2,
                "failed_count": 0,
                "recent_ended_count": 0,
                "total_runs": 2
              },
              "pending_items": [],
              "projects": [
                {
                  "project_id": "project-agent-monitor",
                  "project_name": "AgentMonitor",
                  "tasks": [],
                  "independent_sessions": [
                    {"session_id": "session-claude-01", "run_ids": ["run-claude-01"]},
                    {"session_id": "session-codex-01", "run_ids": ["run-codex-01"]}
                  ]
                }
              ],
              "runs": [
                {
                  "source": "claude_code",
                  "project_id": "project-agent-monitor",
                  "project_name": "AgentMonitor",
                  "worktree_id": "wt-main",
                  "task_id": null,
                  "task_id_confirmed": false,
                  "run_id": "run-claude-01",
                  "parent_run_id": null,
                  "session_id": "session-claude-01",
                  "turn_id": "turn-claude-01",
                  "run_title": "Claude 跨端契约核验",
                  "activity": "editing",
                  "activity_detail": "编辑 outbox.py",
                  "work_state": "running",
                  "state_observed_at": "2026-12-05T15:24:50Z",
                  "capabilities": {"approval_wait": "supported", "parent_relation": "unknown"},
                  "last_tool_error": null
                },
                {
                  "source": "codex_cli",
                  "project_id": "project-agent-monitor",
                  "project_name": "AgentMonitor",
                  "worktree_id": "wt-main",
                  "task_id": null,
                  "task_id_confirmed": false,
                  "run_id": "run-codex-01",
                  "parent_run_id": null,
                  "session_id": "session-codex-01",
                  "turn_id": "turn-codex-01",
                  "run_title": "Codex 回归测试",
                  "activity": "testing",
                  "activity_detail": "运行 pytest",
                  "work_state": "running",
                  "state_observed_at": "2026-12-05T15:24:55Z",
                  "capabilities": {"approval_wait": "supported", "parent_relation": "unknown"},
                  "last_tool_error": null
                }
              ],
              "capabilities_summary": {
                "approval_wait": {"supported": 2, "unsupported": 0, "unknown": 0},
                "parent_relation": {"supported": 0, "unsupported": 0, "unknown": 2}
              }
            }
        """.trimIndent()

        val snapshot = WireProtocol.snapshot(relayExportedJson, lenient = true)
        assertTrue(shouldShowUsageSummary(snapshot))
        assertEquals(42.5, snapshot.usageSummary?.sources?.single()?.window5hUsedPct ?: -1.0, 0.001)
        assertEquals(1_280_000L, snapshot.usageSummary?.sources?.single()?.todayTotalTokens)

        val claudeRun = snapshot.runs.first { it.runId == "run-claude-01" }
        assertEquals(Source.CLAUDE_CODE, claudeRun.source)
        assertEquals("Claude Code", DisplayMapper.source(claudeRun.source))
        assertEquals("编辑中 · outbox.py", DisplayMapper.activityLine(claudeRun))

        val codexRun = snapshot.runs.first { it.runId == "run-codex-01" }
        assertEquals(ActivityKind.TESTING, codexRun.activity)
        assertEquals("测试中 · 运行 pytest", DisplayMapper.activityLine(codexRun))

        val store = SnapshotStore()
        assertEquals(MergeOutcome.ACCEPTED, store.install(snapshot, Instant.parse("2026-12-05T15:25:01Z")))
        assertEquals(snapshot, store.current.value?.snapshot)
    }

    @Test
    fun collectorPairingPyVectorsAndEdgeCasesMatchCrossPlatformRules() {
        // Exact URI generated by collector.pairing.build_pairing_uri("https://relay.example.com/", "viewer_tok+123", label="Mac Studio (C++)")
        val pyHttpsUri = "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=viewer_tok%2B123&label=Mac%20Studio%20%28C%2B%2B%29"
        val parsedHttps = PairingUriParser.parse(pyHttpsUri) as PairingParseResult.Success
        val remoteDraft = parsedHttps.draft as PairingDraft.Remote
        assertEquals("https://relay.example.com/", remoteDraft.config.origin.toString())
        assertEquals("viewer_tok+123", remoteDraft.config.viewerToken)
        assertEquals("relay.example.com", parsedHttps.draft.hostDisplay)
        assertEquals("Mac Studio (C++)", parsedHttps.draft.label)

        // Reordered query keys, trailing slash on loopback origin, and empty label= are accepted identically.
        val reordered = "agentmonitor://pair?token=viewer_tok%2B123&v=1&label=&url=http%3A%2F%2F127.0.0.1%3A8765%2F"
        val parsedLoopback = PairingUriParser.parse(reordered, allowDebugLoopback = true) as PairingParseResult.Success
        assertEquals("http://127.0.0.1:8765/", (parsedLoopback.draft as PairingDraft.Remote).config.origin.toString())
        assertEquals("127.0.0.1:8765", parsedLoopback.draft.hostDisplay)
        assertNull(parsedLoopback.draft.label)

        // Overlong CJK label truncates to 39 code points + ellipsis "…" matching Python sanitize_display_text(max_len=40).
        val overlongLabel = "甲".repeat(45)
        val overlongUri = "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=abcd1234&label=$overlongLabel"
        val parsedLong = PairingUriParser.parse(overlongUri) as PairingParseResult.Success
        assertEquals("甲".repeat(39) + "…", parsedLong.draft.label)

        // Reject unknown parameters, authority port, empty userinfo '@', malformed UTF-8 percent bytes,
        // encoded whitespace in url, and collector write tokens (amc_*).
        for (bad in listOf(
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=abcd1234&extra=1",
            "agentmonitor://pair:8080?v=1&url=https%3A%2F%2Frelay.example.com&token=abcd1234",
            "agentmonitor://pair?v=1&url=https%3A%2F%2F%40relay.example.com&token=abcd1234",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=abcd1234&label=%FF",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com%20&token=abcd1234",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=amc_secretwrite12345",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=AMC_SECRETWRITE12345",
            "agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=amc1-legacywrite1234",
        )) {
            assertTrue("Expected failure for: $bad", PairingUriParser.parse(bad, allowDebugLoopback = true) is PairingParseResult.Failure)
        }
        val viewerPrefixed = PairingUriParser.parse("agentmonitor://pair?v=1&url=https%3A%2F%2Frelay.example.com&token=amv_readonlytoken99")
        assertTrue(viewerPrefixed is PairingParseResult.Success)
        // Manual RelayConfig.parse entry must enforce the same write-token rejection.
        assertNull(RelayConfig.parse("https://relay.example.com", "amc_secretwrite12345"))
        assertNull(RelayConfig.parse("https://relay.example.com", "AMC1-LEGACYWRITE1234"))
        assertNotNull(RelayConfig.parse("https://relay.example.com", "amv_readonlytoken99"))
    }
}
