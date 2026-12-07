"""Unit tests for process-level Codex liveness probe and stale-session detection."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from collector import liveness
from collector.liveness import (
    LSOF_COMMAND,
    find_stale_codex_sessions,
    parse_lsof_writable_jsonl,
    probe_live_codex_jsonl,
)
from collector.redactor import alias


def test_parse_lsof_writable_jsonl_filters_process_access_and_paths():
    sample = "\n".join([
        "p101",
        "cCodex",
        "fcwd",
        "a ",
        "n/Users/example/work",
        "f12",
        "aw",
        "n/Users/example/.codex/sessions/2026/12/05/./rollout-11111111-1111-1111-1111-111111111111.jsonl",
        "f13",
        "au",
        "n/Users/example/.codex/sessions/../sessions/2026/12/05/rollout-22222222-2222-2222-2222-222222222222.jsonl",
        "f14",
        "ar",
        "n/Users/example/.codex/sessions/2026/12/05/readonly.jsonl",
        "f15",
        "n/Users/example/.codex/sessions/2026/12/05/no-access-mode.jsonl",
        "f16",
        "aw",
        "nrelative/path/ignored.jsonl",
        "f17",
        "au",
        "n/Users/example/.codex/state_5.sqlite",
        "f18",
        "aw",
        "n/Users/example/.codex/sessions/deleted.jsonl (deleted)",
        "p202",
        "ccodex-cli",
        "f7",
        "au",
        "n//Users/example/.codex/sessions/cli.jsonl",
        "p303",
        "cmycodex",
        "f8",
        "aw",
        "n/Users/example/.codex/sessions/wrong-prefix.jsonl",
        "p404",
        "cpython3",
        "f9",
        "aw",
        "n/Users/example/.codex/sessions/other-proc.jsonl",
    ])
    parsed = parse_lsof_writable_jsonl(sample)
    assert parsed == {
        "/Users/example/.codex/sessions/2026/12/05/rollout-11111111-1111-1111-1111-111111111111.jsonl",
        "/Users/example/.codex/sessions/2026/12/05/rollout-22222222-2222-2222-2222-222222222222.jsonl",
        "/Users/example/.codex/sessions/cli.jsonl",
    }


def test_parse_lsof_writable_jsonl_edge_cases():
    assert parse_lsof_writable_jsonl("") == set()
    assert parse_lsof_writable_jsonl(None) == set()  # type: ignore[arg-type]
    # Access mode must not bleed across fd or repeated n lines.
    bleed = "p1\r\ncCODEX\r\nf4\r\naw\r\nn/a/one.jsonl\r\nn/a/bleed.jsonl\r\nf5\r\nn/a/bleed2.jsonl\r\n"
    assert parse_lsof_writable_jsonl(bleed) == {"/a/one.jsonl"}


def test_probe_live_codex_jsonl_success_and_no_process():
    seen = {}

    def ok_runner(cmd, *, timeout):
        seen["cmd"] = cmd
        seen["timeout"] = timeout
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="p12\nccodex\nf9\nau\nn/Users/example/.codex/sessions/s1.jsonl\n",
            stderr="",
        )

    result = probe_live_codex_jsonl(timeout=1.5, runner=ok_runner)
    assert LSOF_COMMAND == ("/usr/sbin/lsof", "-nP", "-c", "codex", "-c", "Codex", "-Fpcfan")
    assert seen["cmd"] == list(LSOF_COMMAND)
    assert seen["timeout"] == 1.5
    assert result == {"/Users/example/.codex/sessions/s1.jsonl"}

    def no_match_runner(cmd, *, timeout):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    assert probe_live_codex_jsonl(runner=no_match_runner) == set()


@pytest.mark.parametrize(
    "outcome",
    [
        subprocess.CompletedProcess(LSOF_COMMAND, 0, stdout="p1\nccodex\nf3\naw\nn/a.jsonl\n", stderr="lsof: WARNING"),
        subprocess.CompletedProcess(LSOF_COMMAND, 1, stdout="p1\nccodex\n", stderr=""),
        subprocess.CompletedProcess(LSOF_COMMAND, 1, stdout="", stderr="permission denied"),
        subprocess.CompletedProcess(LSOF_COMMAND, 2, stdout="", stderr=""),
        subprocess.CompletedProcess(LSOF_COMMAND, -9, stdout="", stderr=""),
    ],
)
def test_probe_live_codex_jsonl_fail_safe_on_errors_and_stderr(outcome):
    assert probe_live_codex_jsonl(runner=lambda cmd, *, timeout: outcome) is None


@pytest.mark.parametrize(
    "exc",
    [
        subprocess.TimeoutExpired(LSOF_COMMAND, 2.0),
        TimeoutError("timed out"),
        FileNotFoundError("lsof missing"),
        PermissionError("denied"),
    ],
)
def test_probe_live_codex_jsonl_fail_safe_on_exceptions(exc):
    def boom(cmd, *, timeout):
        raise exc

    assert probe_live_codex_jsonl(runner=boom) is None
    assert probe_live_codex_jsonl(timeout=0) is None
    assert probe_live_codex_jsonl(timeout=float("nan")) is None


def test_probe_live_codex_jsonl_kills_timed_out_subprocess(monkeypatch):
    monkeypatch.setattr(liveness, "LSOF_COMMAND", (sys.executable, "-c", "import time; time.sleep(5)"))
    assert probe_live_codex_jsonl(timeout=0.05) is None


def test_find_stale_codex_sessions_fail_safe_and_grace_window():
    now = 1000.0
    sessions = {
        "run-live": {"source": "codex_cli", "session_id": "sess-live", "last_seen_at": now - 120},
        "run-stale-cli": {"source": "codex_cli", "session_id": "sess-dead", "last_seen_at": now - 60},
        "run-stale-desktop": {"source": "codex_desktop", "session_id": "sess-desk", "updated_at": now - 45.0},
        "run-in-grace": {"source": "codex_cli", "session_id": "sess-fresh", "last_seen_at": now - 44.9},
        "run-future": {"source": "codex_cli", "session_id": "sess-future", "last_seen_at": now + 10},
        "run-no-ts": {"source": "codex_cli", "session_id": "sess-nots"},
        "run-antigravity": {"source": "antigravity", "session_id": "conv-1", "last_seen_at": now - 300},
        "run-claude": {"source": "claude_code", "session_id": "cc-1", "last_seen_at": now - 300},
        "run-closed": {"source": "codex_cli", "session_id": "sess-closed", "last_seen_at": now - 300, "closed": True},
        "run-ended": {
            "source": "codex_cli",
            "session_id": "sess-ended",
            "last_seen_at": now - 300,
            "work_state": "turn_ended",
        },
        "run-prefix-collision": {"source": "codex_cli", "session_id": "sess-1", "last_seen_at": now - 100},
    }
    live = {
        "/Users/example/.codex/sessions/2026/12/05/rollout-2026-12-05T10-00-00-sess-live.jsonl",
        "/Users/example/.codex/sessions/2026/12/05/rollout-2026-12-05T10-00-00-sess-10.jsonl",
    }

    assert find_stale_codex_sessions(sessions, None, now=now, grace_seconds=45.0) == []
    stale = find_stale_codex_sessions(sessions, live, now=now, grace_seconds=45.0)
    assert stale == ["run-stale-cli", "run-stale-desktop", "run-prefix-collision"]


def test_find_stale_codex_sessions_supports_aliased_ids_iso_timestamps_and_session_meta(tmp_path):
    live_uuid = "00000000-0000-4000-8000-000000000001"
    dead_uuid = "00000000-0000-4000-8000-000000000002"
    meta_sid = "custom-meta-session-42"

    sessions_dir = tmp_path / "sessions"
    sessions_dir.mkdir()
    meta_file = sessions_dir / "opaque-name.jsonl"
    meta_file.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": meta_sid}}) + "\n",
        encoding="utf-8",
    )
    symlink_file = sessions_dir / "link.jsonl"
    symlink_file.symlink_to(meta_file)

    now = datetime(2026, 12, 5, 15, 10, 0, tzinfo=timezone.utc).timestamp()
    old_iso = "2026-12-05T15:08:00Z"

    open_sessions = {
        "run-aliased-live": {
            "identity": {"source": "codex_cli", "session_id": alias("session", live_uuid)},
            "observed_at": old_iso,
        },
        "run-aliased-dead": {
            "identity": {"source": "codex_cli", "session_id": alias("session", dead_uuid)},
            "observed_at": old_iso,
        },
        "run-meta-live": {
            "source": "codex_desktop",
            "session_id": alias("session", meta_sid),
            "state_observed_at": old_iso,
        },
    }
    live_paths = {
        f"/Users/example/.codex/sessions/2026/12/05/rollout-2026-12-05T14-00-00-{live_uuid}.jsonl",
        str(meta_file),
    }

    stale = find_stale_codex_sessions(
        open_sessions, live_paths, codex_dir=tmp_path, now=now, grace_seconds=45.0
    )
    assert stale == ["run-aliased-dead"]

    # Symlink file alone must not be read for session_meta fallback.
    stale_symlink_only = find_stale_codex_sessions(
        {"run-meta-live": open_sessions["run-meta-live"]},
        {str(symlink_file)},
        codex_dir=tmp_path,
        now=now,
        grace_seconds=45.0,
    )
    assert stale_symlink_only == ["run-meta-live"]


@pytest.mark.parametrize("frac", ["5", "12", "123", "1234", "12345", "123456", "123456789"])
def test_parse_timestamp_normalizes_fractional_seconds_for_py310(frac):
    ts = liveness._parse_timestamp(f"2026-12-05T15:08:09.{frac}Z")
    expected_us = int(frac[:6].ljust(6, "0"))
    expected = datetime(2026, 12, 5, 15, 8, 9, expected_us, tzinfo=timezone.utc).timestamp()
    assert ts == pytest.approx(expected, abs=1e-6)


def test_deferred_creation_codex_session_protected_until_rollout_or_activity(tmp_path, monkeypatch):
    import sqlite3
    from collector.adapters import codex_hook
    from collector.outbox import Outbox
    from collector.redactor import Redactor

    codex_home = tmp_path / "codex_home"
    sqlite_home = tmp_path / "codex_sqlite"
    (codex_home / "sessions").mkdir(parents=True)
    sqlite_home.mkdir(parents=True)
    monkeypatch.delenv("AGENT_MONITOR_CODEX_DIR", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_SQLITE_HOME", str(sqlite_home))

    now = datetime(2026, 12, 6, 15, 10, 0, tzinfo=timezone.utc).timestamp()
    old_iso = "2026-12-06T15:08:00Z"

    with Outbox(":memory:") as q:
        ev = codex_hook.observe(
            {"hook_event_name": "SessionStart", "session_id": "deferred-s1", "source": "startup"},
            "codex_cli", Redactor(), q,
        )
        run_id = ev["payload"]["run_id"]
        q.db.execute("UPDATE hook_sessions SET last_active_at=?", (old_iso,))

        # 1) Past 45s grace with zero live .jsonl and zero persisted rollout -> protected from false run.cancelled!
        assert find_stale_codex_sessions(q.open_codex_sessions(), set(), now=now, grace_seconds=45.0) == []

        # 2) Once state_5.sqlite under $CODEX_SQLITE_HOME records an existing rollout_path on disk,
        #    the session is no longer an unpersisted deferred session and is cleaned up if dead.
        persisted = codex_home / "sessions" / "rollout-2026-12-06T15-08-00-deferred-s1.jsonl"
        persisted.write_text('{"type":"session_meta","payload":{"id":"deferred-s1"}}\n', encoding="utf-8")
        with sqlite3.connect(sqlite_home / "state_5.sqlite") as con:
            con.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, rollout_path TEXT)")
            con.execute("INSERT INTO threads VALUES (?, ?)", ("deferred-s1", str(persisted)))
        assert find_stale_codex_sessions(q.open_codex_sessions(), set(), now=now, grace_seconds=45.0) == [run_id]

        # 3) If UserPromptSubmit arrived, state becomes "running" even without rollout file on disk -> stale if dead.
        persisted.unlink()
        (sqlite_home / "state_5.sqlite").unlink()
        codex_hook.observe(
            {"hook_event_name": "UserPromptSubmit", "session_id": "deferred-s1", "turn_id": "t1"},
            "codex_cli", Redactor(), q,
        )
        q.db.execute("UPDATE hook_sessions SET last_active_at=?", (old_iso,))
        assert find_stale_codex_sessions(q.open_codex_sessions(), set(), now=now, grace_seconds=45.0) == [run_id]
