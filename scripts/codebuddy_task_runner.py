#!/usr/bin/env python3
"""Project-level non-interactive CodeBuddy CLI runner that emits Agent Monitor receipts."""
from __future__ import annotations

import argparse, json, math, os, re, secrets, shutil, signal, subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

ALLOWED_MODELS = ("deepseek-v4.1-flash", "kimi-k3.1-pro", "glm-5.3-flash", "glm-5.4", "minimax-m4")
RECURSION_DENY_TOOLS = ("Agent", "TeamCreate", "TeamDelete", "SendMessage", "CronCreate", "EnterWorktree", "LeaveWorktree", "ComputerUse")
READ_MODE_DENY_TOOLS = ("Edit", "Write", "NotebookEdit", "Bash", "PowerShell")
RUN_ID_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}")
_LOCAL_PATH = re.compile(r"""(?:[A-Za-z]:[\\/][^\s"',;)\]}]*|(?<![A-Za-z0-9_.:-])/(?:Users|home|private|var|tmp|opt|usr|etc|Volumes|mnt|srv|root)(?:/[^\s"',;)\]}]*)?(?=$|[\s"',;)\]}])|(?<![A-Za-z0-9_.:-])/[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)""")
_SECRET_RULES = (
    (re.compile(r"\b(Bearer\s+)(?!\[REDACTED)[A-Za-z0-9._~+/=-]+", re.I), r"\1[REDACTED]"),
    (re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{2,}(?:\.[A-Za-z0-9_-]{2,})?"), "[REDACTED_JWT]"),
    (re.compile(r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{8,}|am[cv]_[A-Za-z0-9._~+/=-]{3,}|gh[pousr]_[A-Za-z0-9_]{8,})"), "[REDACTED_TOKEN]"),
    (re.compile(r"([A-Za-z0-9_.-]*?(?:token|secret|password|passwd|api[_-]?key)\s*[:=]\s*[\"']?)(?!\[REDACTED)[^\s\"',;)\]}]+", re.I), r"\1[REDACTED]"),
)
_AUTH_RE = re.compile(r"authentication\s+required|(?:use|run)\s+/login\b|not\s+logged\s+in|\bunauthorized\b|invalid\s+(?:api[_ -]?key|token)", re.I)
_PERM_RE = re.compile(r"\bpermission\s+denied\b", re.I)
_QUOTA_RE = re.compile(r"quota\s+exceeded|insufficient\s+(?:quota|credits?|balance)|out\s+of\s+credits?|credit\s+balance\b|\brate\s+limit(?:ed)?\b|\b(?:http|status|error|code)\s*[:=]?\s*429\b", re.I)


class LaunchError(RuntimeError):
    """The CodeBuddy binary cannot be resolved or executed safely."""


def _now() -> str: return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
def _norm_exit(rc: int | None) -> int: return 0 if rc is None else ((128 - int(rc)) if rc < 0 else int(rc))
def _number(v) -> float | None: return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
def _public_id(v): return v if isinstance(v, str) and v and "/" not in v and "\\" not in v else None


def _forbidden_binary(value) -> bool:
    if "WorkBuddy.app" in str(value):
        return True
    try:
        return "WorkBuddy.app" in str(Path(value).resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _usable_binary(candidate) -> str | None:
    try:
        path = Path(candidate)
        if not _forbidden_binary(path) and path.is_file() and (os.name != "posix" or os.access(path, os.X_OK)):
            return str(path)
    except (TypeError, ValueError, OSError):
        pass
    return None


def resolve_codebuddy_bin(cli_bin: str | None = None, env: Mapping[str, str] | None = None) -> str:
    """Resolve the CLI in explicit, environment, PATH and user-local order."""
    env = os.environ if env is None else env
    if cli_bin:
        if _forbidden_binary(cli_bin):
            raise LaunchError("Refusing a CodeBuddy binary inside WorkBuddy.app")
        if found := _usable_binary(cli_bin):
            return found
        raise LaunchError("CodeBuddy binary is missing or not executable")
    candidates: list[object] = []
    if env.get("CODEBUDDY_BIN"):
        candidates.append(env["CODEBUDDY_BIN"])
    if which := shutil.which("codebuddy", path=env.get("PATH")):
        candidates.append(which)
    try:
        candidates.append(Path.home() / ".local" / "bin" / "codebuddy")
    except (OSError, RuntimeError):
        pass
    for candidate in candidates:
        if not _forbidden_binary(candidate) and (found := _usable_binary(candidate)):
            return found
    raise LaunchError("CodeBuddy binary was not found")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run one non-interactive CodeBuddy task")
    for flag in ("--codebuddy-bin", "--run-id", "--title", "--task-title", "--reason", "--tools", "--session"):
        parser.add_argument(flag)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--parent-run-id", default="antigravity-main")
    parser.add_argument("--project-id", default="agent-monitor")
    parser.add_argument("--model", required=True)
    parser.add_argument("--allow-any-model", action="store_true")
    parser.add_argument("--effort", default="max", choices=("low", "medium", "high", "xhigh", "max"))
    parser.add_argument("--mode", default="read", choices=("read", "write"))
    parser.add_argument("--permission-mode", choices=("plan", "acceptEdits", "dontAsk", "auto", "bypassPermissions"))
    parser.add_argument("--allowed-tools", action="append", default=[])
    parser.add_argument("--disallowed-tools", action="append", default=[])
    parser.add_argument("--max-turns", type=int)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[1]))
    prompt = parser.add_mutually_exclusive_group(required=True)
    prompt.add_argument("--prompt")
    prompt.add_argument("--prompt-file")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--emit-events-jsonl", nargs="?", const="", default=None)
    return parser


def _split_tools(values: Sequence[str]) -> list[str]:
    merged: list[str] = []
    for value in values:
        for part in str(value).split(","):
            if (part := part.strip()) and part not in merged:
                merged.append(part)
    return merged


def _options(args, parser) -> dict:
    if not args.allow_any_model and args.model not in ALLOWED_MODELS:
        parser.error(f"unsupported model {args.model!r}; pass --allow-any-model to override")
    run_id = args.run_id or f"cb-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(4)}"
    if not RUN_ID_RE.fullmatch(run_id):
        parser.error("invalid --run-id")
    mode = args.mode
    permission_mode = args.permission_mode or ("plan" if mode == "read" else "acceptEdits")
    tools = ("Read,Glob,Grep" if mode == "read" else None) if args.tools is None else args.tools
    max_turns = args.max_turns if args.max_turns is not None else (10 if mode == "read" else 30)
    if max_turns < 1:
        parser.error("--max-turns must be at least 1")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be a finite number greater than zero")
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
    deny_extra = list(RECURSION_DENY_TOOLS) + (list(READ_MODE_DENY_TOOLS) if mode == "read" else [])
    disallowed = list(dict.fromkeys(_split_tools(args.disallowed_tools) + deny_extra))
    lifecycle_override = Path(args.emit_events_jsonl) if args.emit_events_jsonl else None
    receipt = dict(model=args.model, effort=args.effort, mode=mode, permission_mode=permission_mode,
                   tools=tools, allowed_tools=allowed, disallowed_tools=disallowed,
                   max_turns=max_turns, timeout=args.timeout, resumed_session=args.session,
                   observed_model=None, observed_permission_mode=None, api_key_source=None)
    return dict(run_id=run_id, mode=mode, permission_mode=permission_mode, tools=tools,
                max_turns=max_turns, allowed=allowed, disallowed=disallowed, workspace=workspace,
                prompt=prompt, receipt=receipt, repo_root=Path(args.repo_root).resolve(),
                lifecycle_override=lifecycle_override)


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


def _extract_err_strings(val) -> list[str]:
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    if isinstance(val, dict):
        return _extract_err_strings(val.get("message") or val.get("error"))
    if isinstance(val, list):
        return [item for el in val for item in _extract_err_strings(el)]
    return []


def _parse_stream(stdout: str) -> tuple[dict, dict | None, str, list[str]]:
    init, result, scraps, stream_errs = {}, None, [], []
    for raw_line in stdout.splitlines():
        if not (line := raw_line.strip()):
            continue
        try:
            obj = json.loads(line)
        except (TypeError, ValueError):
            scraps.append(line)
            continue
        if not isinstance(obj, dict):
            continue
        kind, sub = obj.get("type"), obj.get("subtype")
        if kind == "system" and sub == "init":
            init = obj
        elif kind == "result":
            result = obj
        elif kind == "error" or (kind == "system" and sub == "error"):
            stream_errs.extend(_extract_err_strings(obj.get("error") or obj.get("message")))
    return init, result, "\n".join(scraps), stream_errs


def _credits(result: dict) -> float | None:
    meta = result.get("_meta")
    raw = meta.get("codebuddy.ai/sessionCost") if isinstance(meta, dict) else None
    if isinstance(raw, dict):
        for key in ("credits", "credit", "cost", "amount", "value", "total"):
            val = raw.get(key)
            if (found := _number(val.get("credits")) if isinstance(val, dict) else _number(val)) is not None:
                return found
    if isinstance(meta, dict) and isinstance(turn := meta.get("codebuddy.ai/turnUsage"), dict):
        if isinstance(tot := turn.get("total"), dict) and (found := _number(tot.get("credits"))) is not None:
            return found
    return found if (found := _number(raw)) is not None else _number(result.get("credits"))


def _classify(stdout: str, stderr: str, raw_exit: int, timed_out: bool) -> dict:
    raw_exit = _norm_exit(raw_exit)
    init, result_obj, scraps, stream_errs = _parse_stream(stdout or "")
    valid_result = isinstance(result_obj, dict)
    result = result_obj if valid_result else {}
    denials = result.get("permission_denials") if isinstance(result.get("permission_denials"), list) else []
    session = result.get("session_id") or init.get("session_id")
    res_errs = [s for k in ("errors", "result_error", "error", "error_message") for s in _extract_err_strings(result.get(k))]
    # Never include `result["result"]` (assistant reply body) in error keyword classification.
    err_blob = "\n".join(part for part in (scraps, *stream_errs, *res_errs, (stderr or "").strip()) if part)
    completed = (not timed_out and raw_exit == 0 and result.get("is_error") is False
                 and result.get("subtype") == "success" and isinstance(session, str)
                 and bool(session) and not denials)
    if timed_out:
        status, error, code = "failed", "timeout", 124
    elif completed:
        status, error, code = "completed", None, 0
    elif _AUTH_RE.search(err_blob):
        status, error, code = "failed", "auth_required", 1
    elif denials or _PERM_RE.search(err_blob):
        status, error, code = "failed", "permission_denied", raw_exit or 1
    elif _QUOTA_RE.search(err_blob):
        status, error, code = "failed", "quota_exceeded", raw_exit or 1
    elif raw_exit == 0 and (not valid_result or not (isinstance(session, str) and session)):
        status, error, code = "failed", "parse_error", 1
    else:
        status, error, code = "failed", "nonzero_exit", raw_exit or 1
    err_msg = "" if status == "completed" else ("; ".join(res_errs or stream_errs) or (stderr or "").strip() or scraps.strip())
    return dict(status=status, exit_code=code, error_code=error, session_id=session,
                usage=result.get("usage") if isinstance(result.get("usage"), dict) else None,
                model_usage=result.get("modelUsage") if isinstance(result.get("modelUsage"), dict) else None,
                credits=_credits(result), permission_denials=denials,
                observed_model=init.get("model"), observed_permission_mode=init.get("permissionMode"),
                api_key_source=init.get("apiKeySource"), error_message=err_msg)


def _ensure_nosymlink_dir(path: Path) -> None:
    if path.is_symlink():
        raise OSError(f"Refusing symlinked directory: {path.name}")
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise OSError(f"Invalid storage directory: {path.name}")


def _write_nofollow_0600(path: Path, data: bytes, *, append: bool = False, exclusive: bool = False) -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise OSError("Refusing to write through a symlink")
    flags = (os.O_WRONLY | os.O_CREAT | (os.O_APPEND if append else os.O_TRUNC)
             | (os.O_EXCL if exclusive else 0) | getattr(os, "O_NOFOLLOW", 0))
    fd = os.open(path, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fd = -1
            fh.write(data)
    finally:
        if fd >= 0:
            os.close(fd)


def _prepare_storage(repo_root: Path, run_id: str, lifecycle_override: Path | None) -> tuple[Path, Path, Path]:
    am_dir = repo_root / ".agent-monitor"
    runs, cb_root = am_dir / "runs", am_dir / "runs" / "codebuddy-events"
    for directory in (am_dir, runs, cb_root):
        _ensure_nosymlink_dir(directory)
    if os.path.lexists(runs / f"{run_id}.json"):
        raise FileExistsError(f"Receipt already exists for --run-id {run_id!r}")
    events_dir = cb_root / run_id
    _ensure_nosymlink_dir(events_dir)
    if lifecycle_override is not None:
        if lifecycle_override.is_symlink() or lifecycle_override.parent.is_symlink():
            raise OSError("Refusing symlinked --emit-events-jsonl path")
        lifecycle_override.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if lifecycle_override.parent.is_symlink():
            raise OSError("Refusing symlinked --emit-events-jsonl directory")
        lifecycle_path = lifecycle_override
    else:
        lifecycle_path = runs / "launcher-events.jsonl"
    return runs, events_dir / "events.jsonl", lifecycle_path


def _persist(paths: tuple[Path, Path, Path], args, opts, outcome: dict,
             started: str, finished: str, run_id: str, stdout_bytes: bytes) -> Path:
    runs, events_path, lifecycle_path = paths
    _write_nofollow_0600(events_path, stdout_bytes)
    session = outcome.get("session_id")
    base = dict(project_id=args.project_id, task_id=args.task_id, run_id=run_id, parent_run_id=args.parent_run_id,
                worktree=str(opts["workspace"]), dry_run=False, runner="workbuddy", title=args.title,
                task_title=args.task_title, reason=args.reason)
    start = dict(base, event_kind="launcher.run_started", observed_at=started)
    ended = dict(base, event_kind=("launcher.run_finished" if outcome["status"] == "completed" else "launcher.run_failed"),
                 observed_at=finished, session_id=session, thread_id=session, events_path=str(events_path),
                 exit_code=outcome["exit_code"], status=outcome["status"])
    _write_nofollow_0600(lifecycle_path, (json.dumps(start) + "\n" + json.dumps(ended) + "\n").encode(), append=True)
    record = dict(base, started_at=started, finished_at=finished, session_id=session,
                  thread_id=session, events_path=str(events_path), status=outcome["status"],
                  exit_code=outcome["exit_code"], error_code=outcome["error_code"],
                  usage=outcome.get("usage"), model_usage=outcome.get("model_usage"), credits=outcome.get("credits"),
                  permission_denials=outcome["permission_denials"], observable_config_receipt=opts["receipt"])
    _write_nofollow_0600(runs / f"{run_id}.json", json.dumps(record).encode(), exclusive=True)
    return events_path


def _scrub(text) -> str | None:
    if not isinstance(text, str) or not text:
        return None
    cleaned = text
    for pattern, repl in _SECRET_RULES:
        cleaned = pattern.sub(repl, cleaned)
    return _LOCAL_PATH.sub("[path]", cleaned)[:300] or None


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


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    opts = _options(args, parser)
    run_id, started = opts["run_id"], _now()
    if args.dry_run:
        if args.codebuddy_bin and _forbidden_binary(args.codebuddy_bin):
            parser.error("refusing a CodeBuddy binary inside WorkBuddy.app")
        outcome = dict(status="dry_run", exit_code=0, error_code=None, dry_run=True,
                       session_id=args.session, usage=None, model_usage=None, credits=None,
                       permission_denials=[], error_message=None)
        print(json.dumps(_summary(args, opts, outcome, run_id), ensure_ascii=True, sort_keys=True))
        return 0
    try:
        storage_paths = _prepare_storage(opts["repo_root"], run_id, opts["lifecycle_override"])
    except OSError as exc:
        parser.error(str(exc))
    try:
        bin_path = resolve_codebuddy_bin(args.codebuddy_bin)
        child_env = {**os.environ, "CODEBUDDY_CODE_DISABLE_BACKGROUND_TASKS": "1"}
        child_env.pop("CODEBUDDY_IS_SANDBOX", None)
        proc = subprocess.Popen(_command(bin_path, args, opts), cwd=str(opts["workspace"]),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                errors="replace", env=child_env, start_new_session=(os.name == "posix"))
    except (LaunchError, OSError) as exc:
        outcome = dict(status="failed", exit_code=127, error_code="launch_error", dry_run=False, session_id=None,
                       usage=None, model_usage=None, credits=None, permission_denials=[], error_message=str(exc))
        _persist(storage_paths, args, opts, outcome, started, _now(), run_id, b"")
        print(json.dumps(_summary(args, opts, outcome, run_id), ensure_ascii=True, sort_keys=True))
        return 127
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=args.timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL) if os.name == "posix" else proc.kill()
        except (ProcessLookupError, PermissionError):
            pass
        stdout, stderr = proc.communicate()
    outcome = _classify(stdout, stderr, _norm_exit(proc.returncode), timed_out)
    outcome["dry_run"] = False
    opts["receipt"].update({k: outcome[k] for k in ("observed_model", "observed_permission_mode", "api_key_source")})
    _persist(storage_paths, args, opts, outcome, started, _now(), run_id, (stdout or "").encode())
    print(json.dumps(_summary(args, opts, outcome, run_id), ensure_ascii=True, sort_keys=True))
    return 0 if outcome["status"] == "completed" else outcome["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
