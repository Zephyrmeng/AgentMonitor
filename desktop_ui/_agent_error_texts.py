"""Localized Chinese detail mappings for multi-agent hook onboarding errors."""
from __future__ import annotations

import re

_ACTION_CMD_RE = re.compile(r"(?:Run:|请先执行：)\s*([^\r\n]+)$")

ERROR_DETAILS: dict[str, str] = {
    "Managed hooks are missing.": "托管的 Hook 条目缺失",
    "Managed hooks need an update for this version.": "托管的 Hook 配置需随版本升级补全",
    "The packaged helper command has changed or is unavailable.": "Hook 辅助程序路径已变更或不可用",
    "Hook helper is unavailable. Restore the packaged helper and retry.": "Hook 辅助程序不可用，请恢复完整应用包后重试",
    "Hook ownership metadata is corrupt. Restore the ownership backup.": "Hook 所有权记录已损坏",
    "Ownership records are corrupt. Restore managed-hooks.json from a backup.": "本地所有权记录文件（managed-hooks.json）已损坏",
    "Could not read or update the hook configuration.": "无法读取或更新 Hook 配置文件",
    "Agent config directory changed. Restore the recorded path before editing hooks.": "Agent 配置目录路径已变更，请先恢复原配置路径",
    "A managed hook was edited, moved, or duplicated. Restore it before retrying.": "托管的 Hook 条目已被外部修改、移位或重复",
    "The managed Antigravity group was edited. Restore it before retrying.": "Antigravity 托管 Hook 组已被外部修改",
    "A managed Kimi hook was edited. Restore it before retrying.": "托管的 Kimi Hook 条目已被外部修改",
    "A managed Kimi hook was duplicated. Restore it before retrying.": "托管的 Kimi Hook 条目存在重复",
    "An identical hook has no ownership record. Review it in the agent settings.": "配置文件中已存在无归属记录的相同 Hook",
    "An identical hook has no ownership record. Review it in ~/.kimi-code/config.toml.": "~/.kimi-code/config.toml 中已存在无归属记录的相同 Hook",
    "An unowned hook occupies the managed slot. Review the agent settings.": "配置文件中已存在未托管的相同 Hook",
    "An unowned Kimi hook occupies the managed slot. Review ~/.kimi-code/config.toml.": "~/.kimi-code/config.toml 中已存在未托管的相同 Hook",
    "Claude Code settings disable user hooks. Check the agent's hook policy.": "Claude Code 配置禁用了用户级 Hook",
    "Claude Code managed policy disables user hooks. Check managed-settings.json.": "Claude Code 系统托管策略禁用了用户级 Hook，请核对 managed-settings.json",
    "WorkBuddy settings disable user hooks. Check ~/.workbuddy/settings.json.": "WorkBuddy 配置禁用了用户级 Hook，请核对 ~/.workbuddy/settings.json",
    "Qwen Code settings disable user hooks (disableAllHooks=true).": "Qwen Code 配置禁用了用户级 Hook（disableAllHooks=true）",
    "Qoder settings disable user hooks. Check ~/.qoder/settings.json.": "Qoder 配置禁用了用户级 Hook，请核对 ~/.qoder/settings.json（或 ~/.qoder-cn/settings.json）",
    "ZCode settings disable hooks (hooks.enabled=false). Enable hooks in ~/.zcode/cli/config.json.": "ZCode 未启用 Hooks（hooks.enabled=false），请在 ~/.zcode/cli/config.json 开启",
    "An active manual 'agent_monitor' hook group exists in hooks.json and would duplicate events with 'agent_monitor_desktop'. Remove the manual group before enabling desktop hooks.":
        "hooks.json 中已存在手动 agent_monitor 组，启用桌面托管会重复上报，请先移除手动组",
    "Agent Monitor hooks are disabled in Codex. Enable them in Codex Hooks settings.": "Codex 中已禁用 AgentMonitor Hook，请在 Codex Hooks 设置中重新启用",
    "DeepSeek Harness hook bridge '@deepseek-ai/dsh-hooks-claude-code' is not installed. Run: dsh plugin --profile default add @deepseek-ai/dsh-hooks-claude-code":
        "未检测到桥接插件 @deepseek-ai/dsh-hooks-claude-code，请先执行：dsh plugin --profile default add @deepseek-ai/dsh-hooks-claude-code",
    "The managed DeepSeek Harness block in cordis.patch.yml was edited. Restore it before retrying.":
        "cordis.patch.yml 中的托管块（id: agent-monitor-hooks）已被外部修改",
    "A managed DeepSeek Harness patch block was duplicated in cordis.patch.yml. Restore it before retrying.":
        "cordis.patch.yml 中的托管块（id: agent-monitor-hooks）存在重复",
    "An unowned 'agent-monitor-hooks' entry exists in cordis.patch.yml. Review ~/.dsh/cordis.patch.yml.":
        "~/.dsh/cordis.patch.yml 中已存在未托管的 agent-monitor-hooks 条目",
    "An unowned agent-monitor-hooks.json already exists in $DSH_HOME. Review ~/.dsh/agent-monitor-hooks.json.":
        "~/.dsh/agent-monitor-hooks.json 中已存在未托管的配置",
    "Existing cordis.patch.yml has an unsupported YAML layout. Edit it manually.":
        "现有 cordis.patch.yml 顶层 YAML 结构不受自动改写支持，请先手动整理为标准列表格式",
}


def extract_actionable_command(raw: object) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    matched = _ACTION_CMD_RE.search(text)
    if matched:
        return matched.group(1).strip()
    translated = ERROR_DETAILS.get(text, "")
    matched = _ACTION_CMD_RE.search(translated)
    return matched.group(1).strip() if matched else ""
