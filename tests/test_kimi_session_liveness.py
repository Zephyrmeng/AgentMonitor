"""Kimi local state, process liveness and stale-session reconciliation."""
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from collector.local_titles import is_kimi_session_lock_alive, lookup_kimi_title, read_kimi_session_lock
from collector.reconciler import find_reconcilable_sessions
from platform_adapters import process


def test_kimi_local_titles_and_session_locks(tmp_path):
    km_dir = tmp_path / "kimi"
    sdir = km_dir / "sessions/wd_demo/session_1"
    (sdir / "agents/main").mkdir(parents=True)
    (sdir / "state.json").write_text(json.dumps({"id": "session_1", "title": "Kimi 状态标题"}), encoding="utf-8")
    (km_dir / "session_index.jsonl").write_text(json.dumps({"sessionId": "session_1", "sessionDir": str(sdir)}) + "\n", encoding="utf-8")
    assert lookup_kimi_title("session_1", kimi_dir=km_dir) == "Kimi 状态标题"

    sdir2 = km_dir / "sessions/wd_demo/session_2"
    wire2 = sdir2 / "agents/main/wire.jsonl"
    wire2.parent.mkdir(parents=True)
    wire2.write_text(json.dumps({"session_title": "Kimi Wire 标题"}) + "\n", encoding="utf-8")
    assert lookup_kimi_title("session_2", transcript_path=wire2, kimi_dir=km_dir) == "Kimi Wire 标题"

    locks_dir = km_dir / "locks/sessions"
    locks_dir.mkdir(parents=True)
    (locks_dir / "session_1.lock").write_text(json.dumps({"pid": os.getpid(), "hostname": "test-host"}), encoding="utf-8")
    assert read_kimi_session_lock("session_1", kimi_dir=km_dir)["pid"] == os.getpid()
    assert is_kimi_session_lock_alive("session_1", kimi_dir=km_dir, hostname="test-host") is True
    assert is_kimi_session_lock_alive("session_missing", kimi_dir=km_dir, hostname="test-host") is False
    (locks_dir / "session_dead.lock").write_text(json.dumps({"pid": 99999999, "hostname": "test-host"}), encoding="utf-8")
    assert is_kimi_session_lock_alive("session_dead", kimi_dir=km_dir, hostname="test-host") is False
    (locks_dir / "session_remote.lock").write_text(json.dumps({"pid": 99999999, "hostname": "other-host"}), encoding="utf-8")
    assert is_kimi_session_lock_alive("session_remote", kimi_dir=km_dir, hostname="test-host") is True


def test_kimi_lock_uses_platform_process_probe(tmp_path, monkeypatch):
    lock = tmp_path / "locks" / "sessions" / "kimi-session.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text('{"pid": 1234, "hostname": "local"}', encoding="utf-8")
    calls = []

    def probe(pid):
        calls.append(pid)
        return True

    def unexpected_kill(*_args):
        raise AssertionError("Kimi lock lookup sent a process signal")

    monkeypatch.setattr("platform_adapters.process.probe_pid_liveness", probe)
    monkeypatch.setattr("os.kill", unexpected_kill)
    assert is_kimi_session_lock_alive("kimi-session", kimi_dir=tmp_path, hostname="local") is True
    assert calls == [1234]


@pytest.mark.parametrize("handle,error,wait,expected", [
    (0, 5, None, None), (0, 87, None, False), (0, 8, None, None),
    (99, 0, 0xFFFFFFFF, None), (99, 0, 258, True), (99, 0, 0, False),
])
def test_windows_kimi_reconciliation_requires_confirmed_exit(tmp_path, monkeypatch, handle, error, wait, expected):
    # Load the real bindings against a fake kernel32, including on non-Windows CI.
    kernel = Mock()
    kernel.OpenProcess.return_value = handle
    kernel.WaitForSingleObject.return_value = wait
    monkeypatch.setattr(ctypes, "WinDLL", Mock(return_value=kernel), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: error, raising=False)
    name = "platform_adapters._windows"
    spec = importlib.util.spec_from_file_location(name, Path(process.__file__).with_name("_windows.py"))
    windows = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(windows)
    monkeypatch.setitem(sys.modules, name, windows)
    monkeypatch.setattr(process, "os", SimpleNamespace(name="nt"))

    locks = tmp_path / "locks/sessions"
    locks.mkdir(parents=True)
    (locks / "s.lock").write_text('{"pid": 4321}', encoding="utf-8")
    assert is_kimi_session_lock_alive("s", kimi_dir=tmp_path) is expected
    assert find_reconcilable_sessions(
        {"r": {"source": "kimi_code", "raw_session_id": "s", "last_seen_at": 10}},
        now=100, kimi_dir=tmp_path,
    ) == ([("r", "run.cancelled")] if expected is False else [])
    assert kernel.OpenProcess.call_count == 2
    assert kernel.CloseHandle.call_count == (2 if handle else 0)
