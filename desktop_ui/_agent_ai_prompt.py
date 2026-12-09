"""Read-only, strictly redacted AI troubleshooting prompt builders for Agent cards and Doctor."""
from __future__ import annotations

import sys

from desktop_runtime._agent_hooks import NAMES as _AGENT_NAMES
from desktop_runtime._diag_redactor import redact_diagnostic_text
from desktop_ui._agent_error_texts import translate_agent_error

__all__ = [
    "agent_ai_button_label",
    "build_agent_ai_prompt",
    "build_doctor_ai_prompt",
]

_PLATFORM_NAMES = {
    "darwin": "macOS",
    "win32": "Windows",
    "linux": "Linux",
}
_STATUS_NAMES = {
    "error": "异常（需排查修复）",
    "awaiting_trust": "已写入 Hook，等待在应用内确认信任",
    "not_enabled": "已检测到安装，尚未启用接入",
    "connected_idle": "已接入（等待新会话活动）",
    "connected_active": "已接入（运行中）",
    "not_installed": "未检测到安装",
}
_DISPLAY_NAMES: dict[str, str] = {
    **_AGENT_NAMES,
    "codex": "Codex CLI / Desktop",
    "codex_cli": "Codex CLI",
    "codex_desktop": "Codex Desktop",
    "claude_code": "Claude Code",
    "codebuddy": "WorkBuddy",
    "kimi": "Kimi Code",
    "kimi_cli": "Kimi Code",
    "kimi_code_cli": "Kimi Code CLI",
    "kimi_code_desktop": "Kimi Code Desktop",
    "z_code": "ZCode",
    "qwen": "Qwen Code",
    "qcode": "Qwen Code",
    "qoder_cli": "Qoder",
    "qoder-cn": "Qoder",
    "qoder_cn": "Qoder",
    "dsh": "DeepSeek Harness",
    "deepseek": "DeepSeek Harness",
    "deepseek-harness": "DeepSeek Harness",
    "system_idle": "AgentMonitor",
}


def _agent_display_name(raw_id: str | None) -> str:
    norm = (raw_id or "").strip().lower()
    if not norm:
        return "本地 Agent"
    return _DISPLAY_NAMES.get(norm, raw_id or "本地 Agent")


def _platform_label(platform: str | None) -> str:
    plat = (platform or sys.platform or "").strip().lower()
    if plat.startswith("win"):
        return "Windows"
    if plat.startswith("linux"):
        return "Linux"
    return _PLATFORM_NAMES.get(plat, plat or "Desktop")


def _clean(value: object) -> str:
    return redact_diagnostic_text(str(value or "").strip())


def agent_ai_button_label(agent: dict, *, has_latched_error: bool = False) -> str:
    """Return '复制给 AI 修复' | '复制给 AI 协助' | '' (hidden)."""
    if not isinstance(agent, dict):
        return ""
    status = str(agent.get("status") or "")
    if status == "error" or has_latched_error:
        return "复制给 AI 修复"
    opt_cmd = str(agent.get("optional_command") or "").strip()
    if status == "awaiting_trust" or (status == "not_enabled" and agent.get("installed") is True) or bool(opt_cmd):
        return "复制给 AI 协助"
    return ""


def _format_doctor_issues(doctor_report: dict | None, *, agent_id: str | None = None) -> list[str]:
    if not isinstance(doctor_report, dict):
        return []
    checks = doctor_report.get("checks")
    if not isinstance(checks, list):
        checks = [
            item
            for items in (doctor_report.get("groups") or {}).values()
            if isinstance(items, list)
            for item in items
        ]
    lines: list[str] = []
    for chk in checks:
        if not isinstance(chk, dict):
            continue
        st = str(chk.get("status") or "").upper()
        chk_agent = str(chk.get("agent_id") or "")
        if agent_id:
            if chk_agent != agent_id and st == "PASS":
                continue
            if chk_agent and chk_agent != agent_id:
                continue
        elif st == "PASS":
            continue
        title = _clean(chk.get("title") or chk.get("id"))
        detail = _clean(chk.get("detail"))
        hint = _clean(chk.get("fix_hint"))
        entry = f"- [{st or 'INFO'}] {title}: {detail}"
        if hint:
            entry += f"（建议：{hint}）"
        lines.append(entry)
    return lines[:12]


def _common_guardrails(target_agent_id: str | None = None) -> list[str]:
    repair_cmd = (
        f"agent-monitor-hook setup repair {target_agent_id}"
        if target_agent_id
        else "agent-monitor-hook setup repair <agent_id>"
    )
    verify_cmd = (
        f"agent-monitor-hook setup verify {target_agent_id}"
        if target_agent_id
        else "agent-monitor-hook setup verify <agent_id>"
    )
    return [
        "### 执行约束（请严格遵守）",
        "1. **先做确定性只读排查**：优先运行 `agent-monitor-hook doctor --json` 与 `agent-monitor-hook setup inspect`（若 PATH 中无该命令，可在 AgentMonitor 应用包目录内调用），只读核对配置文件语法、版本与冲突，不要盲目覆盖。",
        "2. **修改前先展示并征得我确认**：在改动任何现有用户配置（如 `settings.json`、`hooks.json`、`config.toml`、`cordis.patch.yml`）或安装外部插件前，先展示拟修改的差异并等我确认；绝不删除我原有的其他自定义 Hook；若涉及 DeepSeek Harness，先核对 `dsh --version` 并只针对具体 profile 操作，勿写入全局根 `cordis.patch.yml`。",
        f"3. **严禁手动篡改托管账本或密钥**：不要手动编辑 AgentMonitor 私有数据目录下的 `managed-hooks.json`、`route.json`、`identity.json` 或 SQLite 文件。修好外部语法/冲突后，请运行 `{repair_cmd}` 与 `{verify_cmd}`，或提示我回到 AgentMonitor 桌面端点击「检查接入 / 修复 / 启用」由桌面端完成托管写入。",
        "4. **控制边界与生效验证**：AgentMonitor 默认只读监控，仅在桌面端主动开启总开关后支持局域网轻量交互控制；修复完成后请提醒我重启对应 Agent 客户端或新开一个会话，触发一次活动以确认状态看板恢复实时更新。",
    ]


def build_agent_ai_prompt(
    agent: dict,
    *,
    doctor_report: dict | None = None,
    platform: str | None = None,
) -> str:
    """Build a zero-secret, copy-ready prompt for the user's coding AI assistant to diagnose one agent."""
    info = agent if isinstance(agent, dict) else {}
    agent_id = _clean(info.get("id") or "unknown")
    name = _clean(info.get("name") or _agent_display_name(agent_id))
    raw_status = str(info.get("status") or "unknown")
    status_desc = _STATUS_NAMES.get(raw_status, _clean(raw_status))
    plat = _platform_label(platform)
    raw_detail = str(info.get("detail") or "").strip()
    zh_detail = translate_agent_error(raw_detail)
    cfg_path = _clean(info.get("config_path"))
    guidance = _clean(info.get("guidance"))
    opt_cmd = _clean(info.get("optional_command"))
    dsh_mode = _clean(info.get("dsh_mode"))

    lines = [
        f"请协助我排查并完成「{name}」（id: `{agent_id}`）与 AgentMonitor 桌面端的**只读监控接入**。",
        "",
        "### 当前脱敏诊断信息",
        f"- 操作系统：{plat}",
        f"- 目标应用：{name} (`{agent_id}`)",
        f"- 当前状态：{status_desc} (`{_clean(raw_status)}`)",
    ]
    if dsh_mode:
        lines.append(f"- 当前接入模式：`{dsh_mode}`")
    if cfg_path:
        lines.append(f"- 关联配置路径：`{cfg_path}`")
    if raw_detail:
        detail_line = _clean(raw_detail)
        if zh_detail and zh_detail != raw_detail:
            detail_line = f"{_clean(zh_detail)}（原文：{detail_line}）"
        lines.append(f"- 状态说明 / 异常原因：{detail_line}")
    if guidance:
        lines.append(f"- 桌面端提示：{guidance}")
    if opt_cmd:
        lines.append(f"- 可选参考命令：`{opt_cmd}`")

    doc_lines = _format_doctor_issues(doctor_report, agent_id=agent_id)
    if doc_lines:
        lines.extend(["", "### 关联体检项", *doc_lines])

    lines.extend(["", *_common_guardrails(agent_id if agent_id != "unknown" else None)])
    return redact_diagnostic_text("\n".join(lines)).strip() + "\n"


def build_doctor_ai_prompt(
    doctor_report: dict,
    *,
    platform: str | None = None,
) -> str:
    """Build a zero-secret, copy-ready prompt from a Doctor diagnostic report."""
    rep = doctor_report if isinstance(doctor_report, dict) else {}
    overall = _clean(rep.get("overall_status") or "UNKNOWN")
    counts = rep.get("counts") if isinstance(rep.get("counts"), dict) else {}
    p_cnt = int(counts.get("pass") or 0)
    w_cnt = int(counts.get("warn") or 0)
    f_cnt = int(counts.get("fail") or 0)
    plat = _platform_label(platform)

    lines = [
        "请协助我根据以下 AgentMonitor 端到端健康体检（Doctor）摘要，排查本机 AI 编程应用的**只读监控接入与通信状态**。",
        "",
        "### 体检总览（已自动脱敏）",
        f"- 操作系统：{plat}",
        f"- 总体状态：`{overall}`（PASS: {p_cnt} · WARN: {w_cnt} · FAIL: {f_cnt}）",
    ]
    issue_lines = _format_doctor_issues(rep)
    if issue_lines:
        lines.extend(["", "### 待关注的告警与异常项", *issue_lines])
    else:
        lines.extend(["", "### 检查结果", "- 当前所有已运行体检项均为 PASS；如需核对未安装项可运行 `agent-monitor-hook doctor --verbose --json`。"])

    lines.extend(["", *_common_guardrails(None)])
    return redact_diagnostic_text("\n".join(lines)).strip() + "\n"
