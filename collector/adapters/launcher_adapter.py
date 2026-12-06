"""Import a finished, explicitly bound runner receipt. No polling of unrelated runs."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

from collector.outbox import Outbox
from collector.redactor import Redactor, alias, sanitize_display_text
from shared.protocol import validate_event

FIELDS = ("{project_id,task_id,run_id,parent_run_id,worktree,thread_id,session_id,events_path,"
          "started_at,finished_at,observed_at,event_kind,status,exit_code,dry_run,title,task_title,reason}")
EVENT_FIELDS = "{type,thread_id,item:(.item | if type==\"object\" then {type,status,exit_code} else null end)}"


def projection(path, expression, *args):
    """Only the allowlist reaches Python. jq diagnostics may contain input; discard them."""
    result = subprocess.run(["/usr/bin/jq", "-c", *args, expression, str(path)],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode:
        raise ValueError("Invalid source JSON")
    return [json.loads(line) for line in result.stdout.splitlines()]


def events_file(raw_path, oil_runs):
    root = Path(oil_runs).resolve(strict=True)
    path = Path(raw_path)
    if (not path.is_absolute() or path.resolve(strict=True) != path or path.parent.parent != root
            or path.name != "events.jsonl" or not re.fullmatch(r"[0-9]{8}T[0-9]{6}-[a-f0-9]{10}", path.parent.name)):
        raise ValueError("Unexpected delegate events location")
    return path


class LauncherAdapter:
    def __init__(self, redactor, runs_dir, oil_runs):
        self.redactor = redactor
        self.runs = Path(runs_dir).resolve(strict=True)
        self.oil_runs = oil_runs

    def events(self, run_id):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", run_id):
            raise ValueError("Invalid run selector")
        receipt = self.runs / (run_id + ".json")
        lifecycle = self.runs / "launcher-events.jsonl"
        if receipt.is_symlink() or lifecycle.is_symlink():
            raise ValueError("Unexpected launcher source link")
        record, = projection(receipt, FIELDS)
        start, end = projection(lifecycle, "select(.run_id == $run) | " + FIELDS, "--arg", "run", run_id)
        if (record["run_id"] != run_id or record["dry_run"] is not False
                or start["event_kind"] != "launcher.run_started"
                or end["event_kind"] not in ("launcher.run_failed", "launcher.run_finished")
                or start["observed_at"] != record["started_at"] or end["observed_at"] != record["finished_at"]
                or any(start[k] != record[k] or end[k] != record[k]
                       for k in ("project_id", "task_id", "parent_run_id", "worktree", "dry_run"))
                or any(end[k] != record[k] for k in ("events_path", "session_id", "thread_id", "exit_code", "status"))):
            raise ValueError("Inconsistent launcher provenance")
        session = record["thread_id"]
        native = projection(events_file(record["events_path"], self.oil_runs), EVENT_FIELDS)
        threads = [item["thread_id"] for item in native if item["type"] == "thread.started"]
        if not session or record["session_id"] != session or threads != [session] or native[0]["type"] != "thread.started":
            raise ValueError("Unconfirmed launcher thread binding")

        label = self.redactor.label
        _, worktree = self.redactor.workspace(record["worktree"])
        identity = dict(source="codex_cli", project_id=label("project", record["project_id"]),
                        worktree_id=worktree, task_id=label("task", record["task_id"]),
                        task_id_confirmed=True, run_id=label("run", run_id),
                        parent_run_id=label("run", record["parent_run_id"]),
                        session_id=alias("session", session), request_id=None,
                        capabilities=dict(parent_relation="supported", approval_wait="unknown"))
        epoch = alias("epoch", run_id, session, record["started_at"])
        display = dict(project_name=self.redactor.project_name(record["worktree"], project_id=record["project_id"]),
                       run_title=sanitize_display_text(record["title"], max_len=80)
                       or sanitize_display_text(record["reason"], max_len=80),
                       task_title=sanitize_display_text(record["task_title"], max_len=80))
        display = {k: v for k, v in display.items() if v is not None}
        result = []
        turn = 0

        def append(kind, when, error=None):
            seq = len(result) + 1
            payload = dict(identity, **display, turn_id=alias("turn", epoch, str(max(1, turn))))
            if error:
                payload["error_code"] = error
            event = dict(protocol_version=1, event_id=alias("event", epoch, str(seq)),
                         producer_id="mac-launcher", producer_epoch=epoch, seq=seq,
                         observed_at=when, event_type=kind, payload=payload, is_replay=True)
            validate_event(event)
            result.append(event)

        append("run.started", record["started_at"])
        # exec --json has no per-line wall clock. The receipt is the first
        # evidenced collection boundary for the whole delegate file.
        finish = record["finished_at"]
        for obj in native:
            event_type, item = obj["type"], obj["item"] or {}
            error = None
            if event_type == "turn.started":
                turn += 1
                kind = "turn.started"
            elif event_type in ("thread.started", "error"):
                kind = "run.observed"
            elif event_type in ("turn.completed", "turn.failed"):
                kind = "turn.ended" if event_type == "turn.completed" else "turn.failed"
            elif event_type in ("item.started", "item.completed"):
                if item.get("type") in ("command_execution", "mcp_tool_call", "web_search", "file_change"):
                    kind = "tool.started" if event_type == "item.started" else "tool.finished"
                    if event_type == "item.completed":
                        code = item.get("exit_code")
                        if type(code) is int and code != 0:
                            kind, error = "tool.failed", "nonzero_exit"
                        elif item.get("status") == "failed":
                            kind, error = "tool.failed", "other"
                else:
                    kind = "run.observed"  # Includes reasoning and agent_message, without their contents.
            else:
                continue
            append(kind, finish, error)
        if end["event_kind"] == "launcher.run_failed" or record["exit_code"] != 0:
            append("run.failed", finish)
        elif record["status"] == "completed":
            append("run.completed", finish)
        return result


def main():
    parser = argparse.ArgumentParser(description="Import one finished project launcher receipt")
    for flag in ("run-id", "runs-dir", "oil-runs", "mapping", "db"):
        parser.add_argument("--" + flag, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    redactor = Redactor.load(args.mapping)
    adapter = LauncherAdapter(redactor, args.runs_dir, args.oil_runs)
    with Outbox(args.db, redactor.config.get("max_queue_size", 4096)) as queue:
        for event in adapter.events(args.run_id):
            if not queue.enqueue(event):
                raise SystemExit("Outbox full; drain before reimporting this receipt")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Launcher import failed; check the selected receipt, thread binding and outbox.") from None
