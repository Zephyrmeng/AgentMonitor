"""Local coding agent onboarding page supporting all 8 agents with Keyed diff reuse."""
from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from desktop_ui.brand_icons import AgentBadgeWidget, brand_order_index, resolve_brand
from desktop_ui.controls import RefreshSpinButton, SoftGlassButton
from desktop_ui.ipc_transport import Endpoint
from desktop_ui.motion import AnimatedCollapsible, SlidingCapsuleNav
from desktop_ui.theme_palette import current_palette
from desktop_ui.widgets import (
    AnimatedStatusPill, SlidingNumber, SoftGlassCard, SoftGlassDisclosureHeader,
    card, diagnostic_text, label, page, set_pill, time_label,
)

AGENT_STATES = {
    "not_installed": ("○ 未安装", "neutral"),
    "not_enabled": ("○ 未启用", "neutral"),
    "awaiting_trust": ("◐ 等待信任确认", "warn"),
    "connected_idle": ("✓ 已接入，等待活动", "good"),
    "connected_active": ("● 运行中", "running"),
    "error": ("⚠ 异常", "bad"),
}
STATUS_RANK = {
    "connected_active": 0, "error": 1, "awaiting_trust": 2,
    "connected_idle": 3, "not_enabled": 4, "not_installed": 5,
}
ACTIONS = (
    ("启用", "enable", "can_enable"),
    ("检查接入", "check", "installed"),
    ("修复", "repair", "can_repair"),
    ("撤销接入", "disable", "can_disable"),
)
GUIDANCE = {
    "not_installed": "安装对应的应用后，再检查接入。",
    "not_enabled": "启用后，AgentMonitor 将以只读方式接收这个应用上报的活动。",
    "awaiting_trust": "在对应的应用中确认信任后，点击「检查接入」。",
    "connected_idle": "开始一个新会话后，这里会显示收到的活动。",
    "connected_active": "已收到这个应用的实时活动。",
    "error": "可以尝试点击「修复」，或核对下方异常原因与配置文件。",
}
ERROR_DETAILS = {
    "Managed hooks are missing.": "托管的 Hook 条目缺失",
    "The packaged helper command has changed or is unavailable.": "Hook 辅助程序路径已变更或不可用",
    "Could not read or update the hook configuration.": "无法读取或更新 Hook 配置文件",
    "Claude Code settings disable user hooks. Check the agent's hook policy.":
        "Claude Code 配置禁用了用户级 Hook",
    "Claude Code managed policy disables user hooks. Check managed-settings.json.":
        "Claude Code 系统托管策略禁用了用户级 Hook，请核对 managed-settings.json",
    "WorkBuddy settings disable user hooks. Check ~/.workbuddy/settings.json.":
        "WorkBuddy 配置禁用了用户级 Hook，请核对 ~/.workbuddy/settings.json",
    "Qwen Code settings disable user hooks (disableAllHooks=true).":
        "Qwen Code 配置禁用了用户级 Hook（disableAllHooks=true）",
    "Qoder settings disable user hooks. Check ~/.qoder/settings.json.":
        "Qoder 配置禁用了用户级 Hook，请核对 ~/.qoder/settings.json（或 ~/.qoder-cn/settings.json）",
    "ZCode settings disable hooks (hooks.enabled=false). Enable hooks in ~/.zcode/cli/config.json.":
        "ZCode 未启用 Hooks（hooks.enabled=false），请在 ~/.zcode/cli/config.json 开启",
    "An active manual 'agent_monitor' hook group exists in hooks.json and would duplicate events with 'agent_monitor_desktop'. Remove the manual group before enabling desktop hooks.":
        "hooks.json 中已存在手动 agent_monitor 组，启用桌面托管会重复上报，请先移除手动组",
    "Agent Monitor hooks are disabled in Codex. Enable them in Codex Hooks settings.":
        "Codex 中已禁用 AgentMonitor Hook，请在 Codex Hooks 设置中重新启用",
}


class AgentCardWidget(SoftGlassCard):
    """Reusable keyed card for a single coding agent (updated in-place without widget recreation)."""

    def __init__(self, agent_id: str, on_action, parent=None):
        super().__init__(elevated=False, parent=parent)
        self.agent_id = agent_id
        self._agent: dict = {}
        self._busy = False
        self._ready = True
        self._flag_enabled: dict[str, bool] = {}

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
        self.error_label.hide()
        body.addWidget(self.error_label)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(8)
        self.action_buttons: dict[str, SoftGlassButton] = {}
        for text, operation, _ in ACTIONS:
            btn = SoftGlassButton(text)
            btn.clicked.connect(partial(on_action, agent_id, operation))
            self.action_buttons[operation] = btn
            actions_row.addWidget(btn)
        actions_row.addStretch()
        body.addLayout(actions_row)
        box.addLayout(body)

    def update_data(self, agent: dict) -> None:
        self._agent = agent
        status = agent.get("status")
        meta = resolve_brand(agent.get("id"))
        active = status == "connected_active"
        accent = (meta.accent_dark if current_palette().dark else meta.accent_light) if active else None
        self.set_elevated(active, accent=accent)
        self.badge.set_agent(agent.get("id"), active=active)
        self.name_label.setText(agent.get("name") or meta.display_name)
        self.form_chip.setText(meta.form_chip)
        set_pill(self.state_pill, *AGENT_STATES.get(status, ("◌ 状态待确认", "neutral")))

        guidance = GUIDANCE.get(status, "请检查接入状态。")
        if status == "awaiting_trust" and meta.awaiting_trust_guidance:
            guidance = meta.awaiting_trust_guidance
        self.guidance_label.setText(guidance)

        if status == "error":
            parts = []
            if agent.get("detail"):
                raw = str(agent["detail"])
                parts.append(ERROR_DETAILS.get(raw, diagnostic_text(raw)))
            if agent.get("config_path"):
                parts.append(f"配置：{diagnostic_text(agent['config_path'])}")
            self.error_label.setText(" · ".join(parts))
            self.error_label.setVisible(bool(parts))
        else:
            self.error_label.setText("")
            self.error_label.hide()

        if agent.get("last_signal_at"):
            self.meta_line.setText(f"最近活动 · {time_label(agent['last_signal_at'])}")
            self.meta_line.show()
        else:
            self.meta_line.setText("")
            self.meta_line.hide()

        for text, operation, flag in ACTIONS:
            btn = self.action_buttons[operation]
            enabled = agent.get(flag) is True
            self._flag_enabled[operation] = enabled
            btn.setAccessibleName(f"{agent['name']} · {text}")
            primary = (operation == "enable" and enabled) or (operation == "repair" and enabled)
            danger = operation == "disable" and enabled
            restyle = btn.property("primary") != primary or btn.property("danger") != danger
            btn.setProperty("primary", primary)
            btn.setProperty("danger", danger)
            if restyle:
                btn.style().unpolish(btn)
                btn.style().polish(btn)
            # Reduce button noise: keep actionable buttons + check; hide redundant disabled buttons
            show_btn = enabled or operation == "check"
            btn.setVisible(show_btn)
        self._apply_enabled()

    def set_busy(self, busy: bool, ready: bool) -> None:
        self._busy, self._ready = busy, ready
        self._apply_enabled()

    def _apply_enabled(self) -> None:
        allow = self._ready and not self._busy
        for operation, btn in self.action_buttons.items():
            btn.setEnabled(allow and self._flag_enabled.get(operation, False))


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
    """Scalable 8-agent management page with summary bar, segmented filter, and Keyed card reuse."""

    def __init__(self, perform, on_refresh=None):
        self.perform = perform
        self._on_refresh = on_refresh
        self._agents: list[dict] | None = None
        self._cards: dict[str, AgentCardWidget] = {}
        self._filter_idx = 0
        self._busy = False
        self._ready = True

        self.widget, layout = page("Agent", "管理这台电脑上各个 AI 编程应用的只读监控接入。", chip_text="本地 Hook")

        # Top overview & filter bar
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

        # Collapsible section for uninstalled agents so 8 agents fit cleanly in viewport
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
            old.hide()
            old.setParent(None)
            old.deleteLater()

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
            target_layout.itemAt(i).widget().agent_id
            for i in range(target_layout.count())
            if isinstance(target_layout.itemAt(i).widget(), AgentCardWidget)
        ]
        if current_ids == desired_ids:
            for w in ordered_widgets:
                w.show()
            return
        while target_layout.count():
            item = target_layout.takeAt(0)
            w = item.widget()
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
            shown_main = [a for a in installed if a.get("status") in ("connected_active", "connected_idle")]
            shown_uninstalled = []
        elif self._filter_idx == 2:
            shown_main = []
            shown_uninstalled = uninstalled
        else:
            shown_main = installed
            shown_uninstalled = uninstalled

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

        if not shown_main and not shown_uninstalled:
            self.empty_label.setText("当前筛选条件下暂无匹配的 Agent。")
            self.empty_card.show()
        else:
            self.empty_card.hide()

    def _act(self, agent_id: str, action: str) -> None:
        self.perform(Endpoint.AGENT_ACTION, item=agent_id, action=action)
