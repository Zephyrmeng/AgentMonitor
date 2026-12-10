"""Offline unit tests for Track-A DshProjcachePoller and Windows windowless tasklist liveness probe."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collector._win_proc_probe import (
    TASKLIST_COMMAND,
    _CREATE_NO_WINDOW,
    decode_windows_output,
    parse_windows_tasklist_live_sources,
    probe_windows_live_cli_sources,
)
from collector.adapters import deepseek_harness_hook
from collector.dsh_projcache_poller import DshProjcachePoller
from collector.outbox import Outbox
from collector.reconciler import find_reconcilable_sessions, probe_live_cli_sources
from collector.redactor import Redactor, alias
from collector.telemetry_loop import TelemetryLoop
from shared.protocol import Reducer, validate_event

SCHEMA = json.loads((ROOT / "shared/protocol/schema.json").read_text(encoding="utf-8"))
EVENT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorEvent"})
SNAPSHOT_VALIDATOR = Draft202012Validator({"$defs": SCHEMA["$defs"], "$ref": "#/$defs/MonitorSnapshot"})


def _write_proj(
    dsh_dir: Path,
    sid: str,
    *,
    seq: int | None = 1,
    title: str | None = None,
    cwd: str = "/tmp/ws/apollo-api",
    created_ms: int = 1765160000000,
    last_prompt_ms: int | None = 1765160005000,
    totals: tuple[int, int, int, int] | None = (200, 0, 0, 80),
    is_seeded: bool = False,
    parent_sid: str | None = None,
    agent_id: str | None = None,
    agent_type: str | None = None,
    status: str | None = None,
) -> Path:
    s_dir = dsh_dir / "storages" / "session_projcache" / "sessions"
    s_dir.mkdir(parents=True, exist_ok=True)
    path = s_dir / f"{sid}.json"
    identity: dict = {"formatVersion": 3, "createdAt": created_ms, "cwd": cwd, "isSeeded": is_seeded}
    if parent_sid:
        identity["parentSessionId"] = parent_sid
    if agent_id:
        identity["agentId"] = agent_id
    if agent_type:
        identity["agentType"] = agent_type
    rows: dict = {}
    if title is not None:
        rows["title"] = {"seq": seq or 1, "val": title}
    if last_prompt_ms is not None:
        rows["sessionListMetadata"] = {"seq": seq or 1, "val": {"lastPromptAt": last_prompt_ms}}
    if totals is not None:
        u_in, c_read, c_write, out = totals
        rows["tokenUsage"] = {"seq": seq or 1, "val": {"totals": {
            "uncachedInputTokens": u_in, "cacheReadTokens": c_read,
            "cacheWriteTokens": c_write, "outputTokens": out,
        }}}
    if status is not None:
        rows["status"] = {"seq": seq or 1, "val": status}
    doc: dict = {"identity": identity, "rows": rows}
    if seq is not None:
        doc["seq"] = seq
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def test_cold_baseline_filtering_touch_immunity_and_zero_dsh_writes(tmp_path: Path):
    dsh_dir = tmp_path / "dsh_home"
    old1 = _write_proj(dsh_dir, "old-hist-1", seq=10, title="Old session 1", last_prompt_ms=1765100000000)
    _write_proj(dsh_dir, "old-hist-2", seq=5, title="Old session 2", last_prompt_ms=1765100050000)

    def tree_snapshot(root: Path) -> dict[str, bytes]:
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}

    before = tree_snapshot(dsh_dir)
    poller = DshProjcachePoller(dsh_dir=dsh_dir, idle_seconds=25.0)

    # First poll primes cold baseline and MUST NOT report historical sessions as running
    assert poller.poll(now=1000.0) == []
    assert tree_snapshot(dsh_dir) == before

    # Merely touching mtime without advancing seq / lastPromptAt / tokens emits nothing
    os.utime(old1, (1005.0, 1005.0))
    assert poller.poll(now=1005.0) == []

    # Empty seeded placeholder session created after startup is ignored until real activity arrives
    _write_proj(dsh_dir, "seeded-0", seq=0, last_prompt_ms=None, totals=None, is_seeded=True)
    assert poller.poll(now=1010.0) == []

    # Resuming historical session `old-hist-2` with new prompt + seq advance activates it!
    _write_proj(
        dsh_dir, "old-hist-2", seq=9, title="Old session 2",
        last_prompt_ms=1765161000000, totals=(500, 100, 0, 220),
    )
    resumed = poller.poll(now=1015.0)
    assert [e["event_type"] for e in resumed] == ["run.started", "turn.started"]
    for ev in resumed:
        validate_event(ev)
        EVENT_VALIDATOR.validate(ev)
    assert resumed[0]["payload"]["run_title"] == "Old session 2"
    assert resumed[0]["payload"]["project_name"] == "apollo-api"
    assert resumed[1]["payload"]["activity"] == "thinking"


def test_incremental_advance_title_update_subagent_and_idle_convergence(tmp_path: Path):
    dsh_dir = tmp_path / "dsh_home"
    dsh_dir.mkdir()
    poller = DshProjcachePoller(dsh_dir=dsh_dir, idle_seconds=20.0)
    assert poller.poll(now=2000.0) == []  # Prime empty baseline

    # 1. Brand-new session starts without title yet
    _write_proj(dsh_dir, "web-s1", seq=2, title=None, last_prompt_ms=2001000)
    evs_start = poller.poll(now=2001.0)
    assert [e["event_type"] for e in evs_start] == ["run.started", "turn.started"]
    parent_run_id = evs_start[0]["payload"]["run_id"]
    first_turn_id = evs_start[1]["payload"]["turn_id"]
    assert "run_title" not in evs_start[0]["payload"]

    reducer = Reducer()
    for ev in evs_start:
        reducer.apply_event(ev)

    # 2. Same turn advances and DSH asynchronously populates session title -> emits run.observed
    _write_proj(
        dsh_dir, "web-s1", seq=6, title="Refactor Cordis profile patch",
        last_prompt_ms=2001000, totals=(600, 100, 50, 200),
    )
    evs_title = poller.poll(now=2006.0)
    assert len(evs_title) == 1 and evs_title[0]["event_type"] == "run.observed"
    assert evs_title[0]["payload"]["run_title"] == "Refactor Cordis profile patch"
    reducer.apply_event(evs_title[0])

    # 3. Same turn keeps streaming tokens without title change -> refreshes progress quietly (no spam)
    _write_proj(
        dsh_dir, "web-s1", seq=10, title="Refactor Cordis profile patch",
        last_prompt_ms=2001000, totals=(900, 200, 50, 450),
    )
    assert poller.poll(now=2015.0) == []

    # 4. At 2026s (only 11s since 2015s progress < 20s idle threshold) -> still running!
    assert poller.poll(now=2026.0) == []

    # 5. At 2036s (>= 20s quiet after 2015s) -> converges cleanly to run.idle without activity!
    evs_idle = poller.poll(now=2036.0)
    assert len(evs_idle) == 1 and evs_idle[0]["event_type"] == "run.idle"
    assert "activity" not in evs_idle[0]["payload"]
    reducer.apply_event(evs_idle[0])
    snap_idle = reducer.build_snapshot("2026-12-08T03:00:00Z")
    SNAPSHOT_VALIDATOR.validate(snap_idle)
    assert snap_idle["runs"][0]["work_state"] == "idle"

    # 6. User submits a second prompt in the same session -> new turn.started with distinct turn_id
    _write_proj(
        dsh_dir, "web-s1", seq=14, title="Refactor Cordis profile patch",
        last_prompt_ms=2040000, totals=(1200, 300, 50, 500),
    )
    evs_turn2 = poller.poll(now=2040.0)
    assert len(evs_turn2) == 1 and evs_turn2[0]["event_type"] == "turn.started"
    assert evs_turn2[0]["payload"]["turn_id"] != first_turn_id
    reducer.apply_event(evs_turn2[0])
    assert reducer.build_snapshot("2026-12-08T03:00:05Z")["runs"][0]["work_state"] == "running"

    # 7. Subagent projected session links parent_run_id and falls back to agentType as title
    _write_proj(
        dsh_dir, "sub-s1", seq=3, title=None, parent_sid="web-s1",
        agent_id="worker-a", agent_type="code-reviewer", last_prompt_ms=2041000,
    )
    evs_sub = poller.poll(now=2041.0)
    assert [e["event_type"] for e in evs_sub] == ["run.started", "turn.started"]
    assert evs_sub[0]["payload"]["parent_run_id"] == parent_run_id
    assert evs_sub[0]["payload"]["run_id"] != parent_run_id
    assert evs_sub[0]["payload"]["run_title"] == "code-reviewer"

    # 8. Explicit terminal status transitions subagent to turn.ended immediately
    _write_proj(
        dsh_dir, "sub-s1", seq=5, title=None, parent_sid="web-s1",
        agent_id="worker-a", agent_type="code-reviewer", last_prompt_ms=2041000, status="completed",
    )
    evs_end = poller.poll(now=2043.0)
    assert len(evs_end) == 1 and evs_end[0]["event_type"] == "turn.ended"
    for ev in (*evs_title, *evs_idle, *evs_turn2, *evs_sub, *evs_end):
        validate_event(ev)
        EVENT_VALIDATOR.validate(ev)


def test_realtime_hook_dedup_yielding_and_telemetry_loop_integration(tmp_path: Path):
    dsh_dir = tmp_path / "dsh_home"
    state_dir = tmp_path / "am_state"
    state_dir.mkdir()
    # Pre-existing cold file before user clicks Enable in Desktop UI
    _write_proj(dsh_dir, "cold-before-enable", seq=4, title="Cold before enable")

    enabled_flag = {"on": False}
    ipc_hook_sessions: set[str] = set()
    delivered: list[dict] = []
    now_box = [3000.0]

    loop = TelemetryLoop(
        dsh_dir=dsh_dir,
        state_dir=state_dir,
        dsh_passive_enabled=lambda: enabled_flag["on"],
        dsh_passive_interval_s=5.0,
        on_passive_events=lambda batch: delivered.extend(batch),
        active_hook_sessions=lambda: ipc_hook_sessions,
        clock=lambda: now_box[0],
    )

    with Outbox(":memory:") as outbox:
        # Disabled -> zero polling
        loop.sweep_stale_codex(outbox, 10.0)
        assert delivered == []

        # Enable Track-A -> immediate tick primes cold baseline (does NOT emit cold-before-enable!)
        enabled_flag["on"] = True
        loop.sweep_stale_codex(outbox, 15.0)
        assert delivered == []

        # Three new sessions appear:
        # - `hook-direct`: handled by fast-path Outbox.observe_hook
        # - `hook-ipc`: handled by sandbox IPC fallback (reported via aliased session_id!)
        # - `desktop-only`: DSH Desktop Electron session with zero plugin -> Track-A must report it!
        deepseek_harness_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "hook-direct", "cwd": "/tmp/ws/p1"},
            Redactor(), outbox,
        )
        ipc_hook_sessions.add(alias("session", "hook-ipc"))

        _write_proj(dsh_dir, "hook-direct", seq=2, title="Via direct hook")
        _write_proj(dsh_dir, "hook-ipc", seq=2, title="Via IPC hook")
        _write_proj(dsh_dir, "desktop-only", seq=2, title="DSH Desktop Electron session")

        # Within 5s throttle window (18.0 < 15.0 + 5.0) -> throttled
        now_box[0] = 3003.0
        loop.sweep_stale_codex(outbox, 18.0)
        assert delivered == []

        # At 20.5s (>= 15.0 + 5.0) -> emits ONLY `desktop-only`, yielding on both hooked sessions!
        now_box[0] = 3006.0
        loop.sweep_stale_codex(outbox, 20.5)
        assert [e["event_type"] for e in delivered] == ["run.started", "turn.started"]
        assert all(e["payload"]["run_title"] == "DSH Desktop Electron session" for e in delivered)
        assert all(e["payload"]["session_id"] == alias("session", "desktop-only") for e in delivered)


def test_windows_tasklist_parser_create_no_window_and_reconciler_fallback(monkeypatch):
    csv_sample = "\r\n".join([
        '"System Idle Process","0","Services","0","8 K"',
        '"svchost.exe","1240","Services","0","24,120 K"',
        '"dsh.exe","9812","Console","1","112,400 K"',
        '"DeepSeek Harness.exe","10244","Console","1","265,000 K"',
        '"claude.exe","4410","Console","1","95,000 K"',
        '"CodeBuddy.exe","5512","Console","1","140,000 K"',
        '"WorkBuddy.exe","5513","Console","1","141,000 K"',
        '"qodercli.exe","6610","Console","1","88,000 K"',
        '"zcode-cli.exe","7710","Console","1","74,000 K"',
        '"qwen-code.exe","8810","Console","1","81,000 K"',
    ])
    assert parse_windows_tasklist_live_sources(csv_sample) == {
        "deepseek_harness", "claude_code", "workbuddy", "codebuddy", "qoder", "zcode", "qwen_code",
    }

    only_system = '"explorer.exe","3100","Console","1","90,000 K"\r\n"pwsh.exe","4100","Console","1","60,000 K"\r\n'
    assert parse_windows_tasklist_live_sources(only_system) == set()
    assert probe_windows_live_cli_sources(runner=lambda cmd, timeout: (0, only_system, "")) == set()

    # Fail-safe None on nonzero rc, stderr, localized GBK/Chinese `信息:` or non-CSV notice, or timeout
    assert probe_windows_live_cli_sources(runner=lambda cmd, timeout: (1, only_system, "")) is None
    assert probe_windows_live_cli_sources(runner=lambda cmd, timeout: (0, only_system, "Access denied")) is None
    assert probe_windows_live_cli_sources(runner=lambda cmd, timeout: (0, "INFO: No tasks are running.\r\n", "")) is None
    assert probe_windows_live_cli_sources(runner=lambda cmd, timeout: (0, "信息: 没有运行的任务匹配指定标准。\r\n", "")) is None
    assert probe_windows_live_cli_sources(runner=lambda cmd, timeout: (0, "信息：没有运行的任务匹配指定标准。\r\n", "")) is None
    assert probe_windows_live_cli_sources(runner=lambda cmd, timeout: (0, "Unexpected single-column localized message\r\n", "")) is None
    assert probe_windows_live_cli_sources(
        runner=lambda cmd, timeout: (_ for _ in ()).throw(subprocess.TimeoutExpired(TASKLIST_COMMAND, timeout)),
    ) is None

    # Verify GBK / CP936 console byte decoding (strict UTF-8 first, then locale/GB18030 fallback)
    cn_notice_gbk = "信息: 没有运行的任务匹配指定标准。\r\n".encode("gbk")
    assert decode_windows_output(cn_notice_gbk, fallback_encoding="cp936") == "信息: 没有运行的任务匹配指定标准。\r\n"
    cn_csv_gbk = '"System","4","Services","0","144 K"\r\n"dsh.exe","8812","Console","1","92,400 K"\r\n'.encode("gbk")
    assert parse_windows_tasklist_live_sources(decode_windows_output(cn_csv_gbk, fallback_encoding="cp936")) == {"deepseek_harness"}

    # Verify Windows Popen uses CREATE_NO_WINDOW + shell=False + GBK decoding and routes through reconciler
    captured_popen: dict = {}
    popen_payload = {"out": only_system.encode("utf-8")}

    class _FakeProc:
        returncode = 0
        def communicate(self, timeout=None):
            return (popen_payload["out"], b"")

    def fake_popen(cmd, **kwargs):
        captured_popen["cmd"] = cmd
        captured_popen["kwargs"] = kwargs
        return _FakeProc()

    monkeypatch.setattr("collector._win_proc_probe.os.name", "nt")
    monkeypatch.setattr("collector.reconciler.os.name", "nt")
    monkeypatch.setattr("collector._win_proc_probe.subprocess.Popen", fake_popen)

    # GBK `信息:` from real subprocess MUST return fail-safe None (never empty set() that kills active runs!)
    popen_payload["out"] = cn_notice_gbk
    assert probe_live_cli_sources(timeout=1.2) is None
    open_dsh = {"run-win-1": {"source": "deepseek_harness", "work_state": "running", "updated_at": 100.0}}
    assert find_reconcilable_sessions(
        open_dsh, now=155.0, grace_seconds=45.0, live_cli_sources=None,
    ) == []

    popen_payload["out"] = only_system.encode("utf-8")
    live_win = probe_live_cli_sources(timeout=1.2)
    assert live_win == set()
    assert captured_popen["cmd"] == list(TASKLIST_COMMAND)
    assert captured_popen["kwargs"]["shell"] is False
    assert captured_popen["kwargs"]["creationflags"] == _CREATE_NO_WINDOW

    # Reconciler cancels exited DSH process on Windows after 45s grace when tasklist returns valid CSV without dsh.exe
    assert find_reconcilable_sessions(
        open_dsh, now=155.0, grace_seconds=45.0, live_cli_sources=live_win,
    ) == [("run-win-1", "run.cancelled")]


def test_windows_non_posix_guards_in_hook_installer_sender_and_pairing(tmp_path: Path, monkeypatch):
    import pytest
    from collector import hook_installer, pairing, sender

    monkeypatch.delattr(os, "fchmod", raising=False)
    monkeypatch.delattr(os, "getuid", raising=False)
    real_os_open = os.open

    def win_like_os_open(path, flags, mode=0o777, *, dir_fd=None):
        if dir_fd is not None:
            raise NotImplementedError("dir_fd unavailable on Windows")
        if Path(path).is_dir():
            raise PermissionError("Windows CRT os.open cannot open directories")
        return real_os_open(path, flags, mode)

    monkeypatch.setattr(os, "open", win_like_os_open)

    # 1. hook_installer install / update-with-backup / rollback / uninstall without os.fchmod or directory fsync
    claude_cfg = tmp_path / "claude" / "settings.json"
    cmd_a = "python collector/hook_cli.py claude_code outbox_a.sqlite mapping.json"
    cmd_b = "python collector/hook_cli.py claude_code outbox_b.sqlite mapping.json"
    res1 = hook_installer.install_agent_hooks("claude_code", claude_cfg, cmd_a, apply=True)
    assert res1.applied and claude_cfg.is_file()
    res2 = hook_installer.install_agent_hooks("claude_code", claude_cfg, cmd_b, apply=True)
    assert res2.applied and res2.backup_path is not None and res2.backup_path.is_file()
    rb = hook_installer.rollback(claude_cfg, res2.backup_path, apply=True)
    assert rb.applied and rb.changed
    un = hook_installer.uninstall_agent_hooks("claude_code", claude_cfg, apply=True)
    assert un.applied

    dsh_patch = tmp_path / "dsh_cfg" / "cordis.patch.yml"
    bridge_pkg = dsh_patch.parent / "node_modules/@deepseek-ai/dsh-hooks-claude-code/package.json"
    bridge_pkg.parent.mkdir(parents=True, exist_ok=True)
    bridge_pkg.write_text('{"name":"@deepseek-ai/dsh-hooks-claude-code","version":"0.2.2"}', encoding="utf-8")
    res_dsh = hook_installer.install_agent_hooks("deepseek_harness", dsh_patch, "python collector/hook_cli.py deepseek_harness", apply=True)
    assert res_dsh.applied and dsh_patch.is_file()

    # 2. sender.read_private_secret_file & resolve_endpoint without os.getuid and with 0o666 Windows-like mode
    state_dir = tmp_path / "win_state"
    state_dir.mkdir()
    state_dir.chmod(0o777)
    sec = state_dir / "write-token"
    sec.write_text("amc1-win-token-xyz\n", encoding="utf-8")
    sec.chmod(0o666)
    assert sender.read_private_secret_file(sec) == "amc1-win-token-xyz"

    ov = state_dir / "relay-endpoint"
    ov.write_text("https://relay.example.com/api/v1/events\r\n", encoding="utf-8")
    ov.chmod(0o666)
    assert sender.resolve_endpoint("http://127.0.0.1:8765/api/v1/events", state_dir / "outbox.sqlite") == (
        "https://relay.example.com/api/v1/events"
    )

    # 3. pairing._read_private_file without os.getuid and with 0o666 mode; symlink still rejected
    assert pairing._read_private_file(sec, label="viewer token file") == "amc1-win-token-xyz"
    sym_sec = state_dir / "sym-token"
    try:
        sym_sec.symlink_to(sec)
    except OSError:
        if os.name != "nt":
            raise
        pytest.skip("Windows unprivileged environment cannot create symlinks (WinError 1314)")
    with pytest.raises(ValueError):
        sender.read_private_secret_file(sym_sec)
    with pytest.raises(ValueError):
        pairing._read_private_file(sym_sec, label="viewer token file")


def test_cold_empty_dir_without_mapping_json_bom_and_cross_thread_outbox_flush(tmp_path: Path):
    import queue
    import threading

    dsh_dir = tmp_path / "win_dsh_home"
    empty_state = tmp_path / "brand_new_empty_state"
    empty_state.mkdir()
    mapping_file = empty_state / "mapping.json"
    assert not mapping_file.exists()

    # Pre-existing cold session before monitoring starts
    _write_proj(dsh_dir, "old-hist-win11", seq=5, title="历史冷基线会话", cwd=r"C:\Temp\OldWinRepo")

    # 1. Cold empty state_dir with NO mapping.json + cross-thread SQLite Outbox owner (reproduces Win11 Item 5c)
    cmd_q: queue.Queue = queue.Queue()
    res_q: queue.Queue = queue.Queue()
    delivered: list[dict] = []

    def owner_worker() -> None:
        outbox = Outbox(empty_state / "outbox.sqlite", producer_id="desktop-collector")
        try:
            def on_passive(batch: list[dict]) -> None:
                for ev in batch:
                    if outbox.enqueue(ev):
                        delivered.append(ev)

            loop = TelemetryLoop(
                dsh_dir=dsh_dir,
                state_dir=empty_state,
                mapping_path=mapping_file,
                dsh_passive_enabled=True,
                dsh_passive_interval_s=5.0,
                on_passive_events=on_passive,
                clock=lambda: 4000.0,
            )
            # Owner thread initial tick primes cold baseline at monotonic=50.0
            loop.sweep_stale_codex(outbox, 50.0)
            res_q.put((loop, outbox))
            while True:
                action = cmd_q.get()
                if action == "tick":
                    loop.sweep_stale_codex(outbox, 50.25)
                    batch, _ = outbox.peek_batch(20)
                    res_q.put(batch)
                elif action == "stop":
                    break
        finally:
            outbox.db.close()

    t = threading.Thread(target=owner_worker, daemon=True)
    t.start()
    try:
        loop, owner_outbox = res_q.get(timeout=5.0)
        assert not mapping_file.exists()
        assert loop.poll_dsh_passive(70.0, outbox=owner_outbox) == []

        # New Windows formatVersion=3 session arrives while mapping.json still does NOT exist;
        # polled from MAIN thread (triggers sqlite3.ProgrammingError inside on_passive -> buffered, not lost!)
        _write_proj(
            dsh_dir, "live-win11-proj-01", seq=3,
            title="Windows 11 真机免插件会话实测", cwd=r"C:\Temp\Win11ProjCacheDemo",
        )
        p1 = loop.poll_dsh_passive(76.0, outbox=owner_outbox)
        assert [e["event_type"] for e in p1] == ["run.started", "turn.started"]
        assert p1[0]["payload"]["project_id"] == "project-unmapped"
        assert p1[0]["payload"]["project_name"] == "Win11ProjCacheDemo"
        assert p1[0]["payload"]["run_title"] == "Windows 11 真机免插件会话实测"

        # Owner thread next 0.25s tick (monotonic=50.25 < 76.0!) immediately flushes pending events into Outbox
        cmd_q.put("tick")
        queued_batch = res_q.get(timeout=5.0)
        assert [e["event_type"] for e in delivered] == ["run.started", "turn.started"]
        assert len(queued_batch) == 2

        # 2. UTF-8 BOM mapping.json + flat/ISO-8601 timestamp fallback + deletion recovery
        mapping_file.write_bytes(
            b"\xef\xbb\xbf" + json.dumps({
                "workspaces": {r"C:\Temp\BomRepo": {"project_id": "proj-win-bom", "project_name": "WinBomProject"}},
            }).encode("utf-8")
        )
        flat_path = dsh_dir / "storages" / "session_projcache" / "sessions" / "iso-flat-win11.json"
        flat_path.write_text(json.dumps({
            "seq": 2, "title": "ISO Flat Session", "cwd": r"C:\Temp\BomRepo",
            "lastPromptAt": "2026-12-08T04:30:00Z",
        }), encoding="utf-8")
        p2 = loop.poll_dsh_passive(82.0)
        assert [e["event_type"] for e in p2] == ["run.started", "turn.started"]
        assert p2[0]["payload"]["project_id"] == "proj-win-bom"
        assert p2[0]["payload"]["project_name"] == "WinBomProject"
    finally:
        cmd_q.put("stop")
        t.join(timeout=5.0)


@pytest.mark.parametrize("desktop_sink", [False, True])
def test_queue_pressure_retries_only_unaccepted_dsh_terminals(tmp_path, desktop_sink):
    from types import SimpleNamespace
    from desktop_runtime._quota_settings import _make_dsh_passive_callbacks

    dsh = tmp_path / "dsh"
    board = []
    with Outbox(":memory:", 2) as outbox:
        sink = None
        if desktop_sink:
            _, _, sink = _make_dsh_passive_callbacks(SimpleNamespace(outbox=outbox), tmp_path, board.extend)
        loop = TelemetryLoop(dsh_dir=dsh, dsh_passive_enabled=True, on_passive_events=sink, clock=lambda: 5000)
        assert loop.poll_dsh_passive(0, outbox=outbox) == []
        for sid in ("one", "two"):
            _write_proj(dsh, sid, seq=1)
        assert len(loop.poll_dsh_passive(5, outbox=outbox)) == 4
        queued, _ = outbox.peek_batch(10)
        outbox.acknowledge_many(e["event_id"] for e in queued)
        board.clear()

        blocker = outbox.emit("collector.heartbeat", {"status": "alive"})
        assert outbox.peek_batch(1) == ([blocker], False)
        for sid in ("one", "two"):
            _write_proj(dsh, sid, seq=2, status="completed")
        endings = loop.poll_dsh_passive(10, outbox=outbox)
        assert [e["event_type"] for e in endings] == ["turn.ended", "turn.ended"]
        assert outbox.stats()["rejected_critical"] == 1
        if desktop_sink:
            assert board == endings[:1]
        assert loop.poll_dsh_passive(15, outbox=outbox) == []
        loop.configure_dsh_passive(enabled=False)
        assert loop.poll_dsh_passive(16, outbox=outbox) == []
        loop.configure_dsh_passive(enabled=True)
        outbox.acknowledge(blocker["event_id"])

        assert loop.poll_dsh_passive(20, outbox=outbox) == []
        assert outbox.peek_batch(10) == (endings, False)
        if desktop_sink:
            assert board == endings


def test_windows_interpreter_only_cannot_prove_cli_exit():
    def tasklist(_cmd, *, timeout):
        return 0, '"node.exe","313","Console","1","1,024 K"\n', ""

    live = probe_windows_live_cli_sources(runner=tasklist)
    assert live is None
    assert find_reconcilable_sessions(
        {"qwen": {"source": "qwen_code", "work_state": "running", "updated_at": 100}},
        now=161, live_cli_sources=live,
    ) == []


def test_dsh_late_terminal_keeps_published_ownership_and_survives_restart(tmp_path):
    home, db = tmp_path / "dsh", tmp_path / "outbox.sqlite"
    redactor = Redactor({"workspaces": {"/tmp/ws/apollo-api": {"project_id": "project-apollo"}}})
    poller = DshProjcachePoller(dsh_dir=home, redactor=redactor)
    reducer = Reducer()

    def record(events):
        from collector.telemetry_loop import enqueue_passive_prefix

        with Outbox(db) as queue:
            assert enqueue_passive_prefix(queue, events) == len(events)
        for event in events:
            assert reducer.apply_event(event).applied

    assert poller.poll(now=2000) == []
    _write_proj(home, "session", cwd="", seq=1, last_prompt_ms=2001000)
    started = poller.poll(now=2001)
    record(started)
    idle = poller.poll(now=2027)
    assert [event["event_type"] for event in idle] == ["run.idle"]
    record(idle)

    path = _write_proj(home, "session", seq=2, last_prompt_ms=2001000)
    doc = json.loads(path.read_text())
    doc["rows"]["turnBoundary"] = {"val": {"lastTurnEnd": {"reason": {"kind": "max-tokens"}}}}
    path.write_text(json.dumps(doc))
    failed, = poller.poll(now=2028)
    assert failed["event_type"] == "turn.failed"
    assert failed["payload"]["failure_reason"] == "max_turns"
    assert failed["payload"]["project_id"] == "project-unmapped"
    assert failed["payload"]["turn_id"] == started[0]["payload"]["turn_id"]
    record([failed])
    assert reducer.build_snapshot("2026-12-09T00:00:00Z")["runs"][0]["failure_reason"] == "max_turns"

    restarted = DshProjcachePoller(dsh_dir=home, redactor=redactor)
    assert restarted.poll(now=2029) == []
    _write_proj(home, "session", seq=3, last_prompt_ms=2030000)
    next_turn = restarted.poll(now=2030)
    assert next_turn[-1]["payload"]["turn_id"] != failed["payload"]["turn_id"]
    record(next_turn)
    assert reducer.build_snapshot("2026-12-09T00:00:00Z")["runs"][0]["work_state"] == "running"


def test_dsh_nested_parent_links_with_descendants_scanned_first(tmp_path):
    poller = DshProjcachePoller(dsh_dir=tmp_path)
    assert poller.poll(now=2000) == []
    root = _write_proj(tmp_path, "root", title="Root")
    parent = "root"
    for level in range(1, 4):
        sid = f"worker-{level}"
        path = _write_proj(tmp_path, sid, parent_sid=parent, agent_id=f"agent-{level}", title=sid)
        os.utime(path, (2000 + level, 2000 + level))
        parent = sid
    os.utime(root, (2000, 2000))

    events = [e for e in poller.poll(now=2004) if e["event_type"] == "run.started"]
    assert [e["payload"]["run_title"] for e in events] == ["worker-3", "worker-2", "worker-1", "Root"]
    runs = {event["payload"]["run_title"]: event["payload"] for event in events}
    assert runs["worker-1"]["parent_run_id"] == runs["Root"]["run_id"]
    assert runs["worker-2"]["parent_run_id"] == runs["worker-1"]["run_id"]
    assert runs["worker-3"]["parent_run_id"] == runs["worker-2"]["run_id"]
