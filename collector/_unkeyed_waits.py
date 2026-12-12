"""Durable ordering of null-key resolutions, including results received before their request."""
from datetime import datetime, timezone
import json

from collector._outbox_identity import _parse_utc_epoch
from shared.protocol._ordering import IPC_SETTLEMENT_PRODUCER, _Stamp


SCHEMA = """CREATE TABLE IF NOT EXISTS hook_unkeyed_order (
    run TEXT, turn TEXT, kind TEXT, producer TEXT, epoch TEXT, seq INTEGER, observed_at TEXT,
    PRIMARY KEY(run,turn,kind,producer,epoch))"""


def _openings(raw):
    if not raw:
        return []
    latest = json.loads(raw)
    others = latest.pop("others", [])
    return [*others, latest]


def _encode(openings):
    # Keep the original stamp fields at the top level for older collectors.
    latest = openings[-1]
    return json.dumps(dict(latest, others=openings[:-1]) if len(openings) > 1 else latest)


def add_opening(event, previous=None):
    # Even a later same-stream opening cannot replace the first: a partial
    # resolution can change which timestamp is visible and advance work order.
    openings = _openings(previous)
    at = _Stamp.from_event(event).at
    earlier = all(at < _Stamp.from_event(item).at for item in openings)
    openings.append({key: event[key] for key in ("producer_id", "producer_epoch", "seq", "observed_at")})
    return _encode(openings), earlier


def legacy_opening(db, run):
    """An ACKed pre-upgrade request has a time baseline but no comparable producer sequence."""
    row = db.execute("SELECT last_active_at FROM hook_sessions WHERE run=?", (run,)).fetchone()
    epoch = _parse_utc_epoch(row[0]) if row else None
    if epoch is None:
        return None
    at = datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")
    return add_opening(dict(producer_id="legacy", producer_epoch="upgrade", seq=0, observed_at=at))[0]


def resolve(db, binding, event):
    where = "run=? AND turn=? AND kind=? AND request=''"
    row = db.execute("SELECT opened FROM hook_waits WHERE " + where, binding).fetchone()
    record(db, binding, event)
    if row is None:
        return False
    stamp = _Stamp.from_event(event)
    companion = stamp.stream[0] == IPC_SETTLEMENT_PRODUCER
    # A read-only sandbox preload can also bring in a row from an older writer.
    opens = _openings(row[0] or legacy_opening(db, binding[0]))
    remaining = [item for item in opens if not stamp.settles(_Stamp.from_event(item), companion=companion)]
    if not remaining:
        db.execute("DELETE FROM hook_waits WHERE " + where, binding)
        return True
    if len(remaining) != len(opens):
        db.execute("UPDATE hook_waits SET opened=?,hint_event=NULL WHERE " + where, (_encode(remaining), *binding))
    return min(opens, key=lambda item: _Stamp.from_event(item).at) not in remaining


def allows(db, binding, event):
    stamp = _Stamp.from_event(event)
    rows = db.execute("SELECT producer,epoch,seq,observed_at FROM hook_unkeyed_order WHERE run=? AND turn=? AND kind=?",
                      binding)
    return all(stamp.after_resolution(_Stamp((producer, epoch), seq, datetime.fromisoformat(at)))
               for producer, epoch, seq, at in rows)


def record(db, binding, event):
    stamp = _Stamp.from_event(event)
    # Fixed-width UTC timestamps compare chronologically in SQLite, including equal instants.
    db.execute("INSERT INTO hook_unkeyed_order VALUES(?,?,?,?,?,?,?) "
               "ON CONFLICT(run,turn,kind,producer,epoch) DO UPDATE SET "
               "seq=max(seq,excluded.seq),observed_at=max(observed_at,excluded.observed_at)",
               (*binding, *stamp.stream, stamp.seq, stamp.at.isoformat(timespec="microseconds")))
