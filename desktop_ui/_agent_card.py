"""Keyed Soft Glass card widget for a single local coding agent with AI assist prompt copy."""
from __future__ import annotations

from functools import partial

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from desktop_ui._agent_ai_prompt import agent_ai_button_label, build_agent_ai_prompt
from desktop_ui._agent_error_texts import (
    ACTIONS,
    AGENT_STATES,
    ERROR_DETAILS,
     extract_actionable_command,
    resolve_agent_guidance,
    translate_agent_error,
)
from desktop_ui.brand_icons import AgentBadgeWidget, resolve_brand
from desktop_ui.collapsible import ElidedCaptionLabel
from desktop_ui.controls import AnimatedCopyButton, SoftGlassButton, StatusButton
from desktop_ui.theme_palette import current_palette
from desktop_ui.widgets import (
    AnimatedStatusPill,
    SoftGlassCard,
    diagnostic_text,
    label,
    set_pill,
    time_label,
)


def translate_agent_detail(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        return "未知异常"
    mapped = translate_agent_error(text)
    return mapped if mapped is not None else ERROR_DETAILS.get(text, diagnostic_text(text))


def format_action_outcome(action: str, agent: dict) -> tuple[str | None, str, str, str]:
    """Return (button_success_label, inline_note, toast_message, tone) for completed agent action."""
    name = agent.get("name") or resolve_brand(agent.get("id")).display_name
    st = agent.get("status")
    if st == "error":
        reason = translate_agent_detail(agent.get("detail"))
        prefix = {"disable": "撤销未完成", "repair": "修复未完成", "enable": "启用未完成"}.get(action, "仍存在异常")
        return None, f"⚠ {prefix}，请核对上方详情", f"{name} {prefix}：{reason}", "error"
    if st == "awaiting_trust":
        if action in ("enable", "repair"):
            return "已写入", "◐ 已写入配置，请前往应用内确认信任", f"已写入 {name} 配置，请在应用内确认信任", "warn"
        return None, "◐ 仍在等待信任确认，请在应用内允许后重试", f"{name} 仍在等待信任确认", "warn"
    if st in ("connected_active", "connected_idle"):
        if action == "enable":
            return "已启用", "✓ 已启用只读接入", f"已启用 {name} 只读接入", "good"
        if action == "repair":
            return "已修复", "✓ 已修复接入配置", f"已修复 {name} 接入配置", "good"
        return "已确认", "✓ 检查通过，接入正常", f"{name} 接入正常", "good"
    if action == "disable":
        return "已撤销", "✓ 已撤销只读接入", f"已撤销 {name} 的只读接入", "good"
    note = "当前未启用接入" if st == "not_enabled" else "尚未检测到已安装应用"
    return "已检查", note, f"{name}：{note}", "info"


class AgentCardWidget(SoftGlassCard):
    """Reusable keyed card for a single coding agent (updated in-place without widget recreation)."""

    def __init__(self, agent_id: str, on_action, parent=None, *, on_toast=None):
        super().__init__(elevated=False, parent=parent)
        self.agent_id = agent_id
        self._agent: dict = {}
        self._on_toast = on_toast or (lambda *a, **kw: None)
        self._busy, self._ready = False, True
        self._flag_enabled: dict[str, bool] = {}
        self._latched_error: tuple[str, str] | None = None

        box = QVBoxLayout(self)
        box.setContentsMargins(8, 8, 16, 13)
        box.setSpacing(6)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(4)
        self.badge = AgentBadgeWidget(agent_id, size=50, glyph_size=30, active=False)
        head.addWidget(self.badge, alignment=Qt.AlignmentFlag.AlignVCenter)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)
        title_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(6)
        self.name_label = label("", style="section")
        self.name_label.setWordWrap(False)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.form_chip = label("", style="chip")
        self.form_chip.setWordWrap(False)
        self.form_chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        name_row.addWidget(self.name_label, alignment=Qt.AlignmentFlag.AlignVCenter)
        name_row.addWidget(self.form_chip, alignment=Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch()
        title_col.addLayout(name_row)

        self.meta_line = label("", style="caption", mono=True)
        self.meta_line.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.meta_line.hide()
        title_col.addWidget(self.meta_line)
        head.addLayout(title_col, stretch=1)

        self.state_pill = AnimatedStatusPill("◌ 状态待确认", "neutral")
        head.addWidget(self.state_pill, alignment=Qt.AlignmentFlag.AlignVCenter)
        box.addLayout(head)

        body = QVBoxLayout()
        body.setContentsMargins(8, 0, 0, 0)
        body.setSpacing(8)
        self.guidance_label = label("", style="muted")
        body.addWidget(self.guidance_label)
        self.error_label = label("", style="caption", mono=True)
        self.error_label.setWordWrap(True)
        self.error_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error_label.setMinimumWidth(0)
        self.error_label.hide()
        body.addWidget(self.error_label)

        self._fix_cmd = ""
        self.fix_cmd_wrap = QFrame()
        self.fix_cmd_wrap.setProperty("tile", True)
        cmd_row = QHBoxLayout(self.fix_cmd_wrap)
        cmd_row.setContentsMargins(10, 6, 10, 6)
        cmd_row.setSpacing(8)
        self.fix_cmd_label = label("", style="caption", mono=True)
        self.fix_cmd_label.setWordWrap(True)
        self.fix_cmd_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.copy_fix_cmd_btn = AnimatedCopyButton(
            "复制命令", "✓ 已复制",
            lambda: QApplication.clipboard().setText(self._fix_cmd) if self._fix_cmd else None,
        )
        cmd_row.addWidget(self.fix_cmd_label, stretch=1)
        cmd_row.addWidget(self.copy_fix_cmd_btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.fix_cmd_wrap.hide()
        body.addWidget(self.fix_cmd_wrap)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(6)
        self.action_buttons: dict[str, StatusButton] = {}
        for text, operation, _ in ACTIONS:
            btn = StatusButton(text)
            btn.clicked.connect(partial(on_action, agent_id, operation))
            self.action_buttons[operation] = btn
            actions_row.addWidget(btn)
        self.action_feedback = ElidedCaptionLabel()
        self.action_feedback.hide()
        self._action_spacer = QWidget()
        self._action_spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        actions_row.addWidget(self.action_feedback, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
        actions_row.addWidget(self._action_spacer, stretch=1)
        body.addLayout(actions_row)

        # Dedicated secondary row keeps 620px narrow viewports 100% overflow-free
        self.aux_wrap = QWidget()
        aux_row = QHBoxLayout(self.aux_wrap)
        aux_row.setContentsMargins(0, 0, 0, 0)
        aux_row.setSpacing(8)
        self._err_config_path = ""
        self.open_config_btn = SoftGlassButton("打开配置文件")
        self.open_config_btn.setStyleSheet("padding: 5px 10px;")
        self.open_config_btn.clicked.connect(self._open_config_readonly)
        self.open_config_btn.hide()
        self.ai_assist_btn = AnimatedCopyButton("复制给 AI 修复", "✓ 已复制", self._copy_ai_prompt)
        self.ai_assist_btn.hide()
        aux_row.addWidget(self.open_config_btn)
        aux_row.addWidget(self.ai_assist_btn)
        aux_row.addStretch()
        self.aux_wrap.hide()
        body.addWidget(self.aux_wrap)
        box.addLayout(body)

        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.setInterval(4000)
        self._feedback_timer.timeout.connect(self.clear_action_feedback)

    def _open_config_readonly(self) -> None:
        if self._err_config_path:
            from desktop_ui import pages_agents
            pages_agents.open_config_file_readonly(self._err_config_path)

    def _copy_ai_prompt(self) -> None:
        payload = dict(self._agent)
        if payload.get("status") != "error" and self._latched_error is not None:
            payload = {**payload, "status": "error", "detail": self._latched_error[0]}
            if self._latched_error[1]:
                payload["config_path"] = self._latched_error[1]
        prompt = build_agent_ai_prompt(payload)
        QApplication.clipboard().setText(prompt)
        self._on_toast("已复制给 AI 的协助提示词，粘贴给你的 AI 助手即可排查", tone="good")

    def show_action_feedback(self, text: str, *, tone: str = "info", auto_hide: bool = True) -> None:
        self._feedback_timer.stop()
        p = current_palette()
        color = {"good": p.ended, "warn": p.attention, "error": p.failed}.get(tone, p.text_secondary)
        self.action_feedback.setStyleSheet(f"color: {color};")
        self.action_feedback.setText(text)
        has_text = bool(text)
        self.action_feedback.setVisible(has_text)
        self._action_spacer.setVisible(not has_text)
        if has_text and auto_hide:
            self._feedback_timer.start()

    def clear_action_feedback(self) -> None:
        self._feedback_timer.stop()
        self.action_feedback.setText("")
        self.action_feedback.hide()
        self._action_spacer.show()

    def latch_action_error(self, detail: object, config_path: object = None) -> None:
        self._latched_error = (str(detail or ""), str(config_path or "")) if detail else None

    def clear_latched_error(self) -> None:
        self._latched_error = None

    def update_data(self, agent: dict) -> None:
        self._agent = agent
        status, meta = agent.get("status"), resolve_brand(agent.get("id"))
        if status in ("connected_active", "connected_idle", "awaiting_trust", "not_installed"):
            self._latched_error = None
        active = status == "connected_active"
        accent = (meta.accent_dark if current_palette().dark else meta.accent_light) if active else None
        self.set_elevated(active, accent=accent)
        self.badge.set_agent(agent.get("id"), active=active)
        self.name_label.setText(agent.get("name") or meta.display_name)
        self.form_chip.setText(meta.form_chip)
        set_pill(self.state_pill, *AGENT_STATES.get(status, ("◌ 状态待确认", "neutral")))
        has_latched = status != "error" and self._latched_error is not None
        self.guidance_label.setText(
            "启用未完成：请按下方提示完成修复后，再次点击「启用」。" if has_latched else resolve_agent_guidance(agent, meta)
        )

        err_detail = agent.get("detail") if status == "error" else (self._latched_error[0] if has_latched else "")
        err_cfg = agent.get("config_path") if status == "error" else (self._latched_error[1] if has_latched else "")
        if status == "error" or has_latched:
            parts = ([translate_agent_detail(err_detail)] if err_detail else []) + (
                [f"配置：{diagnostic_text(err_cfg)}"] if err_cfg else []
            )
            self.error_label.setStyleSheet(f"color: {current_palette().failed};")
            self.error_label.setText(" · ".join(parts))
            self.error_label.setVisible(bool(parts))
            self._fix_cmd = extract_actionable_command(err_detail)
            self.fix_cmd_label.setText(self._fix_cmd)
            self.fix_cmd_wrap.setVisible(bool(self._fix_cmd))
            self._err_config_path = str(err_cfg or agent.get("config_path") or "").strip()
            self.open_config_btn.setVisible(bool(self._err_config_path))
        else:
            opt_cmd = str(agent.get("optional_command") or "").strip() if status in ("connected_idle", "connected_active") else ""
            self._fix_cmd = opt_cmd
            self._err_config_path = ""
            self.error_label.setText("")
            self.error_label.hide()
            self.open_config_btn.hide()
            self.fix_cmd_label.setText(opt_cmd)
            self.fix_cmd_wrap.setVisible(bool(opt_cmd))

        ai_lbl = agent_ai_button_label(agent, has_latched_error=has_latched)
        if ai_lbl:
            self.ai_assist_btn.set_idle_text(ai_lbl)
            self.ai_assist_btn.show()
        else:
            self.ai_assist_btn.hide()
        self.aux_wrap.setVisible(bool(self._err_config_path) or bool(ai_lbl))

        if agent.get("last_signal_at"):
            self.meta_line.setText(f"最近活动 · {time_label(agent['last_signal_at'])}")
            self.meta_line.show()
        else:
            self.meta_line.setText("")
            self.meta_line.hide()

        for text, operation, flag in ACTIONS:
            btn, enabled = self.action_buttons[operation], agent.get(flag) is True
            self._flag_enabled[operation] = enabled
            btn.setAccessibleName(f"{agent['name']} · {text}")
            primary, danger = ((operation in ("enable", "repair")) and enabled), (operation == "disable" and enabled)
            if btn.property("primary") != primary or btn.property("danger") != danger:
                btn.setProperty("primary", primary)
                btn.setProperty("danger", danger)
                btn.style().unpolish(btn)
                btn.style().polish(btn)
            show_btn = enabled or operation == "check"
            if not show_btn and btn.status != "idle":
                btn.set_status("idle")
            btn.setVisible(show_btn)
        self._apply_enabled()

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = busy, ready
        if not ready:
            self.clear_latched_error()
            self.clear_action_feedback()
            for btn in self.action_buttons.values():
                if btn.status != "idle":
                    btn.set_status("idle")
        self._apply_enabled()

    def _apply_enabled(self) -> None:
        allow = self._ready and not self._busy
        for operation, btn in self.action_buttons.items():
            btn.setEnabled(allow and self._flag_enabled.get(operation, False))
        self.open_config_btn.setEnabled(bool(self._err_config_path))
        self.ai_assist_btn.setEnabled(bool(self._agent))
