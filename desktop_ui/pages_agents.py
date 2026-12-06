from functools import partial

from PySide6.QtWidgets import QFrame, QHBoxLayout, QVBoxLayout

from desktop_ui.ipc_transport import Endpoint
from desktop_ui.widgets import button, label, page, set_pill, time_label


AGENT_STATES = {
    "not_installed": ("○ 未安装", "neutral"),
    "not_enabled": ("○ 未启用", "neutral"),
    "awaiting_trust": ("◐ 等待信任确认", "warn"),
    "connected_idle": ("✓ 已接入，等待活动", "good"),
    "connected_active": ("● 运行中", "good"),
    "error": ("⚠ 异常", "bad"),
}
ACTIONS = (
    ("启用", "enable", "can_enable"),
    ("检查接入", "check", "installed"),
    ("修复", "repair", "can_repair"),
    ("撤销接入", "disable", "can_disable"),
)
GUIDANCE = {
    "not_installed": "安装对应的应用后，再检查接入。",
    "not_enabled": "启用后，AgentMonitor 将接收这个应用上报的活动。",
    "awaiting_trust": "在对应的应用中确认信任后，点击「检查接入」。",
    "connected_idle": "开始一个新会话后，这里会显示收到的活动。",
    "connected_active": "已收到这个应用的活动。",
    "error": "可以尝试修复接入，或打开诊断信息查看详情。",
}


class AgentsPage:
    def __init__(self, perform):
        self.perform = perform
        self.widget, layout = page("Agent", "管理这台电脑上各个应用的监控接入。")
        self.rows = QVBoxLayout()
        self.rows.setSpacing(12)
        layout.addLayout(self.rows)
        layout.addStretch()
        self._agents = None
        self.render([])

    def render(self, agents):
        if agents == self._agents:
            return
        self._agents = agents
        while self.rows.count():
            self.rows.takeAt(0).widget().deleteLater()
        if not agents:
            self.rows.addWidget(label("等待检查这台电脑上的 Agent。", style="muted"))
        for agent in agents:
            card = QFrame()
            card.setProperty("card", True)
            box = QVBoxLayout(card)
            title = QHBoxLayout()
            title.addWidget(label(agent["name"], style="section"), stretch=1)
            state = label(style="pill")
            status = agent.get("status")
            set_pill(state, *AGENT_STATES.get(status, ("◌ 状态待确认", "neutral")))
            title.addWidget(state)
            box.addLayout(title)
            guidance = GUIDANCE.get(status, "请检查接入状态。")
            if status == "awaiting_trust" and agent["id"].startswith("codex"):
                guidance = "打开 Codex 的 /hooks，确认信任 AgentMonitor 的接入后，点击「检查接入」。"
            box.addWidget(label(guidance, style="muted"))
            if agent.get("last_signal_at"):
                box.addWidget(label(f"最近活动 · {time_label(agent['last_signal_at'])}", style="muted"))
            actions = QHBoxLayout()
            for text, operation, flag in ACTIONS:
                control = button(text, partial(self._act, agent["id"], operation))
                control.setAccessibleName(f"{agent['name']} · {text}")
                control.setEnabled(agent.get(flag) is True)
                actions.addWidget(control)
            actions.addStretch()
            box.addLayout(actions)
            self.rows.addWidget(card)

    def _act(self, agent_id, action):
        self.perform(Endpoint.AGENT_ACTION, item=agent_id, action=action)
