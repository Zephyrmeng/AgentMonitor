"""Stable packaged hook helper and deterministic CLI entry (`doctor` / `setup`)."""
from __future__ import annotations

from argparse import ArgumentParser
import json
import math
from pathlib import Path
import sqlite3
import sys

from collector._win_codex_liveness import observe_record_with_lease
from collector.hook_cli import observe_record
from collector.outbox import Outbox, profile_outbox_path
from collector.redactor import Redactor
from platform_adapters.process import is_pid_alive
from ._agent_opt_out import is_source_opted_out
from ._control_hook_bridge import is_control_hook_candidate, run_permission_hook_bridge
from ._hook_ipc_fallback import deliver_hook_via_ipc
from ._route_config import read_route_config
from .profiles import _read_json, current_core_lease, read_runtime_state, routing_lock

_MAX_BODY = 1024 * 1024
_LOCK_TIMEOUT_SECONDS = 0.35
_OUTBOX_TIMEOUT_SECONDS = 0.15
_DEFAULT_CONTROL_WAIT_SECONDS = 115.0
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


def _deliver_via_ipc(state_path: Path, route_path: Path | None, record: dict,
                     source: str, data_dir: Path | None, observed_state) -> None:
    try:
        ok = deliver_hook_via_ipc(record, source, state_path, route_path=route_path, observed_state=observed_state)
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
                data_dir, source, "ipc_fallback", "delivery_failed",
                "Direct outbox write and loopback IPC fallback both failed",
            )


def _observe_direct(state_path: Path, route_path: Path | None, record: dict,
                    source: str, data_dir: Path | None) -> Redactor | None:
    """Write the observation straight to the active Outbox; return the Redactor used."""
    eff_dir = data_dir if data_dir is not None else state_path.parent
    if is_source_opted_out(eff_dir, source):
        return None
    state = None
    try:
        with routing_lock(state_path, timeout=_LOCK_TIMEOUT_SECONDS):
            state = read_runtime_state(state_path)
            if (not state.collection_enabled or not is_pid_alive(state.core_pid)
                    or not current_core_lease(state_path, state)):
                return None
            path = profile_outbox_path(state.profiles_root, state.active_profile_id)
            mapping = _read_json(state.mapping_path)
            if not isinstance(mapping, dict):
                _log_delivery_failure(data_dir, source, "mapping", "invalid_mapping", "Invalid mapping JSON")
                return None
            redactor = Redactor(mapping)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with Outbox(path, redactor.config.get("max_queue_size", 4096),
                        producer_id="desktop-collector", timeout=_OUTBOX_TIMEOUT_SECONDS) as queue:
                observe_record_with_lease(observe_record, record, source, redactor, queue)
            return redactor
    except (PermissionError, OSError, sqlite3.OperationalError, RuntimeError):
        _deliver_via_ipc(state_path, route_path, record, source, data_dir, state)
        return None


def _bridge_redactor(state_path: Path | None, redactor: Redactor | None) -> Redactor | None:
    """Best-effort Redactor for the control bridge when the direct path did not build one."""
    if redactor is not None or state_path is None:
        return redactor
    try:
        if not state_path.is_file():
            return None
        mapping = _read_json(read_runtime_state(state_path).mapping_path)
        return Redactor(mapping) if isinstance(mapping, dict) else None
    except Exception:
        return None


def run_hook_helper(argv):
    if argv and argv[0] in ("doctor", "setup"):
        from ._hook_cli_commands import run_management_cli
        return run_management_cli(list(argv))

    data_dir: Path | None = None
    source_name = "unknown"
    output: dict = {}
    delivery_receipts = []
    try:
        parser = _Arguments(add_help=False, allow_abbrev=False)
        parser.add_argument("--source", choices=_SOURCES, required=True)
        parser.add_argument("--state", type=Path, default=None)
        parser.add_argument("--route", type=Path, default=None)
        parser.add_argument("--control-wait-sec", type=float, default=None)
        args = parser.parse_args(argv)
        source_name = args.source
        if args.state is None and args.route is None:
            return 0
        state_path, route_path = _resolve_state_from_args(args.state, args.route)
        if state_path is None and route_path is None:
            return 0
        state_ready = state_path is not None and state_path.is_file()
        if state_ready:
            data_dir = state_path.parent
        raw = sys.stdin.buffer.read(_MAX_BODY + 1)
        if len(raw) > _MAX_BODY:
            _log_delivery_failure(data_dir, source_name, "stdin", "oversized_payload", "Hook stdin exceeded 1 MiB")
            return 0
        record = json.loads(raw)
        if not isinstance(record, dict):
            return 0
        opt_out_dir = data_dir or (state_path.parent if state_path is not None else None)
        if is_source_opted_out(opt_out_dir, args.source):
            return 0
        redactor = None
        if state_ready:
            try:
                redactor = _observe_direct(state_path, route_path, record, args.source, data_dir)
            except Exception:
                redactor = None
        # Observation always lands first so `approval.requested` streams before any blocking wait.
        if is_control_hook_candidate(args.source, record):
            redactor = _bridge_redactor(state_path, redactor)
            wait_sec = args.control_wait_sec
            if wait_sec is None or not math.isfinite(wait_sec) or wait_sec <= 0:
                wait_sec = _DEFAULT_CONTROL_WAIT_SECONDS
            output = run_permission_hook_bridge(
                record, args.source, state_path=state_path, route_path=route_path,
                max_wait_seconds=wait_sec, redactor=redactor, delivery_receipts=delivery_receipts)
    except (Exception, KeyboardInterrupt):
        pass  # Hooks must never block agent operations or print local input.
    finally:
        print(json.dumps(output, ensure_ascii=False, separators=(",", ":")), flush=True)
        for confirm in delivery_receipts:
            try:
                confirm()
            except Exception:
                pass
    return 0


def main():
    return run_hook_helper(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
