"""Regression tests for AgentsPage action feedback, guidance alignment, and zero-jitter disclosure."""
from __future__ import annotations

import os

import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QScrollArea

from desktop_ui.app import DesktopApplication
from desktop_ui.ipc_transport import Endpoint, IpcError
from desktop_ui.main_window import MainWindow
from desktop_ui.motion_engine import motion_clock, motion_config
from desktop_ui.pages_agents import AgentsPage


@pytest.fixture(scope="module")
def app():
    existing = QApplication.instance()
    instance = existing if existing is not None else DesktopApplication([])
    instance.setQuitOnLastWindowClosed(False)
    return instance


@pytest.fixture
def manual_clock(monkeypatch):
    clock = motion_clock()
    monkeypatch.setenv("AGENT_MONITOR_REDUCE_MOTION", "0")
    motion_config().set_reduced_motion(False)
    motion_config().set_tempo(1.0)
    clock.set_manual_mode(True)
    try:
        yield clock
    finally:
        motion_config().set_tempo(None)
        motion_config().set_reduced_motion(None)
        clock.set_manual_mode(False)


def test_error_guidance_matches_visible_buttons_and_translates_ownership_errors(app):
    page = AgentsPage(lambda *a, **kw: None)
    page.widget.resize(780, 640)
    page.widget.show()
    try:
        page.render([
            {
                "id": "codex", "name": "Codex CLI / Desktop", "status": "error", "installed": True,
                "can_enable": False, "can_repair": True, "can_disable": True,
                "detail": "Hook ownership metadata is corrupt. Restore the ownership backup.",
                "config_path": "/tmp/mock/.codex/hooks.json",
            },
            {
                "id": "claude", "name": "Claude Code", "status": "error", "installed": True,
                "can_enable": False, "can_repair": False, "can_disable": True,
                "detail": "A managed hook was edited, moved, or duplicated. Restore it before retrying.",
                "config_path": "/tmp/mock/.claude/settings.json",
            },
            {
                "id": "qwen_code", "name": "Qwen Code", "status": "error", "installed": True,
                "can_enable": False, "can_repair": False, "can_disable": False,
                "detail": "Qwen Code settings disable user hooks (disableAllHooks=true).",
                "config_path": "/tmp/mock/.qwen/settings.json",
            },
        ])
        QApplication.processEvents()

        codex_card = page._cards["codex"]
        assert codex_card.action_buttons["repair"].isVisible() is True
        assert codex_card.action_buttons["repair"].property("primary") is True
        assert codex_card.action_buttons["disable"].isVisible() is True
        assert "修复" in codex_card.guidance_label.text()
        assert "Hook 所有权记录已损坏" in codex_card.error_label.text()

        # When can_repair is False, Repair button is hidden AND guidance must NOT tell user to click Repair!
        claude_card = page._cards["claude"]
        assert claude_card.action_buttons["repair"].isVisible() is False
        assert claude_card.action_buttons["disable"].isVisible() is True
        assert "修复" not in claude_card.guidance_label.text()
        assert "检查接入" in claude_card.guidance_label.text() and "撤销接入" in claude_card.guidance_label.text()
        assert "外部修改" in claude_card.error_label.text()

        qwen_card = page._cards["qwen_code"]
        assert qwen_card.action_buttons["repair"].isVisible() is False
        assert qwen_card.action_buttons["disable"].isVisible() is False
        assert "修复" not in qwen_card.guidance_label.text()
        assert "撤销接入" not in qwen_card.guidance_label.text()
    finally:
        page.widget.close()
        page.widget.deleteLater()


def test_agent_action_buttons_show_loading_inline_feedback_and_toasts_even_when_unchanged(app, manual_clock):
    pending_calls: list[dict] = []
    toasts: list[tuple[str, str]] = []

    def fake_perform(endpoint, on_success=None, body=None, on_error=None, **target):
        pending_calls.append({
            "endpoint": endpoint, "on_success": on_success, "on_error": on_error, "target": target,
        })
        return True

    page = AgentsPage(fake_perform, on_toast=lambda msg, tone="good": toasts.append((msg, tone)))
    page.widget.resize(780, 640)
    page.widget.show()
    try:
        codex_awaiting = {
            "id": "codex", "name": "Codex CLI / Desktop", "status": "awaiting_trust", "installed": True,
            "can_enable": False, "can_repair": False, "can_disable": True,
        }
        page.render([codex_awaiting])
        card = page._cards["codex"]
        check_btn = card.action_buttons["check"]

        # 1) Clicking "检查接入" immediately enters loading state with visible inline feedback
        check_btn.click()
        assert len(pending_calls) == 1
        assert pending_calls[-1]["endpoint"] == Endpoint.AGENT_ACTION
        assert pending_calls[-1]["target"] == {"item": "codex", "action": "check"}
        assert check_btn.status == "loading" and check_btn.text() == "检查中…"
        assert card.action_feedback.isVisible() and "检查中" in card.action_feedback.text()

        # 2) Even if backend returns identical awaiting_trust state, user gets explicit toast + inline feedback!
        pending_calls.pop()["on_success"](dict(codex_awaiting))
        assert check_btn.status == "idle" and check_btn.text() == "检查接入"
        assert card.action_feedback.isVisible() and "等待信任确认" in card.action_feedback.text()
        assert toasts[-1] == ("Codex CLI / Desktop 仍在等待信任确认", "warn")

        # 3) Repair transition from error -> connected_idle updates card, counts, button check-pop & toast
        page.render([{
            "id": "codex", "name": "Codex CLI / Desktop", "status": "error", "installed": True,
            "can_enable": False, "can_repair": True, "can_disable": True,
            "detail": "Managed hooks need an update for this version.",
        }])
        card.action_buttons["repair"].click()
        assert card.action_buttons["repair"].status == "loading"
        pending_calls.pop()["on_success"]({
            "id": "codex", "name": "Codex CLI / Desktop", "status": "connected_idle", "installed": True,
            "can_enable": False, "can_repair": False, "can_disable": True,
        })
        assert card._agent["status"] == "connected_idle"
        assert not card.action_buttons["repair"].isVisible()
        assert card.action_buttons["repair"].status == "idle"
        assert "已修复接入配置" in card.action_feedback.text()
        assert toasts[-1] == ("已修复 Codex CLI / Desktop 接入配置", "good")

        # 4) IPC failure resets loading button cleanly
        check_btn.click()
        assert check_btn.status == "loading"
        pending_calls.pop()["on_error"](IpcError("ipc_fail", "failed", "retry", True))
        assert check_btn.status == "idle" and check_btn.text() == "检查接入"
        assert "请求未完成" in card.action_feedback.text()
    finally:
        page.widget.close()
        page.widget.deleteLater()


def test_uninstalled_agents_expand_and_collapse_with_zero_layout_or_scrollbar_jitter(app, manual_clock):
    win = MainWindow()
    win.resize(840, 720)
    win.show()
    try:
        win.tabs.setCurrentIndex(1)
        manual_clock.advance(500.0)
        QApplication.processEvents()

        scroll: QScrollArea = win.tabs._stack.widget(1)
        vbar = scroll.verticalScrollBar()

        # Part A: Crossing non-scrollable -> scrollable threshold keeps viewport width strictly constant
        one_installed = [
            {"id": "antigravity", "name": "Antigravity", "status": "connected_active", "installed": True,
             "can_enable": False, "can_repair": False, "can_disable": True},
        ]
        four_uninstalled = [
            {"id": bid, "name": bid, "status": "not_installed", "installed": False,
             "can_enable": False, "can_repair": False, "can_disable": False}
            for bid in ("claude", "zcode", "qwen_code", "qoder")
        ]
        win.resize(840, 820)
        win.agents.render(one_installed + four_uninstalled)
        QApplication.processEvents()
        assert vbar.maximum() == 0 and vbar.property("scrollable") is False
        vp_w_initial = scroll.viewport().width()

        win.agents.uninstalled_header.click()
        widths_seen = set()
        for _ in range(26):
            QApplication.processEvents()
            widths_seen.add(scroll.viewport().width())
            manual_clock.advance(16.0)
        assert widths_seen == {vp_w_initial}
        assert vbar.maximum() > 0 and vbar.property("scrollable") is True

        win.agents.uninstalled_header.click()
        for _ in range(26):
            QApplication.processEvents()
            widths_seen.add(scroll.viewport().width())
            manual_clock.advance(16.0)
        assert widths_seen == {vp_w_initial}
        assert vbar.maximum() == 0 and vbar.property("scrollable") is False

        # Part B: Scrolled to bottom with 4 installed + 4 uninstalled -> zero header jump & zero card squash!
        win.resize(840, 720)
        four_installed = [
            {"id": "antigravity", "name": "Antigravity", "status": "connected_active", "installed": True,
             "can_enable": False, "can_repair": False, "can_disable": True},
            {"id": "codex", "name": "Codex CLI / Desktop", "status": "error", "installed": True,
             "can_enable": False, "can_repair": True, "can_disable": True,
             "detail": "Managed hooks need an update for this version.", "config_path": "/tmp/mock/hooks.json"},
            {"id": "workbuddy", "name": "WorkBuddy", "status": "not_enabled", "installed": True,
             "can_enable": True, "can_repair": False, "can_disable": False},
            {"id": "kimi_code", "name": "Kimi Code", "status": "not_enabled", "installed": True,
             "can_enable": True, "can_repair": False, "can_disable": False},
        ]
        win.agents.render(four_installed + four_uninstalled)
        manual_clock.advance(500.0)
        QApplication.processEvents()
        vbar.setValue(vbar.maximum())
        QApplication.processEvents()

        ag_geo_before = win.agents._cards["antigravity"].geometry()
        hdr_y_before = win.agents.uninstalled_header.y()
        hdr_vp_y_before = hdr_y_before - vbar.value()

        win.agents.uninstalled_header.click()
        expand_heights = []
        claude_heights = set()
        for _ in range(26):
            QApplication.processEvents()
            assert win.agents._cards["antigravity"].geometry() == ag_geo_before
            assert win.agents.uninstalled_header.y() == hdr_y_before
            assert win.agents.uninstalled_header.y() - vbar.value() == hdr_vp_y_before
            expand_heights.append(win.agents.uninstalled_collapse.height())
            claude_heights.add(win.agents._cards["claude"].height())
            manual_clock.advance(16.0)

        # Monotonic non-decreasing height during expand, inner card never squashed
        assert expand_heights == sorted(expand_heights)
        assert expand_heights[0] == 0 and expand_heights[-1] > 400
        assert len(claude_heights) == 1 and next(iter(claude_heights)) >= 120

        win.agents.uninstalled_header.click()
        collapse_heights = []
        for _ in range(26):
            QApplication.processEvents()
            assert win.agents._cards["antigravity"].geometry() == ag_geo_before
            assert win.agents.uninstalled_header.y() == hdr_y_before
            collapse_heights.append(win.agents.uninstalled_collapse.height())
            manual_clock.advance(16.0)
        assert collapse_heights == sorted(collapse_heights, reverse=True)
        assert collapse_heights[-1] == 0

        # Part C: Long Chinese error feedback + 3 visible buttons never overflow viewport width (even at min 620w)
        long_conflict = (
            "An active manual 'agent_monitor' hook group exists in hooks.json and would duplicate events "
            "with 'agent_monitor_desktop'. Remove the manual group before enabling desktop hooks."
        )
        win.agents.render([
            {"id": "codex", "name": "Codex CLI / Desktop", "status": "error", "installed": True,
             "can_enable": False, "can_repair": True, "can_disable": True,
             "detail": long_conflict, "config_path": "/tmp/mock/.codex/hooks.json"},
        ])
        QApplication.processEvents()
        codex_card = win.agents._cards["codex"]
        codex_card.show_action_feedback(
            "⚠ 修复未完成：hooks.json 中已存在手动 agent_monitor 组，启用桌面托管会重复上报，请先移除手动组",
            tone="error", auto_hide=False,
        )
        for test_w in (840, 620):
            win.resize(test_w, 720)
            QApplication.processEvents()
            vp_w = scroll.viewport().width()
            assert codex_card.minimumSizeHint().width() <= vp_w
            assert codex_card.width() <= vp_w
        assert "重复上报" in codex_card.action_feedback.text()
        assert codex_card.action_feedback.toolTip() != ""
    finally:
        win.quit_application()
        win.deleteLater()
        QApplication.processEvents()
