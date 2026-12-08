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
    "CodeBuddy settings disable user hooks. Check ~/.codebuddy/settings.json.": "CodeBuddy CLI 配置禁用了用户级 Hook，请核对 ~/.codebuddy/settings.json",
    "Qwen Code settings disable user hooks (disableAllHooks=true).": "Qwen Code 配置禁用了用户级 Hook（disableAllHooks=true）",
    "Qoder settings disable user hooks. Check ~/.qoder/settings.json.": "Qoder 配置禁用了用户级 Hook，请核对 ~/.qoder/settings.json（或 ~/.qoder-cn/settings.json）",
    "ZCode settings disable hooks (hooks.enabled=false). Enable hooks in ~/.zcode/cli/config.json.": "ZCode 未启用 Hooks（hooks.enabled=false），请在 ~/.zcode/cli/config.json 开启",
    "An active manual 'agent_monitor' hook group exists in hooks.json and would duplicate events with 'agent_monitor_desktop'. Remove the manual group before enabling desktop hooks.":
        "hooks.json 中已存在手动 agent_monitor 组，启用桌面托管会重复上报，请先移除手动组",
    "Agent Monitor hooks are disabled in Codex. Enable them in Codex Hooks settings.": "Codex 中已禁用 AgentMonitor Hook，请在 Codex Hooks 设置中重新启用",
    "DeepSeek Harness hook bridge '@deepseek-ai/dsh-hooks-claude-code' is not installed. Run: dsh plugin --profile default add @deepseek-ai/dsh-hooks-claude-code":
        "未检测到桥接插件 @deepseek-ai/dsh-hooks-claude-code，请先执行：dsh plugin --profile default add @deepseek-ai/dsh-hooks-claude-code",
    "DeepSeek Harness hook bridge '@deepseek-ai/dsh-hooks-claude-code' is not installed. Run: dsh plugin --profile web add @deepseek-ai/dsh-hooks-claude-code@<dsh-version>":
        "当前 Profile 缺少桥接插件 @deepseek-ai/dsh-hooks-claude-code，可点击「修复」自动切换为免插件只读监控，或执行：dsh plugin --profile web add @deepseek-ai/dsh-hooks-claude-code@<你的dsh版本号>",
    "DeepSeek Harness hook bridge '@deepseek-ai/dsh-hooks-claude-code' 0.0.1 is incompatible with DSH 0.2.x. Upgrade the plugin to match your dsh version or click Repair to switch to plugin-free monitoring.":
        "检测到不兼容的旧版桥接插件 0.0.1（在 DSH 0.2.x 下会触发 cordis 崩溃），请点击「修复」清理旧补丁并切回免插件监控，或将插件升级至与 dsh 一致的版本",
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
    "Invalid TOML syntax in Kimi config.toml.":
        "Kimi 配置文件（config.toml）存在 TOML 语法错误，请点击下方「打开配置文件」检查括号、引号或键值格式后重试",
    "Could not parse a [[hooks]] block in Kimi config.toml.":
        "无法解析 Kimi config.toml 中的 [[hooks]] 配置块，请打开配置文件核对语法格式后重试",
    "Unexpected [[hooks]] block structure in Kimi config.toml.":
        "Kimi config.toml 中的 [[hooks]] 结构异常，请确保每个 [[hooks]] 均为标准表数组段落",
    "Kimi config.toml exceeds the supported size.":
        "Kimi config.toml 文件体积超出安全上限（1 MB），请打开配置文件检查内容是否异常膨胀",
    "Kimi config.toml is not valid UTF-8.":
        "Kimi config.toml 不是有效的 UTF-8 编码文件，请将其保存为 UTF-8 编码后重试",
    "Existing 'hooks' field in Kimi config.toml must be an array of tables.":
        "Kimi config.toml 中的 hooks 字段须为 [[hooks]] 表数组格式，请打开配置文件调整后重试",
    "Inline hooks array in Kimi config.toml cannot be edited safely; use [[hooks]] tables.":
        "Kimi config.toml 使用了内联 hooks = [...] 写法，为避免丢失注释请改为 [[hooks]] 表段落格式",
    "Kimi [[hooks]] entry violates strict 4-key schema.":
        "Kimi [[hooks]] 条目包含未受支持的字段，仅允许 event / command / timeout / matcher",
    "Kimi [[hooks]] must omit matcher for wildcard matching (matcher='*' is invalid regex).":
        "Kimi [[hooks]] 通配匹配须省略 matcher 字段（matcher='*' 非合法正则），请打开配置文件移除该行",
    "TOML parsing requires Python 3.11+ (tomllib) or 'tomli' on Python 3.10.":
        "当前运行环境缺少 TOML 解析模块（需 Python 3.11+ tomllib 或安装 tomli）",
}


def translate_agent_error(raw: object) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text in ERROR_DETAILS:
        return ERROR_DETAILS[text]
    lower = text.lower()
    if "kimi" in lower and ("toml" in lower or "config.toml" in lower):
        return "Kimi 配置文件（config.toml）格式异常，请点击「打开配置文件」检查 TOML 语法与 [[hooks]] 段落后重试"
    return None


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


AGENT_STATES = {
    "not_installed": ("○ 未安装", "neutral"),
    "not_enabled": ("○ 未启用", "neutral"),
    "awaiting_trust": ("◐ 等待信任确认", "warn"),
    "connected_idle": ("✓ 已接入，等待活动", "good"),
    "connected_active": ("● 运行中", "running"),
    "error": ("⚠ 异常", "bad"),
}
STATUS_RANK = {
    "connected_active": 0,
    "error": 1,
    "awaiting_trust": 2,
    "connected_idle": 3,
    "not_enabled": 4,
    "not_installed": 5,
}
ACTIONS = (
    ("启用", "enable", "can_enable"),
    ("检查接入", "check", "installed"),
    ("修复", "repair", "can_repair"),
    ("撤销接入", "disable", "can_disable"),
)
LOADING_LABELS = {"enable": "启用中…", "check": "检查中…", "repair": "修复中…", "disable": "撤销中…"}
GUIDANCE = {
    "not_installed": "安装对应的应用后，再检查接入。",
    "not_enabled": "启用后，AgentMonitor 将以只读方式接收这个应用上报的活动。",
    "awaiting_trust": "在对应的应用中确认信任后，点击「检查接入」。",
    "connected_idle": "开始一个新会话后，这里会显示收到的活动。",
    "connected_active": "已收到这个应用的实时活动。",
}


def resolve_agent_guidance(agent: dict, meta) -> str:
    status, custom = agent.get("status"), str(agent.get("guidance") or "").strip()
    if status == "awaiting_trust" and meta.awaiting_trust_guidance:
        return meta.awaiting_trust_guidance
    if status in ("connected_idle", "connected_active") and custom:
        return custom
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


def format_batch_enable_outcome(result: dict, display_name_fn) -> tuple[str, str, str]:
    """Return (inline_text, toast_text, tone) for POST /ipc/v1/agents/enable-all response."""
    enabled = [str(x) for x in (result.get("enabled") or []) if x]
    errors = [e for e in (result.get("errors") or []) if isinstance(e, dict)]
    defer_hints = result.get("defer_hints") if isinstance(result.get("defer_hints"), dict) else {}

    parts: list[str] = []
    if enabled:
        names = "、".join(display_name_fn(aid) for aid in enabled)
        parts.append(f"✓ 已一键接入 {len(enabled)} 个应用（{names}）")
    else:
        parts.append("当前没有需要新启用的本机 Agent")
    for hint in defer_hints.values():
        if isinstance(hint, str) and hint.strip():
            parts.append(hint.strip())
    if errors:
        err_names = "、".join(display_name_fn(e.get("id")) for e in errors)
        parts.append(f"另有 {len(errors)} 项需手动处理（{err_names}），请前往「Agent」页查看")

    inline_text = " · ".join(parts)
    if errors and not enabled:
        return inline_text, f"批量接入未完成：{len(errors)} 项需手动处理", "warn"
    if errors or defer_hints:
        toast = f"已接入 {len(enabled)} 个 Agent（含注意事项）" if enabled else inline_text
        return inline_text, toast, "warn" if errors else "good"
    toast = f"已一键接入 {len(enabled)} 个本机 Agent" if enabled else "所有可接入的本机 Agent 均已启用"
    return inline_text, toast, "good"
