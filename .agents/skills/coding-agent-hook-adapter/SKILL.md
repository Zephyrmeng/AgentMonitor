---
name: coding-agent-hook-adapter
description: >-
  Use when researching, calibrating, or adding a new local AI coding agent
  (hook adapter, install plan, local title reader, desktop runtime, and brand icons)
  in AgentMonitor.
---

# Local Coding Agent Read-Only Adapter Runbook

## 1. Mandatory First-Hand Verification Before Coding

Never guess hook schemas from memory. Verify official docs or installed/open-source upstream code for:
1. Exact config path and env-var overrides (`*_CONFIG_DIR`, `*_HOME`).
2. Schema strictness (e.g. `.strict()` / `deny_unknown_fields`), handler keys, timeout units (seconds vs ms), and policy-disable flags (`disableAllHooks`, `allowManagedHooksOnly`, `requirements.toml`).
3. Wildcard `matcher` semantics (whether `"*"` is literal/glob or JS/Rust `RegExp` where `"*"` silently fails).
4. Neutral read-only contract: confirm `exit 0` + stdout `"{}\n"` + empty stderr never modifies approvals and never injects `<system-reminder>` / async hook context into the model prompt.
5. Subagent attribution (`agent_id`, `agent_type`, `transcript_path`) and approval/reply resolution events (prevent phone UI from sticking in pending wait state when `PermissionRequest` omits `tool_use_id`).
6. Read-only title & liveness sources (SQLite `?mode=ro`, sidecar `.title.json`, JSONL, native session lock files).

## 2. Verified Quirks Across Current 8 Agents

- **Antigravity**: `~/.gemini/config/hooks.json`; CLI binary is `agy`; parse `Stop` `terminationReason`/`fullyIdle`/`continuationActive`; UTF-8 BOM tolerant; detect legacy `agent_monitor` group to prevent duplicate events.
- **Codex**: `$CODEX_HOME/hooks.json` + `config.toml` (`[features].hooks` stable default `true`); no `StopFailure`; include `SessionEnd`/`Interrupt`; `apply_patch` stores patch in `tool_input["command"]`; preserve `{"hooks": []}` slot on non-trailing uninstall to keep `trusted_hash` indices intact; respect `deferred_creation`.
- **Claude Code**: `~/.claude/settings.json` (`CLAUDE_CONFIG_DIR`); include `PostToolUseFailure`/`StopFailure`/`SessionEnd`/`PermissionDenied` with `onFailure: "continue"`; never attach `WorktreeCreate`/`WorktreeRemove`/`MessageDisplay`; macOS app is `Claude.app`.
- **WorkBuddy**: `~/.workbuddy/settings.json` (`WORKBUDDY_CONFIG_DIR > CODEBUDDY_CONFIG_DIR`); `SessionStart` omits `cwd` (fall back to env or ro `workbuddy.db`).
- **Kimi Code**: `~/.kimi-code/config.toml` (`KIMI_CODE_HOME`); TOML `HookDefSchema` `.strict()` allows only 4 keys and uses JS `RegExp`—**omit `matcher` for wildcard, never write `matcher = "*"`**; filter `Stop` to `/agents/main/wire.jsonl`; use native `.lock` files for liveness.
- **ZCode**: `~/.zcode/cli/config.json`; requires `hooks.enabled = true` (restore original on uninstall), `type: "process"`, `timeoutMs: 2000`, `onError: "allow"`; camelCase payload (`turnId`/`requestId`/`toolCallId`).
- **Qwen Code**: `~/.qwen/settings.json`; synchronous `timeout: 2`, **never set `async: true`** (avoids `<qwen:async-hook-context>` injection); read `<sessionId>.title.json`.
- **Qoder**: `~/.qoder/settings.json` & `~/.qoder-cn/settings.json` (`QODER_CONFIG_DIR`/`QODERCN_CONFIG_DIR`); Claude-style 13 events, **never set `async: true`**.

## 3. End-to-End Touchpoint Checklist

1. `shared/protocol/` (`schema.json` + `telemetry.py` `Source` enum, legacy fallback, `UsageSummary.sources.maxItems`).
2. `collector/` (`activity.py`, `adapters/<agent>_hook.py`, `adapters/__init__.py`, `hook_cli.py`, `local_titles*.py`, `hook_installer.py`, `install_plan/<agent>_hooks_patch_plan.json`, `INSTALL_AND_ROLLBACK.md`).
3. `desktop_runtime/` (`_agent_hooks*.py`, `agent_manager.py`, `_core_status.py`, `hook_entry.py`).
4. `desktop_ui/` (`brand_icons.py` 02 tinted-halo bare vector + `pages_agents.py` policy conflict zh-CN messages + `pages_status.py`).
5. `android/` (`MonitorModels.kt`, `DisplayMapper.kt`, `WidgetModels.kt`, `OverviewComponents.kt`, `scripts/generate_agent_halo_icons.py`, `THIRD_PARTY_NOTICES.md`).
6. Verification: isolated `tmp_path` smoke of `install -> reinstall (changed=False) -> upgrade -> default uninstall`, subprocess `hook_cli.py` returning `{}` + `rc=0` + valid schema, full `pytest`, Gradle unit tests, and `check_public_export.py`.
