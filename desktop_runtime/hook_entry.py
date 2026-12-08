"""Stable packaged hook helper. All exit paths answer with a neutral object."""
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
from .profiles import _read_json, current_core_lease, read_runtime_state, routing_lock

_MAX_BODY = 1024 * 1024
_LOCK_TIMEOUT_SECONDS = 0.35
_OUTBOX_TIMEOUT_SECONDS = 0.15
_SOURCES = (
    "codex", "codex_cli", "codex_desktop", "claude", "claude_code", "antigravity",
    "workbuddy", "kimi", "kimi_code", "zcode", "qwen", "qwen_code", "qcode",
    "qoder", "qoder_cli", "qoder-cn", "qoder_cn", "qodercn", "qoderclicn",
    "dsh", "deepseek", "deepseek_harness", "deepseek-harness",
)


class _Arguments(ArgumentParser):
    def error(self, message):
        raise ValueError("Invalid hook arguments")


def run_hook_helper(argv):
    try:
        parser = _Arguments(add_help=False, allow_abbrev=False)
        parser.add_argument("--source", choices=_SOURCES, required=True)
        parser.add_argument("--state", type=Path, required=True)
        args = parser.parse_args(argv)
        if not args.state.is_absolute() or not args.state.is_file():
            return 0
        raw = sys.stdin.buffer.read(_MAX_BODY + 1)
        if len(raw) > _MAX_BODY:
            return 0
        record = json.loads(raw)
        if not isinstance(record, dict):
            return 0
        # Keep the helper well below the 2s host hook timeout so neutral "{}" is always emitted.
        try:
            with routing_lock(args.state, timeout=_LOCK_TIMEOUT_SECONDS):
                state = read_runtime_state(args.state)
                if (not state.collection_enabled or not is_pid_alive(state.core_pid)
                        or not current_core_lease(args.state, state)):
                    return 0
                path = profile_outbox_path(state.profiles_root, state.active_profile_id)
                mapping = _read_json(state.mapping_path)
                if not isinstance(mapping, dict):
                    return 0
                redactor = Redactor(mapping)
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with Outbox(path, redactor.config.get("max_queue_size", 4096),
                            producer_id="desktop-collector", timeout=_OUTBOX_TIMEOUT_SECONDS) as queue:
                    observe_record(record, args.source, redactor, queue)
        except (PermissionError, OSError, sqlite3.OperationalError, RuntimeError):
            deliver_hook_via_ipc(record, args.source, args.state)
    except (Exception, KeyboardInterrupt):
        pass  # Hooks must never block agent operations or print local input.
    finally:
        print("{}")
    return 0


def main():
    return run_hook_helper(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
