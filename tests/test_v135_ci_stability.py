"""Deterministic CI stability regressions for MotionClock WeakSet, MotionConfig weakref, and UTC clock assumptions."""
import gc
import os
import time

import pytest

from desktop_runtime.control_gate import ApprovalGate
from shared.protocol.control import parse_utc_timestamp, utc_now_iso


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    pytest.importorskip("shiboken6")
    from PySide6.QtWidgets import QApplication
    existing = QApplication.instance()
    instance = existing if existing is not None else QApplication([])
    instance.setQuitOnLastWindowClosed(False)
    return instance


def test_motion_clock_hidden_windows_drops_destroyed_widgets_and_cpp_deletes(app, monkeypatch):
    import shiboken6
    from PySide6.QtWidgets import QWidget
    from desktop_ui.motion_engine import MotionClock, motion_config
    from desktop_ui.widgets import CountBadge

    monkeypatch.setenv("AGENT_MONITOR_REDUCE_MOTION", "0")
    motion_config().set_reduced_motion(None)
    clock = MotionClock()
    clock.set_manual_mode(True)

    # 1. Python GC drops hidden window without leaving stale address collisions.
    seen_ids = set()
    for _ in range(8):
        win = QWidget()
        seen_ids.add(id(win))
        clock.set_window_visible(win, False)
        assert win in clock._hidden_windows
        win.close()
        del win
    gc.collect()
    assert len(clock._hidden_windows) == 0

    # 2. C++ shiboken6.delete while Python wrapper is still alive must not raise RuntimeError.
    cpp_deleted = QWidget()
    clock.set_window_visible(cpp_deleted, False)
    shiboken6.delete(cpp_deleted)
    assert clock.is_window_hidden(cpp_deleted) is True
    assert cpp_deleted in clock._hidden_windows
    clock.set_window_visible(cpp_deleted, True)
    assert cpp_deleted not in clock._hidden_windows

    cpp_deleted_gc = QWidget()
    clock.set_window_visible(cpp_deleted_gc, False)
    shiboken6.delete(cpp_deleted_gc)
    assert len(clock._hidden_windows) == 1
    del cpp_deleted_gc
    gc.collect()
    assert len(clock._hidden_windows) == 0

    # 3. Subsequent parentless CountBadge instances never hit false-hidden on address reuse.
    for _ in range(32):
        badge = CountBadge(1)
        badge._bounce._clock = clock
        badge.set_value(3)
        assert badge._scale > 1.05
        badge.deleteLater()


def test_motion_config_uses_weakref_instead_of_raw_app_id(app, monkeypatch):
    from desktop_ui.motion_engine import MotionConfig
    class _FakeAccessibility:
        def __init__(self, signals):
            self.motionPreferenceChanged = signals

    class _FakeSignals:
        def __init__(self, hits):
            self._hits = hits

        def connect(self, fn):
            self._hits.append(fn)

    class _FakeStyleHints:
        def __init__(self, hits):
            self._acc = _FakeAccessibility(_FakeSignals(hits))

        def accessibility(self):
            return self._acc

    class _FakeApp:
        def __init__(self, hits):
            self._hints = _FakeStyleHints(hits)

        def styleHints(self):
            return self._hints

    cfg = MotionConfig()
    hits = []
    fake_one = _FakeApp(hits)
    monkeypatch.setattr("desktop_ui.motion_engine.QApplication.instance", lambda: fake_one)
    cfg.ensure_bound()
    assert len(hits) == 1
    assert cfg._bound_app_ref is not None and cfg._bound_app_ref() is fake_one
    del fake_one
    gc.collect()
    assert cfg._bound_app_ref() is None

    fake_two = _FakeApp(hits)
    monkeypatch.setattr("desktop_ui.motion_engine.QApplication.instance", lambda: fake_two)
    cfg.ensure_bound()
    assert len(hits) == 2


def test_control_gate_explicit_microsecond_change_rejects_under_frozen_wall_clock(tmp_path):
    gate = ApprovalGate(tmp_path, enabled=True)
    gate.register_client("ws", "phone", "control")
    now_ts = time.time()
    created_at = utc_now_iso(now_ts)
    action = {
        "action_id": "act-clock", "run_id": "run-clock", "source": "claude_code",
        "action_kind": "approval", "title": "Pending approval",
        "created_at": created_at, "expires_at": utc_now_iso(now_ts + 60.0),
        "can_fallback_local": True,
    }
    assert gate.admit_and_register(action)["admitted"] is True
    assert gate.admit_and_register(dict(action))["admitted"] is True
    shifted = utc_now_iso(parse_utc_timestamp(action["created_at"]).timestamp() + 0.001)
    assert shifted.endswith("Z") and shifted != created_at
    assert gate.admit_and_register({**action, "created_at": shifted}) == {
        "admitted": False, "decision": "handback", "reason": "action_id_conflict",
    }
