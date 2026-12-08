"""Local coding agent onboarding page supporting all 9 agents with Keyed diff reuse."""
from functools import partial

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from desktop_ui._agent_error_texts import ERROR_DETAILS, extract_actionable_command, translate_agent_error
from desktop_ui.brand_icons import AgentBadgeWidget, brand_order_index, resolve_brand
from desktop_ui.collapsible import ElidedCaptionLabel
from desktop_ui.controls import AnimatedCopyButton, RefreshSpinButton, SoftGlassButton, StatusButton
from desktop_ui.file_actions import open_config_file_readonly
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.motion import AnimatedCollapsible, SlidingCapsuleNav
from desktop_ui.theme_palette import current_palette
from desktop_ui.widgets import (
    AnimatedStatusPill, SlidingNumber, SoftGlassCard, SoftGlassDisclosureHeader,
    card, diagnostic_text, label, page, set_pill, time_label,
)

AGENT_STATES = {
    "not_installed": ("○ 未安装", "neutral"), "not_enabled": ("○ 未启用", "neutral"),
    "awaiting_trust": ("◐ 等待信任确认", "warn"), "connected_idle": ("✓ 已接入，等待活动", "good"),
    "connected_active": ("● 运行中", "running"), "error": ("⚠ 异常", "bad"),
}
STATUS_RANK = {
    "connected_active": 0, "error": 1, "awaiting_trust": 2,
    "connected_idle": 3, "not_enabled": 4, "not_installed": 5,
}
ACTIONS = (
    ("启用", "enable", "can_enable"), ("检查接入", "check", "installed"),
    ("修复", "repair", "can_repair"), ("撤销接入", "disable", "can_disable"),
)
LOADING_LABELS = {"enable": "启用中…", "check": "检查中…", "repair": "修复中…", "disable": "撤销中…"}
GUIDANCE = {
    "not_installed": "安装对应的应用后，再检查接入。",
    "not_enabled": "启用后，AgentMonitor 将以只读方式接收这个应用上报的活动。",
    "awaiting_trust": "在对应的应用中确认信任后，点击「检查接入」。",
    "connected_idle": "开始一个新会话后，这里会显示收到的活动。",
    "connected_active": "已收到这个应用的实时活动。",
}


def _resolve_guidance(agent: dict, meta) -> str:
    status, custom = agent.get("status"), str(agent.get("guidance") or "").strip()
    if status == "awaiting_trust" and meta.awaiting_trust_guidance: return meta.awaiting_trust_guidance
    if status in ("connected_idle", "connected_active") and custom: return custom
    if status == "error":
        can_repair, can_disable = agent.get("can_repair") is True, agent.get("can_disable") is True
        if can_repair and can_disable:
            return "可点击「修复」自动补全或重建接入配置，也可点击「撤销接入」移除托管条目。"
        if can_repair:
            return "可点击「修复」自动补全或重建接入配置，或核对下方异常原因与配置文件。"
        if can_disable:
            return "请根据下方原因调整对应应用的配置后点击「检查接入」，或点击「撤销接入」移除托管记录。"
        return "请根据下方异常原因核对配置文件后，再点击「检查接入」。"
    return GUIDANCE.get(status, "请检查接入状态。")


def _translate_detail(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        return "未知异常"
    mapped = translate_agent_error(text)
    return mapped if mapped is not None else ERROR_DETAILS.get(text, diagnostic_text(text))


def _action_outcome(action: str, agent: dict) -> tuple[str | None, str, str, str]:
    """Return (button_success_label, inline_note, toast_message, tone) for completed agent action."""
    name = agent.get("name") or resolve_brand(agent.get("id")).display_name
    st = agent.get("status")
    if st == "error":
        reason = _translate_detail(agent.get("detail"))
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

    def __init__(self, agent_id: str, on_action, parent=None):
        super().__init__(elevated=False, parent=parent)
        self.agent_id = agent_id
        self._agent: dict = {}
        self._busy, self._ready = False, True
        self._flag_enabled: dict[str, bool] = {}
        self._latched_error: tuple[str, str] | None = None

        box = QVBoxLayout(self)
        box.setContentsMargins(8, 8, 16, 13)
        box.setSpacing(6)

        head = QHBoxLayout(); head.setContentsMargins(0, 0, 0, 0); head.setSpacing(4)
        self.badge = AgentBadgeWidget(agent_id, size=50, glyph_size=30, active=False)
        head.addWidget(self.badge, alignment=Qt.AlignmentFlag.AlignVCenter)

        title_col = QVBoxLayout(); title_col.setContentsMargins(0, 0, 0, 0); title_col.setSpacing(2)
        title_col.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        name_row = QHBoxLayout(); name_row.setContentsMargins(0, 0, 0, 0); name_row.setSpacing(6)
        self.name_label = label("", style="section"); self.name_label.setWordWrap(False)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.form_chip = label("", style="chip"); self.form_chip.setWordWrap(False)
        self.form_chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        name_row.addWidget(self.name_label, alignment=Qt.AlignmentFlag.AlignVCenter)
        name_row.addWidget(self.form_chip, alignment=Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(); title_col.addLayout(name_row)

        self.meta_line = label("", style="caption", mono=True)
        self.meta_line.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed); self.meta_line.hide()
        title_col.addWidget(self.meta_line); head.addLayout(title_col, stretch=1)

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

        actions_row = QHBoxLayout(); actions_row.setSpacing(6)
        self.action_buttons: dict[str, StatusButton] = {}
        for text, operation, _ in ACTIONS:
            btn = StatusButton(text)
            btn.clicked.connect(partial(on_action, agent_id, operation))
            self.action_buttons[operation] = btn
            actions_row.addWidget(btn)
        self._err_config_path = ""
        self.open_config_btn = SoftGlassButton("打开配置文件")
        self.open_config_btn.setStyleSheet("padding: 5px 10px;")
        self.open_config_btn.clicked.connect(lambda: open_config_file_readonly(self._err_config_path) if self._err_config_path else None)
        self.open_config_btn.hide()
        actions_row.addWidget(self.open_config_btn)
        self.action_feedback = ElidedCaptionLabel()
        self.action_feedback.hide()
        self._action_spacer = QWidget()
        self._action_spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        actions_row.addWidget(self.action_feedback, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
        actions_row.addWidget(self._action_spacer, stretch=1)
        body.addLayout(actions_row)
        box.addLayout(body)

        self._feedback_timer = QTimer(self)
        self._feedback_timer.setSingleShot(True)
        self._feedback_timer.setInterval(4000)
        self._feedback_timer.timeout.connect(self.clear_action_feedback)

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
        self.action_feedback.setText(""); self.action_feedback.hide(); self._action_spacer.show()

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
            "启用未完成：请按下方提示完成修复后，再次点击「启用」。" if has_latched else _resolve_guidance(agent, meta)
        )

        err_detail = agent.get("detail") if status == "error" else (self._latched_error[0] if has_latched else "")
        err_cfg = agent.get("config_path") if status == "error" else (self._latched_error[1] if has_latched else "")
        if status == "error" or has_latched:
            parts = ([_translate_detail(err_detail)] if err_detail else []) + (
                [f"配置：{diagnostic_text(err_cfg)}"] if err_cfg else []
            )
            self.error_label.setStyleSheet(f"color: {current_palette().failed};")
            self.error_label.setText(" · ".join(parts)); self.error_label.setVisible(bool(parts))
            self._fix_cmd = extract_actionable_command(err_detail)
            self.fix_cmd_label.setText(self._fix_cmd); self.fix_cmd_wrap.setVisible(bool(self._fix_cmd))
            self._err_config_path = str(err_cfg or agent.get("config_path") or "").strip()
            self.open_config_btn.setVisible(bool(self._err_config_path))
        else:
            opt_cmd = str(agent.get("optional_command") or "").strip() if status in ("connected_idle", "connected_active") else ""
            self._fix_cmd = opt_cmd; self._err_config_path = ""
            self.error_label.setText(""); self.error_label.hide(); self.open_config_btn.hide()
            self.fix_cmd_label.setText(opt_cmd); self.fix_cmd_wrap.setVisible(bool(opt_cmd))

        if agent.get("last_signal_at"):
            self.meta_line.setText(f"最近活动 · {time_label(agent['last_signal_at'])}"); self.meta_line.show()
        else:
            self.meta_line.setText(""); self.meta_line.hide()

        for text, operation, flag in ACTIONS:
            btn, enabled = self.action_buttons[operation], agent.get(flag) is True
            self._flag_enabled[operation] = enabled
            btn.setAccessibleName(f"{agent['name']} · {text}")
            primary, danger = ((operation in ("enable", "repair")) and enabled), (operation == "disable" and enabled)
            if btn.property("primary") != primary or btn.property("danger") != danger:
                btn.setProperty("primary", primary); btn.setProperty("danger", danger)
                btn.style().unpolish(btn); btn.style().polish(btn)
            show_btn = enabled or operation == "check"
            if not show_btn and btn.status != "idle":
                btn.set_status("idle")
            btn.setVisible(show_btn)
        self._apply_enabled()

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = busy, ready
        if not ready:
            self.clear_latched_error(); self.clear_action_feedback()
            for btn in self.action_buttons.values():
                if btn.status != "idle": btn.set_status("idle")
        self._apply_enabled()

    def _apply_enabled(self) -> None:
        allow = self._ready and not self._busy
        for operation, btn in self.action_buttons.items():
            btn.setEnabled(allow and self._flag_enabled.get(operation, False))
        self.open_config_btn.setEnabled(bool(self._err_config_path))


def _metric_chip(caption_text: str, role: str) -> tuple[QWidget, SlidingNumber]:
    chip = QFrame(); chip.setProperty("tile", True)
    row = QHBoxLayout(chip); row.setContentsMargins(10, 4, 10, 4); row.setSpacing(5)
    num = SlidingNumber(0, point_size=14, color_role=role, compact=True)
    cap = label(caption_text, style="caption"); cap.setWordWrap(False)
    row.addWidget(num); row.addWidget(cap)
    return chip, num


class AgentsPage:
    """Scalable 8-agent management page with summary bar, segmented filter, and Keyed card reuse."""

    def __init__(self, perform, on_refresh=None, on_toast=None):
        self.perform = perform
        self._on_refresh = on_refresh
        self._on_toast = on_toast or (lambda *a, **kw: None)
        self._agents: list[dict] | None = None
        self._cards: dict[str, AgentCardWidget] = {}
        self._filter_idx = 0
        self._busy, self._ready = False, True

        self.widget, layout = page("Agent", "管理这台电脑上各个 AI 编程应用的只读监控接入。", chip_text="本地 Hook")
        bar_card, bar_box = card(elevated=True, spacing=10, margins=(16, 12, 16, 12))
        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        w_run, self.running_count = _metric_chip("运行中", "running")
        w_conn, self.connected_count = _metric_chip("已接入", "good")
        w_attn, self.attention_count = _metric_chip("待处理", "warn")
        for item in (w_run, w_conn, w_attn):
            top_row.addWidget(item)
        top_row.addStretch()
        self.refresh_btn = RefreshSpinButton("全部检查")
        self.refresh_btn.clicked.connect(self._handle_refresh)
        top_row.addWidget(self.refresh_btn)
        bar_box.addLayout(top_row)

        self.filter_nav = SlidingCapsuleNav(compact=True)
        for title in ("全部", "已接入", "未安装"):
            self.filter_nav.add_item(title)
        self.filter_nav.currentChanged.connect(self._on_filter_changed)
        bar_box.addWidget(self.filter_nav)
        layout.addWidget(bar_card)

        self.empty_card, empty_box = card(margins=(16, 14, 16, 14))
        self.empty_label = label("等待检查这台电脑上的 Agent。", style="muted")
        empty_box.addWidget(self.empty_label)
        layout.addWidget(self.empty_card)

        self.rows = QVBoxLayout()
        self.rows.setSpacing(10)
        layout.addLayout(self.rows)

        self.uninstalled_header = SoftGlassDisclosureHeader("未安装的其他 Agent (0)")
        self.uninstalled_header.clicked.connect(self._toggle_uninstalled)
        self.uninstalled_header.hide()
        layout.addWidget(self.uninstalled_header)

        self._uninstalled_wrap = QWidget()
        self.uninstalled_rows = QVBoxLayout(self._uninstalled_wrap)
        self.uninstalled_rows.setContentsMargins(0, 4, 0, 0)
        self.uninstalled_rows.setSpacing(10)
        self.uninstalled_collapse = AnimatedCollapsible(self._uninstalled_wrap, max_expanded_height=None, parent=self.widget)
        self.uninstalled_collapse.progressChanged.connect(self.uninstalled_header.set_progress)
        layout.addWidget(self.uninstalled_collapse)

        layout.addStretch()
        self.render([])

    def _handle_refresh(self) -> None:
        if self._on_refresh is not None:
            self._on_refresh()

    def _toggle_uninstalled(self, checked: bool) -> None:
        self.uninstalled_collapse.set_expanded(checked)

    def _on_filter_changed(self, index: int) -> None:
        self._filter_idx = index
        self._relayout()

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = busy, ready
        self.refresh_btn.setEnabled(ready and not busy)
        for card_widget in self._cards.values():
            card_widget.set_busy(busy, ready)

    def render(self, agents: list[dict]) -> None:
        if agents == self._agents:
            return
        self._agents = [dict(item) for item in agents]
        seen_ids = set()
        for agent in self._agents:
            aid = agent["id"]
            seen_ids.add(aid)
            widget = self._cards.get(aid)
            if widget is None:
                widget = AgentCardWidget(aid, self._act, parent=self.widget)
                widget.set_busy(self._busy, self._ready)
                self._cards[aid] = widget
            widget.update_data(agent)

        for stale_id in [k for k in self._cards if k not in seen_ids]:
            old = self._cards.pop(stale_id)
            old.clear_action_feedback()
            for btn in old.action_buttons.values():
                btn.set_status("idle")
            old.hide(); old.setParent(None); old.deleteLater()

        running = sum(1 for a in self._agents if a.get("status") == "connected_active")
        connected = sum(1 for a in self._agents if a.get("status") in ("connected_active", "connected_idle"))
        attention = sum(1 for a in self._agents if a.get("status") in ("error", "awaiting_trust"))
        uninstalled = sum(1 for a in self._agents if a.get("status") == "not_installed")
        self.running_count.set_value(running)
        self.connected_count.set_value(connected)
        self.attention_count.set_value(attention)
        self.filter_nav.set_item_text(0, f"全部 ({len(self._agents)})" if self._agents else "全部")
        self.filter_nav.set_item_text(1, f"已接入 ({connected})" if self._agents else "已接入")
        self.filter_nav.set_item_text(2, f"未安装 ({uninstalled})" if self._agents else "未安装")
        self._relayout()

    def _place_ordered(self, target_layout: QVBoxLayout, ordered_widgets: list[AgentCardWidget]) -> None:
        desired_ids = [w.agent_id for w in ordered_widgets]
        current_ids = [
            target_layout.itemAt(i).widget().agent_id for i in range(target_layout.count())
            if isinstance(target_layout.itemAt(i).widget(), AgentCardWidget)
        ]
        if current_ids == desired_ids:
            for w in ordered_widgets:
                w.show()
            return
        while target_layout.count():
            w = target_layout.takeAt(0).widget()
            if w is not None and w not in ordered_widgets:
                w.hide()
        for w in ordered_widgets:
            target_layout.addWidget(w)
            w.show()

    def _relayout(self) -> None:
        agents = self._agents or []
        if not agents:
            self._place_ordered(self.rows, [])
            self._place_ordered(self.uninstalled_rows, [])
            self.uninstalled_header.hide()
            self.uninstalled_collapse.set_expanded(False, instant=True)
            self.empty_label.setText("等待检查这台电脑上的 Agent。")
            self.empty_card.show()
            return

        installed = sorted(
            [a for a in agents if a.get("status") != "not_installed"],
            key=lambda a: (STATUS_RANK.get(a.get("status"), 9), brand_order_index(a.get("id")), a.get("name", "")),
        )
        uninstalled = sorted(
            [a for a in agents if a.get("status") == "not_installed"],
            key=lambda a: (brand_order_index(a.get("id")), a.get("name", "")),
        )
        if self._filter_idx == 1:
            shown_main, shown_uninstalled = [a for a in installed if a.get("status") in ("connected_active", "connected_idle")], []
        elif self._filter_idx == 2:
            shown_main, shown_uninstalled = [], uninstalled
        else:
            shown_main, shown_uninstalled = installed, uninstalled

        self._place_ordered(self.rows, [self._cards[a["id"]] for a in shown_main if a["id"] in self._cards])
        self._place_ordered(self.uninstalled_rows, [self._cards[a["id"]] for a in shown_uninstalled if a["id"] in self._cards])

        has_uninstalled = bool(shown_uninstalled)
        self.uninstalled_header.setText(f"未安装的其他 Agent ({len(shown_uninstalled)})")
        self.uninstalled_header.setVisible(has_uninstalled)
        if has_uninstalled and (self._filter_idx == 2 or not shown_main):
            self.uninstalled_header.setChecked(True)
            self.uninstalled_collapse.set_expanded(True, instant=True)
        elif not has_uninstalled:
            self.uninstalled_header.setChecked(False)
            self.uninstalled_collapse.set_expanded(False, instant=True)
        else:
            self.uninstalled_collapse.refresh_height()

        self.empty_label.setText("当前筛选条件下暂无匹配的 Agent。")
        self.empty_card.setVisible(not shown_main and not shown_uninstalled)

    def _act(self, agent_id: str, action: str) -> None:
        if self._busy or not self._ready:
            return
        card_widget = self._cards.get(agent_id)
        btn = card_widget.action_buttons.get(action) if card_widget is not None else None
        if btn is not None:
            btn.set_status("loading", LOADING_LABELS.get(action, "处理中…"))
        if card_widget is not None:
            card_widget.show_action_feedback(LOADING_LABELS.get(action, "正在处理…"), tone="info", auto_hide=False)

        def _succeeded(data):
            updated = data if isinstance(data, dict) and data.get("id") else None
            target_card = self._cards.get(agent_id)
            agent_doc = updated or (target_card._agent if target_card is not None else {"id": agent_id})
            if target_card is not None:
                if agent_doc.get("status") == "error":
                    target_card.latch_action_error(agent_doc.get("detail"), agent_doc.get("config_path"))
                else:
                    target_card.clear_latched_error()
                    target_card.update_data(agent_doc)
            if updated is not None and self._agents is not None:
                self.render([updated if item.get("id") == updated["id"] else item for item in self._agents])
            target_card = self._cards.get(agent_id)
            target_btn = target_card.action_buttons.get(action) if target_card is not None else None
            ok_label, inline_note, toast_msg, tone = _action_outcome(action, agent_doc)
            if target_btn is not None:
                target_btn.set_status("success", ok_label) if (ok_label and target_btn.isVisible()) else target_btn.set_status("idle")
            if target_card is not None:
                target_card.show_action_feedback(inline_note, tone=tone)
            self._on_toast(toast_msg, tone=tone)

        def _failed(*_):
            target_card = self._cards.get(agent_id)
            if target_card is not None:
                if action in target_card.action_buttons:
                    target_card.action_buttons[action].set_status("idle")
                target_card.show_action_feedback("⚠ 请求未完成，请查看顶部提示", tone="error")

        if self.perform(Endpoint.AGENT_ACTION, on_success=_succeeded, on_error=_failed, item=agent_id, action=action) is False:
            _failed()
            if card_widget is not None:
                card_widget.clear_action_feedback()
