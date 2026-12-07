"""Status overview page matching Android Overview Soft Glass card hierarchy."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from desktop_ui.brand_icons import BRAND_ORDER, AgentBadgeWidget, agent_display_name, resolve_brand
from desktop_ui.controls import StatusButton
from desktop_ui.motion import AnimatedBanner
from desktop_ui.widgets import (
    AnimatedStatusPill, SlidingNumber, button, card, label, meta_tile, page, section_header,
    set_pill, time_label,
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


def _step_row(title_text: str, desc_text: str, pill_text: str, action_text: str, callback):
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
    act = button(action_text, callback)
    row.addWidget(act)
    return tile, pill, desc, act


class _ActivityFeed(QWidget):
    """Structured recent activity list keeping .text() compatibility for tests."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._plain = "等待活动"
        self._box = QVBoxLayout(self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(2)
        self._empty = label("等待活动", style="muted", mono=True)
        self._box.addWidget(self._empty)
        self._rows: list[tuple[QWidget, AgentBadgeWidget, QLabel, QLabel]] = []

    def text(self) -> str:
        return self._plain

    def setText(self, text: str) -> None:
        self._plain = text
        for row_w, _, _, _ in self._rows:
            row_w.hide()
        self._empty.setText(text)
        self._empty.show()

    def set_events(self, entries: list[tuple[str | None, str, str, str]]) -> None:
        if not entries:
            self.setText("暂无活动")
            return
        self._plain = "\n".join(f"{stamp}  ·  {agent}  ·  {kind}" for _, stamp, agent, kind in entries)
        self._empty.hide()
        while len(self._rows) < len(entries):
            row_w = QWidget()
            r = QHBoxLayout(row_w)
            r.setContentsMargins(0, 0, 0, 0)
            r.setSpacing(4)
            badge = AgentBadgeWidget(None, size=34, glyph_size=20)
            stamp_lbl = label("", style="caption", mono=True)
            stamp_lbl.setWordWrap(False)
            desc_lbl = label("", style="muted")
            r.addWidget(badge, alignment=Qt.AlignmentFlag.AlignVCenter)
            r.addWidget(stamp_lbl, alignment=Qt.AlignmentFlag.AlignVCenter)
            r.addWidget(desc_lbl, stretch=1, alignment=Qt.AlignmentFlag.AlignVCenter)
            self._box.addWidget(row_w)
            self._rows.append((row_w, badge, stamp_lbl, desc_lbl))
        for idx, (row_w, badge, stamp_lbl, desc_lbl) in enumerate(self._rows):
            if idx < len(entries):
                src, stamp, agent, kind = entries[idx]
                badge.set_agent(src)
                stamp_lbl.setText(stamp)
                desc_lbl.setText(f"{agent}  ·  {kind}")
                row_w.show()
            else:
                row_w.hide()


class StatusPage:
    def __init__(self, toggle, recover, open_agents=None, open_devices=None):
        self._open_agents = open_agents or (lambda: None)
        self._open_devices = open_devices or (lambda: None)
        self.widget, layout = page("状态", "查看这台电脑的只读监控状态与最近活动。", chip_text="V1 只读")

        summary, box = card(elevated=True, spacing=12)
        pills = QHBoxLayout()
        pills.setSpacing(8)
        self.state = AnimatedStatusPill("◌ 正在连接", "neutral")
        self.mode = AnimatedStatusPill("◌ 连接方式待确认", "neutral")
        pills.addWidget(self.state)
        pills.addWidget(self.mode)
        pills.addStretch()
        box.addLayout(pills)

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

        ob_inner, ob_box = card(spacing=8)
        ob_head = QHBoxLayout()
        ob_head.setSpacing(8)
        ob_head.addWidget(label("三步快速上手", style="section"), stretch=1)
        self.onboarding_chip = label("0 / 3 已完成", style="chip")
        ob_head.addWidget(self.onboarding_chip)
        ob_box.addLayout(ob_head)
        t1, self.step1_pill, self.step1_desc, self.step_agents_btn = _step_row(
            "1. 接入本地 Agent", "在「Agent」页启用本机 AI 编程应用的只读接入",
            "第 1 步", "前往 Agent", self._open_agents,
        )
        t2, self.step2_pill, self.step2_desc, self.step_monitor_btn = _step_row(
            "2. 开启监控", "启动本机只读事件采集与连接监听",
            "第 2 步", "开启监控", toggle,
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

        layout.addLayout(section_header("最近活动", "实时事件流"))
        activity_card, activity_box = card(spacing=6, margins=(16, 14, 16, 14))
        self.events = _ActivityFeed()
        activity_box.addWidget(self.events)
        layout.addWidget(activity_card)
        layout.addStretch()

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

    def render(self, data):
        monitoring = data.get("monitoring") is True
        raw_mode = data.get("mode")
        mode = MODE_NAMES.get(raw_mode)
        set_pill(self.state, "● 监控中" if monitoring else "○ 已停止监控", "running" if monitoring else "neutral")
        set_pill(self.mode, f"↔ {mode}" if mode else "◌ 连接方式待确认", "good" if mode else "neutral")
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
        done_count = int(step1_done) + int(step2_done) + int(step3_done)
        self.onboarding_chip.setText(f"{done_count} / 3 已完成")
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
        self.step_monitor_btn.setText("已开启" if step2_done else "开启监控")
        set_pill(self.step3_pill, "✓ 已完成" if step3_done else "第 3 步", "good" if step3_done else "neutral")
        self.onboarding_card.set_shown(done_count < 3)

        events = []
        for event in (data.get("recent_events") or [])[:8]:
            if isinstance(event, dict):
                payload = event.get("payload")
                source = event.get("source") or (payload.get("source") if isinstance(payload, dict) else None)
                agent = agent_display_name(source, fallback="已接入的 Agent")
                kind = EVENT_NAMES.get(event.get("kind") or event.get("type"), "收到活动")
                stamp = time_label(event.get("observed_at") or event.get("ts") or event.get("at"))
                events.append((source, stamp, agent, kind))
        self.events.set_events(events)

    def unavailable(self, state):
        set_pill(self.state, f"◌ {state}", "neutral")
        set_pill(self.mode, "◌ 连接方式待确认", "neutral")
        self.agents.setText("等待确认")
        self._sync_agent_badges([], [])
        self.phones.setText("等待确认")
        self.events.setText("等待监控服务连接")
        self.onboarding_card.set_shown(False, instant=True)

    def show_error(self, message=None, action=None):
        if message:
            self.error.setText(f"⚠ {message}")
            self.recover.setVisible(bool(action))
            self.recover.setText(action or "重试")
        self.banner.set_shown(bool(message))
