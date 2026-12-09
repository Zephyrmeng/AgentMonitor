"""Status overview page with read-only attention/running board, 10-source quota strip, and collapsible onboarding."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout

from desktop_ui.brand_icons import BRAND_ORDER, AgentBadgeWidget, agent_display_name
from desktop_ui.controls import StatusButton
from desktop_ui.motion import AnimatedBanner
from desktop_ui.status_board_cards import (
    AttentionBoardSection,
    EnhancedActivityFeed,
    QuotaOverviewStrip,
    RunningBoardSection,
)
from desktop_ui.widgets import (
    AnimatedStatusPill,
    SlidingNumber,
    button,
    card,
    label,
    meta_tile,
    page,
    section_header,
    set_pill,
    time_label,
)

MODE_NAMES = {"lan": "局域网", "remote": "远程中继"}
EVENT_NAMES = {
    "collector.heartbeat": "收到活动", "activity.confirmed": "活动状态更新",
    "run.observed": "发现运行", "run.started": "开始运行", "run.idle": "进入空闲",
    "run.completed": "运行结束", "run.failed": "失败", "run.cancelled": "运行已取消",
    "turn.started": "开始处理", "turn.ended": "本轮已结束", "turn.failed": "处理异常",
    "tool.started": "开始使用工具", "tool.finished": "工具执行结束", "tool.failed": "工具运行异常",
    "approval.requested": "待审批", "approval.resolved": "已确认",
    "reply.requested": "待答复", "reply.received": "收到回复", "stop_failure": "停止时遇到问题",
}


def _step_row(title_text: str, desc_text: str, pill_text: str, action_text: str | None, callback):
    tile = QFrame()
    tile.setProperty("tile", True)
    row = QHBoxLayout(tile)
    row.setContentsMargins(12, 9, 12, 9)
    row.setSpacing(10)
    pill = AnimatedStatusPill(pill_text, "neutral")
    row.addWidget(pill)
    text_col = QVBoxLayout()
    text_col.setSpacing(2)
    text_col.addWidget(label(title_text, style="section"))
    desc = label(desc_text, style="caption")
    text_col.addWidget(desc)
    row.addLayout(text_col, stretch=1)
    act = button(action_text or "开启监控", callback)
    if action_text is None:
        act.hide()
    row.addWidget(act)
    return tile, pill, desc, act


class StatusPage:
    def __init__(
        self,
        toggle,
        recover,
        open_agents=None,
        open_devices=None,
        open_quota_settings=None,
        on_onboarding_collapsed_changed=None,
        on_enable_all=None,
        on_dismiss_failed=None,
    ):
        self._open_agents = open_agents or (lambda: None)
        self._open_devices = open_devices or (lambda: None)
        self._open_quota_settings = open_quota_settings or (lambda: None)
        self._on_onboarding_collapsed_changed = on_onboarding_collapsed_changed or (lambda _: None)
        self._on_enable_all = on_enable_all
        self._onboarding_collapsed = False
        self._onboarding_force_open = False
        self._last_done_count = 0
        self._batch_feedback_latched = ""

        self.widget, layout = page("状态", "查看这台电脑的只读监控看板、配额概览与最近活动。", chip_text="V1 只读")

        summary, box = card(elevated=True, spacing=10)
        pills = QHBoxLayout()
        pills.setSpacing(8)
        self.state = AnimatedStatusPill("◌ 正在连接", "neutral")
        self.mode = AnimatedStatusPill("◌ 连接方式待确认", "neutral")
        pills.addWidget(self.state)
        pills.addWidget(self.mode)
        pills.addStretch()
        self.reopen_onboarding_btn = button("重新打开快速上手", self.reopen_onboarding)
        self.reopen_onboarding_btn.setStyleSheet("min-height: 26px; padding: 3px 10px; font-size: 12px;")
        self.reopen_onboarding_btn.hide()
        pills.addWidget(self.reopen_onboarding_btn)
        box.addLayout(pills)

        self.endpoint_label = label("监听地址 · 等待连接监控服务", style="caption", mono=True)
        self.endpoint_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.endpoint_label)

        tiles = QHBoxLayout()
        tiles.setSpacing(10)
        self.agents = label("等待确认", style="metric")
        self.agents.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.phones = SlidingNumber("等待确认", point_size=15)
        self.agents_tile = meta_tile("已接入的 Agent", self.agents, on_click=open_agents)
        self.agents_tile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._agent_badges_row = QHBoxLayout()
        self._agent_badges_row.setContentsMargins(0, 0, 0, 0)
        self._agent_badges_row.setSpacing(0)
        self._agent_badges: list[AgentBadgeWidget] = []
        for _ in range(len(BRAND_ORDER)):
            b = AgentBadgeWidget(None, size=34, glyph_size=20)
            b.hide()
            self._agent_badges.append(b)
            self._agent_badges_row.addWidget(b, alignment=Qt.AlignmentFlag.AlignVCenter)
        self._agent_badges_row.addStretch()
        self.agents_tile.layout().addLayout(self._agent_badges_row)
        self.phones_tile = meta_tile("已配对手机", self.phones, on_click=open_devices)
        self.phones_tile.layout().addStretch()
        tiles.addWidget(self.agents_tile, stretch=3)
        tiles.addWidget(self.phones_tile, stretch=2)
        box.addLayout(tiles)

        self.toggle = StatusButton("开启监控", primary=True)
        self.toggle.clicked.connect(toggle)
        self.toggle.setEnabled(False)
        box.addWidget(self.toggle)
        layout.addWidget(summary)

        disc_inner, disc_box = card(elevated=True, spacing=8)
        disc_head = QHBoxLayout()
        disc_head.setSpacing(8)
        self.discover_title_lbl = label("已自动发现 0 个本机 Agent", style="section")
        self.discover_pill = AnimatedStatusPill("自动扫描", "running")
        disc_head.addWidget(self.discover_title_lbl, stretch=1)
        disc_head.addWidget(self.discover_pill)
        disc_box.addLayout(disc_head)
        self.discover_desc_lbl = label("", style="muted")
        disc_box.addWidget(self.discover_desc_lbl)
        disc_actions = QHBoxLayout()
        disc_actions.setSpacing(8)
        self.enable_all_btn = StatusButton("一键全部接入", primary=True)
        self.enable_all_btn.clicked.connect(self._trigger_enable_all)
        self.discover_repair_btn = button("前往修复", self._open_agents)
        self.discover_repair_btn.hide()
        self.discover_agents_btn = button("查看 Agent 页", self._open_agents)
        disc_actions.addWidget(self.enable_all_btn)
        disc_actions.addWidget(self.discover_repair_btn)
        disc_actions.addWidget(self.discover_agents_btn)
        disc_actions.addStretch()
        disc_box.addLayout(disc_actions)
        self.discover_feedback_lbl = label("", style="caption")
        self.discover_feedback_lbl.hide()
        disc_box.addWidget(self.discover_feedback_lbl)
        self.auto_discover_card = AnimatedBanner(disc_inner, parent=self.widget)
        layout.addWidget(self.auto_discover_card)

        ob_inner, ob_box = card(spacing=8)
        ob_head = QHBoxLayout()
        ob_head.setSpacing(8)
        ob_head.addWidget(label("三步快速上手", style="section"), stretch=1)
        self.onboarding_chip = label("0 / 3 已完成", style="chip")
        ob_head.addWidget(self.onboarding_chip)
        self.collapse_onboarding_btn = button("收起引导", self.collapse_onboarding)
        self.collapse_onboarding_btn.setStyleSheet("min-height: 26px; padding: 3px 10px; font-size: 12px;")
        ob_head.addWidget(self.collapse_onboarding_btn)
        ob_box.addLayout(ob_head)
        t1, self.step1_pill, self.step1_desc, self.step_agents_btn = _step_row(
            "1. 接入本地 Agent", "在「Agent」页启用本机 AI 编程应用的只读接入",
            "第 1 步", "前往 Agent", self._open_agents,
        )
        # Step 2 hides duplicate action button to avoid visual redundancy with the primary toggle right above
        t2, self.step2_pill, self.step2_desc, self.step_monitor_btn = _step_row(
            "2. 开启监控", "点击上方卡片中的「开启监控」启动本机只读采集与监听",
            "第 2 步", None, toggle,
        )
        self.step_monitor_btn.setEnabled(False)
        t3, self.step3_pill, self.step3_desc, self.step_devices_btn = _step_row(
            "3. 连接手机", "在同一局域网扫码配对手机，或切换为远程中继",
            "第 3 步", "前往连接", self._open_devices,
        )
        for step_tile in (t1, t2, t3):
            ob_box.addWidget(step_tile)
        self.onboarding_card = AnimatedBanner(ob_inner, parent=self.widget)
        layout.addWidget(self.onboarding_card)

        banner_inner, banner_box = card(spacing=8, margins=(14, 12, 14, 12))
        banner_row = QHBoxLayout()
        banner_row.setSpacing(10)
        self.error = label("", style="errorBanner")
        banner_row.addWidget(self.error, stretch=1)
        self.recover = button("重试", recover)
        banner_row.addWidget(self.recover)
        banner_box.addLayout(banner_row)
        self.banner = AnimatedBanner(banner_inner, parent=self.widget)
        layout.addWidget(self.banner)

        self.attention_section = AttentionBoardSection(self.widget, on_dismiss_failed=on_dismiss_failed)
        layout.addWidget(self.attention_section.banner)

        self.running_section = RunningBoardSection(self.widget)
        layout.addWidget(self.running_section.banner)

        self.quota_strip = QuotaOverviewStrip(self._open_quota_settings)
        self.quota_strip.attach_to(layout)

        layout.addLayout(section_header("最近活动", "实时事件流"))
        activity_card, activity_box = card(spacing=6, margins=(16, 14, 16, 14))
        self.events = EnhancedActivityFeed()
        activity_box.addWidget(self.events)
        layout.addWidget(activity_card)
        layout.addStretch()

    def set_onboarding_collapsed_setting(self, collapsed: bool) -> None:
        self._onboarding_collapsed = bool(collapsed)
        if collapsed:
            self._onboarding_force_open = False
        self._sync_onboarding_visibility()

    def collapse_onboarding(self) -> None:
        self._onboarding_collapsed = True
        self._onboarding_force_open = False
        self._sync_onboarding_visibility()
        self._on_onboarding_collapsed_changed(True)

    def reopen_onboarding(self) -> None:
        self._onboarding_collapsed = False
        self._onboarding_force_open = True
        self._sync_onboarding_visibility()
        self._on_onboarding_collapsed_changed(False)

    def _sync_onboarding_visibility(self) -> None:
        show = self._onboarding_force_open or (self._last_done_count < 3 and not self._onboarding_collapsed)
        self.onboarding_card.set_shown(show)
        self.reopen_onboarding_btn.setVisible(not show)

    def _sync_agent_badges(self, connected_ids: list[str], awaiting_ids: list[str]) -> None:
        ordered = list(dict.fromkeys(connected_ids + awaiting_ids))
        for i, badge in enumerate(self._agent_badges):
            if i < len(ordered):
                aid = ordered[i]
                badge.set_agent(aid, active=(aid in connected_ids))
                badge.setToolTip(agent_display_name(aid))
                badge.show()
            else:
                badge.hide()

    def _format_endpoint(self, data: dict, board: dict) -> str:
        monitoring = data.get("monitoring") is True
        raw_mode = data.get("mode")
        ep = str(board.get("listen_endpoint") or "").strip()
        if not ep and raw_mode == "lan" and data.get("lan_running") and data.get("lan_host") and data.get("lan_port"):
            ep = f"{data['lan_host']}:{data['lan_port']}"
        if raw_mode == "remote":
            prefix = "远程中继（投递中）" if monitoring else "远程中继（已暂停）"
            return f"{prefix} · {ep}" if ep else prefix
        if monitoring and ep:
            return f"监听地址 · {ep}"
        return "监听未启动 · 开启监控后绑定局域网端口"

    def render(self, data):
        monitoring = data.get("monitoring") is True
        raw_mode = data.get("mode")
        mode = MODE_NAMES.get(raw_mode)
        board = data.get("board_summary") if isinstance(data.get("board_summary"), dict) else {}
        set_pill(self.state, "● 监控中" if monitoring else "○ 已停止监控", "running" if monitoring else "neutral")
        set_pill(self.mode, f"↔ {mode}" if mode else "◌ 连接方式待确认", "good" if mode else "neutral")
        self.endpoint_label.setText(self._format_endpoint(data, board))

        want_primary, want_subtle = (not monitoring), monitoring
        if self.toggle.property("primary") != want_primary or self.toggle.property("subtleStop") != want_subtle:
            self.toggle.setProperty("primary", want_primary)
            self.toggle.setProperty("subtleStop", want_subtle)
            self.toggle.style().unpolish(self.toggle)
            self.toggle.style().polish(self.toggle)
        if self.toggle.status != "loading":
            self.toggle.setText("停止监控" if monitoring else "开启监控")

        connected_raw = data.get("agents_connected")
        awaiting_raw = data.get("agents_awaiting_trust")
        connected_ids = [item for item in (connected_raw or []) if isinstance(item, str) and item]
        awaiting_ids = [
            item for item in (awaiting_raw or [])
            if isinstance(item, str) and item and item not in connected_ids
        ]
        if isinstance(connected_raw, list):
            display_items = list(dict.fromkeys(agent_display_name(item) for item in connected_ids))
            for item in dict.fromkeys(awaiting_ids):
                display_items.append(f"{agent_display_name(item)}（待信任）")
            agents_text = "、".join(display_items) if display_items else "暂未接入"
            self._sync_agent_badges(connected_ids, awaiting_ids)
        elif type(connected_raw) in {int, str}:
            agents_text = str(connected_raw)
            self._sync_agent_badges([], [])
        else:
            agents_text = "等待确认"
            self._sync_agent_badges([], [])
        phones = data.get("paired_phone_count")
        self.agents.setText(agents_text)
        self.agents.setMinimumHeight(0)
        self.agents.updateGeometry()
        self.agents_tile.updateGeometry()
        if self.agents_tile.parentWidget() is not None and self.agents_tile.parentWidget().layout() is not None:
            self.agents_tile.parentWidget().layout().activate()
        if type(phones) is int:
            self.phones.set_value(phones)
        else:
            self.phones.setText("等待确认")

        step1_done = bool(connected_ids)
        step2_done = monitoring
        step3_done = (raw_mode == "remote") or (type(phones) is int and phones > 0)
        self._last_done_count = int(step1_done) + int(step2_done) + int(step3_done)
        self.onboarding_chip.setText(f"{self._last_done_count} / 3 已完成")
        if step1_done:
            set_pill(self.step1_pill, "✓ 已完成", "good")
            self.step1_desc.setText("本地 Agent 已接入就绪")
        elif awaiting_ids:
            set_pill(self.step1_pill, "◐ 待信任", "warn")
            self.step1_desc.setText("请在对应应用中确认信任后，前往「Agent」页点击检查接入")
        else:
            set_pill(self.step1_pill, "第 1 步", "neutral")
            self.step1_desc.setText("在「Agent」页启用本机 AI 编程应用的只读接入")
        set_pill(self.step2_pill, "✓ 已完成" if step2_done else "第 2 步", "good" if step2_done else "neutral")
        self.step2_desc.setText(
            "只读采集与监听已启动" if step2_done else "点击上方卡片中的「开启监控」启动本机只读采集与监听"
        )
        set_pill(self.step3_pill, "✓ 已完成" if step3_done else "第 3 步", "good" if step3_done else "neutral")
        self._sync_auto_discover(board, connected_ids)
        self._sync_onboarding_visibility()

        self.attention_section.render(
            board.get("attention_items") or [],
            int(board.get("pending_count") or 0),
            int(board.get("failed_count") or 0),
            int(board.get("read_failed_count") or 0),
        )
        self.running_section.render(
            board.get("running_items") or [],
            int(board.get("running_count") or 0),
        )
        if isinstance(board.get("quota_items"), list) and board["quota_items"]:
            self.quota_strip.render(board["quota_items"])

        events = []
        for event in (data.get("recent_events") or [])[:8]:
            if isinstance(event, dict):
                payload = event.get("payload")
                source = event.get("source") or (payload.get("source") if isinstance(payload, dict) else None)
                agent = agent_display_name(source, fallback="已接入的 Agent")
                raw_kind = str(event.get("kind") or event.get("type") or "")
                kind_lbl = EVENT_NAMES.get(raw_kind, "收到活动")
                stamp = time_label(event.get("observed_at") or event.get("ts") or event.get("at"))
                title = str(event.get("title") or "").strip()
                proj = str(event.get("project_name") or "").strip()
                detail = f"{proj} — {title}" if (proj and title and proj not in title) else (title or proj)
                events.append({
                    "source": source, "stamp": stamp, "agent": agent,
                    "raw_kind": raw_kind, "kind_label": kind_lbl, "detail": detail,
                })
        self.events.set_events(events)

    def unavailable(self, state):
        set_pill(self.state, f"◌ {state}", "neutral")
        set_pill(self.mode, "◌ 连接方式待确认", "neutral")
        self.endpoint_label.setText("监听地址 · 等待连接监控服务")
        self.agents.setText("等待确认")
        self._sync_agent_badges([], [])
        self.phones.setText("等待确认")
        self.events.setText("等待监控服务连接")
        self.attention_section.render([], 0, 0)
        self.running_section.render([], 0)
        self.auto_discover_card.set_shown(False, instant=True)
        self.onboarding_card.set_shown(False, instant=True)
        self.reopen_onboarding_btn.hide()

    def _trigger_enable_all(self) -> None:
        if self._on_enable_all is not None:
            self._on_enable_all()

    def show_batch_enable_feedback(self, text: str, *, tone: str = "good") -> None:
        from desktop_ui.theme_palette import current_palette
        p = current_palette()
        color = {"good": p.ended, "warn": p.attention, "error": p.failed}.get(tone, p.text_secondary)
        self._batch_feedback_latched = text
        self.discover_feedback_lbl.setStyleSheet(f"color: {color};")
        self.discover_feedback_lbl.setText(text)
        self.discover_feedback_lbl.setVisible(bool(text))
        if text:
            self.auto_discover_card.set_shown(True)
            self.auto_discover_card.refresh_height()

    def _sync_auto_discover(self, board: dict, connected_ids: list[str]) -> None:
        installed = [x for x in (board.get("installed_agents") or []) if isinstance(x, str) and x]
        enableable = [x for x in (board.get("enableable_agents") or []) if isinstance(x, str) and x]
        repairable = [x for x in (board.get("repairable_agents") or []) if isinstance(x, str) and x]
        initial_done = board.get("initial_onboarding_done") is True

        show = bool(enableable) or (not initial_done and bool(installed) and not connected_ids) or bool(self._batch_feedback_latched)
        if not show:
            self.auto_discover_card.set_shown(False)
            return

        target_ids = enableable if enableable else installed
        names = "、".join(dict.fromkeys(agent_display_name(aid) for aid in target_ids))
        if enableable:
            self.discover_title_lbl.setText(f"已自动发现 {len(enableable)} 个本机 Agent")
            self.discover_desc_lbl.setText(
                f"检测到 {names} 已安装，点击下方按钮可一键开启严格只读活动接入（不干预审批或运行）。"
            )
            set_pill(self.discover_pill, f"{len(enableable)} 待接入", "running")
            self.enable_all_btn.show()
        else:
            self.discover_title_lbl.setText(f"已自动发现 {len(installed)} 个本机 Agent")
            self.discover_desc_lbl.setText(
                f"本机已安装 {names}。" if names else "已完成本机 Agent 自动扫描。"
            )
            set_pill(self.discover_pill, "✓ 已完成扫描", "good")
            self.enable_all_btn.setVisible(not initial_done and bool(installed))

        if repairable:
            self.discover_repair_btn.setText(f"前往修复 ({len(repairable)})")
            self.discover_repair_btn.show()
        else:
            self.discover_repair_btn.hide()
        self.auto_discover_card.set_shown(True)
        self.auto_discover_card.refresh_height()

    def show_error(self, message=None, action=None):
        if message:
            self.error.setText(f"⚠ {message}")
            self.recover.setVisible(bool(action))
            self.recover.setText(action or "重试")
        self.banner.set_shown(bool(message))
