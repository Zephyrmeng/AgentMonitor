"""Small read-only status queries against queues and the embedded relay."""
from contextlib import closing
from datetime import datetime, timezone
import json
import sqlite3
from time import time

_SOURCES = {
    "claude_code": "claude",
    "codex_cli": "codex",
    "codex_desktop": "codex",
    "antigravity": "antigravity",
    "workbuddy": "workbuddy",
    "codebuddy": "codebuddy",
    "kimi_code": "kimi_code",
    "zcode": "zcode",
    "qwen_code": "qwen_code",
    "qoder": "qoder",
    "deepseek_harness": "deepseek_harness",
}
_SIGNAL_SECONDS = 90


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
        return stamp.timestamp() if stamp.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _query(path, statement):
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)) as db:
        return db.execute(statement).fetchall()


def _decode(body):
    try:
        value = json.loads(body)
        return value if isinstance(value, dict) else {}
    except (ValueError, RecursionError):
        return {}


def inspect_activity(queue, relay, monitoring):
    rows = []
    signals = {}

    def signal(source, observed):
        stamp = _timestamp(observed)
        if source in _SOURCES and stamp is not None and stamp <= time() + 5:
            agent = _SOURCES[source]
            signals[agent] = max(stamp, signals.get(agent, float("-inf")))
        return stamp

    if queue:
        try:
            source_sql = ",".join(f"'{s}'" for s in _SOURCES)
            for source, observed in _query(queue, f"""
                SELECT json_extract(identity, '$.source') AS source, max(last_active_at)
                FROM hook_sessions WHERE json_valid(identity)
                      AND source IN ({source_sql})
                GROUP BY source
            """):
                signal(source, observed)
            rows += _query(queue, "SELECT body FROM queue ORDER BY position DESC LIMIT 48")
        except sqlite3.Error:
            pass
    if relay:
        try:
            rows += _query(relay, "SELECT event_json FROM events ORDER BY cursor_seq DESC LIMIT 48")
        except sqlite3.Error:
            pass
    events = {}
    for (body,) in rows:
        event = _decode(body)
        payload = event.get("payload")
        if not isinstance(payload, dict):
            continue
        source = payload.get("source")
        event_id = event.get("event_id")
        if not isinstance(source, str) or source not in _SOURCES or not isinstance(event_id, str):
            continue
        observed = signal(source, event.get("observed_at"))
        kind = event.get("event_type")
        if observed is not None and isinstance(kind, str):
            item = {"source": source, "kind": kind, "observed_at": event["observed_at"]}
            for t_key in ("run_title", "task_title", "activity_detail", "failure_reason"):
                val = payload.get(t_key)
                if isinstance(val, str) and val.strip():
                    item["title"] = val.strip()[:72]
                    break
            proj = payload.get("project_name")
            if isinstance(proj, str) and proj.strip():
                item["project_name"] = proj.strip()[:48]
            events[event_id] = (observed, item)
    recent = [event for _, event in sorted(events.values(), key=lambda item: item[0], reverse=True)[:12]]
    last_signals = {agent: (datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
                            monitoring and time() - stamp <= _SIGNAL_SECONDS)
                    for agent, stamp in signals.items()}
    return last_signals, recent
