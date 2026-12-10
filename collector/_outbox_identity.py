"""Freeze run ownership for hook and passive observations."""
from datetime import datetime, timezone
import json
import re
from uuid import uuid4

from collector.redactor import UNMAPPED_PROJECT
from shared.protocol import DISPLAY_FIELDS, TELEMETRY_FIELDS, run_identity

_STRICT_CORE_IDENTITY = ("source", "run_id", "session_id")
OUTBOX_IDENTITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS passive_run_identity (run TEXT PRIMARY KEY, identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hook_seen_turns (
    run TEXT NOT NULL, turn TEXT NOT NULL, PRIMARY KEY (run, turn)
) WITHOUT ROWID;
"""


def _filter_frozen_fields(frozen, ownership, disp, telem, raw_sid=None):
    frozen_id = run_identity(frozen)
    if frozen_id != ownership:
        strict_mismatch = any(frozen_id[k] != ownership[k] for k in _STRICT_CORE_IDENTITY)
        fp, op = frozen_id["parent_run_id"], ownership["parent_run_id"]
        if strict_mismatch or (op is not None and op != fp):
            disp.clear()
            if strict_mismatch or fp is not None:
                telem.clear()
                raw_sid = None
        else:
            same_mapped_project = (
                frozen_id["project_id"] == ownership["project_id"]
                and frozen_id["project_id"] != UNMAPPED_PROJECT
            )
            unmapped_refinement = (
                frozen_id["project_id"] == UNMAPPED_PROJECT
                and frozen_id["worktree_id"] in (None, ownership["worktree_id"])
            )
            same_project = same_mapped_project or unmapped_refinement
            if not same_project:
                disp.pop("project_name", None)
            if (not same_project
                    or not frozen_id["task_id_confirmed"]
                    or not ownership["task_id_confirmed"]
                    or frozen_id["task_id"] != ownership["task_id"]):
                disp.pop("task_title", None)
    return raw_sid


def freeze_imported_payload(payload, frozen):
    display = {k: payload[k] for k in DISPLAY_FIELDS if k in payload}
    telemetry = {k: payload[k] for k in TELEMETRY_FIELDS if k in payload}
    _filter_frozen_fields(frozen, run_identity(payload), display, telemetry)
    base = {k: v for k, v in payload.items() if k not in DISPLAY_FIELDS and k not in TELEMETRY_FIELDS}
    return {**base, **frozen, **display, **telemetry}


def resolve_hook_payload( base_identity, ownership, display, telemetry, clean_raw_sid,
                          row, kind, turn, request, error, new_turn):
    ident = base_identity
    disp = dict(display)
    telem = dict(telemetry)
    raw_sid = clean_raw_sid
    if row:
        frozen = json.loads(row[0])
        raw_sid = _filter_frozen_fields(frozen, ownership, disp, telem, raw_sid)
        ident = frozen
    if not ident["task_id_confirmed"]:
        disp.pop("task_title", None)
    resolved_turn = turn
    if resolved_turn is None:
        resolved_turn = uuid4().hex if not row or new_turn or (row[2] and kind == "turn.started") else row[1]
    payload = dict(ident, **disp, **telem, turn_id=resolved_turn, request_id=request)
    if error is not None:
        payload["error_code"] = error
    return ident, resolved_turn, raw_sid, payload


def _parse_utc_epoch(value):
    if not isinstance(value, str) or not value:
        return None
    iso = value[:-1] + "+00:00" if value.endswith("Z") else value
    iso = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), iso)
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def can_admit_hook_turn(db, run, current, incoming_turn, *, start_time):
    """A different turn needs a fresh start at or after the current activity."""
    if current is None or current[1] == incoming_turn:
        return True
    active_time = _parse_utc_epoch(current[3])
    if start_time is not None and (active_time is None or start_time >= active_time):
        seen = db.execute("SELECT 1 FROM hook_seen_turns WHERE run=? AND turn=?", (run, incoming_turn)).fetchone()
        if seen is None:
            return True
    remember_hook_turn(db, run, current[1])  # Pre-upgrade sessions may have no history yet.
    return False


def remember_hook_turn(db, run, turn):
    db.execute("INSERT OR IGNORE INTO hook_seen_turns VALUES(?,?)", (run, turn))


def store_hook_session(db, session, previous_turn):
    run, _, turn, *_ = session
    if previous_turn is not None and previous_turn != turn:
        # Capture a pre-upgrade session before its only record is overwritten.
        remember_hook_turn(db, run, previous_turn)
    remember_hook_turn(db, run, turn)
    db.execute("INSERT OR REPLACE INTO hook_sessions"
               "(run,identity,turn,closed,last_active_at,state,raw_session_id) VALUES(?,?,?,?,?,?,?)", session)


def passive_identity(db, run):
    row = db.execute("SELECT identity FROM passive_run_identity WHERE run=?", (run,)).fetchone()
    return json.loads(row[0]) if row is not None else None


def resolve_passive_identity(db, event):
    payload = event["payload"]
    ident = run_identity(payload)
    existing = passive_identity(db, ident["run_id"])
    if existing is not None:
        return existing, {**event, "payload": {**payload, **existing}}
    hook = db.execute("SELECT identity FROM hook_sessions WHERE run=?", (ident["run_id"],)).fetchone()
    if hook is not None:
        ident = run_identity(json.loads(hook[0]))
    return ident, {**event, "payload": {**payload, **ident}}


def store_passive_identity(db, ident):
    # Persisted only after the observation is accepted into the queue transaction.
    db.execute("INSERT OR IGNORE INTO passive_run_identity VALUES(?,?)",
               (ident["run_id"], json.dumps(ident)))
