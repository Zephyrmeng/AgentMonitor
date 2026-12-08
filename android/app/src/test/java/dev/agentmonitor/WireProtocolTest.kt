package dev.agentmonitor

import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

// Keep the wire spelling independent of Kotlin serializers, including required nulls.
internal object Raw {
    const val health = """{"status":"ok","read_only":true,"authority_id":"A","snapshot_version":8,"cursor_seq":1,"link_health":"online","mac_last_seen_at":null}"""
    const val time = "2026-12-04T00:00:00Z"
    private const val counts = """{"supported":0,"unsupported":0,"unknown":1}"""
    const val identity = """"source":"codex_cli","project_id":"p","worktree_id":null,"task_id":null,"task_id_confirmed":false,"run_id":"r","parent_run_id":null,"session_id":"s","turn_id":"t","capabilities":{"approval_wait":"unknown","parent_relation":"unknown"}"""
    const val run = """{$identity,"work_state":"running","state_observed_at":"$time","last_tool_error":{"event_id":"tool-err","observed_at":"$time","turn_id":"t","error_code":"timeout"}}"""
    const val pending = """{"project_id":"p","run_id":"r","session_id":"s","turn_id":"t","request_id":null,"work_state":"approval_requested","waiting_since":"$time"}"""
    const val task = """{"task_id":"task","run_ids":[]}"""
    const val session = """{"session_id":"s","run_ids":["r"]}"""
    const val ungroupedSession = """{"session_id":"s","run_ids":[]}"""
    const val project = """{"project_id":"p","tasks":[$task],"independent_sessions":[$session]}"""

    fun snapshot(version: Int, cursor: Int, authority: String = "A") = """
        {"authority_id":"$authority","protocol_version":1,"read_only":true,"snapshot_version":$version,
         "cursor_seq":$cursor,"generated_at":"2026-12-04T01:02:03.123456Z","mac_last_seen_at":"$time","data_as_of":null,
         "link_health":"online","summary":{"pending_attention_count":1,"running_count":1,"failed_count":0,
         "recent_ended_count":0,"total_runs":1},"projects":[$project],"runs":[$run],"pending_items":[$pending],
         "capabilities_summary":{"approval_wait":$counts,"parent_relation":$counts}}
    """.trimIndent()

    fun event(seq: Int, id: String = "evt-$seq") = """
        {"protocol_version":1,"event_id":"$id","producer_id":"mac","producer_epoch":"epoch","seq":$seq,
         "observed_at":"$time","event_type":"approval.requested","payload":{$identity,"request_id":null}}
    """.trimIndent()

    private fun rows(cursors: IntRange) = cursors.joinToString(",") {
        """{"cursor_seq":$it,"received_at":"$time","event":${event(it)},"is_replay":true,"should_alert":false}"""
    }

    fun page(cursors: IntRange, end: Int, last: Int? = cursors.lastOrNull(), more: Boolean = false,
             authority: String = "A", reset: Boolean = false) = """
        {"authority_id":"$authority","events":[${rows(cursors)}],"cursor_seq":$end,"page_last_cursor":$last,
         "has_more":$more,"cursor_valid":${!reset},"reset_required":$reset}
    """.trimIndent()

    fun replay(cursors: IntRange, end: Int, authority: String = "A") =
        """{"type":"replay_events","authority_id":"$authority","cursor_seq":$end,"events":[${rows(cursors)}],"should_alert":false}"""

    fun frame(type: String, version: Int, cursor: Int, authority: String = "A", id: String = "critical",
              reason: String = "cursor_ahead"): String {
        val extra = when (type) {
            "cursor_reset_required" -> ""","reason":"$reason" """
            "critical_update" -> ""","server_broadcast_at":"$time","server_received_at":"$time","alert_event":${event(cursor, id)}"""
            else -> ""","server_broadcast_at":"$time" """
        }
        return """{"type":"$type","authority_id":"$authority","cursor_seq":$cursor,"snapshot":${snapshot(version, cursor, authority)}$extra}"""
    }
}

class WireProtocolTest {
    @Test
    fun healthAcceptsOptionalNonnegativeQuarantinedCount() {
        fun withCount(value: String) = Raw.health.dropLast(1) + ""","quarantined_count":$value}"""
        assertEquals(0L, WireProtocol.health(Raw.health).quarantinedCount)
        assertEquals(0L, WireProtocol.health(withCount("0")).quarantinedCount)
        assertEquals(2L, WireProtocol.health(withCount("2")).quarantinedCount)
        for (invalid in listOf("-1", "\"2\"", "2.0", "null")) {
            assertThrows(IllegalArgumentException::class.java) { WireProtocol.health(withCount(invalid)) }
        }
    }

    @Test
    fun wireModelsReadHealthPagesAndAllFiveFrameTypes() {
        val health = WireProtocol.health(Raw.health)
        assertEquals("A", health.authorityId)
        assertEquals(1L, WireProtocol.page(Raw.page(1..1, 1)).pageLastCursor)
        assertEquals(2L, WireProtocol.frame(Raw.replay(1..2, 2)).cursorSeq)
        for (type in listOf("snapshot", "snapshot_update", "critical_update", "cursor_reset_required")) {
            assertEquals("A", WireProtocol.frame(Raw.frame(type, 4, 2)).authorityId)
        }
        val page = Raw.page(1..1, 1)
        for (invalid in listOf(
            page.replace(Raw.time, "2026-02-30T00:00:00Z"),
            page.replace("evt-1", "evt/1"),
            page.replace("approval.requested", "tool.failed"), // missing error_code
            page.replace("approval.requested", "collector.heartbeat"), // run payload
            page.replace("\"is_replay\":true", "\"is_replay\":false"),
            page.replace("\"should_alert\":false", "\"should_alert\":true"),
        )) assertThrows(IllegalArgumentException::class.java) { WireProtocol.page(invalid) }
        val beat = page.replace("approval.requested", "collector.heartbeat")
            .replace("""{${Raw.identity},"request_id":null}""", """{"status":"alive"}""")
        assertEquals(EventType.HEARTBEAT, WireProtocol.page(beat).events.single().event.eventType)
        assertThrows(IllegalArgumentException::class.java) { WireProtocol.frame(Raw.replay(1..101, 101)) }
        val initial = Raw.frame("snapshot", 1, 1)
        for (mismatch in listOf(
            initial.replaceFirst("\"A\"", "\"B\""),
            initial.replaceFirst("\"cursor_seq\":1", "\"cursor_seq\":2"),
        )) {
            assertThrows(InitialEnvelopeMismatch::class.java) { WireProtocol.frame(mismatch) }
        }
    }

    @Test
    fun sourceSerializerDecodesNewFiveAgentsAndAliases() {
        val cases = listOf(
            "workbuddy" to Source.WORKBUDDY,
            "codebuddy" to Source.CODEBUDDY,
            "codebuddy_cli" to Source.CODEBUDDY,
            "codebuddy-cli" to Source.CODEBUDDY,
            "cbc" to Source.CODEBUDDY,
            "kimi_code" to Source.KIMI_CODE,
            "zcode" to Source.ZCODE,
            "qwen_code" to Source.QWEN_CODE,
            "qcode" to Source.QWEN_CODE,
            "qwen" to Source.QWEN_CODE,
            "qoder" to Source.QODER,
            "qoder_cli" to Source.QODER,
            "qoder-cn" to Source.QODER,
            "deepseek_harness" to Source.DEEPSEEK_HARNESS,
            "dsh" to Source.DEEPSEEK_HARNESS,
            "deepseek" to Source.DEEPSEEK_HARNESS,
            "deepseek-harness" to Source.DEEPSEEK_HARNESS,
            "future_unknown_agent" to Source.UNKNOWN,
        )
        for ((wire, expected) in cases) {
            val raw = Raw.snapshot(1, 1).replace("\"source\":\"codex_cli\"", "\"source\":\"$wire\"")
            val parsed = WireProtocol.snapshot(raw)
            assertEquals("wire=$wire", expected, parsed.runs.single().source)
        }
        val encodedQwen = WireProtocol.encodeSnapshot(
            WireProtocol.snapshot(Raw.snapshot(1, 1).replace("\"source\":\"codex_cli\"", "\"source\":\"qcode\"")),
        )
        assertEquals(true, encodedQwen.contains("\"source\":\"qwen_code\""))
        val encodedQoder = WireProtocol.encodeSnapshot(
            WireProtocol.snapshot(Raw.snapshot(1, 1).replace("\"source\":\"codex_cli\"", "\"source\":\"qoder_cli\"")),
        )
        assertEquals(true, encodedQoder.contains("\"source\":\"qoder\""))
        val encodedDeepSeek = WireProtocol.encodeSnapshot(
            WireProtocol.snapshot(Raw.snapshot(1, 1).replace("\"source\":\"codex_cli\"", "\"source\":\"dsh\"")),
        )
        assertEquals(true, encodedDeepSeek.contains("\"source\":\"deepseek_harness\""))
        val encodedCbc = WireProtocol.encodeSnapshot(
            WireProtocol.snapshot(Raw.snapshot(1, 1).replace("\"source\":\"codex_cli\"", "\"source\":\"cbc\"")),
        )
        assertEquals(true, encodedCbc.contains("\"source\":\"codebuddy\""))
    }

    @Test
    fun usageSourceSummaryAndBucketsMaintainBidirectionalAndForwardCompatibility() {
        val fullUsageJson = """
            {"captured_at":"2026-12-07T06:00:00Z","sources":[
                {"source":"codex_cli","window_5h_used_pct":42.0,"window_5h_reset_at":"2026-12-07T09:00:00Z",
                 "window_7d_used_pct":26.5,"window_7d_reset_at":"2026-12-11T00:00:00Z",
                 "today_total_tokens":1240000,"today_input_tokens":310000,"today_output_tokens":90000,
                 "today_cached_input_tokens":840000,"quota_kind":"rolling_windows","quota_state":"fresh",
                 "source_updated_at":"2026-12-07T05:59:30Z","plan_label":"Plus",
                 "cycle_used_pct":null,"cycle_reset_at":null,"cycle_window_kind":null,
                 "credits_remaining":120.0,"credits_total":null,"credits_unit":"Credits","today_used_credits":null,
                 "buckets":null},
                {"source":"antigravity","quota_kind":"multi_bucket","quota_state":"fresh",
                 "source_updated_at":"2026-12-07T05:58:00Z","today_total_tokens":850000,
                 "buckets":[
                     {"bucket_id":"gemini","bucket_label":"Gemini","window_kind":"5h","is_primary_bucket":true,"used_pct":15.0,"reset_at":"2026-12-07T10:30:00Z"},
                     {"bucket_id":"claude_gpt","bucket_label":"Claude/GPT","window_kind":"5h","is_primary_bucket":false,"used_pct":70.0,"reset_at":null}
                 ]},
                {"source":"workbuddy","quota_kind":"local_usage_only","quota_state":"fresh",
                 "today_used_credits":12.5,"credits_unit":"Credits"},
                {"source":"qoder","quota_kind":"future_quota_kind_v2","quota_state":"future_state_v2",
                 "cycle_used_pct":55.0,"cycle_reset_at":"2027-01-01T00:00:00Z","cycle_window_kind":"future_biweekly",
                 "credits_remaining":900,"credits_total":2000,"credits_unit":"Cr",
                 "buckets":[{"bucket_id":"addon","bucket_label":"Add-on","window_kind":"future_pack","used_pct":null}]},
                {"source":"deepseek_harness","quota_kind":"balance_only","quota_state":"fresh",
                 "credits_remaining":110.0,"credits_unit":"¥","today_total_tokens":420000},
                {"source":"codebuddy","quota_kind":"local_usage_only","quota_state":"fresh",
                 "today_used_credits":19.9,"credits_unit":"Credits","today_total_tokens":80000}
            ]}
        """.trimIndent()

        // 1. Legacy 9-field UsageSourceSummary still decodes cleanly with all new fields defaulting to null.
        val legacyJson = """
            {"captured_at":"2026-12-07T06:00:00Z","sources":[
                {"source":"codex_cli","window_5h_used_pct":35.0,"today_total_tokens":50000}
            ]}
        """.trimIndent()
        val legacySnap = WireProtocol.snapshot(Raw.snapshot(1, 1).dropLast(1) + ""","usage_summary":$legacyJson}""")
        val legacySource = legacySnap.usageSummary!!.sources.single()
        assertEquals(35.0, legacySource.window5hUsedPct ?: -1.0, 0.001)
        assertEquals(null, legacySource.quotaKind)
        assertEquals(null, legacySource.buckets)
        assertEquals(legacySnap, WireProtocol.snapshot(WireProtocol.encodeSnapshot(legacySnap)))

        // 2. Extended multi-agent usage_summary round-trips losslessly in both Snapshot and Heartbeat events.
        val extRaw = Raw.snapshot(2, 2).dropLast(1) + ""","usage_summary":$fullUsageJson}"""
        val extSnap = WireProtocol.snapshot(extRaw)
        val sources = extSnap.usageSummary!!.sources
        assertEquals(6, sources.size)
        assertEquals("Plus", sources[0].planLabel)
        assertEquals(120.0, sources[0].creditsRemaining ?: -1.0, 0.001)
        assertEquals(true, sources[1].buckets?.first()?.isPrimaryBucket)
        assertEquals(15.0, sources[1].buckets?.first()?.usedPct ?: -1.0, 0.001)
        assertEquals(12.5, sources[2].todayUsedCredits ?: -1.0, 0.001)
        assertEquals("future_quota_kind_v2", sources[3].quotaKind)
        assertEquals("future_pack", sources[3].buckets?.single()?.windowKind)
        assertEquals(Source.DEEPSEEK_HARNESS, sources[4].source)
        assertEquals("¥", sources[4].creditsUnit)
        assertEquals(Source.CODEBUDDY, sources[5].source)
        assertEquals("local_usage_only", sources[5].quotaKind)
        assertEquals(19.9, sources[5].todayUsedCredits ?: -1.0, 0.001)
        assertEquals("Credits", sources[5].creditsUnit)
        assertEquals(80000L, sources[5].todayTotalTokens)
        assertEquals(extSnap, WireProtocol.snapshot(WireProtocol.encodeSnapshot(extSnap)))

        val beatPage = Raw.page(1..1, 1)
            .replace("approval.requested", "collector.heartbeat")
            .replace("""{${Raw.identity},"request_id":null}""", """{"status":"alive","usage_summary":$fullUsageJson}""")
        val beatUsage = (WireProtocol.page(beatPage).events.single().event.payload as HeartbeatPayload).usageSummary
        assertEquals(6, beatUsage?.sources?.size)

        // 3. Reject malformed bucket/credit values while keeping schema boundaries tight.
        val invalidPayloads = listOf(
            fullUsageJson.replace("\"cycle_used_pct\":55.0", "\"cycle_used_pct\":105.0"),
            fullUsageJson.replace("\"used_pct\":15.0", "\"used_pct\":-0.1"),
            fullUsageJson.replace("\"today_used_credits\":12.5", "\"today_used_credits\":-1.0"),
            fullUsageJson.replace("\"credits_remaining\":120.0", "\"credits_remaining\":-5"),
            fullUsageJson.replace("\"is_primary_bucket\":true", "\"is_primary_bucket\":\"true\""),
            fullUsageJson.replace("\"bucket_id\":\"gemini\"", "\"bucket_id\":\"bad/id\""),
            fullUsageJson.replace("\"source_updated_at\":\"2026-12-07T05:59:30Z\"", "\"source_updated_at\":\"not-utc\""),
        )
        for (bad in invalidPayloads) {
            assertThrows(IllegalArgumentException::class.java) {
                WireProtocol.snapshot(Raw.snapshot(3, 3).dropLast(1) + ""","usage_summary":$bad}""")
            }
        }
    }
}
