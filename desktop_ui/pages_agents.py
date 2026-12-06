"""Local coding agent onboarding page using Soft Glass grouped cards."""
from functools import partial

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout

from desktop_ui.ipc_transport import Endpoint
from desktop_ui.widgets import button, card, diagnostic_text, label, page, set_pill, time_label


AGENT_STATES = {
    "not_installed": ("○ 未安装", "neutral"),
    "not_enabled": ("○ 未启用", "neutral"),
    "awaiting_trust": ("◐ 等待信任确认", "warn"),
    "connected_idle": ("✓ 已接入，等待活动", "good"),
    "connected_active": ("● 运行中", "running"),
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
}


class AgentsPage:
    def __init__(self, perform):
        self.perform = perform
        self.widget, layout = page("Agent", "管理这台电脑上各个应用的只读监控接入。", chip_text="本地 Hook")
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
            old = self.rows.takeAt(0).widget()
            if old is not None:
                old.hide()
                old.setParent(None)
                old.deleteLater()
        if not agents:
            empty_card, empty_box = card(margins=(16, 14, 16, 14))
            empty_box.addWidget(label("等待检查这台电脑上的 Agent。", style="muted"))
            self.rows.addWidget(empty_card)
        for agent in agents:
            status = agent.get("status")
            item_card, box = card(elevated=(status == "connected_active"), spacing=8)
            title = QHBoxLayout()
            title.setSpacing(8)
            title.addWidget(label(agent["name"], style="section"), stretch=1)
            state = label(style="pill")
            set_pill(state, *AGENT_STATES.get(status, ("◌ 状态待确认", "neutral")))
            title.addWidget(state)
            box.addLayout(title)

            guidance = GUIDANCE.get(status, "请检查接入状态。")
            if status == "awaiting_trust" and agent["id"].startswith("codex"):
                guidance = (
                    "请在 Codex CLI 输入 /hooks，或在 Codex Desktop 打开 Settings → Hooks "
                    "确认信任 AgentMonitor 后，点击「检查接入」。"
                )
            box.addWidget(label(guidance, style="muted"))
            if status == "error":
                parts = []
                if agent.get("detail"):
                    raw_detail = str(agent["detail"])
                    parts.append(ERROR_DETAILS.get(raw_detail, diagnostic_text(raw_detail)))
                if agent.get("config_path"):
                    parts.append(f"配置：{diagnostic_text(agent['config_path'])}")
                if parts:
                    box.addWidget(label(" · ".join(parts), style="caption", mono=True))
            if agent.get("last_signal_at"):
                box.addWidget(label(f"最近活动 · {time_label(agent['last_signal_at'])}", style="caption", mono=True))

            actions = QHBoxLayout()
            actions.setSpacing(8)
            for text, operation, flag in ACTIONS:
                enabled = agent.get(flag) is True
                control = button(
                    text,
                    partial(self._act, agent["id"], operation),
                    primary=(operation == "enable" and enabled),
                    danger=(operation == "disable" and enabled),
                )
                control.setAccessibleName(f"{agent['name']} · {text}")
                control.setEnabled(enabled)
                actions.addWidget(control)
            actions.addStretch()
            box.addLayout(actions)
            self.rows.addWidget(item_card)

    def _act(self, agent_id, action):
        self.perform(Endpoint.AGENT_ACTION, item=agent_id, action=action)
