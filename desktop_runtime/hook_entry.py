"""Stable packaged hook helper and deterministic CLI entry (`doctor` / `setup`)."""
from __future__ import annotations

from argparse import ArgumentParser
import json
from pathlib import Path
import sqlite3
import sys

from collector.hook_cli import observe_record
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from platform_adapters.process import is_pid_alive
from ._hook_ipc_fallback import deliver_hook_via_ipc
from ._route_config import read_route_config
from .profiles import _read_json, current_core_lease, read_runtime_state, routing_lock

_MAX_BODY = 1024 * 1024
_LOCK_TIMEOUT_SECONDS = 0.35
_OUTBOX_TIMEOUT_SECONDS = 0.15
_SOURCES = (
    "codex", "codex_cli", "codex_desktop", "claude", "claude_code", "antigravity",
    "workbuddy", "codebuddy", "cbc", "kimi", "kimi_code", "zcode", "qwen", "qwen_code", "qcode",
    "qoder", "qoder_cli", "qoder-cn", "qoder_cn", "qodercn", "qoderclicn",
    "dsh", "deepseek", "deepseek_harness", "deepseek-harness",
)


class _Arguments(ArgumentParser):
    def error(self, message):
        raise ValueError("Invalid hook arguments")


def _log_delivery_failure(data_dir: Path | None, source: str, stage: str, category: str, summary: str) -> None:
    if data_dir is None:
        return
    try:
        from ._diag_redactor import append_hook_error
        append_hook_error(data_dir, source=source, stage=stage, category=category, summary=summary)
    except Exception:
        pass


def _resolve_state_from_args(state_arg: Path | None, route_arg: Path | None) -> tuple[Path | None, Path | None]:
    route_path = route_arg if (route_arg is not None and route_arg.is_absolute()) else None
    if state_arg is not None:
        if not state_arg.is_absolute():
            return None, route_path
        return state_arg, route_path
    if route_path is None:
        return None, None
    rdoc = read_route_config(route_path)
    if not isinstance(rdoc, dict):
        return None, route_path
    raw_state = rdoc.get("state_path")
    if isinstance(raw_state, str) and raw_state.strip():
        cand = Path(raw_state)
        if cand.is_absolute():
            return cand, route_path
    return route_path.with_name("runtime-state.json"), route_path


def run_hook_helper(argv):
    if argv and argv[0] in ("doctor", "setup"):
        from ._hook_cli_commands import run_management_cli
        return run_management_cli(list(argv))

    data_dir: Path | None = None
    source_name = "unknown"
    try:
        parser = _Arguments(add_help=False, allow_abbrev=False)
        parser.add_argument("--source", choices=_SOURCES, required=True)
        parser.add_argument("--state", type=Path, default=None)
        parser.add_argument("--route", type=Path, default=None)
        args = parser.parse_args(argv)
        source_name = args.source
        if args.state is None and args.route is None:
            return 0
        state_path, route_path = _resolve_state_from_args(args.state, args.route)
        if state_path is None or not state_path.is_file():
            return 0
        data_dir = state_path.parent
        raw = sys.stdin.buffer.read(_MAX_BODY + 1)
        if len(raw) > _MAX_BODY:
            _log_delivery_failure(data_dir, source_name, "stdin", "oversized_payload", "Hook stdin exceeded 1 MiB")
            return 0
        record = json.loads(raw)
        if not isinstance(record, dict):
            return 0
        # Keep the helper well below the 2s host hook timeout so neutral "{}" is always emitted.
        try:
            with routing_lock(state_path, timeout=_LOCK_TIMEOUT_SECONDS):
                state = read_runtime_state(state_path)
                if (not state.collection_enabled or not is_pid_alive(state.core_pid)
                        or not current_core_lease(state_path, state)):
                    return 0
                path = profile_outbox_path(state.profiles_root, state.active_profile_id)
                mapping = _read_json(state.mapping_path)
                if not isinstance(mapping, dict):
                    _log_delivery_failure(data_dir, source_name, "mapping", "invalid_mapping", "Invalid mapping JSON")
                    return 0
                redactor = Redactor(mapping)
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with Outbox(path, redactor.config.get("max_queue_size", 4096),
                            producer_id="desktop-collector", timeout=_OUTBOX_TIMEOUT_SECONDS) as queue:
                    observe_record(record, args.source, redactor, queue)
        except (PermissionError, OSError, sqlite3.OperationalError, RuntimeError):
            ok = False
            try:
                ok = deliver_hook_via_ipc(record, args.source, state_path, route_path=route_path)
            except Exception:
                ok = False
            if not ok:
                try:
                    st_chk = read_runtime_state(state_path)
                    active = st_chk.collection_enabled and is_pid_alive(st_chk.core_pid)
                except Exception:
                    active = False
                if active:
                    _log_delivery_failure(
                        data_dir, source_name, "ipc_fallback", "delivery_failed",
                        "Direct outbox write and loopback IPC fallback both failed",
                    )
    except (Exception, KeyboardInterrupt):
        pass  # Hooks must never block agent operations or print local input.
    finally:
        print("{}")
    return 0


def main():
    return run_hook_helper(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
