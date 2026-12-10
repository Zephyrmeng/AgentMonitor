"""Batch 2 desktop board regressions through transport, replay, settings and Qt."""
import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
import sqlite3
import stat
from threading import Condition, Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from desktop_runtime._quota_settings import KIMI_QUOTA_SECRET_SLOT, build_public_quota_settings
from desktop_runtime._status_board import BoardMirror, build_board_summary, project_quota_items
from desktop_runtime.profiles import Profile
from platform_adapters.secrets import SecretStore
from test_desktop_quota_settings import _make_isolated_core
from test_desktop_v110_board import _require_qt
from test_status_board_dismiss import _event

STAMP = "2026-01-01T12:00:00Z"
NOW = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize(("source_s", "capture_s", "now_s", "expected"), [
    (3600, None, 900, "stale"),
    (3600, 0, 900, "stale"),
    (600, 0, 570, "fresh"),  # Online and local probes have independent clocks.
    (600, 0, 600, "fresh"),
    (3600, 0, 10, "stale"),
    (3600, 900, 900, "stale"),
    (3600, 3600, 900, "stale"),
    (None, 61, 0, "stale"),
    (None, 0, 0, "fresh"),
    (60, 0, 0, "fresh"),
    (61, None, 0, "stale"),
    (0, 3600, 0, "fresh"),  # The trustworthy source clock stands on its own.
    (-301, 0, 0, "stale"),
])
def test_quota_freshness_uses_trusted_source_or_capture_time(source_s, capture_s, now_s, expected):
    entry = {"quota_state": "fresh", "window_5h_used_pct": 10}
    summary = {"sources": {"codex_cli": entry}}
    if source_s is not None:
        entry["source_updated_at"] = (NOW + timedelta(seconds=source_s)).isoformat()
    if capture_s is not None:
        summary["captured_at"] = (NOW + timedelta(seconds=capture_s)).isoformat()
    items = project_quota_items(summary, now=NOW + timedelta(seconds=now_s), freshness_s=300)
    codex = next(item for item in items if item["source"] == "codex_cli")
    assert codex["quota_state"] == expected
    assert codex["source_updated_at"] == entry.get("source_updated_at")


def test_expired_window_with_unknown_source_time_shows_pending_refresh():
    entry = {"source": "codex_cli", "source_updated_at": None, "window_5h_used_pct": 80,
             "window_5h_reset_at": STAMP}
    quota = project_quota_items({"captured_at": STAMP, "sources": [entry]}, now=NOW)[0]
    assert (quota["quota_state"], quota["display_value"]) == ("window_reset", "5h 待刷新")


def test_switching_profiles_binds_each_delivery_to_its_original_mirror(tmp_path, monkeypatch):
    async def exercise():
        core = _make_isolated_core(tmp_path)
        status = 200
        loop = asyncio.get_running_loop()
        entered, release_post = asyncio.Event(), Event()
        inflight = _event(5, "drained-alpha", STAMP, event_type="run.started")

        def post(body):
            if isinstance(body, dict) and inflight in body["events"]:
                loop.call_soon_threadsafe(entered.set)
                assert release_post.wait(timeout=5)
            return status

        core.remote_transport = lambda endpoint, bearer: post
        await core.start()
        try:
            lan = core.selected
            profiles = []
            for host in ("alpha", "beta"):
                pid = str(uuid4())
                profile = Profile(pid, "remote", endpoint=f"https://{host}.example.test/api/v1/events", cred_ref=host)
                core.store.save(profile)
                core.secret_store.store(host, "test-value")
                profiles.append(profile)
            a, b = profiles
            await core.monitor_start()
            await core._ingest_local([_event(1, "lan-only", STAMP, event_type="run.started")])
            await core.monitor_stop()
            assert core.relay_path.is_file()
            assert core._board_mirror.resolve_snapshot(core)["runs"][0]["run_id"] == "lan-only"
            await core.switch_profile(a.profile_id)
            with monkeypatch.context() as m:
                def forbidden(*args):
                    pytest.fail("Remote mode accessed the LAN database")
                m.setattr(BoardMirror, "_load_readonly_relay_snapshot", forbidden)
                assert core._board_mirror.resolve_snapshot(core) is None
                await core.monitor_start()
                sender_a = core.controller._sender.sender
                event = _event(2, "alpha-only", STAMP, event_type="run.started")
                status = 503
                assert sender_a.post_once([event], False) == 503
                assert not (core._board_mirror.resolve_snapshot(core) or {}).get("runs")
                status = 204
                assert sender_a.post_once([event], False) == 204
                status = 200
                assert [r["run_id"] for r in core._board_mirror.resolve_snapshot(core)["runs"]] == ["alpha-only"]
                await core.monitor_stop()
                await core.monitor_start()
                late = _event(3, "late-alpha", STAMP, event_type="run.started")
                sender_a.post({"events": [late]})
                assert [r["run_id"] for r in core._board_mirror.resolve_snapshot(core)["runs"]] == ["alpha-only"]
                draining = core.controller._sender.sender
                delivery = asyncio.create_task(asyncio.to_thread(draining.post_once, [inflight], False))
                await asyncio.wait_for(entered.wait(), timeout=5)
                with monkeypatch.context() as write_error:
                    switch = core.controller.switch_profile

                    async def finish_delivery(target):
                        if target == b.profile_id:
                            release_post.set()
                            assert await delivery == 200
                        return await switch(target)

                    write_error.setattr(core.controller, "switch_profile", finish_delivery)

                    def fail_save(**changes):
                        raise OSError("settings write failed")
                    write_error.setattr(core, "_save_settings", fail_save)
                    with pytest.raises(OSError, match="settings write failed"):
                        await core.switch_profile(b.profile_id)
                assert core.selected == a and core.controller.state.active_profile_id == a.profile_id
                assert {r["run_id"] for r in core._board_mirror.resolve_snapshot(core)["runs"]} == {"alpha-only", "drained-alpha"}
                with monkeypatch.context() as delayed:
                    started, release = asyncio.Event(), asyncio.Event()
                    switch = core.controller.switch_profile

                    async def pause(target):
                        started.set()
                        await release.wait()
                        return await switch(target)

                    delayed.setattr(core.controller, "switch_profile", pause)
                    request = asyncio.create_task(core.switch_profile(b.profile_id))
                    await started.wait()
                    request.cancel()
                    await asyncio.sleep(0)
                    request.cancel()
                    release.set()
                    with pytest.raises(asyncio.CancelledError):
                        await request
                assert core.selected == b and core.controller.state.active_profile_id == b.profile_id
                assert sender_a.post({"events": [late]}) == 200
                current = core.controller._sender.sender
                assert current.post((_event(4, "beta-only", STAMP, event_type="run.started"),)) == 200
                assert [r["run_id"] for r in core._board_mirror.resolve_snapshot(core)["runs"]] == ["beta-only"]
                await core.switch_profile(a.profile_id)
                sender_a.post([late])
                assert not (core._board_mirror.resolve_snapshot(core) or {}).get("runs")
            await core.monitor_stop()
            await core.switch_profile(lan.profile_id)
            assert core._board_mirror.resolve_snapshot(core)["runs"][0]["run_id"] == "lan-only"
        finally:
            await core.close()
    asyncio.run(exercise())


def test_pending_items_survive_unbound_turn_end_and_missing_run(monkeypatch):
    core, mirror = SimpleNamespace(), BoardMirror()
    mirror.observe_batch([_event(i, "r", STAMP, event_type="approval.requested", request_id=f"req-{i}")
                          for i in (1, 2)])
    assert build_board_summary(core, mirror)["pending_count"] == 2
    mirror.observe_batch([_event(3, "r", STAMP, event_type="turn.ended")])
    snap = mirror.resolve_snapshot(core)
    assert snap["runs"][0]["work_state"] == "turn_ended"
    board = build_board_summary(core, mirror)
    assert board["pending_count"] == 2
    assert [row["request_id"] for row in board["attention_items"]] == ["req-1", "req-2"]
    assert all(row["agent_name"] == "CodeBuddy CLI" for row in board["attention_items"])
    monkeypatch.setattr(mirror, "resolve_snapshot", lambda _: {
        **snap, "runs": [], "pending_items": [*snap["pending_items"], snap["pending_items"][0]],
    })
    board = build_board_summary(core, mirror)
    assert board["pending_count"] == len(board["attention_items"]) == 2
    assert all(row["run_id"] == "r" for row in board["attention_items"])


@pytest.mark.parametrize("receipt_column", [True, False])
def test_readonly_sqlite_replay_clamps_heartbeat_and_labels_cached_quota(tmp_path, receipt_column):
    db_path = tmp_path / "relay.sqlite"
    usage = {"captured_at": STAMP, "sources": [{"source": "codex_cli", "source_updated_at": STAMP,
             "window_7d_used_pct": 30, "quota_state": "fresh"}]}
    event = {**_event(1, "unused", "2099-01-01T12:00:00Z"), "event_type": "collector.heartbeat",
             "payload": {"status": "alive", "usage_summary": usage}}
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("CREATE TABLE events(cursor_seq INTEGER, event_json TEXT)")
        if receipt_column:
            db.execute("ALTER TABLE events ADD COLUMN received_at TEXT")
            db.execute("INSERT INTO events VALUES(1, ?, ?)", (json.dumps(event), STAMP))
        else:
            db.execute("INSERT INTO events VALUES(1, ?)", (json.dumps(event),))
        db.commit()
    mirror = BoardMirror()
    core = SimpleNamespace(selected=SimpleNamespace(mode="lan"), relay_path=db_path, monitoring=True)
    snapshot = mirror.resolve_snapshot(core)
    if receipt_column:
        assert snapshot["mac_last_seen_at"] == STAMP
    assert snapshot["usage_summary"] == usage
    quota = build_board_summary(core, mirror, now=NOW)["quota_items"][0]
    assert (quota["quota_state"], quota["source_updated_at"], quota["display_value"]) == ("stale", STAMP, "7d 剩 70%")
    assert snapshot["usage_summary"] == usage


@pytest.mark.parametrize(("state", "reset", "used", "other", "badge"), [
    ("fresh", STAMP, 0, False, "待刷新"),
    ("window_reset", None, 0, True, "待刷新"),
    ("window_reset", STAMP, 80, True, "待刷新"),
    ("probe_error", STAMP, 20, False, "查询失败"),
    ("probe_error", None, 20, False, "查询失败"),
    ("stale", None, 20, False, "缓存"),
    ("auth_expired", None, 20, False, "登录过期"),
])
def test_window_state_reaches_both_card_and_tray(state, reset, used, other, badge):
    app = _require_qt()
    from desktop_ui.status_board_cards import _QuotaTile
    from desktop_ui.tray_popover import TrayQuickPopover
    entry = {"quota_state": state, "window_5h_used_pct": used, "window_5h_reset_at": reset}
    if other:
        entry.update(window_7d_used_pct=25, window_7d_reset_at="2026-01-02T12:00:00Z")
    items = project_quota_items({"sources": {"codex_cli": entry}}, now=NOW)
    tile = _QuotaTile(lambda: None)
    pop = TrayQuickPopover(**{name: lambda: None for name in (
        "on_open_status", "on_open_quota", "on_open_main", "on_open_pairing", "on_toggle_monitoring", "on_quit")})
    try:
        tile.update_quota(items[0])
        pop.update_snapshot({"board_summary": {"quota_items": items}}, can_toggle=True, can_pair=False)
        assert tile.state_chip.text() == badge and not tile.state_chip.isHidden()
        tray = pop.quota_summary_lbl.text()
        assert badge in tray
        for value in (tile.val_lbl.text(), tray):
            assert "100%" not in value
            if state == "window_reset" or reset:
                assert "5h 待刷新" in value
                assert items[0]["min_remaining_pct"] == (75 if other else None)
            else:
                assert "5h 剩 80%" in value
            if other:
                assert "7d 剩 75%" in value
    finally:
        pop.close()
        tile.close()
        app.processEvents()


def test_stopped_memory_and_old_running_quota_keep_source_time():
    event = {**_event(1, "unused", STAMP), "event_type": "collector.heartbeat", "payload": {"status": "alive",
             "usage_summary": {"captured_at": STAMP, "sources": [{"source": "codex_cli", "quota_state": "fresh",
             "window_7d_used_pct": 35, "source_updated_at": STAMP}]}}}
    mirror = BoardMirror()
    mirror.observe_batch([event])
    for active, hour, expected in [(True, 12, "fresh"), (False, 12, "stale"), (True, 13, "stale")]:
        item = build_board_summary(SimpleNamespace(monitoring=active), mirror, now=NOW.replace(hour=hour))["quota_items"][0]
        assert (item["quota_state"], item["source_updated_at"]) == (expected, STAMP)


def test_kimi_backend_follows_effective_entry_through_fallback_and_recovery(tmp_path, monkeypatch):
    app = _require_qt()
    from PySide6.QtWidgets import QWidget
    from desktop_ui.quota_settings_card import QuotaSettingsSection

    store = SecretStore(tmp_path, use_keychain=False)
    keyring = {}
    can_write = True

    def keychain(method, name, *args):
        if method == "set_password" and can_write:
            keyring[name] = args[0]
        if method == "delete_password":
            keyring.pop(name, None)
        return (method != "set_password" or can_write), keyring.get(name)

    monkeypatch.setattr(store, "_keychain", True)
    monkeypatch.setattr(store, "_can_persist_in_keychain", lambda: True)
    monkeypatch.setattr(store, "_keychain_call", keychain)
    core = SimpleNamespace(secret_store=store, settings={}, home=tmp_path, env={"PATH": ""})
    host = QWidget()
    card = QuotaSettingsSection(lambda *a, **kw: None, parent_widget=host)
    slot = KIMI_QUOTA_SECRET_SLOT
    file_kind = "dpapi_file" if os.name == "nt" else "protected_file"
    file_label = "DPAPI 加密文件" if os.name == "nt" else "本机受保护文件"
    try:
        assert store.secret_storage_kind(slot) == "none"
        for can_write, expected, label in [(True, "keychain", "系统钥匙串"), (False, file_kind, file_label),
                                           (True, "keychain", "系统钥匙串")]:
            store.store(slot, "test-new" if not can_write else "test-keychain")
            assert store.secret_storage_kind(slot) == expected
            settings = build_public_quota_settings(core)
            assert settings["has_kimi_quota_key"] and settings["kimi_key_storage"] == expected
            card.render(settings)
            assert label in card.kimi_key_badge.text() and label in card.kimi_desc_label.text()
            if not can_write:
                assert store.load(slot) == "test-new" and "系统钥匙串" not in card.kimi_key_badge.text()
                if os.name == "posix":
                    assert stat.S_IMODE((store.directory / store._name(slot)).stat().st_mode) == 0o600
        store.delete(slot)
        assert store.secret_storage_kind(slot) == "none"
        card.render(build_public_quota_settings(core))
        assert card.kimi_key_badge.text() == "未保存"
    finally:
        host.close()
        app.processEvents()



def test_persisted_overlay_is_cached_with_and_without_active_collector(tmp_path):
    from collector.usage_online_cache import ONLINE_QUOTA_CACHE_FILENAME, save_online_quota_cache

    entry = {"quota_kind": "rolling_windows", "quota_state": "fresh",
             "source_updated_at": STAMP, "window_7d_used_pct": 30}
    cache = {"codex_cli": entry}
    save_online_quota_cache(tmp_path / ONLINE_QUOTA_CACHE_FILENAME, cache, may_create_dir=True)
    mirror = BoardMirror()
    core = SimpleNamespace(data_dir=tmp_path, selected=SimpleNamespace(mode="lan"), monitoring=False)
    quota = build_board_summary(core, mirror, now=NOW)["quota_items"][0]
    assert (quota["quota_state"], quota["source_updated_at"]) == ("stale", STAMP)

    online = SimpleNamespace(enabled=True, sources=["codex_cli"], _cond=Condition(),
                             _cached_overlays={}, _persisted_quotas=cache)
    telemetry = SimpleNamespace(online_quota=online, _cached_usage=None)
    core.controller = SimpleNamespace(_sender=SimpleNamespace(sender=SimpleNamespace(telemetry=telemetry)))
    core.monitoring = True
    quota = build_board_summary(core, mirror, now=NOW)["quota_items"][0]
    assert (quota["quota_state"], quota["source_updated_at"]) == ("stale", STAMP)
    assert entry["quota_state"] == "fresh"
    del entry["source_updated_at"]
    quota = build_board_summary(core, mirror, now=NOW)["quota_items"][0]
    assert quota["source_updated_at"] is None


@pytest.mark.parametrize("entry", [
    {"buckets": [{"bucket_id": "primary", "bucket_label": "主池", "used_pct": 0, "reset_at": STAMP}]},
    {"cycle_used_pct": 0, "cycle_reset_at": STAMP, "credits_remaining": 100, "credits_total": 100},
    {"quota_state": "window_reset", "credits_remaining": 100, "credits_total": 100},
])
def test_expired_buckets_and_credit_cycle_never_fall_back_to_full(entry):
    quota = project_quota_items({"sources": {"antigravity": entry}}, now=NOW)[0]
    assert quota["min_remaining_pct"] is None
    assert "待刷新" in quota["display_value"] and "100%" not in quota["display_value"]
