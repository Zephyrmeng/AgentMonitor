"""Sub-batch 1B-2: 10-source board, failed-run dismissal/24h noise reduction, CodeBuddy desktop chain."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from collector.outbox import Outbox
from desktop_runtime._agent_hooks import expected_groups
from desktop_runtime._core_ipc import create_ipc_app
from desktop_runtime._core_v12_ops import dismiss_board_failed_runs
from desktop_runtime._status_board import (
    ALL_QUOTA_BRANDS, FAILED_RETENTION_SECONDS, _SOURCE_LABELS, BoardMirror,
    _is_active_failed_run, _parse_utc, build_board_summary, project_quota_items,
)
from desktop_runtime.agent_manager import AgentManager
from platform_adapters._shell_path import resolve_agent_binary

NOW = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _event(seq: int, run_id: str, observed_at: str, *, event_type: str = "run.failed",
           source: str = "codebuddy", **extra) -> dict:
    payload = {
        "source": source, "project_id": "proj-am", "worktree_id": "wt-main",
        "task_id": f"task-{run_id}", "task_id_confirmed": True, "run_id": run_id,
        "parent_run_id": None, "session_id": f"sess-{run_id}", "turn_id": "turn-1",
        "request_id": None, "project_name": "AgentMonitor", "run_title": "看板失败任务",
        "capabilities": {"approval_wait": "supported", "parent_relation": "supported"},
    }
    payload.update(extra)
    return {
        "protocol_version": 1, "event_id": str(uuid4()), "producer_id": "test-producer",
        "producer_epoch": "epoch-1", "seq": seq, "event_type": event_type,
        "observed_at": observed_at, "payload": payload,
    }


class _Core:
    """Minimal DesktopCore stand-in with persisted settings and an in-memory board mirror."""

    def __init__(self, root: Path, settings: dict | None = None) -> None:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.settings_path = root / "desktop-settings.json"
        if settings is not None:
            self.settings_path.write_text(json.dumps(settings), encoding="utf-8")
        self.settings = (
            json.loads(self.settings_path.read_text(encoding="utf-8"))
            if self.settings_path.exists() else {}
        )
        self._board_mirror = BoardMirror()
        self.selected = SimpleNamespace(mode="remote", endpoint="https://relay.example.test")
        self.lan = self.controller = self.data_dir = self.relay_path = None
        self.lan_running = False
        self.gate = asyncio.Lock()
        self.shutdown_requested = asyncio.Event()

    def _save_settings(self, **changes):
        self.settings = {**self.settings, **changes}
        self.settings_path.write_text(json.dumps(self.settings), encoding="utf-8")

    def dismiss_failed_runs(self, run_ids=None):
        return dismiss_board_failed_runs(self, run_ids=run_ids)


def _failed_pair(now: datetime = NOW) -> list[dict]:
    return [
        _event(1, "run-1", _iso(now - timedelta(minutes=5))),
        _event(2, "run-2", _iso(now - timedelta(minutes=2))),
    ]


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _helper(tmp_path: Path) -> Path:
    helper = tmp_path / "bin" / ("agent-monitor-hook.exe" if os.name == "nt" else "agent-monitor-hook")
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text("#!/bin/sh\nprintf '{}\\n'\n", encoding="utf-8")
    if os.name != "nt":
        helper.chmod(0o700)
    return helper


def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    if os.name != "nt":
        path.chmod(0o755)
    return path


def test_all_quota_brands_render_codebuddy_tenth_source(tmp_path):
    assert len(ALL_QUOTA_BRANDS) == 10
    assert ALL_QUOTA_BRANDS[3] == ("workbuddy", "workbuddy", "WorkBuddy")
    assert ALL_QUOTA_BRANDS[4] == ("codebuddy", "codebuddy", "CodeBuddy CLI")
    assert len({brand[0] for brand in ALL_QUOTA_BRANDS}) == 10
    assert _SOURCE_LABELS["codebuddy"] == "CodeBuddy CLI"

    items = project_quota_items({"sources": {"codebuddy": {
        "quota_kind": "local_usage_only", "quota_state": "fresh", "today_total_tokens": 2500,
    }}})
    assert len(items) == 10
    codebuddy = next(item for item in items if item["brand_id"] == "codebuddy")
    assert codebuddy["source"] == "codebuddy"
    assert codebuddy["label"] == "CodeBuddy CLI"
    assert codebuddy["display_value"] == "今日 2.5k"

    core = _Core(tmp_path)
    core._board_mirror.observe_batch([
        _event(1, "run-cb", _iso(NOW), event_type="run.started", source="codebuddy"),
    ])
    board = build_board_summary(core, core._board_mirror, now=NOW)
    assert board["running_items"][0]["agent_name"] == "CodeBuddy CLI"
    assert board["running_items"][0]["source"] == "codebuddy"


def test_failed_retention_hides_stale_runs_and_failed_count(tmp_path):
    assert FAILED_RETENTION_SECONDS == 86400
    assert _parse_utc("2026-12-08T12:00:00Z") == NOW
    assert _parse_utc("2026-12-08T13:00:00+01:00") == NOW
    assert _parse_utc("2026-12-08T12:00:00") == NOW
    assert _parse_utc("not-a-timestamp") is None and _parse_utc(None) is None

    fresh = _event(1, "run-fresh", _iso(NOW - timedelta(hours=23, minutes=59)))
    expired = _event(2, "run-expired", _iso(NOW - timedelta(hours=24, minutes=1)))
    core = _Core(tmp_path)
    core._board_mirror.observe_batch([fresh, expired])
    board = build_board_summary(core, core._board_mirror, now=NOW)
    assert board["failed_count"] == 1
    assert [item["run_id"] for item in board["attention_items"]] == ["run-fresh"]
    assert _is_active_failed_run(
        {"run_id": "run-expired", "state_observed_at": _iso(NOW - timedelta(hours=24, minutes=1))},
        NOW, {},
    ) is False

    bulk = dismiss_board_failed_runs(core, now=NOW)
    assert (bulk["dismissed"], bulk["board"]["read_failed_count"]) == (1, 1)
    assert set(core.settings["dismissed_failed_runs"]) == {"run-fresh"}

    only_expired = _Core(tmp_path / "expired")
    only_expired._board_mirror.observe_batch([expired])
    empty = build_board_summary(only_expired, only_expired._board_mirror, now=NOW)
    assert empty["failed_count"] == 0 and empty["attention_items"] == []


def test_dismiss_all_failed_runs_persists_and_survives_reload(tmp_path):
    core = _Core(tmp_path)
    core._board_mirror.observe_batch(_failed_pair())
    result = dismiss_board_failed_runs(core, now=NOW)
    assert result["dismissed"] == 2 and result["failed_count"] == 0
    assert result["board"]["read_failed_count"] == 2
    assert result["board"]["attention_items"] == []
    later = build_board_summary(core, core._board_mirror, now=NOW + timedelta(days=2))
    assert later["read_failed_count"] == 2 and later["failed_count"] == 0
    watermarks = core.settings["dismissed_failed_runs"]
    assert watermarks == {
        "run-1": _iso(NOW - timedelta(minutes=5)), "run-2": _iso(NOW - timedelta(minutes=2)),
    }
    assert _read_json(core.settings_path)["dismissed_failed_runs"] == watermarks

    reloaded = _Core(tmp_path)
    reloaded._board_mirror.observe_batch(_failed_pair())
    board = build_board_summary(reloaded, reloaded._board_mirror, now=NOW)
    assert board["failed_count"] == 0 and board["attention_items"] == []

    empty_list = _Core(tmp_path / "empty-list")
    empty_list._board_mirror.observe_batch(_failed_pair())
    assert dismiss_board_failed_runs(empty_list, [], now=NOW)["dismissed"] == 2
    assert set(empty_list.settings["dismissed_failed_runs"]) == {"run-1", "run-2"}


def test_dismiss_specific_run_ids_keeps_other_failures(tmp_path):
    core = _Core(tmp_path)
    core._board_mirror.observe_batch(_failed_pair())
    result = dismiss_board_failed_runs(core, ["run-1"], now=NOW)
    assert result["dismissed"] == 1 and result["failed_count"] == 1
    assert set(core.settings["dismissed_failed_runs"]) == {"run-1"}
    assert [item["run_id"] for item in result["board"]["attention_items"]] == ["run-2"]

    # Idempotent repeat keeps the original (newer-or-equal) watermark.
    again = dismiss_board_failed_runs(core, ["run-1"], now=NOW)
    assert again["failed_count"] == 1
    assert core.settings["dismissed_failed_runs"]["run-1"] == _iso(NOW - timedelta(minutes=5))


def test_same_run_id_with_newer_observed_at_resurfaces(tmp_path):
    core = _Core(tmp_path)
    old = NOW - timedelta(minutes=10)
    core._board_mirror.observe_batch([_event(1, "run-1", _iso(old), event_type="turn.failed", turn_id="turn-1")])
    dismiss_board_failed_runs(core, now=NOW)
    assert build_board_summary(core, core._board_mirror, now=NOW)["failed_count"] == 0

    newer = NOW - timedelta(minutes=1)
    core._board_mirror.observe_batch([
        _event(2, "run-1", _iso(NOW - timedelta(minutes=2)), event_type="turn.started", turn_id="turn-2"),
        _event(3, "run-1", _iso(newer), event_type="turn.failed", turn_id="turn-2"),
    ])
    assert build_board_summary(core, core._board_mirror, now=NOW)["failed_count"] == 1
    assert _is_active_failed_run(
        {"run_id": "run-1", "state_observed_at": _iso(newer)}, NOW, {"run-1": _iso(old)},
    ) is True
    assert _is_active_failed_run(
        {"run_id": "run-1", "state_observed_at": _iso(newer)}, NOW, {"run-1": _iso(newer)},
    ) is False


def test_ipc_dismiss_failed_route_empty_body_valid_and_invalid_ids(tmp_path):
    port, bearer = 18765, "test-bearer"
    auth = {"Authorization": f"Bearer {bearer}"}

    def _client(core):
        app = create_ipc_app(core, port, bearer)
        return TestClient(app, base_url=f"http://127.0.0.1:{port}")

    core = _Core(tmp_path / "all")
    core._board_mirror.observe_batch(_failed_pair(datetime.now(timezone.utc)))
    client = _client(core)
    response = client.post("/ipc/v1/board/dismiss-failed", headers=auth)
    assert response.status_code == 200
    assert response.json()["dismissed"] == 2 and response.json()["failed_count"] == 0
    assert response.json()["board"]["attention_items"] == []

    partial = _Core(tmp_path / "partial")
    partial._board_mirror.observe_batch(_failed_pair(datetime.now(timezone.utc)))
    partial_client = _client(partial)
    response = partial_client.post("/ipc/v1/board/dismiss-failed", headers=auth, json={"run_ids": ["run-2"]})
    assert response.status_code == 200 and response.json()["failed_count"] == 1
    assert set(partial.settings["dismissed_failed_runs"]) == {"run-2"}

    for body in ({"run_ids": [1]}, {"run_ids": [""]}, {"run_ids": "run-1"}, {"run_ids": [None]}):
        invalid = partial_client.post("/ipc/v1/board/dismiss-failed", headers=auth, json=body)
        assert invalid.status_code == 400
        assert invalid.json()["code"] == "invalid_request"


def test_codebuddy_config_isolation_binary_resolution_and_workbuddy_rejection(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "platform_adapters._shell_path._well_known_dirs",
        lambda agent, home, env, platform: [Path(home) / ".local/bin"],
    )
    home = tmp_path / "home"
    home.mkdir()
    workbuddy_dir, codebuddy_dir = tmp_path / "wb-cfg", tmp_path / "cb-cfg"
    mgr = AgentManager(
        tmp_path / "data", _helper(tmp_path), tmp_path / "state.json", home_dir=home, platform="test",
        env={"HOME": str(home), "PATH": "", "WORKBUDDY_CONFIG_DIR": str(workbuddy_dir),
             "CODEBUDDY_CONFIG_DIR": str(codebuddy_dir)},
    )
    assert mgr.paths["workbuddy"].resolve() == (workbuddy_dir / "settings.json").resolve()
    assert mgr.paths["codebuddy"].resolve() == (codebuddy_dir / "settings.json").resolve()
    assert mgr.paths["workbuddy"] != mgr.paths["codebuddy"]

    both = tmp_path / "both-bin"
    _executable(both / "codebuddy")
    _executable(both / "cbc")
    resolved = resolve_agent_binary(
        "codebuddy", home=home, env={"PATH": str(both)}, platform="linux", allow_login_shell=False,
    )
    assert resolved.path == str(both / "codebuddy") and resolved.tier == "process_path"

    only_cbc = tmp_path / "cbc-bin"
    _executable(only_cbc / "cbc")
    assert resolve_agent_binary(
        "codebuddy", home=home, env={"PATH": str(only_cbc)}, platform="linux", allow_login_shell=False,
    ).path == str(only_cbc / "cbc")

    _executable(home / ".local" / "bin" / "codebuddy")
    well_known = resolve_agent_binary(
        "codebuddy", home=home, env={"PATH": ""}, platform="linux", allow_login_shell=False,
    )
    assert well_known.path == str(home / ".local/bin/codebuddy") and well_known.tier == "well_known"

    bundle = tmp_path / "Applications/WorkBuddy.app/Contents/MacOS"
    bundled = _executable(bundle / "cbc")
    direct = resolve_agent_binary(
        "codebuddy", home=tmp_path / "bare-home", env={"PATH": str(bundle)}, platform="linux",
        allow_login_shell=False,
    )
    assert direct.path is None

    evil_home = tmp_path / "evil-home"
    evil_home.mkdir()
    link = evil_home / ".local" / "bin" / "codebuddy"
    link.parent.mkdir(parents=True)
    link.symlink_to(bundled)
    assert resolve_agent_binary(
        "codebuddy", home=evil_home, env={"PATH": ""}, platform="linux", allow_login_shell=False,
    ).path is None
    symlink_mgr = AgentManager(
        tmp_path / "evil-data", _helper(tmp_path), tmp_path / "evil-state.json", home_dir=evil_home,
        platform="test", env={"HOME": str(evil_home), "PATH": ""},
    )
    assert symlink_mgr.check("codebuddy")["installed"] is False

    _executable(home / ".local" / "bin" / "cbc")
    detected = AgentManager(
        tmp_path / "data-2", _helper(tmp_path), tmp_path / "state-2.json", home_dir=home,
        platform="test", env={"HOME": str(home), "PATH": ""},
    ).detect_all()
    assert [item["id"] for item in detected][:5] == [
        "claude", "codex", "antigravity", "workbuddy", "codebuddy",
    ]
    assert next(item for item in detected if item["id"] == "codebuddy")["installed"] is True


def test_codebuddy_agent_manager_enable_check_repair_disable(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    codebuddy_dir, workbuddy_dir = tmp_path / "cb-cfg", tmp_path / "wb-cfg"
    settings_path = codebuddy_dir / "settings.json"
    user_group = {"hooks": [{"type": "command", "command": "echo user"}]}
    original = {
        "enabledPlugins": {"demo@market": True}, "sandbox": {"mode": "read-only"},
        "hooks": {"PreToolUse": [user_group]},
    }
    _write_json(settings_path, original)
    mgr = AgentManager(
        tmp_path / "data", _helper(tmp_path), tmp_path / "state.json", home_dir=home, platform="test",
        env={"HOME": str(home), "PATH": "", "CODEBUDDY_CONFIG_DIR": str(codebuddy_dir),
             "WORKBUDDY_CONFIG_DIR": str(workbuddy_dir)},
    )
    assert mgr.check("codebuddy")["status"] == "not_enabled"
    enabled = mgr.enable("codebuddy")
    assert enabled["status"] == "connected_idle" and Path(enabled["config_path"]).resolve() == settings_path.resolve()

    document = _read_json(settings_path)
    assert document["enabledPlugins"] == original["enabledPlugins"]
    assert document["sandbox"] == original["sandbox"]
    assert document["hooks"]["PreToolUse"][0] == user_group
    assert set(document["hooks"]) == set(expected_groups("codebuddy", "cmd"))
    assert document["hooks"]["PostToolUse"][0]["matcher"] == "*"
    assert "echo user" not in json.dumps(document["hooks"]["PostToolUse"])
    assert mgr.check("codebuddy")["status"] == "connected_idle"
    assert mgr.repair("codebuddy")["status"] == "connected_idle"

    disabled = mgr.disable("codebuddy")
    assert disabled["status"] == "not_enabled"
    assert _read_json(settings_path) == original
    assert not (workbuddy_dir / "settings.json").exists()


def test_codebuddy_doctor_diagnostics_core_status_and_hook_entry(tmp_path, monkeypatch):
    from desktop_runtime import diagnostics
    from desktop_runtime._core_status import inspect_activity
    from desktop_runtime.doctor import run_doctor

    home = tmp_path / "home"
    home.mkdir()
    codebuddy_dir = home / ".codebuddy"
    _write_json(codebuddy_dir / "settings.json", {"marker": True, "hooks": {}})
    env = {"HOME": str(home), "USERPROFILE": str(home), "PATH": "", "CODEBUDDY_CONFIG_DIR": str(codebuddy_dir)}

    report = run_doctor(tmp_path / "doctor-data", home_dir=home, env=env)
    checks = {check["id"]: check for check in report["checks"]}
    assert checks["agent_codebuddy"]["group"] == "Agents"
    assert checks["agent_codebuddy"]["status"] in {"PASS", "WARN", "FAIL"}
    assert "codebuddy" in json.dumps(report)

    assert "codebuddy" in diagnostics._AGENT_IDS
    exported = diagnostics.export_sanitized_bundle(
        tmp_path, tmp_path / "diag.json",
        {"monitoring": True, "mode": "lan", "agents_connected": ["codebuddy", "workbuddy"]},
    )
    assert _read_json(exported)["status"]["agents_connected"] == ["codebuddy", "workbuddy"]

    queue_path = tmp_path / "outbox.sqlite"
    live = datetime.now(timezone.utc)
    with Outbox(queue_path, 64, producer_id="test") as queue:
        assert queue.enqueue(_event(1, "run-live", _iso(live), event_type="run.started"))
    signals, recent = inspect_activity(queue_path, None, True)
    assert signals["codebuddy"][1] is True
    assert recent and recent[0]["source"] == "codebuddy"

    hook_env = {**os.environ, "PYTHONPATH": str(ROOT)}
    for source in ("codebuddy", "cbc"):
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "desktop_runtime.hook_entry", "--source", source],
            input="{}", capture_output=True, text=True, timeout=10, cwd=str(ROOT), env=hook_env,
        )
        assert (proc.returncode, proc.stdout.strip(), proc.stderr) == (0, "{}", "")

    monkeypatch.setenv("AGENT_MONITOR_CODEBUDDY_DIR", str(tmp_path / "empty-cb"))
    (tmp_path / "empty-cb").mkdir()
    from desktop_runtime._hook_ipc_fallback import ingest_raw_hook_record

    state_path = tmp_path / "runtime-state.json"
    state_path.write_text("{}", encoding="utf-8")
    mapping_path = tmp_path / "mapping.json"
    mapping_path.write_text(json.dumps({"workspaces": {}}), encoding="utf-8")
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir()
    state = SimpleNamespace(
        collection_enabled=True, active_profile_id="11111111-2222-4333-8444-555555555555", state_path=state_path,
        mapping_path=mapping_path, profiles_root=profiles_root,
    )
    controller = SimpleNamespace(state=state, state_path=state_path)
    fallback_core = SimpleNamespace(monitoring=True, controller=controller, settings={"lan_profile_id": state.active_profile_id},
                                    _board_mirror=BoardMirror(state.active_profile_id),
                                    selected=SimpleNamespace(profile_id=state.active_profile_id, mode="lan"))
    assert ingest_raw_hook_record(fallback_core, {
        "source": "cbc",
        "record": {"hook_event_name": "SessionStart", "session_id": "cb-raw", "cwd": str(tmp_path)},
    }) == {"accepted": 1, "monitoring": True}
    snapshot = fallback_core._board_mirror.resolve_snapshot(fallback_core)
    assert snapshot and snapshot["runs"][0]["source"] == "codebuddy"
