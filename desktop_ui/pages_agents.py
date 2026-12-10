"""Local coding agent onboarding page supporting all 9 agents with Keyed diff reuse."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout, QWidget

from desktop_ui._agent_card import AgentCardWidget, format_action_outcome, translate_agent_detail
from desktop_ui._agent_error_texts import (
    ACTIONS,
    AGENT_STATES,
    ERROR_DETAILS,
    GUIDANCE,
    LOADING_LABELS,
    STATUS_RANK,
    format_batch_enable_outcome,
)
from desktop_ui._flow_layout import FlowLayout
from desktop_ui.brand_icons import agent_display_name, brand_order_index
from desktop_ui.controls import RefreshSpinButton, SoftGlassButton, StatusButton
from desktop_ui.file_actions import open_config_file_readonly
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.motion import AnimatedBanner, AnimatedCollapsible, SlidingCapsuleNav
from desktop_ui.widgets import (
    SlidingNumber,
    SoftGlassDisclosureHeader,
    card,
    label,
    page,
)

__all__ = [
    "ACTIONS",
    "AGENT_STATES",
    "AgentCardWidget",
    "AgentsPage",
    "ERROR_DETAILS",
    "GUIDANCE",
    "LOADING_LABELS",
    "STATUS_RANK",
    "open_config_file_readonly",
    "translate_agent_detail",
]


def _metric_chip(caption_text: str, role: str) -> tuple[QWidget, SlidingNumber]:
    chip = QFrame()
    chip.setProperty("tile", True)
    row = QHBoxLayout(chip)
    row.setContentsMargins(10, 4, 10, 4)
    row.setSpacing(5)
    num = SlidingNumber(0, point_size=14, color_role=role, compact=True)
    cap = label(caption_text, style="caption")
    cap.setWordWrap(False)
    row.addWidget(num)
    row.addWidget(cap)
    return chip, num


class AgentsPage:
    """Scalable 9-agent management page with batch enable, Doctor jump, and Keyed card reuse."""

    def __init__(self, perform, on_refresh=None, on_toast=None, on_open_doctor=None, on_enable_all=None):
        self.perform = perform
        self._on_refresh = on_refresh
        self._on_toast = on_toast or (lambda *a, **kw: None)
        self._on_open_doctor = on_open_doctor or (lambda: None)
        self._on_enable_all = on_enable_all
        self._agents: list[dict] | None = None
        self._cards: dict[str, AgentCardWidget] = {}
        self._filter_idx = 0
        self._busy, self._ready = False, True

        self.widget, layout = page("Agent", "管理这台电脑上各个 AI 编程应用的只读监控接入。", chip_text="本地 Hook")
        bar_card, bar_box = card(elevated=True, spacing=10, margins=(16, 12, 16, 12))
        top_row = FlowLayout(8)
        w_run, self.running_count = _metric_chip("运行中", "running")
        w_conn, self.connected_count = _metric_chip("已接入", "good")
        w_attn, self.attention_count = _metric_chip("待处理", "warn")
        for item in (w_run, w_conn, w_attn):
            top_row.addWidget(item)
        self.refresh_btn = RefreshSpinButton("全部检查")
        self.refresh_btn.clicked.connect(self._handle_refresh)
        top_row.addWidget(self.refresh_btn)
        top_row.setAlignment(self.refresh_btn, Qt.AlignmentFlag.AlignRight)
        bar_box.addLayout(top_row)

        nav_row = QHBoxLayout()
        nav_row.setSpacing(8)
        self.filter_nav = SlidingCapsuleNav(compact=True)
        for title in ("全部", "已接入", "未安装"):
            self.filter_nav.add_item(title)
        self.filter_nav.currentChanged.connect(self._on_filter_changed)
        nav_row.addWidget(self.filter_nav, stretch=1)
        self.doctor_btn = SoftGlassButton("端到端体检")
        self.doctor_btn.clicked.connect(self._on_open_doctor)
        nav_row.addWidget(self.doctor_btn)
        self.enable_all_btn = StatusButton("一键接入已发现", primary=True)
        self.enable_all_btn.clicked.connect(self._handle_enable_all)
        self.enable_all_btn.hide()
        nav_row.addWidget(self.enable_all_btn)
        bar_box.addLayout(nav_row)
        layout.addWidget(bar_card)

        self.health_banner = AnimatedBanner(tone="warn", parent=self.widget)
        layout.addWidget(self.health_banner)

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

    def _handle_enable_all(self) -> None:
        if self._on_enable_all is not None:
            self._on_enable_all()
            return
        if self._busy or not self._ready:
            return
        self.enable_all_btn.set_status("loading", "正在接入…")

        def _done(data: dict) -> None:
            self.enable_all_btn.set_status("idle")
            if isinstance(data.get("agents"), list):
                self.render(data["agents"])
            _, toast_msg, tone = format_batch_enable_outcome(data, agent_display_name)
            self._on_toast(toast_msg, tone=tone)

        def _err(*_) -> None:
            self.enable_all_btn.set_status("idle")

        if self.perform(Endpoint.ENABLE_ALL_AGENTS, on_success=_done, on_error=_err) is False:
            self.enable_all_btn.set_status("idle")

    def render_health(self, health_data: dict) -> None:
        items = [it for it in (health_data.get("items") or []) if isinstance(it, dict)]
        repair_ids = [
            str(it.get("id")) for it in items
            if it.get("can_repair") and it.get("opted_out") is not True and it.get("id")
        ]
        if not repair_ids:
            raw_ids = [str(x) for x in (health_data.get("needs_repair_agents") or []) if x]
            repair_ids = raw_ids if int(health_data.get("needs_repair_count") or 0) > 0 else []
        if repair_ids:
            names = "、".join(agent_display_name(aid) for aid in repair_ids)
            self.health_banner.set_tone("warn")
            self.health_banner.setText(
                f"⚠ 健康巡检发现 {len(repair_ids)} 个已接入应用（{names}）的 Hook 配置需要修复，可在下方卡片点击「修复」或运行端到端体检。"
            )
            self.health_banner.set_shown(True)
        else:
            self.health_banner.set_shown(False)

    def _toggle_uninstalled(self, checked: bool) -> None:
        self.uninstalled_collapse.set_expanded(checked)

    def _on_filter_changed(self, index: int) -> None:
        self._filter_idx = index
        self._relayout()

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = busy, ready
        allow = ready and not busy
        self.refresh_btn.setEnabled(allow)
        self.doctor_btn.setEnabled(allow)
        self.enable_all_btn.setEnabled(allow)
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
                widget = AgentCardWidget(aid, self._act, parent=self.widget, on_toast=self._on_toast)
                widget.set_busy(self._busy, self._ready)
                self._cards[aid] = widget
            widget.update_data(agent)

        for stale_id in [k for k in self._cards if k not in seen_ids]:
            old = self._cards.pop(stale_id)
            old.clear_action_feedback()
            for btn in old.action_buttons.values():
                btn.set_status("idle")
            old.hide()
            old.setParent(None)
            old.deleteLater()

        running = sum(1 for a in self._agents if a.get("status") == "connected_active")
        connected = sum(1 for a in self._agents if a.get("status") in ("connected_active", "connected_idle"))
        attention = sum(1 for a in self._agents if a.get("status") in ("error", "awaiting_trust"))
        uninstalled = sum(1 for a in self._agents if a.get("status") == "not_installed")
        enableable = sum(
            1 for a in self._agents
            if a.get("installed") and a.get("status") == "not_enabled" and a.get("opted_out") is not True
        )
        self.running_count.set_value(running)
        self.connected_count.set_value(connected)
        self.attention_count.set_value(attention)
        self.enable_all_btn.setVisible(enableable > 0)
        if not any(a.get("can_repair") and a.get("opted_out") is not True for a in self._agents):
            self.health_banner.set_shown(False)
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
            ok_label, inline_note, toast_msg, tone = format_action_outcome(action, agent_doc)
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
