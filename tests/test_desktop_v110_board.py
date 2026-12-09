"""Regression tests for v1.1.0 Mac desktop read-only status board, menu-bar popover, and efficiency UX."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from uuid import uuid4

import pytest

from desktop_ui._agent_error_texts import ERROR_DETAILS, translate_agent_error
from desktop_ui.file_actions import (
    open_config_file_readonly,
    reveal_action_label,
    reveal_in_file_manager,
)


def _require_desktop_core():
    pytest.importorskip("cryptography")
    from desktop_runtime._status_board import project_quota_items
    from desktop_runtime.core import DesktopCore
    from platform_adapters.secrets import SecretStore

    return DesktopCore, SecretStore, project_quota_items


def _require_qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from desktop_ui.app import DesktopApplication

    app = QApplication.instance() or DesktopApplication([])
    app.setQuitOnLastWindowClosed(False)
    return app


def _make_v1_event(
    seq: int,
    event_type: str,
    *,
    source: str,
    run_id: str,
    observed_at: str,
    project_id: str = "proj-am",
    project_name: str = "AgentMonitor",
    run_title: str = "重构桌面看板",
    request_id: str | None = None,
    extra_payload: dict | None = None,
) -> dict:
    payload = {
        "source": source,
        "project_id": project_id,
        "worktree_id": "wt-main",
        "task_id": f"task-{run_id}",
        "task_id_confirmed": True,
        "run_id": run_id,
        "parent_run_id": None,
        "session_id": f"sess-{run_id}",
        "turn_id": "turn-1",
        "request_id": request_id,
        "project_name": project_name,
        "run_title": run_title,
        "capabilities": {"approval_wait": "supported", "parent_relation": "supported"},
    }
    if extra_payload:
        payload.update(extra_payload)
    return {
        "protocol_version": 1,
        "event_id": str(uuid4()),
        "producer_id": "test-producer",
        "producer_epoch": "epoch-1",
        "seq": seq,
        "event_type": event_type,
        "observed_at": observed_at,
        "payload": payload,
    }


def test_file_actions_cross_platform_reveal_and_readonly_open(tmp_path):
    calls: list[list[str]] = []
    bundle = tmp_path / "agent-monitor-diag.zip"
    bundle.write_bytes(b"PK\x03\x04")

    assert reveal_action_label("darwin") == "在访达中显示"
    assert reveal_action_label("win32") == "在资源管理器中显示"
    assert reveal_action_label("linux") == "打开所在文件夹"

    assert reveal_in_file_manager(bundle, platform="darwin", runner=calls.append) is True
    assert calls[-1] == ["open", "-R", str(bundle)]

    assert reveal_in_file_manager(bundle, platform="win32", runner=calls.append) is True
    assert calls[-1][0] == "explorer" and "/select," in calls[-1][1]

    assert reveal_in_file_manager(bundle, platform="linux", runner=calls.append) is True
    assert calls[-1] == ["xdg-open", str(tmp_path)]

    # Corrupt TOML config is opened strictly read-only without mutating a single byte
    bad_toml = tmp_path / "config.toml"
    raw_corrupt = b"[[hooks]\nevent = 'Stop'\n"
    bad_toml.write_bytes(raw_corrupt)
    calls.clear()
    assert open_config_file_readonly(bad_toml, platform="darwin", runner=calls.append) is True
    assert calls == [["open", "-t", str(bad_toml)]]
    assert bad_toml.read_bytes() == raw_corrupt


def test_kimi_toml_errors_have_friendly_chinese_guidance():
    for key in (
        "Invalid TOML syntax in Kimi config.toml.",
        "Could not parse a [[hooks]] block in Kimi config.toml.",
        "Inline hooks array in Kimi config.toml cannot be edited safely; use [[hooks]] tables.",
        "Existing 'hooks' field in Kimi config.toml must be an array of tables.",
    ):
        assert key in ERROR_DETAILS
        zh = translate_agent_error(key)
        assert zh and "config.toml" in zh and ("打开配置文件" in zh or "[[hooks]]" in zh)
    fallback = translate_agent_error("Unexpected TOML token in Kimi config.toml line 12")
    assert fallback and "打开配置文件" in fallback


def test_board_summary_projection_and_lowest_subpool_quota_sorting(tmp_path):
    DesktopCore, SecretStore, project_quota_items = _require_desktop_core()

    usage = {
        "captured_at": "2026-12-08T03:00:00Z",
        "sources": {
            "antigravity": {
                "quota_kind": "multi_bucket",
                "quota_state": "fresh",
                "buckets": [
                    {"bucket_id": "gemini", "bucket_label": "Gemini", "used_pct": 0.0},
                    {"bucket_id": "claude", "bucket_label": "Claude", "used_pct": 82.0},
                ],
            },
            "kimi_code": {
                "quota_kind": "rolling_windows",
                "quota_state": "auth_expired",
                "window_5h_used_pct": 30.0,
            },
            "codex_cli": {
                "quota_kind": "rolling_windows",
                "quota_state": "fresh",
                "window_5h_used_pct": 25.0,
                "window_7d_used_pct": 40.0,
            },
            "qoder": {
                "quota_kind": "credits_pool",
                "quota_state": "stale",
                "cycle_used_pct": 35.0,
                "cycle_window_kind": "monthly",
            },
            "deepseek_harness": {
                "quota_kind": "balance_only",
                "quota_state": "fresh",
                "credits_remaining": 18.5,
                "credits_unit": "CNY",
            },
            "claude_code": {
                "quota_kind": "local_usage_only",
                "quota_state": "fresh",
                "today_total_tokens": 42500,
            },
        },
    }
    quotas = project_quota_items(usage)
    assert len(quotas) == 10
    # Antigravity (Claude pool 18% remaining) and Kimi (auth_expired) surface at the very top!
    top_brands = [q["brand_id"] for q in quotas[:2]]
    assert set(top_brands) == {"antigravity", "kimi_code"}
    by_brand = {q["brand_id"]: q for q in quotas}
    assert by_brand["antigravity"]["min_remaining_pct"] == 18.0
    assert by_brand["antigravity"]["display_value"] == "Claude 剩 18%"
    assert by_brand["kimi_code"]["state_badge"] == "登录过期"
    assert by_brand["qoder"]["state_badge"] == "缓存"
    assert by_brand["codex"]["display_value"] == "7d 剩 60%"
    assert by_brand["deepseek_harness"]["display_value"] == "余额 ¥18.50"
    assert by_brand["claude"]["display_value"] == "今日 42.5k"

    async def _exercise_core():
        core = DesktopCore(
            tmp_path / "data",
            secret_store=SecretStore(tmp_path / "sec", use_keychain=False),
            lan_host="127.0.0.1",
            lan_port=0,
            advertise=False,
        )
        await core.start()
        try:
            await core.monitor_start()
            now_utc = datetime.now(timezone.utc)
            t1 = (now_utc - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
            t2 = (now_utc - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
            t3 = (now_utc - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
            batch = [
                _make_v1_event(
                    1, "approval.requested", source="codex_cli", run_id="run-1",
                    observed_at=t1, run_title="审批数据库迁移",
                    request_id="req-1", extra_payload={"activity": "executing", "activity_detail": "执行 alembic upgrade"},
                ),
                _make_v1_event(
                    2, "run.failed", source="deepseek_harness", run_id="run-2",
                    observed_at=t2, run_title="夜间回归构建",
                    extra_payload={"failure_reason": "rate_limited", "activity_detail": "连接上游超时"},
                ),
                _make_v1_event(
                    3, "run.started", source="claude_code", run_id="run-3",
                    observed_at=t3, run_title="渲染看板卡片",
                    extra_payload={"activity": "testing", "activity_detail": "正在运行单测"},
                ),
            ]
            await core._ingest_local(batch)
            # Populate in-memory TelemetryLoop cache directly (zero network / zero extra threads)
            core.controller._sender.sender.telemetry._cached_usage = usage
            st = core.status()
            board = st["board_summary"]
            assert f":{core.lan.port}" in board["listen_endpoint"]
            assert board["pending_count"] == 1
            assert board["failed_count"] == 1
            assert board["running_count"] == 1
            assert [it["state_label"] for it in board["attention_items"]] == ["待审批", "失败"]
            assert board["attention_items"][0]["title"] == "审批数据库迁移"
            assert "触发接口限流" in board["attention_items"][1]["summary"]
            assert board["running_items"][0]["title"] == "渲染看板卡片"
            assert board["quota_items"][0]["brand_id"] in {"antigravity", "kimi_code"}

            # Onboarding collapse setting persists round-trip via update_settings
            assert core.public_settings()["onboarding_collapsed"] is False
            updated = await core.update_settings({"onboarding_collapsed": True})
            assert updated["onboarding_collapsed"] is True
        finally:
            await core.close()

    asyncio.run(_exercise_core())


def test_status_page_board_onboarding_collapse_and_quota_jump():
    app = _require_qt()
    from desktop_ui.main_window import MainWindow

    saved_patches: list[dict] = []
    win = MainWindow()
    win._save_onboarding_collapsed = lambda val: saved_patches.append({"onboarding_collapsed": val})
    try:
        win.show()
        board_payload = {
            "listen_endpoint": "en0 · 192.168.31.70:8765", "pending_count": 1, "failed_count": 1, "running_count": 1,
            "attention_items": [
                {"run_id": "r1", "source": "codex_cli", "agent_name": "Codex CLI", "title": "确认只读配置",
                 "project_name": "AgentMonitor", "work_state": "approval_requested", "state_label": "待审批",
                 "summary": "等待终端确认", "observed_at": "2026-12-08T03:10:00Z"},
                {"run_id": "r2", "source": "kimi_code", "agent_name": "Kimi Code", "title": "同步配额",
                 "project_name": "AgentMonitor", "work_state": "failed", "state_label": "失败",
                 "summary": "凭证已过期", "observed_at": "2026-12-08T03:11:00Z"},
            ],
            "running_items": [
                {"run_id": "r3", "source": "antigravity", "agent_name": "Antigravity", "title": "实现桌面快览弹窗",
                 "project_name": "AgentMonitor", "work_state": "running", "state_label": "运行中",
                 "summary": "正在编辑 status_board_cards.py", "observed_at": "2026-12-08T03:12:00Z"},
            ],
            "quota_items": [
                {"brand_id": "antigravity", "source": "antigravity", "label": "Antigravity", "min_remaining_pct": 18.0,
                 "min_pool_label": "Claude", "display_value": "Claude 剩 18%", "quota_state": "fresh",
                 "state_badge": "", "today_total_tokens": 12000, "is_low": True, "is_alert": True},
            ] + [
                {"brand_id": b, "source": b, "label": b, "min_remaining_pct": None, "min_pool_label": "",
                 "display_value": "暂无记录", "quota_state": "fresh", "state_badge": "",
                 "today_total_tokens": 0, "is_low": False, "is_alert": False}
                for b in ("codex", "claude", "workbuddy", "codebuddy", "kimi_code", "zcode", "qwen_code",
                          "qoder", "deepseek_harness")
            ],
        }
        status_doc = {
            "monitoring": True, "mode": "lan", "agents_connected": [], "paired_phone_count": 0,
            "board_summary": board_payload,
            "recent_events": [{"source": "codex_cli", "kind": "approval.requested",
                               "observed_at": "2026-12-08T03:10:00Z", "title": "确认只读配置", "project_name": "AgentMonitor"}],
        }
        win._render_status(status_doc)
        app.processEvents()

        assert "en0 · 192.168.31.70:8765" in win.status.endpoint_label.text()
        assert len(win.status.quota_strip.tiles) == 10
        assert all(not t.isHidden() for t in win.status.quota_strip.tiles)
        assert win.status.attention_section.banner._expanded is True
        assert win.status.running_section.banner._expanded is True
        assert "确认只读配置" in win.status.events.text()
        # Step 2 duplicate button stays hidden
        assert win.status.step_monitor_btn.isHidden()

        # Onboarding collapse & reopen from both StatusPage and SettingsPage
        assert win.status.onboarding_card._expanded is True
        win.status.collapse_onboarding_btn.click()
        assert win.status.onboarding_card._expanded is False
        assert not win.status.reopen_onboarding_btn.isHidden()
        assert saved_patches[-1] == {"onboarding_collapsed": True}

        win.settings.reopen_onboarding_btn.click()
        assert win.tabs.currentIndex() == 0
        assert win.status.onboarding_card._expanded is True
        assert saved_patches[-1] == {"onboarding_collapsed": False}

        # Clicking quota strip button jumps to Settings tab; 620px narrow window fits cleanly in 2 columns
        win.status.quota_strip.open_btn.click()
        assert win.tabs.currentIndex() == 3
        win.tabs.setCurrentIndex(0); win.resize(620, 720); app.processEvents()
        scroll0 = win.tabs._stack.widget(0)
        assert win.status.quota_strip.columns == 2 and win.status.widget.width() <= scroll0.viewport().width()
        win.resize(960, 720); app.processEvents()
        assert win.status.quota_strip.columns == 3 and win.status.widget.width() <= scroll0.viewport().width()

        empty_doc = {**status_doc, "board_summary": {**board_payload, "pending_count": 0, "failed_count": 0, "running_count": 0, "attention_items": [], "running_items": []}}
        win._render_status(empty_doc)
        assert win.status.attention_section.banner._expanded is False and win.status.running_section.banner._expanded is False
    finally:
        win.tray_popover.close(); win.tray.hide(); win.timer.stop(); win.close()


def test_attention_dismiss_failed_button_ipc_and_mainwindow_wiring(monkeypatch):
    app = _require_qt()
    from PySide6.QtWidgets import QWidget

    from desktop_ui.ipc_client import IpcClient
    from desktop_ui.ipc_transport import Endpoint, IpcResult, Runtime
    from desktop_ui.main_window import MainWindow
    from desktop_ui.status_board_cards import AttentionBoardSection

    failed_item = {
        "run_id": "r-1", "source": "codebuddy", "agent_name": "CodeBuddy CLI", "title": "夜间构建",
        "project_name": "AgentMonitor", "work_state": "failed", "state_label": "失败",
        "summary": "退出码 2", "observed_at": "2026-12-08T03:30:00Z",
    }
    pending_item = {**failed_item, "run_id": "r-2", "work_state": "approval_requested", "state_label": "待审批"}

    # 1. AttentionBoardSection「清除失败」: visible only when failed_count > 0, click forwards callback
    host = QWidget()
    clicks: list[int] = []
    section = AttentionBoardSection(host, on_dismiss_failed=lambda: clicks.append(1))
    try:
        section.render([failed_item], pending_count=0, failed_count=1)
        assert not section.dismiss_failed_btn.isHidden()
        section.dismiss_failed_btn.click()
        assert clicks == [1]

        section.render([pending_item], pending_count=1, failed_count=0)
        assert section.dismiss_failed_btn.isHidden()

        section.render([], pending_count=0, failed_count=0)
        assert section.dismiss_failed_btn.isHidden() and section.banner._expanded is False
    finally:
        host.deleteLater()

    # 2. IpcClient.dismiss_failed always POSTs Endpoint.DISMISS_FAILED, with run_ids only when given
    client = IpcClient()
    sent: list[tuple] = []
    client.submit = lambda endpoint, callback, body=None, **kw: sent.append((endpoint, body, callback))
    try:
        client.dismiss_failed()
        assert sent[-1][0] is Endpoint.DISMISS_FAILED and sent[-1][1] == {}

        results: list[IpcResult] = []
        client.dismiss_failed(["r-1", "r-2"], results.append)
        assert sent[-1][0] is Endpoint.DISMISS_FAILED
        assert sent[-1][1] == {"run_ids": ["r-1", "r-2"]}
        payload = IpcResult(data={"dismissed": 2})
        sent[-1][2](payload)
        assert results == [payload]
    finally:
        client.deleteLater()

    # 3. MainWindow end-to-end: click clears failed rows on board and in the visible tray quick-look
    win = MainWindow()
    try:
        win.show()
        win.client.runtime = Runtime(12345, "tok", 1, "launch-1")
        board = {
            "listen_endpoint": "en0 · 192.168.31.70:8765",
            "pending_count": 0, "failed_count": 1, "running_count": 0,
            "attention_items": [failed_item], "running_items": [], "quota_items": [],
        }
        win._render_status({
            "monitoring": True, "mode": "lan", "agents_connected": [], "paired_phone_count": 0,
            "board_summary": board, "recent_events": [],
        })
        app.processEvents()
        assert not win.status.attention_section.dismiss_failed_btn.isHidden()
        assert "1 失败" in win.tray.toolTip()

        win.tray_popover.update_snapshot(win._status, can_toggle=True, can_pair=True)
        win.tray_popover.show()
        app.processEvents()
        assert win.tray_popover.isVisible() and not win.tray_popover.rows[0].isHidden()

        cleared_board = {**board, "failed_count": 0, "read_failed_count": 1, "attention_items": []}
        dismiss_calls: list[dict] = []

        def fake_dismiss(run_ids=None, callback=None):
            dismiss_calls.append({"run_ids": run_ids})
            callback(IpcResult(data={"dismissed": 1, "board": cleared_board}))

        monkeypatch.setattr(win.client, "dismiss_failed", fake_dismiss)
        monkeypatch.setattr(win, "refresh", lambda: None)
        win.status.attention_section.dismiss_failed_btn.click()
        app.processEvents()

        assert dismiss_calls == [{"run_ids": None}]
        assert win._status["board_summary"]["failed_count"] == 0
        assert win.status.attention_section.dismiss_failed_btn.isHidden()
        assert win.status.attention_section.banner._expanded is True
        assert "已读" in win.status.attention_section.count_pill.text()
        assert win.tray_popover.rows[0].isHidden() and not win.tray_popover.empty_lbl.isHidden()
        assert "1 项失败（已读）" in win.tray.toolTip() and "全部正常" not in win.tray.toolTip()
        assert "已读" in win.tray_popover.attn_pill.text()
    finally:
        win.tray_popover.close(); win.tray.hide(); win.timer.stop(); win.close()


def test_tray_popover_readonly_and_segmented_switch_and_diagnostics_reveal(monkeypatch, tmp_path):
    app = _require_qt()
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    from desktop_ui.main_window import MainWindow
    from desktop_ui.segmented_switch import SoftGlassSegmentedSwitch
    from desktop_ui.tray_popover import build_tray_icon, format_tray_tooltip

    assert format_tray_tooltip(True, 2, 1, 3) == "AgentMonitor · 监控中（2 待处理 · 1 失败）"
    assert not build_tray_icon(2, 1, template=True).isNull()

    win = MainWindow()
    try:
        win.show()
        app.processEvents()
        win._render_status({
            "monitoring": True,
            "mode": "lan",
            "board_summary": {
                "listen_endpoint": "en0 · 192.168.31.70:8765",
                "pending_count": 1,
                "failed_count": 0,
                "running_count": 0,
                "attention_items": [{
                    "run_id": "r1", "source": "codex_cli", "agent_name": "Codex CLI",
                    "title": "待审批命令", "project_name": "AgentMonitor",
                    "work_state": "approval_requested", "state_label": "待审批",
                    "summary": "等待确认", "observed_at": "2026-12-08T03:20:00Z",
                }],
                "running_items": [],
                "quota_items": [{
                    "brand_id": "antigravity", "label": "Antigravity",
                    "display_value": "Claude 剩 18%",
                }],
            },
        })
        assert "1 待处理" in win.tray.toolTip()

        win.toggle_tray_popover()
        app.processEvents()
        assert win.tray_popover.isVisible()
        assert bool(win.tray_popover.windowFlags() & Qt.WindowType.Popup)
        btn_texts = {b.text() for b in win.tray_popover.findChildren(QPushButton)}
        assert btn_texts == {"打开主窗口", "连接手机", "停止监控", "退出"}

        # Clicking a row closes the popover and switches MainWindow to Status tab
        win.tabs.setCurrentIndex(2)
        QTest.mouseClick(win.tray_popover.rows[0], Qt.MouseButton.LeftButton)
        assert not win.tray_popover.isVisible()
        assert win.tabs.currentIndex() == 0

        # Segmented mode switch on DevicesPage
        assert isinstance(win.devices.mode, SoftGlassSegmentedSwitch)
        win.tabs.setCurrentIndex(2)
        win.devices.set_busy(False, True)
        switched: list[dict] = []
        win.devices.perform = lambda ep, *, body=None, on_success=None, **kw: (
            switched.append(body or {}), on_success({}) if on_success else None, True
        )[-1]
        win.devices.render_profiles({
            "active_profile_id": "lan-1",
            "profiles": [
                {"profile_id": "lan-1", "mode": "lan", "label": None},
                {"profile_id": "rem-1", "mode": "remote", "label": "relay.example.com"},
            ],
        })
        app.processEvents()
        right_seg = QPoint(int(win.devices.mode.width() * 0.75), win.devices.mode.height() // 2)
        QTest.mouseClick(win.devices.mode, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, right_seg)
        assert switched == [{"profile_id": "rem-1"}]

        # Export diagnostics -> Reveal in Finder button invokes file_actions helper
        revealed: list[str] = []
        monkeypatch.setattr("desktop_ui.pages_settings.reveal_in_file_manager", lambda p: revealed.append(p) or True)
        diag_zip = str(tmp_path / "diag.zip")
        win.settings.perform = lambda ep, *, on_success=None, **kw: (
            on_success({"redacted": True, "path": diag_zip}) if on_success else None
        ) or True
        win.settings.export()
        assert not win.settings.reveal_diag_btn.isHidden()
        win.settings.reveal_diag_btn.click()
        assert revealed == [diag_zip]

        # Kimi TOML error card displays Open Config File button and opens read-only
        opened_cfgs: list[str] = []
        monkeypatch.setattr("desktop_ui.pages_agents.open_config_file_readonly", lambda p: opened_cfgs.append(p) or True)
        kimi_cfg = str(tmp_path / "config.toml")
        win.agents.render([{
            "id": "kimi_code", "name": "Kimi Code", "status": "error",
            "installed": True, "can_enable": False, "can_repair": False, "can_disable": False,
            "detail": "Invalid TOML syntax in Kimi config.toml.",
            "config_path": kimi_cfg,
        }])
        k_card = win.agents._cards["kimi_code"]
        assert "TOML 语法错误" in k_card.error_label.text()
        assert not k_card.open_config_btn.isHidden()
        k_card.open_config_btn.click()
        assert opened_cfgs == [kimi_cfg]

        win._theme = "light"; win.update_theme(); assert win._last_tray_badge == (1, 0, False)
        win._theme = "dark"; win.update_theme(); assert win._last_tray_badge == (1, 0, True)
    finally:
        win.tray_popover.close(); win.tray.hide(); win.timer.stop(); win.close()


def test_board_mirror_multithreaded_concurrency_and_bool_bucket_guard():
    pytest.importorskip("cryptography")
    import threading
    from types import SimpleNamespace
    from desktop_runtime._status_board import BoardMirror, build_board_summary, project_quota_items

    # Guard: boolean used_pct must not be treated as numeric 1.0%
    q_items = project_quota_items({
        "sources": {
            "antigravity": {
                "quota_kind": "multi_bucket",
                "quota_state": "fresh",
                "buckets": [
                    {"bucket_id": "corrupt_bool", "bucket_label": "Bool", "used_pct": True},
                    {"bucket_id": "claude", "bucket_label": "Claude", "used_pct": 80.0},
                ],
            },
        },
    })
    ag_q = next(q for q in q_items if q["brand_id"] == "antigravity")
    assert ag_q["min_remaining_pct"] == 20.0
    assert ag_q["display_value"] == "Claude 剩 20%"

    mirror = BoardMirror()
    dummy_core = SimpleNamespace(
        selected=SimpleNamespace(mode="remote", endpoint="https://relay.example.com"),
        lan=None,
        controller=None,
        data_dir=None,
        relay_path=None,
        lan_running=False,
    )
    errors: list[BaseException] = []
    stop_flag = threading.Event()

    def _writer(worker_id: int) -> None:
        try:
            for idx in range(1, 81):
                ev = _make_v1_event(
                    idx,
                    "run.started" if idx % 3 else "approval.requested",
                    source="codex_cli",
                    run_id=f"w{worker_id}-run-{idx}",
                    observed_at=f"2026-12-08T04:{idx // 60:02d}:{idx % 60:02d}Z",
                    request_id=None if idx % 3 else f"req-{worker_id}-{idx}",
                )
                ev["producer_id"] = f"producer-{worker_id}"
                mirror.observe_batch([ev])
        except BaseException as exc:
            errors.append(exc)

    def _reader() -> None:
        try:
            while not stop_flag.is_set():
                summary = build_board_summary(dummy_core, mirror)
                assert isinstance(summary["running_count"], int)
                assert len(summary["quota_items"]) == 10
        except BaseException as exc:
            errors.append(exc)

    readers = [threading.Thread(target=_reader, daemon=True) for _ in range(3)]
    writers = [threading.Thread(target=_writer, args=(wid,), daemon=True) for wid in range(2)]
    for t in readers + writers:
        t.start()
    for w in writers:
        w.join(timeout=5.0)
    stop_flag.set()
    for r in readers:
        r.join(timeout=5.0)

    assert errors == []
    final_snap = mirror.resolve_snapshot(dummy_core)
    assert final_snap is not None
    assert len(final_snap["runs"]) == 160
