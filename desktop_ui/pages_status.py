"""Status overview page matching Android Overview Soft Glass card hierarchy."""
from PySide6.QtWidgets import QHBoxLayout, QLabel

from desktop_ui.widgets import button, card, label, meta_tile, page, section_header, set_pill, time_label


MODE_NAMES = {"lan": "局域网", "remote": "远程中继"}
AGENT_NAMES = {
    "codex": "Codex CLI / Desktop", "codex_cli": "Codex CLI", "codex_desktop": "Codex Desktop",
    "claude": "Claude Code", "claude_code": "Claude Code", "antigravity": "Antigravity",
}
EVENT_NAMES = {
    "collector.heartbeat": "收到活动", "activity.confirmed": "活动状态更新",
    "run.observed": "发现运行", "run.started": "开始运行", "run.idle": "进入空闲",
    "run.completed": "运行结束", "run.failed": "运行异常", "run.cancelled": "运行已取消",
    "turn.started": "开始处理", "turn.ended": "处理结束", "turn.failed": "处理异常",
    "tool.started": "开始使用工具", "tool.finished": "工具执行结束", "tool.failed": "工具运行异常",
    "approval.requested": "等待确认", "approval.resolved": "已确认",
    "reply.requested": "等待回复", "reply.received": "收到回复", "stop_failure": "停止时遇到问题",
}


class StatusPage:
    def __init__(self, toggle, recover):
        self.widget, layout = page("状态", "查看这台电脑的只读监控状态与最近活动。", chip_text="V1 只读")

        summary, box = card(elevated=True, spacing=12)
        pills = QHBoxLayout()
        pills.setSpacing(8)
        self.state = label("◌ 正在连接", style="pill")
        self.mode = label("◌ 连接方式待确认", style="pill")
        pills.addWidget(self.state)
        pills.addWidget(self.mode)
        pills.addStretch()
        box.addLayout(pills)

        tiles = QHBoxLayout()
        tiles.setSpacing(10)
        self.agents = label("等待确认", style="metric")
        self.phones = label("等待确认", style="metric")
        tiles.addWidget(meta_tile("已接入的 Agent", self.agents), stretch=3)
        tiles.addWidget(meta_tile("已配对手机", self.phones), stretch=2)
        box.addLayout(tiles)

        self.toggle = button("开启监控", toggle, primary=True)
        self.toggle.setEnabled(False)
        box.addWidget(self.toggle)
        layout.addWidget(summary)

        self.banner, banner_box = card(spacing=8, margins=(14, 12, 14, 12))
        banner_row = QHBoxLayout()
        banner_row.setSpacing(10)
        self.error = label("", style="pill")
        banner_row.addWidget(self.error, stretch=1)
        self.recover = button("重试", recover)
        banner_row.addWidget(self.recover)
        banner_box.addLayout(banner_row)
        layout.addWidget(self.banner)
        self.banner.hide()

        layout.addLayout(section_header("最近活动", "实时事件流"))
        activity_card, activity_box = card(spacing=6, margins=(16, 14, 16, 14))
        self.events: QLabel = label("等待活动", style="muted", mono=True)
        activity_box.addWidget(self.events)
        layout.addWidget(activity_card)
        layout.addStretch()

    def render(self, data):
        monitoring = data.get("monitoring") is True
        mode = MODE_NAMES.get(data.get("mode"))
        set_pill(self.state, "● 监控中" if monitoring else "○ 已停止监控", "running" if monitoring else "neutral")
        set_pill(self.mode, f"↔ {mode}" if mode else "◌ 连接方式待确认", "good" if mode else "neutral")
        self.toggle.setText("停止监控" if monitoring else "开启监控")

        agents = data.get("agents_connected")
        if isinstance(agents, list):
            connected = "、".join(dict.fromkeys(
                AGENT_NAMES[item] for item in agents if isinstance(item, str) and item in AGENT_NAMES
            ))
            agents = connected or (f"{len(agents)} 个" if agents else "暂未接入")
        phones = data.get("paired_phone_count")
        self.agents.setText(str(agents) if type(agents) in {int, str} else "等待确认")
        self.phones.setText(str(phones) if type(phones) is int else "等待确认")

        events = []
        for event in (data.get("recent_events") or [])[:8]:
            if isinstance(event, dict):
                payload = event.get("payload")
                source = event.get("source") or (payload.get("source") if isinstance(payload, dict) else None)
                agent = AGENT_NAMES.get(source, "已接入的 Agent")
                kind = EVENT_NAMES.get(event.get("kind") or event.get("type"), "收到活动")
                stamp = time_label(event.get("observed_at") or event.get("ts") or event.get("at"))
                events.append(f"{stamp}  ·  {agent}  ·  {kind}")
        self.events.setText("\n".join(events) if events else "暂无活动")

    def unavailable(self, state):
        set_pill(self.state, f"◌ {state}", "neutral")
        set_pill(self.mode, "◌ 连接方式待确认", "neutral")
        self.agents.setText("等待确认")
        self.phones.setText("等待确认")
        self.events.setText("等待监控服务连接")

    def show_error(self, message=None, action=None):
        self.banner.setVisible(bool(message))
        if message:
            set_pill(self.error, f"⚠ {message}", "bad")
            self.recover.setVisible(bool(action))
            self.recover.setText(action or "重试")
