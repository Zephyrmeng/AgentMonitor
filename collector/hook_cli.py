"""Fail-open local hook. Invoke the absolute script with a fixed interpreter (-IB)."""
import json
import os
from pathlib import Path
import sys


def _parse_arguments(arguments):
    if len(arguments) == 3 and not any(str(a).startswith("-") for a in arguments):
        return arguments[0], arguments[1], arguments[2]
    source = database = mapping = None
    positional = []
    i = 0
    while i < len(arguments):
        arg = arguments[i]
        if arg == "--source" and i + 1 < len(arguments):
            source = arguments[i + 1]
            i += 2
        elif arg.startswith("--source="):
            source = arg.split("=", 1)[1]
            i += 1
        elif arg == "--db" and i + 1 < len(arguments):
            database = arguments[i + 1]
            i += 2
        elif arg.startswith("--db="):
            database = arg.split("=", 1)[1]
            i += 1
        elif arg == "--mapping" and i + 1 < len(arguments):
            mapping = arguments[i + 1]
            i += 2
        elif arg.startswith("--mapping="):
            mapping = arg.split("=", 1)[1]
            i += 1
        elif not arg.startswith("-"):
            positional.append(arg)
            i += 1
        else:
            raise ValueError("Unsupported CLI flag")
    for item in positional:
        if source is None:
            source = item
        elif database is None:
            database = item
        elif mapping is None:
            mapping = item
        else:
            raise ValueError("Unexpected extra argument")
    if not (source and database and mapping):
        raise ValueError("Missing required hook_cli arguments")
    return source, database, mapping


# This producer records receipt time for a malformed or implausibly future hook clock.
# Its observations remain displayable, but receipt time cannot authorize a run-wide settlement.
RECEIPT_TIME_PRODUCER = "hook-receipt-time"
INVALID_HOOK_TIME = "invalid"


def hook_observed_at(record):
    if not isinstance(record, dict) or "observed_at" not in record:
        return None
    from datetime import datetime, timedelta, timezone
    from shared.protocol.control import parse_utc_timestamp

    value = record["observed_at"]
    try:
        if parse_utc_timestamp(value) > datetime.now(timezone.utc) + timedelta(seconds=60):
            return INVALID_HOOK_TIME
    except ValueError:
        return INVALID_HOOK_TIME
    return value


def observe_record(record, source, redactor, queue, *, observed_at=None):
    if observed_at is None:
        observed_at = hook_observed_at(record)
    if observed_at != INVALID_HOOK_TIME or not hasattr(queue, "producer"):
        return _observe_record(record, source, redactor, queue)
    producer = queue.producer
    try:
        queue.producer = RECEIPT_TIME_PRODUCER
        return _observe_record(record, source, redactor, queue)
    finally:
        queue.producer = producer


def _observe_record(record, source, redactor, queue):
    from collector.activity import classify_tool_activity
    from collector.adapters import (
        antigravity_hook,
        claude_hook,
        codebuddy_hook,
        codex_hook,
        deepseek_harness_hook,
        kimi_hook,
        qoder_hook,
        qwen_hook,
        workbuddy_hook,
        zcode_hook,
    )
    from collector.local_titles_dsh import lookup_dsh_title, read_dsh_projcache_session
    from collector.local_titles import (
        lookup_antigravity_metadata,
        lookup_claude_title,
        lookup_codebuddy_metadata,
        lookup_codex_metadata,
        lookup_kimi_title,
        lookup_qoder_title,
        lookup_qwen_code_title,
        lookup_workbuddy_metadata,
        lookup_zcode_title,
    )

    if not isinstance(record, dict):
        return
    src = source.strip().lower() if isinstance(source, str) else ""
    transcript = record.get("transcript_path") or record.get("transcriptPath")
    if src == "antigravity":
        artifact_dir = record.get("artifactDirectoryPath")
        hint_parent = record.get("rootConversationId") or record.get("parentConversationId")
        antigravity_hook.observe(
            record, redactor, queue,
            metadata_lookup=lambda cid: lookup_antigravity_metadata(
                cid, artifact_dir=artifact_dir, transcript_path=transcript, hint_parent_id=hint_parent,
            ),
            activity_classifier=classify_tool_activity,
        )
    elif src in ("claude", "claude_code"):
        claude_hook.observe(
            record, redactor, queue,
            activity_classifier=classify_tool_activity,
            title_lookup=lambda sid: lookup_claude_title(sid, transcript_path=transcript),
        )
    elif src == "workbuddy":
        workbuddy_hook.observe(
            record, redactor, queue,
            activity_classifier=classify_tool_activity,
            metadata_lookup=lambda sid: lookup_workbuddy_metadata(sid, transcript_path=transcript),
        )
    elif src in ("codebuddy", "cbc"):
        codebuddy_hook.observe(
            record, redactor, queue,
            activity_classifier=classify_tool_activity,
            metadata_lookup=lambda sid: lookup_codebuddy_metadata(sid, transcript_path=transcript),
        )
    elif src in ("kimi", "kimi_code"):
        kimi_hook.observe(
            record, redactor, queue,
            activity_classifier=classify_tool_activity,
            title_lookup=lambda sid: lookup_kimi_title(sid, transcript_path=transcript),
        )
    elif src == "zcode":
        zcode_hook.observe(
            record, redactor, queue,
            activity_classifier=classify_tool_activity,
            title_lookup=lookup_zcode_title,
        )
    elif src in ("qwen", "qwen_code", "qcode"):
        qwen_hook.observe(
            record, redactor, queue,
            activity_classifier=classify_tool_activity,
            title_lookup=lambda sid: lookup_qwen_code_title(sid, transcript_path=transcript),
        )
    elif src in ("qoder", "qoder_cli", "qoder-cn", "qoder_cn", "qodercn", "qoderclicn"):
        qoder_hook.observe(
            record, redactor, queue,
            activity_classifier=classify_tool_activity,
            title_lookup=lambda sid: lookup_qoder_title(sid, transcript_path=transcript),
        )
    elif src in ("dsh", "deepseek", "deepseek_harness", "deepseek-harness"):
        deepseek_harness_hook.observe(
            record, redactor, queue,
            activity_classifier=classify_tool_activity,
            metadata_lookup=read_dsh_projcache_session,
            title_lookup=lookup_dsh_title,
        )
    elif src in ("codex", "codex_cli", "codex_desktop"):
        if src == "codex" and not redactor.codex_source(record.get("session_id")):
            src = os.environ.get("AGENT_MONITOR_CODEX_SOURCE") or "codex"
        codex_hook.observe(
            record, src, redactor, queue,
            metadata_lookup=lookup_codex_metadata,
            activity_classifier=classify_tool_activity,
        )


def main(arguments):
    try:
        # Keep even import/configuration failures inside the neutral response boundary.
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from collector._win_codex_liveness import observe_record_with_lease
        from collector.outbox import Outbox
        from collector.redactor import Redactor

        source, database, mapping = _parse_arguments(list(arguments))
        os.umask(0o077)
        body = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(body) <= 1024 * 1024:
            record = json.loads(body)
            redactor = Redactor.load(mapping)
            with Outbox(database, redactor.config.get("max_queue_size", 4096)) as queue:
                observe_record_with_lease(observe_record, record, source, redactor, queue)
    except Exception:
        pass  # Raw exceptions can contain paths, prompts or tool output.
    print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
