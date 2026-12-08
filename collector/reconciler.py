"""Fail-safe read-only state reconciliation across Antigravity, Kimi, WorkBuddy, and CLI agents."""
from __future__ import annotations

import math
import os
from pathlib import Path
import posixpath
import re
import shutil
import sqlite3
import subprocess
import time

from collector._win_proc_probe import probe_windows_live_cli_sources
from collector.liveness import _TERMINAL_STATES, _TIMESTAMP_KEYS, _parse_timestamp, _unpack_runner_result
from collector.local_titles import _antigravity_candidate_dirs, _safe_id
from collector.local_titles_dsh import read_dsh_session_latest_mtime
from collector.local_titles_extra import (
    _open_ro_sqlite_file,
    _resolve_with_fallbacks,
    _safe_child,
    is_kimi_session_lock_alive,
)
from collector.redactor import alias

PS_COMMAND = ("/bin/ps", "-axo", "args=")
CLI_PROCESS_SOURCES = frozenset({"claude_code", "qwen_code", "qoder", "zcode", "workbuddy", "codebuddy", "deepseek_harness"})
_DSH_CHECKPOINT_IDLE_SECONDS = 180.0

_SQLITE_TIMEOUT = 0.05
_WRAPPERS = frozenset({"env", "nohup", "nice", "time", "caffeinate", "arch", "npx", "bunx", "pnpx"})
_INTERPRETER_RE = re.compile(
    r"^(?:node|nodejs|bun|deno|tsx|ts-node|python\d*(?:\.\d+)*|pypy\d*(?:\.\d+)*)$"
)
_INLINE_CODE_FLAGS = frozenset({"-e", "--eval", "-p", "--print", "-c"})
_ARG_TAKING_FLAGS = frozenset({
    "-r", "--require", "--import", "--loader", "--experimental-loader", "-C", "--conditions",
})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_MACOS_APP_RE = re.compile(r"""^["']?(?:/[^/\n]+)+/([^/\n]+)\.app/Contents/(?:MacOS|Frameworks)/""", re.I)
_CLI_BINARY_ALIASES = {
    "claude": "claude_code",
    "claude-code": "claude_code",
    "qwen": "qwen_code",
    "qwen-code": "qwen_code",
    "qwen_code": "qwen_code",
    "qcode": "qwen_code",
    "qoder": "qoder",
    "qodercli": "qoder",
    "qoder-cli": "qoder",
    "qoder-cn": "qoder",
    "qodercn": "qoder",
    "qoderclicn": "qoder",
    "zcode": "zcode",
    "zcode-cli": "zcode",
    "workbuddy": "workbuddy",
    "codebuddy": "codebuddy",
    "cbc": "codebuddy",
    "dsh": "deepseek_harness",
    "deepseek-harness": "deepseek_harness",
    "dsh-desktop": "deepseek_harness",
}
_PATH_PACKAGE_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("claude_code", (
        "/@anthropic-ai/claude-code/",
        "/.local/share/claude/versions/",
        "/claude/versions/",
        "/.claude/local/",
        "/claude-code/",
        "/anthropic.claude-code-",
        "/anthropic.claude-code/",
    )),
    ("qwen_code", (
        "/@qwen-code/qwen-code/",
        "/@alibaba/qwen-code/",
        "/qwen-code/",
        "/qwen_code/",
        "/alibaba-cloud.tongyi-lingma",
    )),
    ("qoder", (
        "/@qoder/",
        "/qoder/",
        "/qoder-cli/",
        "/qodercli/",
        "/qoder-cn/",
        "/aicoding.aicoding-agent",
    )),
    ("zcode", (
        "/@zcode/",
        "/zcode/",
        "/zcode-cli/",
    )),
    ("workbuddy", (
        "/@tencent/workbuddy",
        "/workbuddy/",
    )),
    ("codebuddy", (
        "/@tencent/codebuddy",
        "/codebuddy/",
        "/tencent-cloud.coding-copilot",
    )),
    ("deepseek_harness", (
        "/@deepseek-ai/dsh/",
        "/@deepseek-ai/deepseek-harness/",
        "/deepseek-harness/",
        "/dsh-desktop/",
        "/dsh-desktop",
    )),
)


def _clean_token_basename(token: str) -> str:
    cleaned = token.strip().strip("\"'")
    if not cleaned:
        return ""
    base = posixpath.basename(cleaned.replace("\\", "/")).lower()
    for suffix in (".exe", ".js", ".mjs", ".cjs", ".py"):
        if base.endswith(suffix) and len(base) > len(suffix):
            base = base[:-len(suffix)]
            break
    return base


def _strip_ps_comm_prefix(raw_line: str) -> str:
    if len(raw_line) > 17 and raw_line[16] == " ":
        comm_col = raw_line[:16].rstrip()
        rest_col = raw_line[17:].lstrip()
        if comm_col and rest_col.startswith(comm_col):
            return rest_col
    line = raw_line.strip()
    parts = line.split(None, 1)
    if len(parts) == 2:
        first, rest = parts[0], parts[1].lstrip()
        if rest.startswith(first):
            return rest
        if "/" not in first and "\\" not in first:
            rest_first = rest.split(None, 1)[0] if rest else ""
            if rest_first and _clean_token_basename(rest_first) == _clean_token_basename(first):
                return rest
    return line


def _match_macos_app_command(cmd_line: str) -> str | None:
    match = _MACOS_APP_RE.match(cmd_line)
    if not match:
        return None
    app_key = re.sub(r"[\s_-]+", "", match.group(1).lower())
    if app_key in ("claude", "claudecode"):
        return "claude_code"
    if app_key in ("qwen", "qwencode"):
        return "qwen_code"
    if app_key.startswith("qoder"):
        return "qoder"
    if app_key.startswith("zcode"):
        return "zcode"
    if app_key.startswith("workbuddy"):
        return "workbuddy"
    if app_key.startswith("codebuddy"):
        return "codebuddy"
    if app_key in ("deepseekharness", "dsh", "dshdesktop"):
        return "deepseek_harness"
    return None


def _match_executable_token(token: str) -> str | None:
    base = _clean_token_basename(token)
    if not base:
        return None
    direct = _CLI_BINARY_ALIASES.get(base)
    if direct is not None:
        return direct
    norm = token.strip().strip("\"'").replace("\\", "/").lower()
    if norm.startswith("@"):
        pkg = norm.split("@", 2)[1] if norm.count("@") >= 2 else norm[1:]
        bounded = "/@" + pkg.strip("/") + "/"
    elif "/" in norm:
        bounded = "/" + norm.strip("/") + "/"
    else:
        return None
    for source, markers in _PATH_PACKAGE_MARKERS:
        if any(marker in bounded for marker in markers):
            return source
    return None


def parse_ps_live_cli_sources(output: str) -> set[str]:
    """Extract active CLI/App agent sources from `ps -axo args=` (or `comm=,args=`) without matching data args."""
    if not isinstance(output, str) or not output:
        return set()
    live: set[str] = set()
    for raw_line in output.splitlines():
        if not raw_line.strip():
            continue
        cmd_line = _strip_ps_comm_prefix(raw_line)
        if not cmd_line:
            continue
        app_source = _match_macos_app_command(cmd_line)
        if app_source is not None:
            live.add(app_source)
            continue
        normalized_line = re.sub(r"/Application\s+Support/", "/Application_Support/", cmd_line, flags=re.I)
        tokens = normalized_line.split()
        i = 0
        saw_exec = False
        in_env = False
        while i < len(tokens) and i < 16:
            tok = tokens[i]
            i += 1
            if (not saw_exec or in_env) and _ENV_ASSIGN_RE.match(tok):
                continue
            if tok.startswith("-"):
                if tok in _INLINE_CODE_FLAGS:
                    break
                if tok in _ARG_TAKING_FLAGS:
                    i += 1
                continue
            saw_exec = True
            mapped = _match_executable_token(tok)
            if mapped is not None:
                live.add(mapped)
                break
            base = _clean_token_basename(tok)
            if base in _WRAPPERS:
                in_env = (base == "env")
                continue
            in_env = False
            if _INTERPRETER_RE.match(base):
                continue
            break
    return live


def _run_ps_default(cmd: list[str], timeout: float) -> tuple[int, str, str] | None:
    resolved_cmd = list(cmd)
    if resolved_cmd and resolved_cmd[0] == "/bin/ps" and not Path(resolved_cmd[0]).exists():
        alt = shutil.which("ps")
        if alt:
            resolved_cmd[0] = alt
    try:
        proc = subprocess.Popen(
            resolved_cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
        )
    except OSError:
        return None
    try:
        out_bytes, err_bytes = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.communicate(timeout=1.0)
        except Exception:
            pass
        return None
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
        return None
    return (
        proc.returncode,
        (out_bytes or b"").decode("utf-8", errors="replace"),
        (err_bytes or b"").decode("utf-8", errors="replace"),
    )


def probe_live_cli_sources(*, timeout: float = 1.5, runner=None) -> set[str] | None:
    """Return live CLI agent sources or None when process state cannot be verified safely."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        return None
    cmd = list(PS_COMMAND)
    if runner is None:
        if os.name == "nt":
            return probe_windows_live_cli_sources(timeout=float(timeout))
        outcome = _run_ps_default(cmd, float(timeout))
    else:
        try:
            outcome = _unpack_runner_result(runner(cmd, timeout=float(timeout)))
        except (subprocess.TimeoutExpired, TimeoutError, OSError):
            return None
    if outcome is None:
        return None
    returncode, stdout, stderr = outcome
    if returncode != 0 or stderr or not stdout.strip():
        return None
    return parse_ps_live_cli_sources(stdout)


def _read_antigravity_summary_index(antigravity_dir=None) -> tuple[dict[str, tuple[str | None, bool, bool, int]], dict[str, str]]:
    """Read (status, killed, not_fully_idle, nesting_depth) indexed by raw conversation_id and alias."""
    by_cid: dict[str, tuple[str | None, bool, bool, int]] = {}
    by_alias: dict[str, str] = {}
    for base in _antigravity_candidate_dirs(antigravity_dir, None, None):
        con = _open_ro_sqlite_file(_safe_child(base, "conversation_summaries.db"), timeout=_SQLITE_TIMEOUT)
        if con is None:
            continue
        try:
            cols = {row[1] for row in con.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
            if "conversation_id" not in cols:
                continue
            s_st = "status" if "status" in cols else "NULL"
            s_kill = "killed" if "killed" in cols else "0"
            s_nfi = "not_fully_idle" if "not_fully_idle" in cols else "0"
            s_depth = "nesting_depth" if "nesting_depth" in cols else "0"
            rows = con.execute(f"SELECT conversation_id, {s_st}, {s_kill}, {s_nfi}, {s_depth} FROM conversation_summaries").fetchall()
            for cid, status, killed, nfi, depth in rows:
                if not isinstance(cid, str) or not cid.strip() or cid in by_cid:
                    continue
                clean_cid = cid.strip()
                norm_status = status.strip() if isinstance(status, str) and status.strip() else None
                by_cid[clean_cid] = (norm_status, killed in (1, True), nfi in (1, True), depth if type(depth) is int else 0)
                by_alias[alias("session", clean_cid)] = clean_cid
        except (OSError, sqlite3.Error):
            continue
        finally:
            con.close()
    return by_cid, by_alias


def _reconcile_antigravity_entry(info: dict, by_cid: dict[str, tuple[str | None, bool, bool, int]], by_alias: dict[str, str]) -> str | None:
    if not by_cid:
        return None
    raw_sid = info.get("raw_session_id")
    cid = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() in by_cid else None
    if cid is None:
        sid = info.get("session_id") or (info.get("identity", {}).get("session_id") if isinstance(info.get("identity"), dict) else None)
        cid = by_alias[sid] if isinstance(sid, str) and sid in by_alias else (sid if isinstance(sid, str) and sid in by_cid else None)
    if cid is None or cid not in by_cid:
        return None
    status, is_killed, not_fully_idle, nesting_depth = by_cid[cid]
    if is_killed:
        return "run.cancelled"
    if status == "CASCADE_RUN_STATUS_IDLE" and info.get("work_state", "running") == "running":
        has_parent = bool(info.get("parent_run_id") or (isinstance(info.get("identity"), dict) and info["identity"].get("parent_run_id")))
        if not_fully_idle and (nesting_depth > 0 or has_parent):
            return None
        return "run.idle"
    return None


def _reconcile_workbuddy_entry(info: dict, *, workbuddy_dir=None) -> str | None:
    raw_sid = info.get("raw_session_id")
    if not _safe_id(raw_sid):
        return None
    base = _resolve_with_fallbacks(
        workbuddy_dir, "AGENT_MONITOR_WORKBUDDY_DIR", ".workbuddy", ("WORKBUDDY_CONFIG_DIR",),
    )
    if base is None:
        return None
    con = _open_ro_sqlite_file(_safe_child(base, "workbuddy.db"), timeout=_SQLITE_TIMEOUT)
    if con is None:
        return None
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(sessions)").fetchall()}
        if "id" not in cols:
            return None
        sel_del = "deleted_at" if "deleted_at" in cols else "NULL"
        sel_st = "status" if "status" in cols else "NULL"
        row = con.execute(
            f"SELECT {sel_del}, {sel_st} FROM sessions WHERE id = ? LIMIT 1",
            (raw_sid,),
        ).fetchone()
        if not row:
            return None
        deleted_at, status = row
        if deleted_at is not None and str(deleted_at).strip() not in ("", "0"):
            return "run.cancelled"
        if isinstance(status, str):
            norm = status.strip().lower()
            if norm in ("cancelled", "canceled", "aborted", "terminated"):
                return "run.cancelled"
            if norm in ("idle", "completed", "done", "finished"):
                return "run.idle" if info.get("work_state", "running") == "running" else "alive"
        return "alive"
    except (OSError, sqlite3.Error):
        return None
    finally:
        con.close()


def _reconcile_dsh_entry(
    info: dict, *, now_ts: float, last_ts: float, grace_seconds: float, dsh_dir=None, live_cli_sources=None,
) -> str | None:
    if (info.get("work_state") != "idle"
            and live_cli_sources is not None
            and "deepseek_harness" not in live_cli_sources):
        return "run.cancelled"
    idle_cutoff = max(_DSH_CHECKPOINT_IDLE_SECONDS, float(grace_seconds))
    if info.get("work_state", "running") != "running" or (now_ts - last_ts) < idle_cutoff:
        return None
    raw_sid = info.get("raw_session_id")
    if not isinstance(raw_sid, str) or not raw_sid.strip():
        return None
    latest_mtime = read_dsh_session_latest_mtime(raw_sid.strip(), dsh_dir=dsh_dir)
    return "run.idle" if (latest_mtime is not None and (now_ts - latest_mtime) >= idle_cutoff) else None


def find_reconcilable_sessions(
    open_sessions: dict[str, dict],
    *,
    now: float | None = None,
    grace_seconds: float = 45.0,
    antigravity_dir=None,
    kimi_dir=None,
    workbuddy_dir=None,
    dsh_dir=None,
    live_cli_sources: set[str] | None = None,
) -> list[tuple[str, str]]:
    """Return sorted `(run_id, event_kind)` reconciliation actions for stale non-Codex sessions."""
    if not isinstance(open_sessions, dict) or not open_sessions:
        return []
    if (isinstance(grace_seconds, bool) or not isinstance(grace_seconds, (int, float))
            or not math.isfinite(grace_seconds)):
        return []
    now_ts = _parse_timestamp(now) if now is not None else time.time()
    if now_ts is None:
        return []

    candidates: list[tuple[str, str, dict, float]] = []
    has_antigravity = False
    for run_id, info in sorted(open_sessions.items()):
        if not isinstance(run_id, str) or not run_id or not isinstance(info, dict):
            continue
        identity = info.get("identity") if isinstance(info.get("identity"), dict) else {}
        source = info.get("source") or identity.get("source")
        if not isinstance(source, str) or source in ("codex_cli", "codex_desktop"):
            continue
        if info.get("closed") is True or info.get("work_state") in _TERMINAL_STATES:
            continue

        last_ts = None
        for key in _TIMESTAMP_KEYS:
            if key in info:
                last_ts = _parse_timestamp(info.get(key))
                if last_ts is not None:
                    break
        if last_ts is None or (now_ts - last_ts) < grace_seconds:
            continue
        if source == "antigravity":
            has_antigravity = True
        candidates.append((run_id, source, info, last_ts))

    if not candidates:
        return []

    ag_by_cid, ag_by_alias = (
        _read_antigravity_summary_index(antigravity_dir) if has_antigravity else ({}, {})
    )
    actions: list[tuple[str, str]] = []
    for run_id, source, info, last_ts in candidates:
        action: str | None = None
        if source == "antigravity":
            action = _reconcile_antigravity_entry(info, ag_by_cid, ag_by_alias)
        elif source == "kimi_code":
            raw_sid = info.get("raw_session_id")
            if isinstance(raw_sid, str) and raw_sid.strip():
                alive = is_kimi_session_lock_alive(raw_sid.strip(), kimi_dir=kimi_dir)
                if alive is False:
                    action = "run.cancelled"
        elif source == "workbuddy":
            wb_state = _reconcile_workbuddy_entry(info, workbuddy_dir=workbuddy_dir)
            if wb_state in ("run.cancelled", "run.idle"):
                action = wb_state
            elif (wb_state is None
                  and info.get("work_state") != "idle"
                  and live_cli_sources is not None
                  and "workbuddy" not in live_cli_sources):
                action = "run.cancelled"
        elif source == "deepseek_harness":
            action = _reconcile_dsh_entry(
                info, now_ts=now_ts, last_ts=last_ts, grace_seconds=grace_seconds,
                dsh_dir=dsh_dir, live_cli_sources=live_cli_sources,
            )
        elif source in CLI_PROCESS_SOURCES:
            if (info.get("work_state") != "idle"
                    and live_cli_sources is not None
                    and source not in live_cli_sources):
                action = "run.cancelled"
        if action is not None:
            actions.append((run_id, action))
    return actions
