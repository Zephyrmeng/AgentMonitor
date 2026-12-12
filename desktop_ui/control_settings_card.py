"""Soft Glass '手机交互控制（轻量闭环）' card for SettingsPage (control off, read-only default)."""
from __future__ import annotations

import inspect
from typing import Callable

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget

from desktop_ui.controls import SoftGlassSwitch
from desktop_ui.motion import AnimatedBanner
from desktop_ui.widgets import AnimatedStatusPill, button, card, label, section_header, set_pill

PILL_OFF = "○ 已关闭 · 仅只读"
PILL_ON = "● 已开启"
DESCRIPTION = (
    "默认关闭，手机保持严格只读。仅支持局域网（LAN）与 Tailscale 直连；远程中继始终只读。"
    "开启后支持 DeepSeek Harness 的批准、拒绝与提问回复，以及 CodeBuddy CLI / Claude Code 的工具权限批准与拒绝；"
    "关闭后会立即向全部挂起请求交还本地处理。"
)


class ControlSettingsSection:
    """手机交互控制总开关与审计日志入口，默认关闭并维持严格只读。"""

    def __init__(self, on_toggle_control, on_open_audit, *, parent_widget: QWidget):
        self._on_toggle_control: Callable[[bool, Callable[[], None]], None] = on_toggle_control
        self._open_audit = on_open_audit
        self._busy = False
        self._ready = True
        self._enabled = False

        self.header_layout = section_header("手机交互控制（轻量闭环）", "默认只读")
        self.card, box = card(spacing=10)
        self.card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(10)
        self.toggle_switch = SoftGlassSwitch("允许手机交互控制")
        self.toggle_switch.setAccessibleName("允许手机交互控制")
        self.toggle_switch.clicked.connect(self._on_switch_clicked)
        self.status_pill = AnimatedStatusPill(PILL_OFF, "neutral")
        top_row.addWidget(self.toggle_switch, stretch=1)
        top_row.addWidget(self.status_pill, alignment=Qt.AlignmentFlag.AlignVCenter)
        box.addLayout(top_row)

        self.desc_label = label(DESCRIPTION, style="muted")
        box.addWidget(self.desc_label)

        self.state_banner = AnimatedBanner(tone="info", parent=parent_widget)
        box.addWidget(self.state_banner)

        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 2, 0, 0)
        action_row.setSpacing(8)
        action_row.addStretch()
        self.audit_btn = button("查看控制审计日志", self._open_audit)
        action_row.addWidget(self.audit_btn)
        box.addLayout(action_row)

        self._apply_enabled()

    @property
    def control_enabled(self) -> bool:
        return self._enabled

    def attach_to(self, layout) -> None:
        layout.addLayout(self.header_layout)
        layout.addWidget(self.card)

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = bool(busy), bool(ready)
        self._apply_enabled()

    def _apply_enabled(self) -> None:
        allow = self._ready and not self._busy
        self.toggle_switch.setEnabled(allow)
        self.audit_btn.setEnabled(allow)

    def render(self, state: dict | None, *, handed_back_count: int = 0) -> None:
        data = state if isinstance(state, dict) else {}
        enabled = data.get("control_enabled") is True
        has_phone = data.get("has_controllable_phone") is True
        online = self._count(data.get("online_controllable_clients"))
        pending_raw = data.get("pending_actions")
        pending = len(pending_raw) if isinstance(pending_raw, list) else self._count(pending_raw)
        grace = data.get("in_resume_grace") is True
        self._enabled = enabled
        with QSignalBlocker(self.toggle_switch):
            self.toggle_switch.setChecked(enabled)
        self._apply_pill(enabled)
        self._apply_banner(enabled, has_phone, online, pending, grace,
                           max(0, self._count(handed_back_count)))

    @staticmethod
    def _count(value) -> int:
        return value if type(value) is int and value > 0 else 0

    def _apply_pill(self, enabled: bool) -> None:
        set_pill(self.status_pill, PILL_ON if enabled else PILL_OFF,
                 "good" if enabled else "neutral")

    def _apply_banner(self, enabled: bool, has_phone: bool, online: int, pending: int,
                      grace: bool, handed_back: int) -> None:
        text, tone = "", "info"
        if not enabled:
            if handed_back > 0:
                text = f"已关闭远程控制，并已将 {handed_back} 条挂起请求交还本地处理。"
            elif grace:
                text = "已关闭远程控制，正在将挂起请求交还本地处理。"
        elif not has_phone:
            text = ("总开关已开启，但目前尚无已授权可控制的手机；"
                    "请前往「手机与连接」为设备分配权限。")
            tone = "warn"
        elif online > 0:
            text = f"已就绪 · 在线可控制设备 {online} 台 · 挂起请求 {pending} 条"
            tone = "good"
        elif pending > 0:
            text = f"已就绪 · 等待可控制手机连接 · 挂起请求 {pending} 条"
        else:
            text = "已就绪 · 等待可控制手机连接"
        self.state_banner.set_tone(tone)
        self.state_banner.setText(text)
        self.state_banner.set_shown(bool(text))

    def _on_switch_clicked(self, checked: bool) -> None:
        target, previous = bool(checked), self._enabled
        self._enabled = target
        self._apply_pill(target)

        def rollback() -> None:
            self._enabled = previous
            with QSignalBlocker(self.toggle_switch):
                self.toggle_switch.setChecked(previous)
            self._apply_pill(previous)

        try:
            arity = len(inspect.signature(self._on_toggle_control).parameters)
        except (TypeError, ValueError):
            arity = 2
        if arity <= 1:
            self._on_toggle_control(target)
        else:
            self._on_toggle_control(target, rollback)
