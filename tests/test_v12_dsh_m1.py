"""Unit and real-Node integration tests for v1.2.0 M1 DeepSeek Harness observer & Track-A poller."""
from __future__ import annotations

import http.server, json, os, shutil, subprocess, sys, threading
from pathlib import Path

from jsonschema import Draft202012Validator
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector._dsh_projcache_signals import extract_proj_signals, load_archived_session_ids
from collector.dsh_projcache_poller import DshProjcachePoller
from desktop_runtime._agent_dsh_discovery import (
    DSH_OBSERVER_ID, DSH_OBSERVER_PKG, decode_win_subprocess_bytes, discover_dsh_homes,
    discover_valid_cordis_profiles, format_dsh_observer_cordis_block,
    inspect_dsh_observer_cordis_patch, is_valid_cordis_profile_dir,
    resolve_windows_system32_tool, rewrite_dsh_observer_cordis_patch, stage_dsh_observer_plugin,
)
from desktop_runtime._agent_hooks_dsh import DshHookError
from shared.protocol import Reducer, validate_event

SCHEMA = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
EVENT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorEvent"})
SNAPSHOT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorSnapshot"})


def _write_proj_doc(dsh_dir: Path, sid: str, doc: dict) -> Path:
    s_dir = dsh_dir / "storages" / "session_projcache" / "sessions"
    s_dir.mkdir(parents=True, exist_ok=True)
    target = s_dir / f"{sid}.json"
    target.write_text(json.dumps(doc), encoding="utf-8")
    return target


def _write_workspace(dsh_dir: Path, archived_ids: list[str]) -> Path:
    st_dir = dsh_dir / "storages"
    st_dir.mkdir(parents=True, exist_ok=True)
    ws = st_dir / "workspace.json"
    ws.write_text(json.dumps({"global": {"archivedSessionIds": archived_ids}}), encoding="utf-8")
    return ws


def _assert_valid_events(events: list[dict], reducer: Reducer | None = None) -> None:
    for ev in events:
        validate_event(ev)
        EVENT_VALIDATOR.validate(ev)
        if reducer is not None:
            reducer.apply_event(ev)


def test_turn_boundary_terminal_mappings_and_goal_convergence(tmp_path: Path):
    dsh_dir = tmp_path / "dsh"
    dsh_dir.mkdir()
    poller = DshProjcachePoller(dsh_dir=dsh_dir, idle_seconds=30.0)
    assert poller.poll(now=1000.0) == []

    reducer = Reducer()
    _write_proj_doc(dsh_dir, "tb-s1", {
        "identity": {"cwd": "/tmp/ws/dsh-app"},
        "rows": {"title": {"seq": 1, "val": "TurnBoundary lifecycle"}, "turnBoundary": {"seq": 2, "val": {"openTurnStartSeq": 1, "lastTurnEnd": None}}},
    })
    e1 = poller.poll(now=1001.0)
    assert [e["event_type"] for e in e1] == ["run.started", "turn.started"]
    _assert_valid_events(e1, reducer)
    assert reducer.build_snapshot("2026-12-08T08:00:01Z")["runs"][0]["work_state"] == "running"

    _write_proj_doc(dsh_dir, "tb-s1", {
        "identity": {"cwd": "/tmp/ws/dsh-app"},
        "rows": {"title": {"seq": 1, "val": "TurnBoundary lifecycle"}, "turnBoundary": {"seq": 4, "val": {"openTurnStartSeq": None, "lastTurnEnd": {"reason": {"kind": "completed"}}}}},
    })
    e2 = poller.poll(now=1003.0)
    assert [e["event_type"] for e in e2] == ["turn.ended"]
    _assert_valid_events(e2, reducer)
    assert reducer.build_snapshot("2026-12-08T08:00:03Z")["runs"][0]["work_state"] == "turn_ended"

    _write_proj_doc(dsh_dir, "tb-s1", {"identity": {"cwd": "/tmp/ws/dsh-app"}, "rows": {"turnBoundary": {"seq": 6, "val": {"openTurnStartSeq": 6}}}})
    e3 = poller.poll(now=1005.0)
    assert [e["event_type"] for e in e3] == ["turn.started"]
    _assert_valid_events(e3, reducer)

    _write_proj_doc(dsh_dir, "tb-s1", {
        "identity": {"cwd": "/tmp/ws/dsh-app"},
        "rows": {"turnBoundary": {"seq": 8, "val": {"openTurnStartSeq": None, "lastTurnEnd": {"reason": {"kind": "max-tokens"}}}}},
    })
    e4 = poller.poll(now=1007.0)
    assert len(e4) == 1 and e4[0]["event_type"] == "turn.failed" and e4[0]["payload"]["failure_reason"] == "max_turns"
    _assert_valid_events(e4, reducer)
    snap_fail = reducer.build_snapshot("2026-12-08T08:00:07Z")
    SNAPSHOT_VALIDATOR.validate(snap_fail)
    assert snap_fail["runs"][0]["work_state"] == "failed" and snap_fail["runs"][0]["failure_reason"] == "max_turns"

    for idx, (rk, exp_type, exp_reason) in enumerate([
        ("error", "turn.failed", "api_error"),
        ("blocked", "turn.failed", "unknown"),
        ("aborted", "run.cancelled", None),
        ("other-pause", "run.idle", None),
    ], start=10):
        _write_proj_doc(dsh_dir, "tb-s1", {"rows": {"turnBoundary": {"seq": idx * 2, "val": {"openTurnStartSeq": idx * 2}}}})
        _assert_valid_events(poller.poll(now=1000.0 + idx * 2), reducer)
        _write_proj_doc(dsh_dir, "tb-s1", {"rows": {"turnBoundary": {"seq": idx * 2 + 1, "val": {"openTurnStartSeq": None, "lastTurnEnd": {"reason": {"kind": rk}}}}}})
        ev_end = poller.poll(now=1000.0 + idx * 2 + 1)
        assert len(ev_end) == 1 and ev_end[0]["event_type"] == exp_type and ev_end[0]["payload"].get("failure_reason") == exp_reason
        _assert_valid_events(ev_end, reducer)

    sig_comp = extract_proj_signals("g-1", {"rows": {"goal": {"seq": 3, "val": {"current": {"goal": {"phase": "complete"}}}}}}, 1.0)
    assert sig_comp.explicit_terminal == "turn.ended"
    sig_blk = extract_proj_signals("g-2", {"rows": {"goal": {"seq": 4, "val": {"current": {"goal": {"phase": "blocked"}}}}}}, 1.0)
    assert sig_blk.explicit_terminal == "turn.failed" and sig_blk.failure_reason == "unknown"


def test_user_questions_reply_cycle_fork_origin_and_archived_sessions(tmp_path: Path):
    dsh_dir = tmp_path / "dsh_uq"
    _write_workspace(dsh_dir, ["archived-cold-1"])
    _write_proj_doc(dsh_dir, "archived-cold-1", {"seq": 3, "rows": {"title": {"seq": 3, "val": "Archived cold"}}})

    poller = DshProjcachePoller(dsh_dir=dsh_dir, idle_seconds=15.0)
    assert poller.poll(now=2000.0) == []

    _write_workspace(dsh_dir, ["archived-cold-1", "archived-new-2"])
    _write_proj_doc(dsh_dir, "archived-new-2", {"seq": 2, "rows": {"turnBoundary": {"seq": 2, "val": {"openTurnStartSeq": 1}}}})
    assert poller.poll(now=2002.0) == []

    reducer = Reducer()
    _write_proj_doc(dsh_dir, "ask-s1", {
        "identity": {"cwd": "/tmp/ws/p1"},
        "rows": {"turnBoundary": {"seq": 2, "val": {"openTurnStartSeq": 1}}, "userQuestions": {"seq": 3, "val": {"active": [{"id": "q-101", "state": "open"}]}}},
    })
    ev_ask = poller.poll(now=2005.0)
    assert [e["event_type"] for e in ev_ask] == ["run.started", "turn.started", "reply.requested"]
    req_id = ev_ask[2]["payload"]["request_id"]
    assert isinstance(req_id, str) and req_id.startswith("request-")
    _assert_valid_events(ev_ask, reducer)
    snap_wait = reducer.build_snapshot("2026-12-08T08:10:05Z")
    SNAPSHOT_VALIDATOR.validate(snap_wait)
    assert snap_wait["runs"][0]["work_state"] == "awaiting_reply" and len(snap_wait["pending_items"]) == 1
    assert poller.poll(now=2030.0) == []

    _write_proj_doc(dsh_dir, "ask-s1", {
        "identity": {"cwd": "/tmp/ws/p1"},
        "rows": {"turnBoundary": {"seq": 2, "val": {"openTurnStartSeq": 1}}, "userQuestions": {"seq": 4, "val": {"active": [{"id": "q-101", "state": "continued"}]}}},
    })
    assert poller.poll(now=2032.0) == []

    _write_proj_doc(dsh_dir, "ask-s1", {
        "identity": {"cwd": "/tmp/ws/p1"},
        "rows": {"turnBoundary": {"seq": 2, "val": {"openTurnStartSeq": 1}}, "userQuestions": {"seq": 5, "val": {"active": []}}},
    })
    ev_resumed = poller.poll(now=2035.0)
    assert len(ev_resumed) == 1 and ev_resumed[0]["event_type"] == "reply.received"
    assert ev_resumed[0]["payload"]["request_id"] == req_id and ev_resumed[0]["payload"]["activity"] == "thinking"
    _assert_valid_events(ev_resumed, reducer)
    snap_run = reducer.build_snapshot("2026-12-08T08:10:35Z")
    assert snap_run["runs"][0]["work_state"] == "running" and snap_run["pending_items"] == []

    _write_proj_doc(dsh_dir, "ask-s1", {
        "identity": {"cwd": "/tmp/ws/p1"},
        "rows": {"turnBoundary": {"seq": 2, "val": {"openTurnStartSeq": 1}}, "userQuestions": {"seq": 6, "val": {"active": [{"id": "q-102", "state": "open"}]}}},
    })
    ev_ask2 = poller.poll(now=2038.0)
    assert [e["event_type"] for e in ev_ask2] == ["reply.requested"]
    _assert_valid_events(ev_ask2, reducer)
    assert len(reducer.build_snapshot("2026-12-08T08:10:38Z")["pending_items"]) == 1

    _write_workspace(dsh_dir, ["archived-cold-1", "archived-new-2", "ask-s1"])
    ev_arch = poller.poll(now=2040.0)
    assert [e["event_type"] for e in ev_arch] == ["turn.ended"]
    _assert_valid_events(ev_arch, reducer)
    snap_arch = reducer.build_snapshot("2026-12-08T08:10:40Z")
    assert snap_arch["runs"][0]["work_state"] == "turn_ended" and snap_arch["pending_items"] == []
    assert poller.poll(now=2045.0) == []

    ws_file = dsh_dir / "storages" / "workspace.json"
    ids1, cache1 = load_archived_session_ids(dsh_dir.resolve())
    assert "ask-s1" in ids1 and cache1 is not None
    ids2, cache2 = load_archived_session_ids(dsh_dir.resolve(), cache1)
    assert ids2 == ids1 and cache2 is cache1
    ws_file.unlink()
    outside = tmp_path / "outside_ws.json"
    outside.write_text('{"global":{"archivedSessionIds":["x"]}}', encoding="utf-8")
    ws_file.symlink_to(outside)
    assert load_archived_session_ids(dsh_dir.resolve()) == (frozenset(), None)
    ws_file.unlink()

    _write_proj_doc(dsh_dir, "fork-session", {"identity": {"cwd": "/tmp/ws/p1", "parentSessionId": "ask-s1", "origin": "fork"}, "rows": {"turnBoundary": {"seq": 2, "val": {"openTurnStartSeq": 1}}}})
    _write_proj_doc(dsh_dir, "real-subagent", {"identity": {"cwd": "/tmp/ws/p1", "parentSessionId": "ask-s1", "origin": "subagent"}, "rows": {"turnBoundary": {"seq": 2, "val": {"openTurnStartSeq": 1}}}})
    _write_proj_doc(dsh_dir, "legacy-subagent", {"identity": {"cwd": "/tmp/ws/p1", "parentSessionId": "ask-s1"}, "rows": {"turnBoundary": {"seq": 2, "val": {"openTurnStartSeq": 1}}}})
    ev_fork_sub = poller.poll(now=2050.0)
    _assert_valid_events(ev_fork_sub)
    by_run = {e["payload"]["run_id"]: e["payload"] for e in ev_fork_sub if e["event_type"] == "run.started"}
    parent_rid = ev_ask[0]["payload"]["run_id"]
    assert len([p for p in by_run.values() if p["parent_run_id"] is None]) == 1
    assert len([p for p in by_run.values() if p["parent_run_id"] == parent_rid]) == 2


def test_dsh_discovery_profiles_staging_cordis_patch_and_windows_helpers(tmp_path: Path):
    assert DSH_OBSERVER_ID == "agent-monitor-observer" and DSH_OBSERVER_PKG == "@agent-monitor/dsh-observer"
    home, env_dir, ptr_target, win_ptr = tmp_path / "home", tmp_path / "env_dsh", tmp_path / "pointed_dsh", tmp_path / "win_state_home"
    dot_dsh, dot_beta = home / ".dsh", home / ".dsh-beta"
    mac_sup = home / "Library" / "Application Support" / "DSH NEXT"
    mac_hh, win_roam = mac_sup / "harness-home", tmp_path / "Roaming" / "DSH Desktop"
    for d in (env_dir, dot_dsh, dot_beta, mac_hh, ptr_target, win_roam, win_ptr):
        d.mkdir(parents=True, exist_ok=True)
    (mac_sup / "desktop-next-location.json").write_text(json.dumps({"harnessHome": str(ptr_target)}), encoding="utf-8")
    (win_roam / "state.json").write_text(json.dumps({"dsh": {"dataDir": str(win_ptr)}}), encoding="utf-8")

    mac_homes = discover_dsh_homes(home, {"AGENT_MONITOR_DSH_DIR": str(env_dir), "DSH_HOME": str(dot_dsh)}, platform="darwin")
    assert mac_homes == [env_dir.resolve(), dot_dsh.resolve(), dot_beta.resolve(), mac_hh.resolve(), ptr_target.resolve()]
    win_homes = discover_dsh_homes(home, {"APPDATA": str(tmp_path / "Roaming"), "LOCALAPPDATA": str(tmp_path / "Local")}, platform="win32")
    assert win_ptr.resolve() in win_homes

    valid_web, valid_cli, bad_prof = dot_dsh / "profiles" / "web", ptr_target / "profiles" / "cli", dot_dsh / "profiles" / "random-dir"
    for p in (valid_web, valid_cli, bad_prof):
        p.mkdir(parents=True, exist_ok=True)
        (p / "cordis.yml").write_text("plugins: {}\n", encoding="utf-8")
    (valid_web / "package.json").write_text(json.dumps({"name": "custom", "dsh": {"profile": "web"}}), encoding="utf-8")
    (valid_cli / "package.json").write_text(json.dumps({"name": "@deepseek-ai/dsh-profile-cli"}), encoding="utf-8")
    (bad_prof / "package.json").write_text(json.dumps({"name": "unrelated-pkg"}), encoding="utf-8")

    assert is_valid_cordis_profile_dir(valid_web) and is_valid_cordis_profile_dir(valid_cli) and not is_valid_cordis_profile_dir(bad_prof)
    assert discover_valid_cordis_profiles(mac_homes) == [
        ("web", valid_web.resolve() / "cordis.patch.yml"),
        ("cli", valid_cli.resolve() / "cordis.patch.yml"),
    ]

    data_dir = tmp_path / "am_data"
    plugin_dir = stage_dsh_observer_plugin(data_dir)
    assert plugin_dir == data_dir / "managed-plugins" / "dsh-observer"
    assert (plugin_dir / "index.mjs").is_file() and (plugin_dir / "package.json").is_file()

    route_path = data_dir / "route.json"
    orig_empty = b"---\n# user header comment\n[]\n"
    assert inspect_dsh_observer_cordis_patch(orig_empty, plugin_dir, route_path) == ("missing", True)
    installed_b, changed1 = rewrite_dsh_observer_cordis_patch(orig_empty, plugin_dir, route_path, install=True)
    assert changed1 is True and b"# user header comment\n" in installed_b
    assert inspect_dsh_observer_cordis_patch(installed_b, plugin_dir, route_path) == ("exact", False)
    assert rewrite_dsh_observer_cordis_patch(installed_b, plugin_dir, route_path, install=True)[1] is False

    tampered_b = installed_b.replace(str(route_path).encode(), b"/other/route.json")
    assert inspect_dsh_observer_cordis_patch(tampered_b, plugin_dir, route_path)[0] == "tampered"
    with pytest.raises(DshHookError):
        rewrite_dsh_observer_cordis_patch(tampered_b, plugin_dir, route_path, install=True)
    fixed_b, _ = rewrite_dsh_observer_cordis_patch(tampered_b, plugin_dir, route_path, install=True, allow_replace_tampered=True)
    restored_b, changed_rm = rewrite_dsh_observer_cordis_patch(fixed_b, plugin_dir, route_path, install=False, restore_empty_seq=True)
    assert changed_rm is True and restored_b == orig_empty
    assert format_dsh_observer_cordis_block(plugin_dir, route_path) in fixed_b.decode("utf-8")

    assert decode_win_subprocess_bytes("正常UTF8文本".encode("utf-8")) == "正常UTF8文本"
    assert decode_win_subprocess_bytes("信息: GBK中文输出".encode("gbk")) == "信息: GBK中文输出"
    assert resolve_windows_system32_tool("tasklist.exe", {"SystemRoot": r"D:\Windows"}) == r"D:\Windows\System32\tasklist.exe"
    assert resolve_windows_system32_tool("where.exe", {}) == r"C:\Windows\System32\where.exe"
    with pytest.raises(ValueError):
        resolve_windows_system32_tool("../cmd.exe", {})


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime unavailable")
def test_real_node_dsh_observer_plugin_delivery_passthrough_and_fail_open(tmp_path: Path):
    received: list[dict] = []
    auth_headers: list[str] = []
    lock = threading.Lock()

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.path == "/ipc/v1/hooks/raw":
                with lock:
                    auth_headers.append(self.headers.get("Authorization", ""))
                    received.append(json.loads(raw.decode("utf-8")))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"accepted":1}')
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, fmt, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    try:
        plugin_dir = stage_dsh_observer_plugin(tmp_path / "am_data")
        route_file = tmp_path / "am_data" / "route.json"
        route_file.write_text(json.dumps({"ipc_port": port, "ipc_bearer": "am-secret-token-123"}), encoding="utf-8")
        if os.name == "posix":
            os.chmod(route_file, 0o600)

        driver = tmp_path / "run_plugin.mjs"
        driver.write_text(
            """
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";

const [pluginDir, routePath, badRoutePath] = process.argv.slice(2);
const resolvedEntry = createRequire(import.meta.url).resolve(pluginDir);
const mod = await import(pathToFileURL(resolvedEntry).href);
assert.equal(mod.name, "agent-monitor-observer");
assert.equal("inject" in mod, false);
assert.equal("using" in mod, false);

const listeners = new Map();
const ctx = {
  get(key) {
    if (key === "sessionProjections") {
      return { get: (sid) => sid === "s-node-1" ? {
        rows: { title: { val: "Node Cordis Live Session" }, approvalState: { val: { turnOpen: true } }, contextTimeline: { val: { commands: [{ status: "running" }, { status: "done" }] } } },
        identity: { cwd: "/tmp/ws/cordis-proj" },
      } : null };
    }
    throw new Error("optional service missing: " + key);
  },
  on(event, fn, opts) {
    if (event === "job/registered" && opts !== undefined) throw new Error("2-arg fallback test");
    const arr = listeners.get(event) || [];
    if (opts?.prepend) arr.unshift(fn); else arr.push(fn);
    listeners.set(event, arr);
    return () => { const cur = listeners.get(event) || [], i = cur.indexOf(fn); if (i >= 0) cur.splice(i, 1); };
  },
};

mod.apply(ctx, { routePath });
ctx.on("approval/request", () => ({ shortCircuited: true }), { prepend: true });
for (const fn of listeners.get("agent/created") || []) fn({ sessionId: "s-node-1" });

const emit = (ev, ...args) => { for (const fn of [...(listeners.get(ev) || [])]) fn(...args); };
emit("session/event", "s-node-1", { type: "turn/start", turnId: 1, prompt: "Inspect DSH" });
emit("session/event", "s-node-1", { type: "tool/start", callId: "c-1", toolName: "Bash", input: { command: "ls" } });
emit("session/event", "s-node-1", { type: "tool/end", callId: "c-1", toolName: "Bash" });
emit("session/event", "s-node-1", { type: "subagent/start", agentId: "sub-9", agentType: "explorer" });
emit("session/event", "s-node-1", { type: "subagent/end", agentId: "sub-9", agentType: "explorer" });
emit("job/registered", { sessionId: "s-node-1", jobId: "job-7", kind: "shell" });
emit("job/settled", { sessionId: "s-node-1", jobId: "job-7", kind: "shell", status: "done" });
emit("goal/changed", "s-node-1", { current: { goal: { phase: "blocked" } } });
emit("agent/error", { sessionId: "s-node-1", message: "upstream 502" });
emit("agent/aborted", { sessionId: "s-node-1" });
emit("session/event", "s-node-1", { type: "turn/end", turnId: 1, reason: { kind: "max-tokens" } });
emit("session/event", "s-node-1", { type: "turn/end", turnId: 2, reason: { kind: "aborted" } });
emit("session/event", "s-node-1", { type: "turn/end", turnId: 3, reason: { kind: "completed" } });

const ac = new AbortController();
const firstApproval = listeners.get("approval/request")[0];
const expectedDecision = { approved: true, token: "orig" };
const origPromise = Promise.resolve(expectedDecision);
const retPromise = firstApproval({ sessionId: "s-node-1", callId: "ap-1", toolName: "Bash", signal: ac.signal }, () => origPromise);
assert.equal(retPromise, origPromise);
assert.deepEqual(await retPromise, expectedDecision);
assert.throws(() => firstApproval({ sessionId: "s-node-1", callId: "ap-err" }, () => { throw new TypeError("exact-err"); }), /exact-err/);

const firstUq = listeners.get("user-questions/request")[0];
assert.equal(firstUq({ sessionId: "s-node-1", callId: "uq-1", intent: { kind: "plan-review" } }, () => "ans-plan"), "ans-plan");
assert.equal(firstUq({ sessionId: "s-node-1", callId: "uq-2", intent: { kind: "question" } }, () => "ans-q"), "ans-q");

mod.apply({ on(e, f) { if (e === "session/event") f("s-bad", { type: "turn/start" }); } }, { routePath: badRoutePath });
await new Promise((r) => setTimeout(r, 120));
emit("dispose");
""".strip(),
            encoding="utf-8",
        )

        bad_route = tmp_path / "bad_route.json"
        bad_route.write_text(json.dumps({"ipc_port": port, "ipc_bearer": "am-secret-token-123"}), encoding="utf-8")
        if os.name == "posix":
            os.chmod(bad_route, 0o644)

        env = {**os.environ, "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1", "ALL_PROXY": "http://127.0.0.1:1"}
        proc = subprocess.run(["node", str(driver), str(plugin_dir), str(route_file), str(bad_route)], capture_output=True, text=True, timeout=10, env=env)
        assert proc.returncode == 0, f"node failed: {proc.stderr}\n{proc.stdout}"
    finally:
        server.shutdown()
        server.server_close()

    assert all(h == "Bearer am-secret-token-123" for h in auth_headers)
    assert all(item["source"] == "deepseek_harness" for item in received)
    recs = [item["record"] for item in received]
    if os.name == "posix":
        assert all(r["session_id"] == "s-node-1" for r in recs)

    names = {r["hook_event_name"] for r in recs}
    assert {
        "UserPromptSubmit", "PreToolUse", "PostToolUse", "SubagentStart", "SubagentStop",
        "StopFailure", "Interrupt", "Stop", "PermissionRequest", "Elicitation",
    } <= names
    assert recs[0]["title"] == "Node Cordis Live Session" and recs[0]["turn_open"] is True
    assert recs[0]["timeline_command_count"] == 2 and recs[0]["active_commands_count"] == 1
    assert len([r for r in recs if r["hook_event_name"] == "PermissionRequest" and r.get("call_id") == "ap-1" and r["supports_remote_control"] is False]) == 1
    assert len([r for r in recs if r["hook_event_name"] == "ApprovalResolved" and r.get("call_id") == "ap-1"]) == 1
    assert [(r["call_id"], r["intent"]["kind"], r["supports_remote_control"]) for r in recs if r["hook_event_name"] == "Elicitation"] == [
        ("uq-1", "plan-review", False),
        ("uq-2", "question", False),
    ]
    assert len([r for r in recs if r["hook_event_name"] == "StopFailure" and r.get("reason") == "max-tokens"]) == 1


def test_agent_manager_dsh_observer_pointer_discovery_and_lifecycle(tmp_path: Path):
    from desktop_runtime.agent_manager import AgentManager
    from desktop_runtime._agent_dsh_discovery import DSH_OBSERVER_ID

    home = tmp_path / "home"
    data_dir = tmp_path / "am_data"
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_bytes(b"#!/bin/sh\nprintf '{}\\n'\n")
    if os.name != "nt":
        helper.chmod(0o700)

    # Custom DSH harness directory pointed to via macOS Application Support/DSH NEXT/desktop-next-location.json
    custom_harness = tmp_path / "custom_dsh_next_harness"
    web_prof = custom_harness / "profiles/web"
    web_prof.mkdir(parents=True, exist_ok=True)
    (web_prof / "cordis.yml").write_text("plugins: {}\n", encoding="utf-8")
    (web_prof / "package.json").write_text(
        json.dumps({"name": "@deepseek-ai/dsh-profile-web", "version": "0.2.3", "dsh": {"profile": "web"}}),
        encoding="utf-8",
    )
    ptr_dir = home / "Library/Application Support/DSH NEXT"
    ptr_dir.mkdir(parents=True, exist_ok=True)
    (ptr_dir / "desktop-next-location.json").write_text(
        json.dumps({"harnessHome": str(custom_harness)}), encoding="utf-8",
    )

    mgr = AgentManager(data_dir, helper, data_dir / "runtime-state.json", home_dir=home, platform="darwin", env={"PATH": ""})
    st0 = mgr.check("dsh")
    assert st0["installed"] is True and st0["status"] == "not_enabled"

    en = mgr.enable("deepseek_harness")
    assert en["status"] == "connected_idle" and en["dsh_mode"] == "dsh_observer"
    patch_file = web_prof / "cordis.patch.yml"
    assert patch_file.is_file() and DSH_OBSERVER_ID in patch_file.read_text(encoding="utf-8")
    staged_mjs = data_dir / "managed-plugins/dsh-observer/index.mjs"
    assert staged_mjs.is_file()

    # Drift detection when staged plugin file is deleted -> repair restores it
    staged_mjs.unlink()
    chk_drift = mgr.check("dsh")
    assert chk_drift["status"] == "error" and chk_drift["can_repair"] is True
    rep = mgr.repair("dsh")
    assert rep["status"] == "connected_idle" and rep["dsh_mode"] == "dsh_observer" and staged_mjs.is_file()

    # Disable removes patch cleanly
    dis = mgr.disable("dsh")
    assert dis["status"] == "not_enabled" and not patch_file.exists()


# ---------------------------------------------------------------------------
# V1.3 control-v2: real-Node hook-gate races for the native DSH plugin
# ---------------------------------------------------------------------------


def _is_alias(value: object, kind: str) -> bool:
    if not isinstance(value, str) or not value.startswith(kind + "-"):
        return False
    suffix = value[len(kind) + 1:]
    return len(suffix) == 32 and all(ch in "0123456789abcdef" for ch in suffix)


class _GateServer:
    """Threaded loopback IPC server with a per-path responder and request journal."""

    def __init__(self, responder):
        self.requests: list[dict] = []
        self.auth: list[str] = []
        self.closed: list[str] = []
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()
        self._responder = responder
        gate = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length)
                try:
                    doc = json.loads(raw.decode("utf-8")) if raw else {}
                except ValueError:
                    doc = {}
                with gate._lock:
                    gate.auth.append(self.headers.get("Authorization", ""))
                    gate.requests.append({"path": self.path, "body": doc})
                    index = gate._counts.get(self.path, 0)
                    gate._counts[self.path] = index + 1
                result = gate._responder(self.path, doc, index)
                if result == "block":
                    self._block()
                    return
                status, payload = result
                if isinstance(payload, dict) and self.path.startswith("/ipc/v2/hook-gate/"):
                    defaults = {"launch_id": "test-launch"}
                    if self.path.endswith("/admit") and payload.get("admitted"):
                        defaults.update(action_id=doc["action"]["action_id"], control_epoch=1,
                                        admission_id="test-admission-" + doc["action"]["action_id"])
                    payload = {**defaults, **payload}
                data = b"" if payload is None else json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

            def _block(self):
                import socket, time
                self.connection.settimeout(0.05)
                deadline = time.monotonic() + 6.0
                while time.monotonic() < deadline:
                    try:
                        if self.connection.recv(1, socket.MSG_PEEK) == b"":
                            break
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                with gate._lock:
                    gate.closed.append(self.path)
                self.close_connection = True

            def log_message(self, *args):
                return

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def bodies(self, path: str) -> list[dict]:
        with self._lock:
            return [item["body"] for item in self.requests if item["path"] == path]

    def gate_paths(self) -> list[str]:
        with self._lock:
            return [item["path"] for item in self.requests if item["path"].startswith("/ipc/v2/hook-gate/")]

    def records(self) -> list[dict]:
        with self._lock:
            return [
                item["body"]["record"] for item in self.requests
                if item["path"] == "/ipc/v1/hooks/raw" and isinstance(item["body"], dict) and "record" in item["body"]
            ]


_DRIVER_PRELUDE = """
import { createRequire } from "node:module";
import { pathToFileURL } from "node:url";

const [pluginDir, routePath, missingRoutePath] = process.argv.slice(2);
const mod = await import(pathToFileURL(createRequire(import.meta.url).resolve(pluginDir)).href);
const unhandled = [];
process.on("unhandledRejection", (reason) => unhandled.push(String((reason && reason.message) || reason)));

function makeCtx() {
  const listeners = new Map();
  const ctx = {
    get() { throw new Error("service unavailable"); },
    on(event, fn, opts) {
      const arr = listeners.get(event) || [];
      if (opts && opts.prepend) arr.unshift(fn); else arr.push(fn);
      listeners.set(event, arr);
      return () => { const cur = listeners.get(event) || [], i = cur.indexOf(fn); if (i >= 0) cur.splice(i, 1); };
    },
  };
  const emit = (event, ...args) => { for (const fn of [...(listeners.get(event) || [])]) fn(...args); };
  return { ctx, emit, listeners };
}
function trackedNext(holder) {
  return (...args) => {
    const req = args.find((a) => a && typeof a === "object" && a.signal);
    holder.signal = req ? req.signal : null;
    return new Promise((_resolve, reject) => {
      const sig = holder.signal;
      if (sig && sig.aborted) return reject(new Error("aborted"));
      sig?.addEventListener?.("abort", () => reject(new Error("aborted")), { once: true });
    });
  };
}
function delayedNext(holder, value, ms) {
  return (...args) => {
    const req = args.find((a) => a && typeof a === "object" && a.signal);
    holder.signal = req ? req.signal : null;
    return new Promise((resolve) => setTimeout(() => resolve(value), ms));
  };
}
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const flush = () => wait(250);
const out = (data) => { console.log(JSON.stringify(data)); };
"""

_REMOTE_SCENARIO = """
const { ctx, listeners } = makeCtx();
mod.apply(ctx, { routePath, waitSegmentSeconds: 0.1, renewIntervalSeconds: 3600 });
const approval = listeners.get("approval/request")[0];
const allowHolder = {};
const allow = await approval(
  { sessionId: "s-remote", callId: "call-allow-1", toolName: "Bash", description: "Run unit tests", signal: new AbortController().signal },
  trackedNext(allowHolder),
);
const denyHolder = {};
const deny = await approval(
  { sessionId: "s-remote", callId: "call-deny-1", toolName: "Write", description: "Edit readme", signal: new AbortController().signal },
  trackedNext(denyHolder),
);
await flush();
out({
  allow, deny, unhandled,
  allowSigAborted: allowHolder.signal?.aborted === true,
  allowSigReason: allowHolder.signal?.reason,
  denySigAborted: denyHolder.signal?.aborted === true,
  denySigReason: denyHolder.signal?.reason,
});
"""

_LOCAL_SCENARIO = """
const { ctx, listeners } = makeCtx();
mod.apply(ctx, { routePath, waitSegmentSeconds: 5, renewIntervalSeconds: 3600 });
const approval = listeners.get("approval/request")[0];
const holder = {};
const result = await approval(
  { sessionId: "s-local", callId: "call-local-1", toolName: "Bash", signal: new AbortController().signal },
  delayedNext(holder, { approved: true, via: "local" }, 150),
);
await flush();
out({ result, localSigAborted: holder.signal?.aborted === true, unhandled });
"""

_BYPASS_SCENARIO = """
const { ctx, listeners } = makeCtx();
mod.apply(ctx, { routePath, waitSegmentSeconds: 5, renewIntervalSeconds: 3600 });
const approval = listeners.get("approval/request")[0];
const holders = [];
const results = [];
for (let i = 0; i < 3; i += 1) {
  const holder = {};
  holders.push(holder);
  results.push(await approval(
    { sessionId: `s-bypass-${i}`, callId: `call-bypass-${i}`, toolName: "Bash", signal: new AbortController().signal },
    delayedNext(holder, { approved: false, via: `local-${i}` }, 120),
  ));
}
await flush();
out({ results, aborted: holders.map((h) => h.signal?.aborted === true), unhandled });
"""

_HOST_ABORT_SCENARIO = """
const { ctx, emit, listeners } = makeCtx();
mod.apply(ctx, { routePath, waitSegmentSeconds: 5, renewIntervalSeconds: 3600 });
const approval = listeners.get("approval/request")[0];
const hostAc = new AbortController();
const abortHolder = {};
const abortPromise = approval(
  { sessionId: "s-host", callId: "call-host-1", toolName: "Bash", signal: hostAc.signal },
  trackedNext(abortHolder),
);
await wait(120);
hostAc.abort("user-cancel");
let abortError = null;
try { await abortPromise; } catch (err) { abortError = String((err && err.message) || err); }
await wait(200);
const disposeHolder = {};
const disposePromise = approval(
  { sessionId: "s-dispose", callId: "call-dispose-1", toolName: "Bash", signal: new AbortController().signal },
  trackedNext(disposeHolder),
);
await wait(120);
emit("dispose");
let disposeError = null;
try { await disposePromise; } catch (err) { disposeError = String((err && err.message) || err); }
await flush();
out({
  abortError, disposeError, unhandled,
  abortSigAborted: abortHolder.signal?.aborted === true,
  abortSigReason: abortHolder.signal?.reason,
  disposeSigAborted: disposeHolder.signal?.aborted === true,
});
"""

_QUESTIONS_SCENARIO = """
const { ctx, listeners } = makeCtx();
mod.apply(ctx, { routePath, waitSegmentSeconds: 0.1, renewIntervalSeconds: 3600 });
const ask = listeners.get("user-questions/request")[0];
const qHolder = {};
const answer = await ask(
  { sessionId: "s-q", callId: "call-q-1", intent: { kind: "question" }, signal: new AbortController().signal },
  trackedNext(qHolder),
);
const pHolder = {};
const plan = await ask(
  { sessionId: "s-q", callId: "call-q-2", intent: { kind: "plan-review" }, signal: new AbortController().signal },
  trackedNext(pHolder),
);
const localHolder = {};
const localAnswer = await ask(
  { sessionId: "s-q", callId: "call-q-3", intent: { kind: "question" }, signal: new AbortController().signal },
  delayedNext(localHolder, "local-answer", 120),
);
await flush();
out({
  answer, plan, localAnswer, unhandled,
  qAborted: qHolder.signal?.aborted === true,
  qReason: qHolder.signal?.reason,
  pAborted: pHolder.signal?.aborted === true,
  localAborted: localHolder.signal?.aborted === true,
});
"""

_PASSIVE_SCENARIO = """
const passive = makeCtx();
mod.apply(passive.ctx, { routePath, waitSegmentSeconds: 0.1, renewIntervalSeconds: 3600 });
const approval = passive.listeners.get("approval/request")[0];
const ask = passive.listeners.get("user-questions/request")[0];
const localPromise = Promise.resolve({ approved: true, token: "local" });
const ret = approval({ sessionId: "s-passive", callId: "call-passive-1", toolName: "Bash", signal: new AbortController().signal }, () => localPromise);
const sameReference = ret === localPromise;
const value = await ret;
const questionAnswer = ask({ sessionId: "s-passive", callId: "call-passive-2", intent: { kind: "question" } }, () => "plain-answer");
let syncThrow = null;
try { approval({ sessionId: "s-passive", callId: "call-passive-3" }, () => { throw new TypeError("sync-passive"); }); } catch (err) { syncThrow = String((err && err.message) || err); }

const missing = makeCtx();
mod.apply(missing.ctx, { routePath: missingRoutePath, waitSegmentSeconds: 0.1, renewIntervalSeconds: 3600 });
const missingApproval = missing.listeners.get("approval/request")[0];
const missingAsk = missing.listeners.get("user-questions/request")[0];
const missingPromise = Promise.resolve("missing-local");
const missingRet = missingApproval({ sessionId: "s-missing", callId: "call-missing-1", toolName: "Bash" }, () => missingPromise);
const missingSame = missingRet === missingPromise;
const missingValue = await missingRet;
const missingAnswer = missingAsk({ sessionId: "s-missing", callId: "call-missing-2" }, () => "missing-answer");
await flush();
out({ sameReference, value, questionAnswer, syncThrow, missingSame, missingValue, missingAnswer, unhandled });
"""


def _write_route(path: Path, port: int, *, control_enabled: bool, bearer: str = "hook-bearer-test") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    state = path.with_name("runtime-state.json")
    state.write_text(json.dumps({"core_pid": os.getpid(), "launch_id": "test-launch"}))
    state.chmod(0o600)
    path.write_text(
        json.dumps({"ipc_port": port, "ipc_bearer": bearer, "control_enabled": control_enabled,
                    "state_path": str(state), "launch_id": "test-launch", "pid": os.getpid()}),
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(path, 0o600)
    return path


def _run_driver(tmp_path: Path, scenario: str, route_file: Path, missing_route: Path) -> dict:
    plugin_dir = stage_dsh_observer_plugin(tmp_path / "am_data")
    driver = tmp_path / "driver.mjs"
    driver.write_text(_DRIVER_PRELUDE.strip() + "\n" + scenario.strip() + "\n", encoding="utf-8")
    env = {
        **os.environ,
        "HTTP_PROXY": "http://127.0.0.1:1",
        "HTTPS_PROXY": "http://127.0.0.1:1",
        "ALL_PROXY": "http://127.0.0.1:1",
    }
    proc = subprocess.run(
        ["node", str(driver), str(plugin_dir), str(route_file), str(missing_route)],
        capture_output=True, text=True, timeout=30, env=env,
    )
    assert proc.returncode == 0, f"node failed: {proc.stderr}\n{proc.stdout}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime unavailable")
def test_dsh_plugin_remote_allow_deny_aborts_local_and_reports_progress(tmp_path: Path):
    def responder(path, doc, index):
        if path == "/ipc/v1/hooks/raw":
            return 200, {"accepted": 1}
        if path == "/ipc/v2/hook-gate/admit":
            return 200, {"admitted": True, "action_id": doc.get("action", {}).get("action_id")}
        if path == "/ipc/v2/hook-gate/renew":
            return 200, {"renewed": True}
        if path == "/ipc/v2/hook-gate/wait":
            if index == 0:
                return 200, {"outcome": "decided", "action_id": doc.get("action_id"), "kind": "approve"}
            return 200, {"outcome": "decided", "action_id": doc.get("action_id"), "kind": "deny", "reason": "policy: not allowed here"}
        if path == "/ipc/v2/hook-gate/resolve":
            return 200, {"resolved": 1}
        return 404, {"error": "unknown"}

    server = _GateServer(responder)
    try:
        route_file = _write_route(tmp_path / "am_data" / "route.json", server.port, control_enabled=True)
        result = _run_driver(tmp_path, _REMOTE_SCENARIO, route_file, tmp_path / "missing_route.json")
    finally:
        server.close()

    assert result["allow"] == {"approved": True, "decision": "allow", "source": "remote"}
    assert result["deny"] == {
        "approved": False, "decision": "deny", "reason": "policy: not allowed here", "source": "remote",
    }
    assert result["allowSigAborted"] is True and result["allowSigReason"] == "remote-decided"
    assert result["denySigAborted"] is True and result["denySigReason"] == "remote-decided"
    assert result["unhandled"] == []
    assert server.auth and all(value == "Bearer hook-bearer-test" for value in server.auth)

    actions = [body["action"] for body in server.bodies("/ipc/v2/hook-gate/admit")]
    assert len(actions) == 2
    allowed_fields = {
        "action_id", "run_id", "source", "action_kind", "title", "created_at", "expires_at",
        "request_id", "tool_name", "summary", "detail", "options", "allowed_kinds",
        "risk_level", "project_name", "can_fallback_local",
    }
    for action in actions:
        assert set(action) <= allowed_fields
        assert action["source"] == "deepseek_harness" and action["action_kind"] == "approval"
        assert action["allowed_kinds"] == ["approve", "deny"] and action["can_fallback_local"] is True
        assert action["request_id"] in ("call-allow-1", "call-deny-1")
        assert action["title"] == f"Permission: {action['tool_name']}"
        assert _is_alias(action["action_id"], "act") and _is_alias(action["run_id"], "run")
        assert action["created_at"].endswith("Z") and action["expires_at"].endswith("Z")
        assert action["created_at"] <= action["expires_at"]
    assert actions[0]["run_id"] == actions[1]["run_id"]
    assert actions[0]["action_id"] != actions[1]["action_id"]
    for action in actions:
        assert "/" not in action.get("summary", "") and "\\" not in action.get("summary", "")

    recs = server.records()
    permission = [r for r in recs if r["hook_event_name"] == "PermissionRequest"]
    assert sorted(r["call_id"] for r in permission) == ["call-allow-1", "call-deny-1"]
    assert all(r["supports_remote_control"] is True for r in permission)
    resolved = [r for r in recs if r["hook_event_name"] == "ApprovalResolved"]
    assert sorted(r["call_id"] for r in resolved) == ["call-allow-1", "call-deny-1"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime unavailable")
def test_dsh_plugin_local_decision_cancels_remote_wait_and_resolves_gate(tmp_path: Path):
    def responder(path, doc, index):
        if path == "/ipc/v1/hooks/raw":
            return 200, {"accepted": 1}
        if path == "/ipc/v2/hook-gate/admit":
            return 200, {"admitted": True}
        if path == "/ipc/v2/hook-gate/wait":
            return "block"
        if path == "/ipc/v2/hook-gate/resolve":
            return 200, {"resolved": 1}
        return 404, {"error": "unknown"}

    server = _GateServer(responder)
    try:
        route_file = _write_route(tmp_path / "am_data" / "route.json", server.port, control_enabled=True)
        result = _run_driver(tmp_path, _LOCAL_SCENARIO, route_file, tmp_path / "missing_route.json")
    finally:
        server.close()

    assert result["result"] == {"approved": True, "via": "local"}
    assert result["localSigAborted"] is False
    assert result["unhandled"] == []
    assert server.closed.count("/ipc/v2/hook-gate/wait") == 1
    resolves = server.bodies("/ipc/v2/hook-gate/resolve")
    assert len(resolves) == 1 and resolves[0]["reason"] == "local_settled"
    action = server.bodies("/ipc/v2/hook-gate/admit")[0]["action"]
    assert resolves[0]["action_id"] == action["action_id"]
    assert resolves[0]["run_id"] == action["run_id"]
    assert resolves[0]["request_id"] == "call-local-1"


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime unavailable")
def test_dsh_plugin_handback_admit_refusal_and_ipc_503_fall_back_locally(tmp_path: Path):
    def responder(path, doc, index):
        if path == "/ipc/v1/hooks/raw":
            return 200, {"accepted": 1}
        if path == "/ipc/v2/hook-gate/admit":
            if index == 1:
                return 200, {"admitted": False, "decision": "handback", "reason": "control_disabled"}
            return 200, {"admitted": True}
        if path == "/ipc/v2/hook-gate/wait":
            if index == 0:
                return 200, {"outcome": "handback", "reason": "no_online_client"}
            return 503, {"code": "shutting_down"}
        if path == "/ipc/v2/hook-gate/resolve":
            return 200, {"resolved": 1}
        return 404, {"error": "unknown"}

    server = _GateServer(responder)
    try:
        route_file = _write_route(tmp_path / "am_data" / "route.json", server.port, control_enabled=True)
        result = _run_driver(tmp_path, _BYPASS_SCENARIO, route_file, tmp_path / "missing_route.json")
    finally:
        server.close()

    assert result["results"] == [
        {"approved": False, "via": "local-0"},
        {"approved": False, "via": "local-1"},
        {"approved": False, "via": "local-2"},
    ]
    assert result["aborted"] == [False, False, False]
    assert result["unhandled"] == []
    assert len(server.bodies("/ipc/v2/hook-gate/admit")) == 3
    assert len(server.bodies("/ipc/v2/hook-gate/wait")) == 2
    permission = [r for r in server.records() if r["hook_event_name"] == "PermissionRequest"]
    assert len(permission) == 3 and all(r["supports_remote_control"] is True for r in permission)


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime unavailable")
def test_dsh_plugin_host_abort_and_dispose_tear_down_both_sides(tmp_path: Path):
    def responder(path, doc, index):
        if path == "/ipc/v1/hooks/raw":
            return 200, {"accepted": 1}
        if path == "/ipc/v2/hook-gate/admit":
            return 200, {"admitted": True}
        if path == "/ipc/v2/hook-gate/wait":
            return "block"
        if path == "/ipc/v2/hook-gate/resolve":
            return 200, {"resolved": 1}
        return 404, {"error": "unknown"}

    server = _GateServer(responder)
    try:
        route_file = _write_route(tmp_path / "am_data" / "route.json", server.port, control_enabled=True)
        result = _run_driver(tmp_path, _HOST_ABORT_SCENARIO, route_file, tmp_path / "missing_route.json")
    finally:
        server.close()

    assert result["abortSigAborted"] is True and result["abortSigReason"] == "user-cancel"
    assert result["abortError"] == "aborted"
    assert result["disposeSigAborted"] is True and result["disposeError"] == "aborted"
    assert result["unhandled"] == []
    assert server.closed.count("/ipc/v2/hook-gate/wait") == 2
    resolves = server.bodies("/ipc/v2/hook-gate/resolve")
    assert any(item["reason"] == "host_aborted" for item in resolves)


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime unavailable")
def test_dsh_plugin_user_questions_remote_reply_and_handback_for_question_and_plan_review(tmp_path: Path):
    def responder(path, doc, index):
        if path == "/ipc/v1/hooks/raw":
            return 200, {"accepted": 1}
        if path == "/ipc/v2/hook-gate/admit":
            return 200, {"admitted": True}
        if path == "/ipc/v2/hook-gate/wait":
            if index == 0:
                return 200, {"outcome": "decided", "action_id": doc.get("action_id"), "kind": "reply", "answer_text": "Use option B"}
            if index == 1:
                return 200, {"outcome": "decided", "action_id": doc.get("action_id"), "kind": "reply", "answer_text": "Approve plan"}
            return 200, {"outcome": "handback", "reason": "local_settled"}
        if path == "/ipc/v2/hook-gate/resolve":
            return 200, {"resolved": 1}
        return 404, {"error": "unknown"}

    server = _GateServer(responder)
    try:
        route_file = _write_route(tmp_path / "am_data" / "route.json", server.port, control_enabled=True)
        result = _run_driver(tmp_path, _QUESTIONS_SCENARIO, route_file, tmp_path / "missing_route.json")
    finally:
        server.close()

    assert result["answer"] == {
        "answered": True, "intentKind": "question", "answer": "Use option B",
        "answers": {"answer": "Use option B"}, "text": "Use option B", "source": "remote",
    }
    assert result["plan"]["intentKind"] == "plan-review" and result["plan"]["answer"] == "Approve plan"
    assert result["qAborted"] is True and result["qReason"] == "remote-decided"
    assert result["pAborted"] is True
    assert result["localAnswer"] == "local-answer" and result["localAborted"] is False
    assert result["unhandled"] == []

    actions = [body["action"] for body in server.bodies("/ipc/v2/hook-gate/admit")]
    assert [item["action_kind"] for item in actions] == ["question", "question", "question"]
    assert [item["allowed_kinds"] for item in actions] == [["reply"], ["reply"], ["reply"]]
    assert actions[0]["title"] == "Question" and actions[1]["title"] == "Plan review"
    recs = server.records()
    elicitations = [r for r in recs if r["hook_event_name"] == "Elicitation"]
    assert sorted((r["call_id"], r["intent"]["kind"]) for r in elicitations) == [
        ("call-q-1", "question"), ("call-q-2", "plan-review"), ("call-q-3", "question"),
    ]
    assert all(r["supports_remote_control"] is True for r in elicitations)
    results = [r for r in recs if r["hook_event_name"] == "ElicitationResult"]
    assert sorted((r["call_id"], r["intent_kind"]) for r in results) == [
        ("call-q-1", "question"), ("call-q-2", "plan-review"), ("call-q-3", "question"),
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime unavailable")
def test_dsh_plugin_control_disabled_and_missing_route_pass_through_synchronously(tmp_path: Path):
    def responder(path, doc, index):
        if path == "/ipc/v1/hooks/raw":
            return 200, {"accepted": 1}
        if path == "/ipc/v2/hook-gate/admit":
            return 200, {"admitted": True}
        if path == "/ipc/v2/hook-gate/wait":
            return 200, {"outcome": "decided", "kind": "approve"}
        if path == "/ipc/v2/hook-gate/resolve":
            return 200, {"resolved": 1}
        return 404, {"error": "unknown"}

    server = _GateServer(responder)
    try:
        route_file = _write_route(tmp_path / "am_data" / "route.json", server.port, control_enabled=False)
        result = _run_driver(tmp_path, _PASSIVE_SCENARIO, route_file, tmp_path / "missing_route.json")
    finally:
        server.close()

    assert result["sameReference"] is True
    assert result["value"] == {"approved": True, "token": "local"}
    assert result["questionAnswer"] == "plain-answer" and result["syncThrow"] == "sync-passive"
    assert result["missingSame"] is True and result["missingValue"] == "missing-local"
    assert result["missingAnswer"] == "missing-answer"
    assert result["unhandled"] == []
    assert server.gate_paths() == []
    recs = server.records()
    assert recs and all(r["supports_remote_control"] is False for r in recs if "supports_remote_control" in r)
    assert len([r for r in recs if r["hook_event_name"] == "PermissionRequest"]) == 2
    assert len([r for r in recs if r["hook_event_name"] == "Elicitation"]) == 1


@pytest.mark.skipif(shutil.which("node") is None, reason="node runtime unavailable")
def test_dsh_plugin_host_abort_does_not_hang_when_local_resolves_cancelled(tmp_path: Path):
    def responder(path, doc, index):
        if path == "/ipc/v1/hooks/raw":
            return 200, {"accepted": 1}
        if path == "/ipc/v2/hook-gate/admit":
            return 200, {"admitted": True}
        if path == "/ipc/v2/hook-gate/wait":
            time.sleep(0.5)
            return 200, {"outcome": "handback", "reason": "host_aborted"}
        if path == "/ipc/v2/hook-gate/resolve":
            return 200, {"resolved": 1}
        return 404, {"error": "unknown"}

    scenario = """
const { ctx, listeners } = makeCtx();
mod.apply(ctx, { routePath, waitSegmentSeconds: 1, renewIntervalSeconds: 3600 });
const approval = listeners.get("approval/request")[0];
const hostAc = new AbortController();
const resPromise = approval(
  { sessionId: "sess-abort-resolve", callId: "call-ar", toolName: "Bash", signal: hostAc.signal },
  (req) => new Promise((resolve) => {
    req.signal.addEventListener("abort", () => {
      resolve({ approved: false, cancelled: true });
    }, { once: true });
  }),
);
await wait(40);
hostAc.abort("host-stop");
const res = await Promise.race([
  resPromise,
  new Promise((_, reject) => setTimeout(() => reject(new Error("hung_on_host_abort")), 1500)),
]);
await flush();
out({ res, unhandled });
"""
    server = _GateServer(responder)
    try:
        route_file = _write_route(tmp_path / "am_data" / "route.json", server.port, control_enabled=True)
        result = _run_driver(tmp_path, scenario, route_file, tmp_path / "missing_route.json")
    finally:
        server.close()

    assert result["res"] == {"approved": False, "cancelled": True}
    assert result["unhandled"] == []
    assert any(b.get("reason") == "host_aborted" for b in server.bodies("/ipc/v2/hook-gate/resolve"))
