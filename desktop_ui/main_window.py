"""Soft Glass main window shell with gliding capsule nav, ToastHost, and periodic Hook health check."""
from collections import deque
import inspect
import json
import os
import sys

from PySide6.QtCore import QEvent, QTimer, Slot
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QMainWindow, QSystemTrayIcon, QVBoxLayout

from desktop_runtime.diagnostics import VERSION
from desktop_ui._agent_error_texts import format_batch_enable_outcome
from desktop_ui.brand_icons import agent_display_name
from desktop_ui.collapsible import make_stable_scroll_area
from desktop_ui.controls import RefreshSpinButton
from desktop_ui.ipc_client import CoreState, IpcClient
from desktop_ui.ipc_transport import ACTION_ERRORS, READ_ERRORS, Endpoint, format_ipc_error_text
from desktop_ui.motion import AmbientCanvasWidget, AnimatedBanner, SoftGlassTabView, ToastHost
from desktop_ui.motion_engine import motion_clock, motion_config
from desktop_ui.pages_agents import AgentsPage
from desktop_ui.pages_devices import DevicesPage
from desktop_ui.pages_settings import SettingsPage
from desktop_ui.pages_status import StatusPage
from desktop_ui.theme import apply_theme, current_palette, pulse_icon
from desktop_ui.tray_popover import build_tray_icon, format_tray_tooltip, setup_tray_for_window
from desktop_ui.widgets import AnimatedStatusPill, diagnostic_text, label, set_pill

ACTIVE_POLL_MS = 1800
BACKGROUND_POLL_MS = 10000
INITIAL_HEALTH_DELAY_MS = 20_000
PERIODIC_HEALTH_INTERVAL_MS = 600_000

__all__ = ["ACTION_ERRORS", "INITIAL_HEALTH_DELAY_MS", "MainWindow", "PERIODIC_HEALTH_INTERVAL_MS", "READ_ERRORS"]


class MainWindow(QMainWindow):
    def __init__(self, supervisor=None, client=None):
        super().__init__()
        self.supervisor = supervisor
        self.client = client if client is not None else IpcClient(self)
        self.state = CoreState("starting", 0)
        self._pending, self._notes, self._status = set(), deque(maxlen=30), {}
        self._core_error = self._recovery = None
        self._busy = self._quitting = self._hide_tip_shown = self.exit_ready = False
        self._theme, self._health_repair_count = "system", 0

        motion_config().ensure_bound()
        self.setWindowTitle("AgentMonitor"); self.setWindowIcon(pulse_icon())
        self.resize(840, 720); self.setMinimumSize(620, 540)

        root = AmbientCanvasWidget(self)
        shell = QVBoxLayout(root); shell.setContentsMargins(18, 14, 18, 14); shell.setSpacing(10)

        brand_bar = QHBoxLayout(); brand_bar.setSpacing(8)
        icon_badge = QLabel(); icon_badge.setPixmap(pulse_icon().pixmap(24, 24))
        brand_bar.addWidget(icon_badge); brand_bar.addWidget(label("AgentMonitor", style="brand"))
        brand_bar.addWidget(label(f"桌面端 · 只读 · v{VERSION}", style="chip")); brand_bar.addStretch()
        self.header_state = AnimatedStatusPill("◌ 连接中", "neutral"); brand_bar.addWidget(self.header_state)
        self.refresh_btn = RefreshSpinButton("刷新"); self.refresh_btn.clicked.connect(self.refresh); brand_bar.addWidget(self.refresh_btn); shell.addLayout(brand_bar)

        self.feedback = AnimatedBanner(tone="error", parent=root)
        shell.addWidget(self.feedback)

        self.tabs = SoftGlassTabView(self)
        self.tabs.setAccessibleName("AgentMonitor 页面")
        self.status = StatusPage(
            self.toggle_monitoring, self.recover,
            open_agents=lambda: self.tabs.setCurrentIndex(1),
            open_devices=lambda: self.tabs.setCurrentIndex(2),
            open_quota_settings=self._open_quota_settings,
            on_onboarding_collapsed_changed=lambda c: self._save_onboarding_collapsed(c),
            on_enable_all=self.enable_all_agents,
            on_dismiss_failed=self.dismiss_failed_runs,
        )
        self.agents = AgentsPage(
            self.perform, on_refresh=self._manual_refresh_agents, on_toast=self.show_toast,
            on_open_doctor=self._open_doctor_panel, on_enable_all=self.enable_all_agents,
        )
        self.devices = DevicesPage(
            self.perform, self.submit, self.refresh_phones, self._open_remote_settings,
            self._report_error, on_toast=self.show_toast,
        )
        self.settings = SettingsPage(
            self.perform, self.show_diagnostics, on_toast=self.show_toast,
            on_reopen_onboarding=self._reopen_onboarding_from_settings,
            on_doctor_repaired=lambda: self.read(Endpoint.AGENTS, self._render_agents),
        )
        self.drawer, self.diagnostics, self._diag_collapse = (self.settings.drawer, self.settings.diagnostics, self.settings.diag_collapse)

        for title, content in (("状态", self.status), ("Agent", self.agents), ("手机与连接", self.devices), ("设置", self.settings)):
            self.tabs.addTab(make_stable_scroll_area(content.widget), title)
        self.tabs.currentChanged.connect(self.refresh_page)
        shell.addWidget(self.tabs, stretch=1)

        self.setCentralWidget(root); self.toast = ToastHost(root); self._build_tray()
        self.timer = QTimer(self); self.timer.setInterval(ACTIVE_POLL_MS)
        self.timer.timeout.connect(self._on_poll_tick); self.timer.start()
        self.health_timer = QTimer(self); self.health_timer.setInterval(INITIAL_HEALTH_DELAY_MS)
        self.health_timer.timeout.connect(self._on_health_tick)
        self._update_controls()

        if supervisor is not None: supervisor.state_changed.connect(self.set_core_state); supervisor.finished.connect(self._core_finished)
        QApplication.instance().styleHints().colorSchemeChanged.connect(self.update_theme)
        self.update_theme()

    def show_toast(self, message: str, *, tone: str = "good", key: str | None = None) -> None:
        if self.isVisible() and not self._quitting: self.toast.show_toast(message, tone=tone, key=key)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "toast"): self.toast.reposition()

    def showEvent(self, event):
        super().showEvent(event)
        motion_clock().set_window_visible(self, True)
        if not self._quitting:
            self.timer.setInterval(ACTIVE_POLL_MS)
            if not self.timer.isActive(): self.timer.start()

    def hideEvent(self, event):
        motion_clock().set_window_visible(self, False)
        if not self._quitting and self.timer.isActive(): self.timer.setInterval(BACKGROUND_POLL_MS)
        super().hideEvent(event)

    def changeEvent(self, event):
        if event.type() == QEvent.Type.WindowStateChange:
            visible = self.isVisible() and not self.isMinimized()
            motion_clock().set_window_visible(self, visible)
            if not self._quitting and self.timer.isActive():
                self.timer.setInterval(ACTIVE_POLL_MS if visible else BACKGROUND_POLL_MS)
        super().changeEvent(event)

    def _on_poll_tick(self):
        if not self._busy:
            self.read(Endpoint.STATUS, self._render_status)
            if self.isVisible() and not self.isMinimized():
                self.refresh_page(self.tabs.currentIndex())

    def _on_health_tick(self):
        if self.health_timer.interval() != PERIODIC_HEALTH_INTERVAL_MS:
            self.health_timer.setInterval(PERIODIC_HEALTH_INTERVAL_MS)
        if not self._busy and not self._quitting and self.client.runtime is not None:
            self.read(Endpoint.AGENTS_HEALTH, self._render_agents_health)

    def _render_agents_health(self, data: dict):
        self.agents.render_health(data)
        items = [it for it in (data.get("items") or []) if isinstance(it, dict)]
        cnt = sum(1 for it in items if it.get("can_repair") and it.get("opted_out") is not True) if items else int(data.get("needs_repair_count") or 0)
        self._health_repair_count = cnt
        if self.agents._agents is None and cnt > 0:
            self.tabs.nav.set_badge(1, cnt, tone="warn")

    def enable_all_agents(self):
        if self._busy or self._quitting or self.client.runtime is None:
            return
        self.status.enable_all_btn.set_status("loading", "正在接入…")
        self.agents.enable_all_btn.set_status("loading", "正在接入…")

        def _ok(data: dict):
            self.status.enable_all_btn.set_status("idle"); self.agents.enable_all_btn.set_status("idle")
            if isinstance(data.get("agents"), list):
                self._render_agents({"agents": data["agents"]})
            inline_txt, toast_txt, tone = format_batch_enable_outcome(data, agent_display_name)
            self.status.show_batch_enable_feedback(inline_txt, tone=tone)
            self.show_toast(toast_txt, tone=tone)

        def _err(*_):
            self.status.enable_all_btn.set_status("idle"); self.agents.enable_all_btn.set_status("idle")

        if self.perform(Endpoint.ENABLE_ALL_AGENTS, on_success=_ok, on_error=_err) is False:
            _err()

    def _open_doctor_panel(self):
        self.reveal(); self.tabs.setCurrentIndex(3)
        scroll = self.tabs._stack.widget(3)
        if hasattr(scroll, "ensureWidgetVisible"):
            QTimer.singleShot(50, lambda: scroll.ensureWidgetVisible(self.settings.doctor.card))
        self.settings.run_doctor_now()

    def _build_tray(self):
        self._last_tray_badge = (0, 0, False)
        setup_tray_for_window(self)

    def _sync_tray_badge(self, p_cnt: int, f_cnt: int):
        key = (p_cnt, f_cnt, current_palette().dark)
        if key != self._last_tray_badge:
            self._last_tray_badge = key
            self.tray.setIcon(build_tray_icon(p_cnt, f_cnt, template=sys.platform == "darwin"))

    def toggle_tray_popover(self):
        can_toggle = self.client.runtime is not None and not self._quitting and bool(self._status) and not self._busy
        can_pair = self.client.runtime is not None and not self._quitting and not self._busy
        self.tray_popover.update_snapshot(self._status, can_toggle=can_toggle, can_pair=can_pair)
        self.tray_popover.toggle_near_tray(self.tray)

    def _open_quota_settings(self):
        self.reveal(); self.tabs.setCurrentIndex(3)
        if hasattr(self.settings, "focus_quota_section"): self.settings.focus_quota_section()

    def _save_onboarding_collapsed(self, collapsed: bool):
        if self.client.runtime is not None and not self._quitting:
            self.submit(Endpoint.SAVE_SETTINGS, lambda _: None, body={"onboarding_collapsed": bool(collapsed)})

    def _reopen_onboarding_from_settings(self):
        self.tabs.setCurrentIndex(0); self.status.reopen_onboarding()

    def _open_remote_settings(self, *, focus_viewer: bool = False):
        self.tabs.setCurrentIndex(3); self.settings.focus_remote_form(focus_viewer=focus_viewer)

    def closeEvent(self, event):
        event.ignore()
        if self.devices.dialog is not None: self.devices.dialog.reject()
        self.hide()
        offscreen = os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen" or QGuiApplication.platformName().lower() == "offscreen"
        if not self._hide_tip_shown and not offscreen and self.tray.isVisible():
            self._hide_tip_shown = True
            self.tray.showMessage(
                "AgentMonitor", "已退回状态栏后台监控，点击图标可重新打开主窗口。",
                QSystemTrayIcon.MessageIcon.Information, 4000,
            )

    def reveal(self):
        if not self._quitting:
            self.showNormal(); self.raise_(); self.activateWindow(); self.refresh()

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.reveal()
        elif reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_tray_popover() if sys.platform == "darwin" else self.reveal()
        elif reason == QSystemTrayIcon.ActivationReason.Context and sys.platform == "darwin":
            self.tray_menu.popup(
                QGuiApplication.primaryScreen().availableGeometry().topRight()
                if not self.tray.geometry().isValid() else self.tray.geometry().bottomLeft()
            )

    def show_pairing(self):
        self.reveal(); self.tabs.setCurrentIndex(2)
        if self.devices.add.isEnabled(): self.devices.open_pairing()

    def update_theme(self):
        apply_theme(QApplication.instance(), self._theme)
        self._sync_tray_badge(self._last_tray_badge[0], self._last_tray_badge[1])
        self.tabs.nav.update()
        if self.centralWidget() is not None: self.centralWidget().update()

    @Slot(object)
    def set_core_state(self, state):
        if self._quitting: return
        self.state, self.client.runtime = state, state.runtime
        self._status, self._core_error, self._recovery = {}, None, None
        if state.phase != "ready":
            self.health_timer.stop()
            text = {"starting": "正在连接", "restarting": "正在恢复连接", "error": "监控服务无法启动"}.get(state.phase, "等待连接")
            self.status.unavailable(text)
            set_pill(self.header_state, f"◌ {text}", "bad" if state.phase == "error" else "neutral")
            self.agents.render([]); self.devices.render_phones([])
            if self.devices.dialog is not None: self.devices.dialog.reject()
            self.status.show_error()
            if state.detail: self.note(state.detail)
            if state.phase == "error":
                self._recovery = self.supervisor.retry if self.supervisor else None
                self.status.show_error("监控服务反复退出。请前往设置查看诊断信息，10 分钟后可以手动重试。", "重试")
        else:
            self.health_timer.start(INITIAL_HEALTH_DELAY_MS)
            self.refresh()
            self.read(Endpoint.PROFILES, self._render_profiles)
            self.read(Endpoint.SETTINGS, self._render_settings)
        self.note(f"core: {state.phase} | restarts: {state.restarts}")
        self._update_controls()

    def submit(self, endpoint, callback, body=None, **target):
        runtime = self.client.runtime
        def receive(result):
            if not self._quitting and runtime == self.client.runtime: callback(result)
        self.client.submit(endpoint, receive, body, **target)

    def read(self, endpoint, callback):
        if not self.client.runtime or endpoint in self._pending or self._quitting: return
        self._pending.add(endpoint)
        runtime = self.client.runtime
        def finished(result):
            self._pending.discard(endpoint)
            if runtime != self.client.runtime or self._quitting: return
            if result.error:
                if endpoint == Endpoint.STATUS:
                    self._status = {}; self.status.unavailable("无法确认监控状态")
                    set_pill(self.header_state, "⚠ 连接异常", "bad"); self._update_controls()
                if endpoint != Endpoint.AGENTS_HEALTH:
                    self._report_error(endpoint, result.error)
            else:
                callback(result.data)
        self.client.submit(endpoint, finished)

    def refresh(self):
        if not self._busy:
            self.read(Endpoint.STATUS, self._render_status)
            self.refresh_page(self.tabs.currentIndex())

    def refresh_page(self, index):
        if self._busy: return
        if index == 1: self.read(Endpoint.AGENTS, self._render_agents)
        if index == 2:
            self.refresh_phones(); self.read(Endpoint.PROFILES, self._render_profiles)
            self.read(Endpoint.INTERFACES, self._render_interfaces)
        if index == 3:
            self.read(Endpoint.PROFILES, self._render_profiles)
            if not self.settings.loaded: self.read(Endpoint.SETTINGS, self._render_settings)

    def refresh_phones(self): self.read(Endpoint.PHONES, self._render_phones)

    def _render_profiles(self, data):
        self.devices.render_profiles(data); self.settings.render_profiles(data)

    def _render_phones(self, data):
        self.devices.render_phones(data.get("phones", []))
        self.devices.update_offer(data.get("active_offer"))

    def _manual_refresh_agents(self):
        def _done(data):
            self._render_agents(data)
            agents = data.get("agents", [])
            attn = sum(1 for a in agents if a.get("status") in ("error", "awaiting_trust"))
            self.show_toast(f"已完成检查，{attn} 项待处理" if attn else "已完成全部 Agent 检查", tone="warn" if attn else "good")
        self.read(Endpoint.AGENTS, _done)

    def _render_agents(self, data):
        agents = data.get("agents", [])
        self.agents.render(agents)
        attention = sum(1 for a in agents if a.get("status") in ("error", "awaiting_trust") and a.get("opted_out") is not True)
        has_err = any(a.get("status") == "error" and a.get("opted_out") is not True for a in agents)
        self.tabs.nav.set_badge(1, attention, tone="bad" if has_err else "warn")
        self._note_data("Agent", [{key: item[key] for key in ("name", "detail", "config_path", "guidance") if item.get(key)} for item in agents])

    def _render_interfaces(self, data):
        self.devices.render_network(data)
        if data.get("diagnostics"): self._note_data("网卡", data["diagnostics"])

    def _render_settings(self, data):
        self.settings.render(data)
        if "onboarding_collapsed" in data:
            self.status.set_onboarding_collapsed_setting(data.get("onboarding_collapsed") is True)
        theme = data.get("theme", "system")
        if self._theme != theme:
            self._theme = theme; self.update_theme()

    def _render_status(self, data):
        self._status = data
        self.status.render(data); self.devices.render_status(data)
        monitoring = data.get("monitoring") is True
        board = data.get("board_summary") if isinstance(data.get("board_summary"), dict) else {}
        p_cnt, f_cnt, r_cnt = int(board.get("pending_count") or 0), int(board.get("failed_count") or 0), int(board.get("running_count") or 0)
        if self.agents._agents is None and (rep_ids := board.get("repairable_agents")):
            self.tabs.nav.set_badge(1, len(rep_ids), tone="warn")
        self.tray.setToolTip(format_tray_tooltip(monitoring, p_cnt, f_cnt, r_cnt))
        self._sync_tray_badge(p_cnt, f_cnt)
        if self.tray_popover.isVisible():
            self.tray_popover.update_snapshot(data, can_toggle=not self._busy, can_pair=not self._busy)
        set_pill(self.header_state, "● 监控中" if monitoring else "○ 已停止", "running" if monitoring else "neutral")
        self._note_data("当前连接", {key: data[key] for key in ("core_pid", "version", "lan_running", "lan_host", "lan_port", "mdns_active") if key in data})
        error = data.get("last_error")
        if error != self._core_error:
            self._core_error = error
            if error:
                self._note_data("监控服务", error)
                if monitoring:
                    self.status.show_error("监控服务报告连接问题。", "重启监控")
                    self._recovery = lambda: self.perform(Endpoint.STOP, on_success=lambda _: self.perform(Endpoint.START))
                else:
                    self.status.show_error("监控服务报告连接问题。请检查当前连接设置。", "查看连接设置")
                    self._recovery = lambda: self.tabs.setCurrentIndex(2)
            else:
                self.status.show_error()
        if self._recovery == self.refresh and not error:
            self.status.show_error(); self._recovery = None
        self._update_controls()

    def _update_controls(self):
        ready = self.client.runtime is not None and not self._quitting
        self.agents.set_busy(self._busy, ready)
        self.devices.set_busy(self._busy, ready)
        self.settings.set_busy(self._busy, ready)
        self.refresh_btn.setEnabled(ready and not self._busy)
        self.status.enable_all_btn.setEnabled(ready and not self._busy)
        self.status.attention_section.dismiss_failed_btn.setEnabled(ready and not self._busy)
        can_toggle = ready and bool(self._status) and not self._busy
        self.status.toggle.setEnabled(can_toggle)
        self.status.step_monitor_btn.setEnabled(can_toggle and not self._status.get("monitoring"))
        self.tray_toggle.setEnabled(can_toggle)
        self.tray_toggle.setText("停止监控" if self._status.get("monitoring") else "开启监控")
        self.tray_pair.setEnabled(ready and not self._busy)

    def toggle_monitoring(self):
        if self.status.toggle.isEnabled():
            stopping = self._status.get("monitoring") is True
            self.status.toggle.set_status("loading", "正在停止…" if stopping else "正在开启…")
            self.perform(Endpoint.STOP if stopping else Endpoint.START)

    def recover(self):
        if self._recovery is not None: self._recovery()

    def _report_error(self, endpoint, error):
        text = format_ipc_error_text(endpoint, error)
        self.feedback.set_tone("error")
        self.feedback.setText(f"⚠ {text.rstrip('。')}。可在「设置 → 诊断信息」中查看详情。")
        self.feedback.set_shown(True)
        self._note_data("本地请求", vars(error))
        if endpoint == Endpoint.STATUS:
            self._recovery = self.refresh; self.status.show_error(text, "重试")

    def perform(self, endpoint, on_success=None, body=None, on_error=None, **target):
        if self._busy or self._quitting or self.client.runtime is None: return False
        self.feedback.set_shown(False); self._busy = True; self._update_controls()
        runtime = self.client.runtime

        def finished(result):
            self._busy = False
            if endpoint in {Endpoint.START, Endpoint.STOP}:
                self.status.toggle.set_status("idle")
                if result.data and "monitoring" in result.data:
                    self._status["monitoring"] = result.data["monitoring"]
                    self.status.render(self._status); self.devices.render_status(self._status)
            self._update_controls()
            if self._quitting or runtime != self.client.runtime: return
            if result.error:
                self._report_error(endpoint, result.error)
                if on_error:
                    on_error(result.error) if len(inspect.signature(on_error).parameters) > 0 else on_error()
            else:
                if endpoint == Endpoint.CLEANUP: self._note_data("维护", result.data)
                if on_success: on_success(result.data)
            if endpoint in {Endpoint.SAVE_SETTINGS, Endpoint.CLEANUP, Endpoint.ENABLE_ALL_AGENTS}:
                self.read(Endpoint.SETTINGS, self._render_settings)
            if endpoint in {Endpoint.REMOTE, Endpoint.PROFILE_DELETE, Endpoint.PROFILE_SWITCH}:
                self.read(Endpoint.PROFILES, self._render_profiles)
            if endpoint == Endpoint.PAIR_START: self.refresh_phones()
            self.refresh()

        self.client.submit(endpoint, finished, body, **target)
        return True

    def dismiss_failed_runs(self, run_ids=None):
        if self._busy or self._quitting or self.client.runtime is None:
            return False
        self.feedback.set_shown(False); self._busy = True; self._update_controls()
        runtime = self.client.runtime

        def finished(result):
            self._busy = False; self._update_controls()
            if self._quitting or runtime != self.client.runtime: return
            if result.error:
                self._report_error(Endpoint.DISMISS_FAILED, result.error)
                return
            board = result.data.get("board") if isinstance(result.data, dict) else None
            if isinstance(board, dict):
                self._status = {**self._status, "board_summary": board}; self._render_status(self._status)
                self.show_toast("已清除失败记录")
            self.refresh()

        self.client.dismiss_failed(run_ids=run_ids, callback=finished)
        return True

    def show_diagnostics(self, visible):
        self.drawer.setChecked(visible)
        if visible: self.diagnostics.setPlainText("\n".join(self._notes))
        self._diag_collapse.set_expanded(visible)

    def note(self, text):
        text = diagnostic_text(text)
        if self._notes and self._notes[-1] == text: return
        self._notes.append(text)
        if self.drawer.isChecked(): self.diagnostics.setPlainText("\n".join(self._notes))

    def _note_data(self, title, data):
        line = f"{title} · {json.dumps(data, ensure_ascii=False)}"
        if diagnostic_text(line) not in self._notes: self.note(line)

    def quit_application(self):
        if self._quitting: return
        self._begin_exit()
        self.client.drained.connect(self._finish_exit if self.supervisor is None else self.supervisor.shutdown); self.client.drain()

    def _begin_exit(self):
        if self.devices.dialog is not None: self.devices.dialog.reject()
        self._quitting = True; self.timer.stop(); self.health_timer.stop()
        motion_clock().set_window_visible(self, False); self._update_controls()
        self.feedback.set_tone("info"); self.feedback.setText("正在退出 AgentMonitor…"); self.feedback.set_shown(True)

    @Slot()
    def _core_finished(self):
        if self._quitting: self._finish_exit()
        else: self._begin_exit(); self.client.drained.connect(self._finish_exit); self.client.drain()

    @Slot()
    def _finish_exit(self):
        try: self.tray_popover.close()
        except (AttributeError, RuntimeError): pass
        self.tray.hide(); self.exit_ready = True; QApplication.instance().quit()
