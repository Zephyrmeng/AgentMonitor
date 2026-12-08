"""v1.2 Desktop Qt UI tests: auto-onboarding, AI prompt redaction, Doctor/Probe, Tailscale, and 620px layout."""
from __future__ import annotations

import os
from typing import Any

import pytest


def _require_qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_ai_prompt_builders_strict_zero_secret_and_path_redaction():
    from desktop_ui._agent_ai_prompt import (
        agent_ai_button_label,
        build_agent_ai_prompt,
        build_doctor_ai_prompt,
    )

    assert agent_ai_button_label({"status": "error", "installed": True}) == "复制给 AI 修复"
    assert agent_ai_button_label({"status": "not_enabled", "installed": True}, has_latched_error=True) == "复制给 AI 修复"
    assert agent_ai_button_label({"status": "awaiting_trust", "installed": True}) == "复制给 AI 协助"
    assert agent_ai_button_label({"status": "not_enabled", "installed": True}) == "复制给 AI 协助"
    assert agent_ai_button_label({
        "status": "connected_idle",
        "installed": True,
        "optional_command": "dsh plugin --profile web add @deepseek-ai/dsh-hooks-claude-code@0.2.2-rc.5",
    }) == "复制给 AI 协助"
    assert agent_ai_button_label({"status": "connected_idle", "installed": True}) == ""
    assert agent_ai_button_label({"status": "not_installed", "installed": False}) == ""

    raw_secrets = (
        "Bearer amc_SUPERSECRETWRITER999",
        "amv_VIEWERSECRET888",
        "sk-proj-1234567890abcdefghij",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhbGljZSJ9.sig12345",
        "/Users/alice_private",
        r"C:\Users\bob_secret",
    )
    dirty_agent = {
        "id": "codex",
        "name": "Codex CLI / Desktop",
        "status": "error",
        "installed": True,
        "detail": (
            f"Auth failed with {raw_secrets[0]} and {raw_secrets[1]} key={raw_secrets[2]} "
            f"jwt={raw_secrets[3]} at /Users/alice_private/.codex/hooks.json"
        ),
        "config_path": r"C:\Users\bob_secret\.codex\hooks.json",
        "guidance": "Check /Users/alice_private/.codex/config.toml",
        "bearer": "ipc_secret_bearer_should_never_be_read",
        "write_token": "amc_HIDDEN_FIELD_TOKEN",
    }
    dirty_doctor = {
        "overall_status": "FAIL",
        "counts": {"pass": 5, "warn": 1, "fail": 1},
        "checks": [
            {
                "id": "codex_hooks_status",
                "group": "Hooks",
                "status": "FAIL",
                "category": "codex_hooks_untrusted",
                "title": "Codex Trust",
                "detail": "Path /Users/alice_private/.codex/hooks.json token=sk-proj-1234567890abcdefghij",
                "fix_hint": r"Inspect C:\Users\bob_secret\.codex\config.toml with Bearer amc_SUPERSECRETWRITER999",
                "agent_id": "codex",
            },
        ],
    }

    p_agent = build_agent_ai_prompt(dirty_agent, doctor_report=dirty_doctor, platform="darwin")
    p_doc = build_doctor_ai_prompt(dirty_doctor, platform="win32")

    for text in (p_agent, p_doc):
        for secret in (
            "amc_SUPERSECRETWRITER999",
            "amv_VIEWERSECRET888",
            "sk-proj-1234567890abcdefghij",
            "eyJhbGciOiJIUzI1NiJ9",
            "alice_private",
            "bob_secret",
            "ipc_secret_bearer_should_never_be_read",
            "amc_HIDDEN_FIELD_TOKEN",
        ):
            assert secret not in text, f"Leaked sensitive fragment {secret!r} in prompt:\n{text}"
        assert "agent-monitor-hook doctor --json" in text
        assert "agent-monitor-hook setup inspect" in text
        assert "managed-hooks.json" in text
    assert "agent-monitor-hook setup repair codex" in p_agent


def test_onboarding_batch_enable_all_and_periodic_health_timer():
    app = _require_qt()
    from desktop_ui.ipc_client import CoreState
    from desktop_ui.ipc_transport import Endpoint, IpcResult, Runtime
    from desktop_ui.main_window import INITIAL_HEALTH_DELAY_MS, PERIODIC_HEALTH_INTERVAL_MS, MainWindow

    calls: list[tuple[Endpoint, Any, str, str]] = []

    class FakeClient:
        def __init__(self):
            self.runtime: Runtime | None = None

        def submit(self, endpoint: Endpoint, callback, body=None, *, item: str = "", action: str = ""):
            calls.append((endpoint, body, item, action))
            if endpoint == Endpoint.ENABLE_ALL_AGENTS:
                callback(IpcResult(data={
                    "enabled": ["claude", "deepseek_harness"],
                    "skipped": [{"id": "codex", "reason": "opted_out"}],
                    "errors": [{"id": "kimi_code", "detail": "Invalid TOML syntax in Kimi config.toml."}],
                    "defer_hints": {
                        "claude": "检测到 Claude Code 当前存在运行中会话，新接入配置将在下次空闲或新建会话后生效。",
                    },
                    "initial_onboarding_done": True,
                    "agents": [
                        {"id": "claude", "name": "Claude Code", "installed": True, "status": "connected_idle",
                         "can_enable": False, "can_repair": False, "can_disable": True, "opted_out": False},
                        {"id": "deepseek_harness", "name": "DeepSeek Harness", "installed": True,
                         "status": "connected_idle", "can_enable": False, "can_repair": False,
                         "can_disable": True, "opted_out": False},
                        {"id": "kimi_code", "name": "Kimi Code", "installed": True, "status": "error",
                         "detail": "Invalid TOML syntax in Kimi config.toml.", "can_enable": False,
                         "can_repair": False, "can_disable": False, "opted_out": False},
                    ],
                }))
            elif endpoint == Endpoint.AGENTS_HEALTH:
                callback(IpcResult(data={
                    "checked_count": 3,
                    "needs_repair_count": 1,
                    "needs_repair_agents": ["claude"],
                    "items": [
                        {"id": "claude", "name": "Claude Code", "installed": True, "status": "error",
                         "health_state": "outdated", "opted_out": False, "can_repair": True, "detail": "missing"},
                        {"id": "codex", "name": "Codex", "installed": True, "status": "error",
                         "health_state": "outdated", "opted_out": True, "can_repair": True, "detail": "opted out"},
                    ],
                }))
            elif endpoint == Endpoint.DOCTOR:
                callback(IpcResult(data={
                    "overall_status": "PASS", "counts": {"pass": 4, "warn": 0, "fail": 0},
                    "groups": {"Core": [], "Network": [], "Agents": [], "Hooks": []}, "checks": [],
                }))
            else:
                callback(IpcResult(data={}))

        def drain(self):
            pass

    fake_client = FakeClient()
    win = MainWindow(client=fake_client)
    win.timer.stop()
    try:
        win.show()
        rt = Runtime(port=18765, bearer="tok_123", pid=999, launch_id="lid")
        win.set_core_state(CoreState("ready", 0, runtime=rt))
        win.timer.stop()
        assert win.health_timer.isActive() is True
        assert win.health_timer.interval() == INITIAL_HEALTH_DELAY_MS

        # Render initial status with auto-discovered enableable & repairable agents
        win._render_status({
            "monitoring": False,
            "mode": "lan",
            "agents_connected": [],
            "paired_phone_count": 0,
            "board_summary": {
                "initial_onboarding_done": False,
                "installed_agents": ["claude", "deepseek_harness", "kimi_code"],
                "enableable_agents": ["claude", "deepseek_harness"],
                "repairable_agents": ["kimi_code"],
            },
        })
        app.processEvents()
        assert "已自动发现 2 个本机 Agent" in win.status.discover_title_lbl.text()
        assert not win.status.enable_all_btn.isHidden()
        assert not win.status.discover_repair_btn.isHidden()
        assert "前往修复 (1)" == win.status.discover_repair_btn.text()

        # Click primary "一键全部接入" button on StatusPage
        win.status.enable_all_btn.click()
        app.processEvents()
        assert any(ep == Endpoint.ENABLE_ALL_AGENTS for ep, *_ in calls)
        fb_text = win.status.discover_feedback_lbl.text()
        assert "已一键接入 2 个应用" in fb_text
        assert "Claude Code" in fb_text and "新接入配置将在下次空闲或新建会话后生效" in fb_text
        assert "Kimi Code" in fb_text

        # Periodic health tick transitions from 20s initial delay to 10min interval & respects opted_out
        win._on_health_tick()
        app.processEvents()
        assert win.health_timer.interval() == PERIODIC_HEALTH_INTERVAL_MS
        assert "Claude Code" in win.agents.health_banner.text()
        assert "Codex" not in win.agents.health_banner.text()

        # AgentsPage "端到端体检" button jumps to Settings tab and triggers Doctor run
        calls.clear()
        win.tabs.setCurrentIndex(1)
        win.agents.doctor_btn.click()
        app.processEvents()
        assert win.tabs.currentIndex() == 3
        assert any(ep == Endpoint.DOCTOR for ep, *_ in calls)

        # Stopping / exiting safely stops health_timer
        win._begin_exit()
        assert win.health_timer.isActive() is False
    finally:
        win.health_timer.stop()
        win.timer.stop()
        win.tray.hide()
        win.close()


def test_doctor_panel_four_groups_probe_summary_copy_and_auto_repair():
    app = _require_qt()
    from PySide6.QtWidgets import QApplication, QLabel, QPushButton
    from desktop_ui.doctor_panel import DoctorPanel
    from desktop_ui.ipc_transport import Endpoint

    calls: list[tuple[Endpoint, Any, str, str]] = []
    toasts: list[tuple[str, str]] = []

    sample_report = {
        "schema_version": 1,
        "overall_status": "WARN",
        "counts": {"pass": 3, "warn": 1, "fail": 1},
        "collapsed_uninstalled_count": 4,
        "groups": {
            "Core": [{"id": "core_running", "group": "Core", "status": "PASS", "category": "ok",
                      "title": "Desktop Core", "detail": "DesktopCore alive.", "fix_hint": ""}],
            "Network": [{"id": "tailscale_status", "group": "Network", "status": "PASS", "category": "ts",
                         "title": "Tailscale Mesh", "detail": "Active (100.88.1.2).", "fix_hint": ""}],
            "Agents": [{"id": "agent_codex", "group": "Agents", "status": "WARN", "category": "agent_not_enabled",
                        "title": "Codex CLI", "detail": "Installed at /Users/alice/.local/bin/codex",
                        "fix_hint": "Enable hooks.", "auto_repairable": True, "agent_id": "codex"}],
            "Hooks": [{"id": "hook_err", "group": "Hooks", "status": "FAIL", "category": "drift",
                       "title": "Claude Hook Drift", "detail": "Missing PreToolUse token=amc_SECRET123",
                       "fix_hint": "Click Repair.", "auto_repairable": True, "agent_id": "claude"}],
        },
    }

    def fake_perform(ep: Endpoint, *, body=None, item="", action="", on_success=None, on_error=None):
        calls.append((ep, body, item, action))
        if ep == Endpoint.DOCTOR and on_success:
            on_success(sample_report)
        elif ep == Endpoint.DOCTOR_PROBE and on_success:
            on_success({
                "probe": {
                    "synthetic": True,
                    "status": "PASS",
                    "mode": "live",
                    "run_id": "run-doctor-synthetic-1",
                    "latency_ms": 8.4,
                    "stages": {"ingest": True, "outbox": True, "relay": True, "board": True},
                    "cleaned": True,
                    "detail": "Live synthetic loopback verified and cleaned.",
                },
                "doctor": sample_report,
            })
        elif ep == Endpoint.DIAGNOSTICS_SUMMARY and on_success:
            on_success({
                "summary": "AgentMonitor Diagnostic Summary v2\nStatus: WARN\nHome: ~\nToken: [REDACTED]",
                "redacted": True,
                "overall_status": "WARN",
            })
        elif ep == Endpoint.AGENT_ACTION and on_success:
            if item == "claude" and action == "repair":
                on_success({"id": item, "status": "error", "detail": "Hook conflict in settings.json"})
            else:
                on_success({"id": item, "status": "connected_idle"})
        return True

    panel = DoctorPanel(fake_perform, on_toast=lambda m, tone="info": toasts.append((m, tone)))
    panel.card.show()
    try:
        # 1) Run Doctor & verify 4 groups + collapsed uninstalled note + redaction
        panel.run_btn.click()
        app.processEvents()
        assert (Endpoint.DOCTOR, None, "", "") in calls
        assert "WARN · 3/5" in panel.overall_pill.text()
        assert not panel.collapsed_note.isHidden()
        assert "已折叠 4 个未安装" in panel.collapsed_note.text()
        rendered_texts = "\n".join(lbl.text() for lbl in panel.groups_wrap.findChildren(QLabel))
        for heading in ("核心服务 (Core)", "网络与多端点监听 (Network)", "Agent 发现与接入 (Agents)", "Hook 投递与冲突检测 (Hooks)"):
            assert heading in rendered_texts
        assert "alice" not in rendered_texts and "amc_SECRET123" not in rendered_texts

        # 2) Auto-repair buttons dispatch `enable` (success) and `repair` (error -> no false-positive success toast)
        toasts.clear()
        fix_btns = [b for b in panel.groups_wrap.findChildren(QPushButton) if b.text() == "修复"]
        assert len(fix_btns) == 2
        fix_btns[0].click()
        fix_btns[1].click()
        app.processEvents()
        assert (Endpoint.AGENT_ACTION, None, "codex", "enable") in calls
        assert (Endpoint.AGENT_ACTION, None, "claude", "repair") in calls
        assert any("已完成 codex 自动修复" in msg and tone == "good" for msg, tone in toasts)
        assert not any("已完成 claude 自动修复" in msg for msg, _ in toasts)
        assert any("claude 修复未完成" in msg and tone == "error" for msg, tone in toasts)

        # 3) Toggle "显示未安装项" sends verbose=True
        calls.clear()
        panel.verbose_switch.click()
        app.processEvents()
        assert (Endpoint.DOCTOR, {"verbose": True}, "", "") in calls

        # 4) Synthetic loopback probe renders stages, latency, and "已无痕清理"
        panel.probe_btn.click()
        app.processEvents()
        assert not panel.probe_tile.isHidden()
        stages_txt = panel.probe_stages_label.text()
        assert "ingest ✓ → outbox ✓ → relay ✓ → board ✓" in stages_txt
        assert "8.4 ms" in stages_txt and "已无痕清理" in stages_txt

        # 5) Copy diagnostics summary & Copy for AI
        QApplication.clipboard().clear()
        panel.copy_summary_btn.click()
        app.processEvents()
        assert "AgentMonitor Diagnostic Summary v2" in QApplication.clipboard().text()

        QApplication.clipboard().clear()
        panel.copy_ai_btn.click()
        app.processEvents()
        ai_clip = QApplication.clipboard().text()
        assert "agent-monitor-hook doctor --json" in ai_clip
        assert "alice" not in ai_clip and "amc_SECRET123" not in ai_clip
    finally:
        panel.card.close()


def test_tailscale_four_states_and_620px_narrow_window_zero_overflow():
    app = _require_qt()
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication
    from desktop_ui.main_window import MainWindow

    orig_font = app.font()
    wide_font = QFont(orig_font)
    wide_font.setStretch(115)
    app.setFont(wide_font)
    win = MainWindow()
    win.timer.stop()
    win.health_timer.stop()
    try:
        win.resize(620, 640)
        win.show()
        app.processEvents()

        # 1) Tailscale 4 states on DevicesPage
        win.devices.render_tailscale({
            "status": "ready", "installed": True, "running": True,
            "ipv4": "100.90.12.34", "magic_dns": "macbook.tail99.ts.net",
        })
        assert "Tailscale 就绪" in win.devices.tailscale_pill.text()
        assert "macbook.tail99.ts.net (100.90.12.34)" in win.devices.tailscale_label.text()
        assert "已自动写入配对码，外出开启可无缝切回" in win.devices.tailscale_label.text()

        win.devices.render_tailscale({"status": "no_magicdns", "ipv4": "100.90.12.34"})
        assert "Tailscale 已连接" in win.devices.tailscale_pill.text()
        assert "MagicDNS" in win.devices.tailscale_label.text()

        win.devices.render_tailscale({"status": "not_running", "installed": True, "running": False})
        assert "Tailscale 未启动" in win.devices.tailscale_pill.text()

        win.devices.render_tailscale({"status": "not_installed", "installed": False, "running": False})
        assert "可选 · Tailscale" in win.devices.tailscale_pill.text()

        # 2) 620px narrow window with ALL buttons simultaneously visible on error AgentCardWidget
        win.agents.render([
            {
                "id": "deepseek_harness",
                "name": "DeepSeek Harness",
                "installed": True,
                "status": "error",
                "detail": "DeepSeek Harness hook bridge '@deepseek-ai/dsh-hooks-claude-code' is not installed. Run: dsh plugin --profile web add @deepseek-ai/dsh-hooks-claude-code@0.2.2-rc.5",
                "config_path": "/tmp/.dsh/profiles/web/cordis.patch.yml",
                "can_enable": False,
                "can_repair": True,
                "can_disable": True,
            },
            {
                "id": "codex",
                "name": "Codex CLI / Desktop",
                "installed": True,
                "status": "not_enabled",
                "detail": "Agent Monitor hooks are disabled.",
                "config_path": "/tmp/.codex/hooks.json",
                "can_enable": True,
                "can_repair": False,
                "can_disable": False,
            },
        ])
        win.tabs.setCurrentIndex(1)
        app.processEvents()

        scroll = win.tabs._stack.widget(1)
        vp_w = scroll.viewport().width()
        dsh_card = win.agents._cards["deepseek_harness"]
        codex_card = win.agents._cards["codex"]

        assert dsh_card.ai_assist_btn.isVisible() and dsh_card.ai_assist_btn.text() == "复制给 AI 修复"
        assert dsh_card.open_config_btn.isVisible()
        assert dsh_card.fix_cmd_wrap.isVisible()
        assert codex_card.ai_assist_btn.isVisible() and codex_card.ai_assist_btn.text() == "复制给 AI 协助"
        assert win.agents.enable_all_btn.isVisible()
        assert win.agents.doctor_btn.isVisible()

        for card_w in (dsh_card, codex_card):
            assert card_w.minimumSizeHint().width() <= vp_w
            assert card_w.width() <= vp_w
            for btn in (*card_w.action_buttons.values(), card_w.open_config_btn, card_w.ai_assist_btn):
                if btn.isVisible():
                    top_left = btn.mapTo(card_w, btn.rect().topLeft())
                    assert top_left.x() >= 0
                    assert top_left.x() + btn.width() <= card_w.width()

        # Clicking "复制给 AI 修复" writes redacted prompt to clipboard
        QApplication.clipboard().clear()
        dsh_card.ai_assist_btn.click()
        app.processEvents()
        assert "DeepSeek Harness" in QApplication.clipboard().text()
        assert "agent-monitor-hook setup repair deepseek_harness" in QApplication.clipboard().text()
    finally:
        app.setFont(orig_font)
        win.tray.hide()
        win.close()


def test_ipc_transport_v12_endpoints_and_verbose_query_params():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import json
    import threading
    from desktop_ui.ipc_transport import Endpoint, Runtime, request

    seen: list[tuple[str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(("GET", self.path, self.headers.get("Authorization", "")))
            body = json.dumps({"ok": True, "path": self.path}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            seen.append(("POST", self.path, self.headers.get("Authorization", "")))
            body = json.dumps({"ok": True, "path": self.path}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        rt = Runtime(port=srv.server_port, bearer="tok_v12", pid=1234, launch_id="l1")
        assert request(rt, Endpoint.DOCTOR, {"verbose": True}).data == {"ok": True, "path": "/ipc/v1/doctor?verbose=true"}
        assert request(rt, Endpoint.DOCTOR_PROBE).data == {"ok": True, "path": "/ipc/v1/doctor/probe"}
        assert request(rt, Endpoint.ENABLE_ALL_AGENTS).data == {"ok": True, "path": "/ipc/v1/agents/enable-all"}
        assert request(rt, Endpoint.AGENTS_HEALTH).data == {"ok": True, "path": "/ipc/v1/agents/health"}
        assert request(rt, Endpoint.DIAGNOSTICS_SUMMARY).data == {"ok": True, "path": "/ipc/v1/diagnostics/summary"}
        assert all(auth == "Bearer tok_v12" for _, _, auth in seen)
    finally:
        srv.shutdown()
        srv.server_close()
