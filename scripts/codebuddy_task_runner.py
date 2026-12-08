#!/usr/bin/env python3
"""Project-level non-interactive CodeBuddy CLI runner that emits Agent Monitor receipts."""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

ALLOWED_MODELS = ("deepseek-v4.1-flash", "kimi-k3.1-pro", "glm-5.3-flash", "glm-5.4", "minimax-m4")
RECURSION_DENY_TOOLS = ("Agent", "TeamCreate", "TeamDelete", "SendMessage", "CronCreate",
                        "EnterWorktree", "LeaveWorktree", "ComputerUse")
READ_MODE_DENY_TOOLS = ("Edit", "Write", "NotebookEdit", "Bash", "PowerShell")
RUN_ID_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}")
_LOCAL_PATH = re.compile(r"""(?:[A-Za-z]:[\\/][^\s"']*|[\\/][^\s"']*)""")


class LaunchError(RuntimeError):
    """The CodeBuddy binary cannot be resolved or executed safely."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _forbidden_binary(value) -> bool:
    text = str(value)
    if "WorkBuddy.app" in text:
        return True
    try:
        return "WorkBuddy.app" in str(Path(value).resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _usable_binary(candidate) -> str | None:
    try:
        path = Path(candidate)
    except (TypeError, ValueError):
        return None
    if _forbidden_binary(path):
        return None
    try:
        executable = os.name != "posix" or os.access(path, os.X_OK)
        if path.is_file() and executable:
            return str(path)
    except OSError:
        pass
    return None


def resolve_codebuddy_bin(cli_bin: str | None = None,
                          env: Mapping[str, str] | None = None) -> str:
    """Resolve the CLI in explicit, environment, PATH and user-local order."""
    env = os.environ if env is None else env
    if cli_bin:
        if _forbidden_binary(cli_bin):
            raise LaunchError("Refusing a CodeBuddy binary inside WorkBuddy.app")
        found = _usable_binary(cli_bin)
        if found:
            return found
        raise LaunchError("CodeBuddy binary is missing or not executable")
    candidates = []
    if env.get("CODEBUDDY_BIN"):
        candidates.append(env["CODEBUDDY_BIN"])
    which = shutil.which("codebuddy", path=env.get("PATH"))
    if which:
        candidates.append(which)
    try:
        candidates.append(Path.home() / ".local" / "bin" / "codebuddy")
    except (OSError, RuntimeError):
        pass
    for candidate in candidates:
        if _forbidden_binary(candidate):
            continue
        found = _usable_binary(candidate)
        if found:
            return found
    raise LaunchError("CodeBuddy binary was not found")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run one non-interactive CodeBuddy task")
    parser.add_argument("--codebuddy-bin")
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--run-id")
    parser.add_argument("--parent-run-id", default="antigravity-main")
    parser.add_argument("--project-id", default="agent-monitor")
    parser.add_argument("--title")
    parser.add_argument("--task-title")
    parser.add_argument("--reason")
    parser.add_argument("--model", required=True)
    parser.add_argument("--allow-any-model", action="store_true")
    parser.add_argument("--effort", default="max", choices=("low", "medium", "high", "xhigh", "max"))
    parser.add_argument("--mode", default="read", choices=("read", "write"))
    parser.add_argument("--permission-mode",
                        choices=("plan", "acceptEdits", "dontAsk", "auto", "bypassPermissions"))
    parser.add_argument("--tools")
    parser.add_argument("--allowed-tools", action="append", default=[])
    parser.add_argument("--disallowed-tools", action="append", default=[])
    parser.add_argument("--max-turns", type=int)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[1]))
    prompt = parser.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--prompt")
    prompt.add_argument("--prompt-file")
    parser.add_argument("--session")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--emit-events-jsonl", action="store_true")
    return parser


def _split_tools(values: Sequence[str]) -> list[str]:
    merged = []
    for value in values:
        for part in str(value).split(","):
            part = part.strip()
            if part and part not in merged:
                merged.append(part)
    return merged


def _options(args, parser) -> dict:
    if not args.allow_any_model and args.model not in ALLOWED_MODELS:
        parser.error(f"unsupported model {args.model!r}; pass --allow-any-model to override")
    run_id = args.run_id or ("cb-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
                             + "-" + secrets.token_hex(4))
    if not RUN_ID_RE.fullmatch(run_id):
        parser.error("invalid --run-id")
    mode = args.mode
    permission_mode = args.permission_mode or ("plan" if mode == "read" else "acceptEdits")
    tools = args.tools
    if tools is None:
        tools = "Read,Glob,Grep" if mode == "read" else None
    max_turns = args.max_turns if args.max_turns is not None else (10 if mode == "read" else 30)
    if max_turns < 1:
        parser.error("--max-turns must be at least 1")
    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")
    workspace = Path(args.workspace)
    if not workspace.is_dir():
        parser.error("--workspace must be an existing directory")
    workspace = workspace.resolve(strict=True)
    if args.prompt is not None:
        prompt = args.prompt
    else:
        try:
            prompt = Path(args.prompt_file).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            parser.error("--prompt-file must be readable UTF-8 text")
        if not prompt.strip():
            parser.error("--prompt-file must not be empty")
    allowed = _split_tools(args.allowed_tools)
    denied = _split_tools(args.disallowed_tools)
    deny_extra = list(RECURSION_DENY_TOOLS) + (list(READ_MODE_DENY_TOOLS) if mode == "read" else [])
    disallowed = []
    for tool in list(denied) + deny_extra:
        if tool not in disallowed:
            disallowed.append(tool)
    receipt = dict(model=args.model, effort=args.effort, mode=mode, permission_mode=permission_mode,
                   tools=tools, allowed_tools=allowed, disallowed_tools=disallowed,
                   max_turns=max_turns, timeout=args.timeout, resumed_session=args.session,
                   observed_model=None, observed_permission_mode=None, api_key_source=None)
    return dict(run_id=run_id, mode=mode, permission_mode=permission_mode, tools=tools,
                max_turns=max_turns, allowed=allowed, disallowed=disallowed, workspace=workspace,
                prompt=prompt, receipt=receipt, repo_root=Path(args.repo_root).resolve())


def _command(bin_path: str, args, opts) -> list[str]:
    cmd = [bin_path, "-p", opts["prompt"], "--output-format", "stream-json",
           "--model", args.model, "--effort", args.effort,
           "--permission-mode", opts["permission_mode"], "--max-turns", str(opts["max_turns"])]
    if opts["tools"] is not None:
        cmd += ["--tools", opts["tools"]]
    if opts["allowed"]:
        cmd += ["--allowedTools", ",".join(opts["allowed"])]
    cmd += ["--disallowedTools", ",".join(opts["disallowed"])]
    if args.session:
        cmd += ["--resume", args.session]
    return cmd


def _parse_stream(stdout: str) -> tuple[dict, dict | None, str]:
    init, result, scraps = {}, None, []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (TypeError, ValueError):
            scraps.append(line)
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("type") == "system" and obj.get("subtype") == "init":
            init = obj
        elif obj.get("type") == "result":
            result = obj
    return init, result, "\n".join(scraps)


def _number(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _credits(result: dict) -> float | None:
    meta = result.get("_meta")
    raw = meta.get("codebuddy.ai/sessionCost") if isinstance(meta, dict) else None
    if isinstance(raw, dict):
        for key in ("credits", "credit", "cost", "amount", "value", "total"):
            value = raw.get(key)
            found = _number(value.get("credits")) if isinstance(value, dict) else _number(value)
            if found is not None:
                return found
    if isinstance(meta, dict) and isinstance(turn := meta.get("codebuddy.ai/turnUsage"), dict):
        if isinstance(total := turn.get("total"), dict) and (found := _number(total.get("credits"))) is not None:
            return found
    return found if (found := _number(raw)) is not None else _number(result.get("credits"))


def _classify(stdout: str, stderr: str, raw_exit: int, timed_out: bool) -> dict:
    init, result, scraps = _parse_stream(stdout or "")
    valid_result = isinstance(result, dict)
    result = result if valid_result else {}
    denials = result.get("permission_denials") if isinstance(result.get("permission_denials"), list) else []
    text = result.get("result") if isinstance(result.get("result"), str) else ""
    session = result.get("session_id") or init.get("session_id")
    combined = "\n".join(part for part in (scraps, text, stderr or "") if part).lower()
    auth = "authentication required" in combined or "/login" in combined
    permitted = bool(denials) or "permission denied" in combined
    quota = any(token in combined for token in ("quota", "credit", "insufficient", "balance", "429"))
    completed = (not timed_out and raw_exit == 0 and result.get("is_error") is False
                 and result.get("subtype") == "success" and isinstance(session, str)
                 and bool(session) and not denials)
    if timed_out:
        status, error, code = "failed", "timeout", 124
    elif completed:
        status, error, code = "completed", None, 0
    elif auth:
        status, error, code = "failed", "auth_required", 1
    elif permitted:
        status, error, code = "failed", "permission_denied", raw_exit or 1
    elif quota:
        status, error, code = "failed", "quota_exceeded", raw_exit or 1
    elif raw_exit == 0 and (not valid_result or not (isinstance(session, str) and session)):
        status, error, code = "failed", "parse_error", 1
    else:
        status, error, code = "failed", "nonzero_exit", raw_exit or 1
    return dict(status=status, exit_code=code, error_code=error, session_id=session,
                usage=result.get("usage") if isinstance(result.get("usage"), dict) else None,
                model_usage=result.get("modelUsage") if isinstance(result.get("modelUsage"), dict) else None,
                credits=_credits(result), permission_denials=denials,
                observed_model=init.get("model"), observed_permission_mode=init.get("permissionMode"),
                api_key_source=init.get("apiKeySource"),
                error_message="" if status == "completed" else (text or (stderr or "").strip()))


def _write_nofollow_0600(path: Path, data: bytes, *, append: bool = False) -> None:
    flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    if path.is_symlink() or path.parent.is_symlink():
        raise OSError("Refusing to write through a symlink")
    fd = os.open(path, flags, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def _persist(repo_root: Path, args, opts, outcome: dict, started: str, finished: str,
             run_id: str, stdout_bytes: bytes) -> Path:
    runs = repo_root / ".agent-monitor" / "runs"
    os.makedirs(runs, mode=0o700, exist_ok=True)
    runs = runs.resolve(strict=True)
    events_dir = runs / "codebuddy-events" / run_id
    os.makedirs(events_dir, mode=0o700, exist_ok=True)
    events_path = events_dir / "events.jsonl"
    _write_nofollow_0600(events_path, stdout_bytes)
    session = outcome.get("session_id")
    base = dict(project_id=args.project_id, task_id=args.task_id, run_id=run_id, parent_run_id=args.parent_run_id,
                worktree=str(opts["workspace"]), dry_run=False, runner="workbuddy", title=args.title,
                task_title=args.task_title, reason=args.reason)
    start = dict(base, event_kind="launcher.run_started", observed_at=started)
    ended = dict(base, event_kind=("launcher.run_finished" if outcome["status"] == "completed" else "launcher.run_failed"),
                 observed_at=finished, session_id=session, thread_id=session, events_path=str(events_path),
                 exit_code=outcome["exit_code"], status=outcome["status"])
    lifecycle = (json.dumps(start) + "\n" + json.dumps(ended) + "\n").encode()
    _write_nofollow_0600(runs / "launcher-events.jsonl", lifecycle, append=True)
    record = dict(base, started_at=started, finished_at=finished, session_id=session,
                  thread_id=session, events_path=str(events_path), status=outcome["status"],
                  exit_code=outcome["exit_code"], error_code=outcome["error_code"],
                  usage=outcome.get("usage"), model_usage=outcome.get("model_usage"), credits=outcome.get("credits"),
                  permission_denials=outcome["permission_denials"], observable_config_receipt=opts["receipt"])
    _write_nofollow_0600(runs / (run_id + ".json"), json.dumps(record).encode())
    return events_path


def _public_id(value):
    return value if isinstance(value, str) and value and "/" not in value and "\\" not in value else None


def _scrub(text):
    return _LOCAL_PATH.sub("[path]", text)[:300] or None if isinstance(text, str) else None


def _summary(args, opts, outcome: dict, run_id: str) -> dict:
    return dict(runner="workbuddy", run_id=run_id, project_id=_public_id(args.project_id),
                task_id=_public_id(args.task_id), parent_run_id=_public_id(args.parent_run_id),
                status=outcome["status"], exit_code=outcome["exit_code"],
                error_code=outcome["error_code"], dry_run=outcome["dry_run"],
                session_id=outcome.get("session_id") or args.session, model=args.model,
                effort=args.effort, mode=opts["mode"], permission_mode=opts["permission_mode"],
                disallowed_tools=opts["disallowed"], allowed_tools=opts["allowed"],
                tools=opts["tools"], max_turns=opts["max_turns"], usage=outcome.get("usage"),
                model_usage=outcome.get("model_usage"), credits=outcome.get("credits"),
                permission_denials_count=len(outcome["permission_denials"]),
                error_message=_scrub(outcome.get("error_message")),
                observable_config_receipt=opts["receipt"])


def _dry_run(args, opts, run_id: str, parser) -> int:
    if args.codebuddy_bin and _forbidden_binary(args.codebuddy_bin):
        parser.error("refusing a CodeBuddy binary inside WorkBuddy.app")
    outcome = dict(status="dry_run", exit_code=0, error_code=None, dry_run=True,
                   session_id=args.session, usage=None, model_usage=None, credits=None,
                   permission_denials=[], error_message=None)
    print(json.dumps(_summary(args, opts, outcome, run_id), ensure_ascii=True, sort_keys=True))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    opts = _options(args, parser)
    run_id = opts["run_id"]
    started = _now()
    if args.dry_run:
        return _dry_run(args, opts, run_id, parser)
    try:
        bin_path = resolve_codebuddy_bin(args.codebuddy_bin)
    except LaunchError as exc:
        outcome = dict(status="failed", exit_code=127, error_code="launch_error", dry_run=False, session_id=None,
                       usage=None, model_usage=None, credits=None, permission_denials=[], error_message=str(exc))
        finished = _now()
        _persist(opts["repo_root"], args, opts, outcome, started, finished, run_id, b"")
        print(json.dumps(_summary(args, opts, outcome, run_id), ensure_ascii=True, sort_keys=True))
        return 127
    child_env = dict(os.environ)
    child_env["CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS"] = "1"
    child_env.pop("CODEBUDDY_IS_SANDBOX", None)
    stdout, stderr, raw_exit, timed_out = "", "", 0, False
    try:
        proc = subprocess.Popen(_command(bin_path, args, opts), cwd=str(opts["workspace"]),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                errors="replace", env=child_env, start_new_session=(os.name == "posix"))
    except OSError as exc:
        outcome = dict(status="failed", exit_code=127, error_code="launch_error", dry_run=False, session_id=None,
                       usage=None, model_usage=None, credits=None, permission_denials=[], error_message=str(exc))
        finished = _now()
        _persist(opts["repo_root"], args, opts, outcome, started, finished, run_id, b"")
        print(json.dumps(_summary(args, opts, outcome, run_id), ensure_ascii=True, sort_keys=True))
        return 127
    try:
        stdout, stderr = proc.communicate(timeout=args.timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except (ProcessLookupError, PermissionError):
            pass
        stdout, stderr = proc.communicate()
    raw_exit = proc.returncode or 0
    outcome = _classify(stdout, stderr, raw_exit, timed_out)
    outcome["dry_run"] = False
    opts["receipt"].update({k: outcome[k] for k in ("observed_model", "observed_permission_mode", "api_key_source")})
    finished = _now()
    _persist(opts["repo_root"], args, opts, outcome, started, finished, run_id, (stdout or "").encode())
    print(json.dumps(_summary(args, opts, outcome, run_id), ensure_ascii=True, sort_keys=True))
    return 0 if outcome["status"] == "completed" else (outcome["exit_code"] if outcome["exit_code"] > 0 else 1)


if __name__ == "__main__":
    raise SystemExit(main())
