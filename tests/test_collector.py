"""Source-to-wire semantics and failure recovery at the public collector boundaries."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
from threading import Barrier, Thread
from time import perf_counter, sleep

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from collector.adapters import antigravity_hook, codex_hook
from collector.adapters.launcher_adapter import LauncherAdapter, events_file
from collector.outbox import Outbox
from collector.redactor import Redactor
from collector.sender import Sender, http_transport
from shared.protocol import Reducer, validate_event

NOW = "2026-12-04T06:00:00Z"
PRIVATE = "/private/OTHER_PROJECT_DO_NOT_EXPORT"
SAMPLE = ROOT / "fixtures/synthetic/launcher_codex_sample.json"
PLAN = ROOT / "collector/install_plan"


def codex(q, name, source="codex_cli", **data):
    record = dict(session_id=PRIVATE, cwd=PRIVATE, turn_id="turn", hook_event_name=name,
                  prompt=PRIVATE, tool_input={"private": PRIVATE})
    return codex_hook.observe({**record, **data}, source, Redactor(), q)


@pytest.mark.parametrize(("hook", "extra", "kind"), [
    ("SessionStart", {}, "run.started"), ("SessionEnd", {}, "run.completed"),
    ("UserPromptSubmit", {}, "turn.started"),
    ("PreToolUse", {"tool_name": "any"}, "tool.started"),
    ("PreToolUse", {"tool_name": "request_user_input"}, "reply.requested"),
    ("PreToolUse", {"tool_name": "request_user_input_async"}, "reply.requested"),
    ("PostToolUse", {}, "tool.finished"),
    ("PermissionRequest", {}, "approval.requested"), ("Stop", {}, "turn.ended"),
    ("StopFailure", {}, "stop_failure"), ("Interrupt", {}, "run.cancelled"),
    ("SubagentStart", {"agent_id": "child"}, "run.started"),
    ("SubagentStop", {"agent_id": "child"}, "turn.ended"),
])
def test_codex_hook_boundary(hook, extra, kind):
    with Outbox(":memory:") as q:
        event = codex(q, hook, "codex_desktop", **extra)
        validate_event(event)
        p = event["payload"]
        assert event == q.peek() and event["event_type"] == kind
        assert (p["task_id"], p["task_id_confirmed"], p["worktree_id"]) == (None, False, None)
        assert PRIVATE not in json.dumps(event)
        assert p["source"] == "codex_desktop"
        assert (p["parent_run_id"] is not None) == hook.startswith("Subagent")


@pytest.mark.parametrize(("response", "error"), [
    ({"timed_out": True}, "timeout"), ({"exit_code": 1, "stderr": PRIVATE}, "nonzero_exit"),
    ({"error_code": "denied"}, "denied"), ({"isError": True, "content": PRIVATE}, "other")])
def test_tool_failure_never_fails_task(response, error):
    with Outbox(":memory:") as q:
        event = codex(q, "PostToolUse", tool_response=response)
        reducer = Reducer()
        reducer.apply_event(event)
        run, = reducer.build_snapshot(NOW)["runs"]
        assert run["last_tool_error"]["error_code"] == error and run["work_state"] == "running"
        assert PRIVATE not in json.dumps(event)


def test_other_session_child_and_posttool_cannot_resolve_approval():
    with Outbox(":memory:") as q:
        reducer = Reducer()
        for name, data in [("PermissionRequest", {"request_id": "private-wait"}),
                           ("PostToolUse", {}), ("SubagentStop", {"agent_id": "child"}),
                           ("Stop", {"session_id": "other"})]:
            reducer.apply_event(codex(q, name, **data))
        snapshot = reducer.build_snapshot(NOW)
        assert len(snapshot["pending_items"]) == 1
        assert [r["work_state"] for r in snapshot["runs"]].count("approval_requested") == 1


def test_antigravity_protojson_turns_across_processes(tmp_path):
    db = tmp_path / "queue"
    redactor = Redactor({"workspaces": {PRIVATE: {"project_id": "project-monitor", "worktree_id": "wt-p0"}}})
    events = []
    for hook in ("SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "PostInvocation",
                 "PreInvocation", "Stop", "PreInvocation"):
        record = dict(hookEventName=hook, conversationId=PRIVATE, cwd=PRIVATE if not events else "/changed",
                      lastUserInput=PRIVATE, toolCall={"name": "ask_question", "args": {"command": PRIVATE}},
                      fullyIdle=True)
        with Outbox(db) as q:
            events.append(antigravity_hook.observe(record, redactor, q))
    assert [e["event_type"] for e in events] == ["run.started", "turn.started", "tool.started",
            "tool.finished", "run.observed", "turn.started", "turn.ended", "turn.started"]
    assert len({e["payload"]["turn_id"] for e in events[:-1]}) == 1
    assert events[-1]["payload"]["turn_id"] != events[-2]["payload"]["turn_id"]
    for e in events:
        assert e["payload"]["capabilities"] == dict(approval_wait="unknown", parent_relation="unknown")
        assert e["payload"]["worktree_id"] == "wt-p0" and e["payload"]["task_id"] is None
    assert PRIVATE not in json.dumps(events)


def test_outbox_bounds_validation_and_duplicates():
    with Outbox(":memory:", 3) as q:
        first = codex(q, "PermissionRequest", request_id="approval")
        old = codex(q, "PreToolUse")
        latest = codex(q, "Stop")
        assert q.stats() == {"evicted_normal": 1}
        assert q.enqueue(first)
        assert not codex(q, "PostToolUse") and not codex(q, "StopFailure")
        assert q.stats() == dict(evicted_normal=1, rejected_critical=1, rejected_normal=1)
        with pytest.raises(ValueError):
            q.enqueue({**first, "raw": PRIVATE})
        with pytest.raises(ValueError):
            q.enqueue({**first, "seq": 999})
        assert q.peek() == first
        q.acknowledge(first["event_id"])
        settlement = q.peek()
        assert settlement["event_type"] == "approval.resolved"
        q.acknowledge(settlement["event_id"])
        assert q.peek() == latest and q.peek() != old


def test_concurrent_writers_allocate_unique_positions(tmp_path):
    db = tmp_path / "queue"
    with Outbox(db):
        pass
    def emit(i):
        with Outbox(db, timeout=2) as q:
            return codex(q, "UserPromptSubmit", turn_id=None)["payload"]["turn_id"]
    with ThreadPoolExecutor(4) as pool:
        turns = list(pool.map(emit, range(16)))
    assert len(set(turns)) == 16
    with Outbox(db) as q:
        assert q.db.execute("SELECT count(DISTINCT id) FROM queue").fetchone() == (16,)


def test_retry_persists_identical_envelope_and_heartbeat_schedule(tmp_path):
    db = tmp_path / "queue"
    now, attempts = [100.0], []
    statuses = iter([OSError(), 503, 204, 200, 200, 200])
    def post(event):
        attempts.append(event)
        status = next(statuses)
        if isinstance(status, Exception):
            raise status
        return status
    def worker(q):
        return Sender(q, post, batch_size=1, clock=lambda: now[0], monotonic=lambda: now[0])
    with Outbox(db) as q:
        original = codex(q, "Stop")
        sender = worker(q)
        assert not sender.tick() and not sender.tick()
        assert q.retry_state() == (1, 101)
    with Outbox(db) as q:
        sender = worker(q)
        assert not sender.tick() and len(attempts) == 1
        now[0] = 101
        assert not sender.tick() and q.retry_state() == (2, 103)
        now[0] = 103
        assert sender.tick() and attempts == [{"events": [original], "drain_more": True}] * 3
        assert sender.tick() and sender.tick()  # Startup heartbeats from both sender epochs.
        assert not sender.tick()
        now[0] = 130
        assert sender.tick() and attempts[-1]["events"][0]["event_type"] == "collector.heartbeat"
        assert attempts[-1]["events"][0]["payload"] == {"status": "alive"}


def test_http_transport_posts_wire_and_ignores_body():
    received = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"irrelevant":"response"}')
        def log_message(self, *args):
            pass
    with HTTPServer(("127.0.0.1", 0), Handler) as server, Outbox(":memory:") as q:
        thread = Thread(target=server.handle_request, daemon=True)
        thread.start()
        event = codex(q, "Stop")
        assert http_transport(f"http://127.0.0.1:{server.server_port}/api/v1/events")(event) == 200
        thread.join(2)
        assert received == [("/api/v1/events", event)]
    with pytest.raises(ValueError):
        http_transport("http://example.invalid/events")


def test_neutral_cli_normal_invalid_locked_and_unmapped(tmp_path):
    db, cfg = tmp_path / "outbox", tmp_path / "config"
    cfg.write_text(json.dumps({"codex_sessions": {"s": "codex_desktop"}}))
    def invoke(body, host="codex"):
        env = {**os.environ, "AGENT_MONITOR_CODEX_DIR": "", "AGENT_MONITOR_ANTIGRAVITY_DIR": ""}
        proc = subprocess.run([sys.executable, "-IB", str(ROOT / "collector/hook_cli.py"), host, str(db), str(cfg)],
                              input=body, capture_output=True, timeout=2, env=env)
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"{}\n", b"")
    record = {"hook_event_name": "PermissionRequest", "session_id": "s", "cwd": PRIVATE}
    invoke(json.dumps(record).encode())
    invoke(json.dumps({**record, "session_id": "unregistered"}).encode())
    invoke(b'{"hookEventName":"Stop","conversationId":"ag","lastUserInput":"private"}', "antigravity")
    invoke(b'INVALID')
    invoke(b"x" * (1024 * 1024 + 1))
    with closing(sqlite3.connect(db)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        invoke(json.dumps(record).encode())
        assert lock.execute("SELECT count(*) FROM queue").fetchone() == (2,)
    cfg.unlink()
    invoke(b"{}")
    with Outbox(db) as q:
        assert q.peek()["payload"]["source"] == "codex_desktop"


def test_checked_synthetic_launcher_fixture_has_only_reviewed_aliases():
    events = json.loads(SAMPLE.read_bytes())
    schema = json.loads((ROOT / "shared/protocol/schema.json").read_bytes())
    wire = Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/MonitorEvent"})
    reducer = Reducer()
    for event in events:
        wire.validate(event)
        validate_event(event)
        p = event["payload"]
        assert p["project_id"] == "project-demo-app" and p["worktree_id"] == "wt-sample-01"
        assert p["session_id"].startswith("session-") and p["turn_id"].startswith("turn-")
        assert not reducer.apply_event(event).should_alert
    snap = reducer.build_snapshot(events[-1]["observed_at"])
    assert snap["runs"][0]["work_state"] == "completed" and snap["summary"]["total_runs"] == 1
    assert snap["runs"][0]["last_tool_error"]["error_code"] == "nonzero_exit"


def test_launcher_provenance_errors_and_multiturn(tmp_path):
    folder = tmp_path / "20261204T010101-0123456789"
    folder.mkdir()
    path = folder / "events.jsonl"
    stream = [{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"},
              {"type": "error", "message": PRIVATE}, {"type": "turn.completed"}, {"type": "turn.started"},
              {"type": "turn.failed"}]
    path.write_text("".join(json.dumps(e) + "\n" for e in stream))
    base = dict(run_id="demo", project_id=PRIVATE, task_id=PRIVATE, parent_run_id="other", worktree=PRIVATE, dry_run=False)
    final = dict(base, started_at=NOW, finished_at=NOW, thread_id="t", session_id="t",
                 events_path=str(path), exit_code=1, status="failed", command=PRIVATE)
    (tmp_path / "demo.json").write_text(json.dumps(final))
    start = dict(base, event_kind="launcher.run_started", observed_at=NOW)
    end = dict(final, event_kind="launcher.run_failed", observed_at=NOW)
    lifecycle = tmp_path / "launcher-events.jsonl"
    lifecycle.write_text(json.dumps(start) + "\n" + json.dumps(end))
    adapter = LauncherAdapter(Redactor(), tmp_path, tmp_path)
    events = adapter.events("demo")
    assert events == adapter.events("demo") and PRIVATE not in json.dumps(events)
    assert [e["event_type"] for e in events][-5:] == ["run.observed", "turn.ended", "turn.started", "turn.failed", "run.failed"]
    assert len({e["payload"]["turn_id"] for e in events}) == 2
    path.write_text(path.read_text().replace('"t"', '"other"'))
    with pytest.raises(ValueError):
        adapter.events("demo")
    with pytest.raises(ValueError):
        events_file(lifecycle, tmp_path)
    with pytest.raises(ValueError):
        adapter.events("../demo")


def test_plan_merges_and_rolls_back_only_its_changes(tmp_path, monkeypatch):
    # Template runs exclusively against this test directory; launchctl is a stub.
    ns = runpy.run_path(str(PLAN / "deployment.py.template"))
    runtime = ns["stage"].__globals__
    paths = {k: tmp_path / k for k in ("codex", "antigravity", "service")}
    cfg = tmp_path / "local.toml"
    state = tmp_path / "state"
    state.mkdir()
    runtime.update(TARGETS=paths, BACKUP=state / "backup", STATE=state, CONFIG=cfg)
    calls = []
    def launch(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1 if argv[1] == "print" else 0)
    monkeypatch.setattr(subprocess, "run", launch)
    old = {"codex": {"hooks": {"PermissionRequest": [{"name": "existing", "hooks": []}]}},
           "antigravity": {"sample_hook_a": {"enabled": True}}}
    for k, v in old.items():
        paths[k].write_text(json.dumps(v))
    cfg.write_text("[features]\nhooks = true\n")
    ns["stage"]()
    ns["deploy"](False)
    installed = json.loads(paths["codex"].read_bytes())
    assert installed["hooks"]["PermissionRequest"][0] == old["codex"]["hooks"]["PermissionRequest"][0]
    assert len(installed["hooks"]["PermissionRequest"]) == 2
    group = json.loads(paths["antigravity"].read_bytes())
    assert group["sample_hook_a"] == old["antigravity"]["sample_hook_a"]
    assert set(group["agent_monitor"]) == {"SessionStart", "PreInvocation", "PostInvocation", "PostToolUse", "Stop", "enabled"}
    assert group["agent_monitor"]["PostToolUse"][0]["hooks"][0]["type"] == "command"
    exact_slot = json.loads((runtime["BACKUP"] / "slots.json").read_bytes())[0]
    extra = b'[other]\nvalue = "preserve"\n'
    cfg.write_bytes(cfg.read_bytes() + ns["header"](exact_slot) + b'\ntrusted_hash = "sha256:' + b'a' * 64 + b'"\n' + extra)
    ns["record_trust"](exact_slot, "sha256:" + "a" * 64)
    current = paths["codex"].read_bytes()
    paths["codex"].write_bytes(current + b" ")
    with pytest.raises(SystemExit, match="External edit"):
        ns["deploy"](True)
    paths["codex"].write_bytes(current)
    ns["deploy"](True)
    assert all(paths[k].read_text() == json.dumps(v) for k, v in old.items())
    assert cfg.read_bytes() == b"[features]\nhooks = true\n" + extra
    assert not paths["service"].exists()


def test_full_queue_heartbeat_cannot_displace_unsent_business():
    with Outbox(":memory:", 1) as q:
        event = codex(q, "PostToolUse")
        assert q.emit("collector.heartbeat", {"status": "alive"}) is None
        assert q.peek() == event and q.stats() == {"rejected_normal": 1}
        q.acknowledge(event["event_id"])
        heartbeat = q.emit("collector.heartbeat", {"status": "alive"})
        newer = q.emit("collector.heartbeat", {"status": "alive"})
        assert q.peek() == newer and newer != heartbeat and q.stats()["evicted_normal"] == 1


def test_fifo_batch_retry_is_atomic(tmp_path):
    path = tmp_path / "outbox"
    attempts = []
    statuses = iter([503, 200])
    def post(body):
        attempts.append(body)
        return next(statuses)
    with Outbox(path) as q:
        waits = [codex(q, "PermissionRequest", request_id=str(i)) for i in range(66)]
        q.emit("approval.resolved", waits[0]["payload"])
        sender = Sender(q, post, clock=lambda: 0)
        for size in (0, 257, 1.5, True):
            with pytest.raises(ValueError):
                Sender(q, post, batch_size=size)
        assert not sender.tick() and q.retry_state() == (1, 1)
        assert q.peek() == waits[0]
    with Outbox(path) as q:
        assert Sender(q, post, clock=lambda: 1, batch_size=1).tick()
        assert attempts[0] == attempts[1] == {"events": waits[:64], "drain_more": True}
        assert q.peek() == waits[64] and q.retry_state() == (0, 0)


def test_quarantine_old_queue_and_send_valid_tail(tmp_path):
    path = tmp_path / "outbox"
    with Outbox(path) as q:
        head = codex(q, "PermissionRequest", request_id="A")
        invalid = {**head, "seq": 2**63}
        body = json.dumps(invalid, indent=2)
        q.acknowledge(head["event_id"])
        q.db.execute("INSERT INTO queue(id,evictable,body) VALUES(?,0,?)", (head["event_id"], body))
        tail = codex(q, "PermissionRequest", request_id="B")
        with pytest.raises(ValueError):
            q.enqueue(invalid)
    with Outbox(path) as q:
        sent = []
        def post(body):
            sent.append(body)
            return 204
        sender = Sender(q, post, batch_size=1)
        sender.next_heartbeat = float("inf")
        assert sender.tick() and q.peek() is None and not sender.tick()
        assert sent == [{"events": [tail], "drain_more": False}]
    with Outbox(path) as q:
        assert q.stats()["quarantined_invalid"] == 1
        assert q.db.execute("SELECT position,event_id,body,reason FROM quarantined_queue").fetchall() == [
            (1, head["event_id"], body, "Invalid V1 MonitorEvent")]


def test_sender_restart_replaces_empty_in_flight_range(tmp_path):
    path = tmp_path / "outbox"
    with Outbox(path, max_queue_size=2) as q:
        first = codex(q, "PreToolUse")
        second = codex(q, "PermissionRequest", request_id="A")
        assert q.peek_batch(1) == ([first], True)
        assert q.db.execute("SELECT last_position FROM in_flight").fetchone() == (1,)

    with sqlite3.connect(path) as legacy:
        legacy.execute("DELETE FROM queue WHERE position=1")
        third = {**second, "event_id": "legacy-B", "seq": second["seq"] + 1,
                 "payload": {**second["payload"], "request_id": "B"}}
        legacy.execute("INSERT INTO queue(id,evictable,body) VALUES(?,0,?)", (third["event_id"], json.dumps(third)))

    sent = []
    def post(body):
        sent.append(body)
        return 200

    with Outbox(path, max_queue_size=2) as q:
        sender = Sender(q, post, batch_size=2)
        assert sender.tick()
        assert sent == [{"events": [second, third], "drain_more": False}]
        assert not sender.tick() and q.peek() is None
        assert q.db.execute("SELECT * FROM in_flight").fetchone() is None


def test_quarantine_tail_cannot_expand_an_in_flight_retry():
    with Outbox(":memory:") as q:
        first = codex(q, "PreToolUse")
        bad = codex(q, "PreToolUse")
        q.db.execute("UPDATE queue SET body=? WHERE id=?",
                     (json.dumps(dict(bad, seq=2**63)), bad["event_id"]))
        assert q.peek_batch(2) == ([first], False)
        tail = codex(q, "PreToolUse")
        assert q.peek_batch(2) == ([first], True)
        q.acknowledge(first["event_id"])
        assert q.peek_batch(2) == ([tail], False)


@pytest.mark.parametrize("batch_size", [1, 64, 256])
def test_bounded_peek_with_full_fifo_and_concurrent_hook(tmp_path, batch_size):
    path = tmp_path / "outbox"
    capacity = 20001
    with Outbox(path, max_queue_size=capacity) as q:
        wait = codex(q, "PermissionRequest", request_id="A")
        # Populate both the historical ACK format and a full live FIFO. Neither
        # the reservation nor a concurrent hook may replay that history.
        q.db.execute("CREATE TABLE acked_events(position INTEGER PRIMARY KEY, id TEXT UNIQUE, body TEXT)")
        hb = dict(wait, event_type="collector.heartbeat", payload={"status": "alive"})
        def rows():
            for seq in range(2, capacity + 1):
                eid = f"hb-{seq}"
                yield eid, json.dumps(dict(hb, seq=seq, event_id=eid))
        with q.transaction():
            q.db.executemany("INSERT INTO acked_events(id,body) VALUES(?,?)", rows())
            q.db.executemany("INSERT INTO queue(id,evictable,body,validated_v1) VALUES(?,1,?,1)", rows())
        start = Barrier(2)
        def write_hooks():
            durations = []
            with Outbox(path, max_queue_size=capacity) as writer:
                start.wait(timeout=5)
                for i in range(12):
                    before = perf_counter()
                    assert codex(writer, "PreToolUse", turn_id=str(i))
                    durations.append(perf_counter() - before)
                    sleep(0.002)
            return durations
        with ThreadPoolExecutor(1) as pool:
            writes = pool.submit(write_hooks)
            start.wait(timeout=5)
            samples = []
            for _ in range(12):
                before = perf_counter()
                batch, more = q.peek_batch(batch_size)
                samples.append(perf_counter() - before)
                assert batch[0] == wait and len(batch) == batch_size and more
                sleep(0.002)
            hook_times = writes.result()
        steady = sorted(samples[1:])
        steady_median = steady[len(steady) // 2]
        print(
            f"20k ACK + full FIFO, batch {batch_size}: steady median peek {steady_median*1000:.3f} ms, "
            f"max peek {max(samples)*1000:.3f} ms, max hook {max(hook_times)*1000:.3f} ms"
        )
        assert steady_median < 0.005 and max(samples) < 0.050 and max(hook_times) < 0.150
        assert q.stats()["evicted_normal"] == len(hook_times)
