"""Control-plane orchestration and batch helpers extracted from MainWindow (v1.3.0 Wave 3)."""
from PySide6.QtCore import Qt, QTimer

from desktop_runtime.diagnostics import VERSION
from desktop_ui._agent_error_texts import format_batch_enable_outcome
from desktop_ui.brand_icons import agent_display_name
from desktop_ui.control_audit_dialog import ControlAuditDialog
from desktop_ui.ipc_transport import Endpoint

DEFAULT_STATE = {
    "control_enabled": False,
    "has_controllable_phone": False,
    "online_controllable_clients": 0,
    "pending_actions": [],
    "in_resume_grace": False,
}


def enable_all_agents(window) -> None:
    """Batch-enable every installed agent with dual-page loading states and outcome toast."""
    if window._busy or window._quitting or window.client.runtime is None:
        return
    window.status.enable_all_btn.set_status("loading", "正在接入…")
    window.agents.enable_all_btn.set_status("loading", "正在接入…")

    def _ok(data: dict):
        window.status.enable_all_btn.set_status("idle"); window.agents.enable_all_btn.set_status("idle")
        if isinstance(data.get("agents"), list):
            window._render_agents({"agents": data["agents"]})
        inline_txt, toast_txt, tone = format_batch_enable_outcome(data, agent_display_name)
        window.status.show_batch_enable_feedback(inline_txt, tone=tone)
        window.show_toast(toast_txt, tone=tone)

    def _err(*_):
        window.status.enable_all_btn.set_status("idle"); window.agents.enable_all_btn.set_status("idle")

    if window.perform(Endpoint.ENABLE_ALL_AGENTS, on_success=_ok, on_error=_err) is False:
        _err()


def dismiss_failed_runs(window, run_ids=None) -> bool:
    """Clear failed runs from the board mirror without polluting MainWindow."""
    if window._busy or window._quitting or window.client.runtime is None:
        return False
    window.feedback.set_shown(False); window._busy = True; window._update_controls()
    runtime = window.client.runtime

    def finished(result):
        window._busy = False; window._update_controls()
        if window._quitting or runtime != window.client.runtime: return
        if result.error:
            window._report_error(Endpoint.DISMISS_FAILED, result.error)
            return
        board = result.data.get("board") if isinstance(result.data, dict) else None
        if isinstance(board, dict):
            window._status = {**window._status, "board_summary": board}; window._render_status(window._status)
            window.show_toast("已清除失败记录")
        window.refresh()

    window.client.dismiss_failed(run_ids=run_ids, callback=finished)
    return True


class MainWindowControlController:
    """Owns control/state rendering, the global toggle, device scopes, and the audit dialog."""

    def __init__(self, window):
        self.window = window
        self.state = dict(DEFAULT_STATE)
        self.audit_dialog: ControlAuditDialog | None = None

    def _apply_chip(self) -> None:
        enabled = self.state.get("control_enabled") is True
        text = f"桌面端 · 控制已开启 · v{VERSION}" if enabled else f"桌面端 · 只读 · v{VERSION}"
        if self.window.mode_chip.text() != text:
            self.window.mode_chip.setText(text)

    def _render(self, data=None, *, handed_back_count: int = 0) -> None:
        if isinstance(data, dict):
            self.state = {**self.state, **data}
        self.window.settings.render_control_state(self.state, handed_back_count=handed_back_count)
        self.window.devices.render_control_state(self.state)
        self._apply_chip()

    def reset_unavailable(self) -> None:
        self.close_dialogs()
        self.state = dict(DEFAULT_STATE)
        self._render()

    def refresh_state(self) -> None:
        window = self.window
        if window.client.runtime is None or window._busy or window._quitting:
            return
        window.read(Endpoint.CONTROL_STATE, self.render_state)

    def render_state(self, data, *, handed_back_count: int = 0) -> None:
        self._render(data if isinstance(data, dict) else {}, handed_back_count=handed_back_count)

    def toggle_control(self, enabled: bool, rollback=None) -> None:
        target = bool(enabled)

        def _ok(data):
            data = data if isinstance(data, dict) else {}
            handed_back = data.get("handed_back") or []
            self._render(data, handed_back_count=len(handed_back))
            if target:
                self.window.show_toast("已开启手机交互控制")
            elif handed_back:
                self.window.show_toast(f"已关闭远程控制，并交还 {len(handed_back)} 条挂起请求")
            else:
                self.window.show_toast("已关闭手机交互控制，恢复仅只读")
            self._refresh_after_action()

        def _err(*_):
            if rollback is not None:
                rollback()

        self.window.perform(Endpoint.CONTROL_TOGGLE, body={"enabled": target},
                            on_success=_ok, on_error=_err)

    def set_device_scope(self, phone_id: str, scope: str, rollback=None) -> None:
        def _ok(_data):
            self.window.show_toast("已降权为仅查看" if scope == "read_only" else "已更新设备权限")
            self.window.refresh_phones()
            self.refresh_state()

        def _err(*_):
            if rollback is not None:
                rollback()

        self.window.perform(Endpoint.DEVICE_SCOPE, item=phone_id, body={"scope": scope},
                            on_success=_ok, on_error=_err)

    def _refresh_after_action(self) -> None:
        self.refresh_state()
        self.window.read(Endpoint.STATUS, self.window._render_status)
        self.window.refresh_phones()

    def open_audit_dialog(self) -> None:
        dialog = self.audit_dialog
        if dialog is not None:
            dialog.raise_(); dialog.refresh()
            return
        phones = self.window.devices._phones or []
        names = {p["phone_id"]: p.get("device_name") or ""
                 for p in phones if isinstance(p, dict) and p.get("phone_id")}
        window = self.window

        def fetch_audit(limit, callback):
            window.submit(Endpoint.CONTROL_AUDIT, callback, body={"limit": limit})

        dialog = ControlAuditDialog(window, fetch_audit, phone_names=names)
        dialog.finished.connect(lambda _=0, d=dialog: self._drop_audit(d))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.audit_dialog = dialog
        dialog.open()

    def _drop_audit(self, dialog) -> None:
        if self.audit_dialog is dialog:
            self.audit_dialog = None

    def open_control_settings(self) -> None:
        window = self.window
        window.tabs.setCurrentIndex(3)
        window.settings.focus_control_section()
        scroll = window.tabs._stack.widget(3)
        if hasattr(scroll, "ensureWidgetVisible"):
            card = window.settings.control.card
            QTimer.singleShot(50, lambda: scroll.ensureWidgetVisible(card))

    def close_dialogs(self) -> None:
        dialog, self.audit_dialog = self.audit_dialog, None
        if dialog is not None:
            try:
                dialog.reject()
            except RuntimeError:
                pass
