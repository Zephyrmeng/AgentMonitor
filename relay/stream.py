"""Serialize projection and subscriptions, and publish reducer-generated snapshots."""

import asyncio
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from time import monotonic

from shared.protocol import (
    FEATURE_DISPLAY_TITLES,
    FEATURE_LIVE_TELEMETRY,
    ApplyResult,
    link_health,
    merge_remote_snapshot,
    project_event_for_features,
    project_snapshot_for_features,
)
from shared.protocol.reducer import requested_wait

from .store import EventStore


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def wire_time(at: datetime | None = None) -> str:
    return (at or utc_now()).isoformat().replace("+00:00", "Z")


def project_envelope(envelope: dict, features: frozenset[str] = frozenset()) -> dict:
    """Project a history page or WS frame without mutating shared broadcast data."""
    if FEATURE_DISPLAY_TITLES in features and FEATURE_LIVE_TELEMETRY in features:
        return envelope
    view = envelope.copy()
    if "events" in view:
        view["events"] = [{**row, "event": project_event_for_features(row["event"], features)}
                          for row in view["events"]]
    if "snapshot" in view:
        view["snapshot"] = project_snapshot_for_features(view["snapshot"], features)
    if "alert_event" in view:
        view["alert_event"] = project_event_for_features(view["alert_event"], features)
    return view


def legacy_envelope(envelope):
    """Backward-compatible helper for viewers requesting no optional V1 features."""
    return project_envelope(envelope)


class RecoveryUnavailable(RuntimeError):
    """The durable projection could not be verified."""


@dataclass(frozen=True)
class DeferredWait:
    event: dict
    received_at: str


SUBSCRIBER_QUEUE_LIMIT = 4096


class Relay:
    def __init__(self, store: EventStore, *, normal_seconds: float, stale_seconds: int,
                 drain_defer_timeout_seconds: float = 5.0,
                 subscriber_queue_size: int = SUBSCRIBER_QUEUE_LIMIT):
        self.store = store
        self.normal_seconds = normal_seconds
        self.stale_seconds = stale_seconds
        self.reducer = store.restore_reducer(stale_seconds=stale_seconds, max_timeline_entries=0)
        self.lock = asyncio.Lock()
        self.subscribers: set[asyncio.Queue] = set()
        self._phone_subscribers = {}
        self.subscriber_queue_size = subscriber_queue_size
        self.drain_defer_timeout_seconds = drain_defer_timeout_seconds
        self._deferred_wait_alerts: dict[tuple, DeferredWait] = {}
        self._drain_deadline = float("inf")
        self._watch_wakeup = asyncio.Event()
        self.normal_timer: asyncio.Task | None = None
        self._needs_recovery: bool = False
        self.local_snapshot = None
        self._snapshot = self._latest_snapshot_locked()
        self.last_announced_health = self._snapshot["link_health"]
        self.health_timer = asyncio.create_task(self._watch_link())

    async def close(self):
        tasks = [task for task in (self.normal_timer, self.health_timer) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _build_snapshot(self) -> dict:
        now = utc_now()
        snapshot = self.reducer.build_snapshot(now)
        local = merge_remote_snapshot(self.local_snapshot, snapshot, received_at=now)
        if local is self.local_snapshot:
            raise RuntimeError("Reducer returned a non-increasing snapshot version")
        self.local_snapshot = local
        self._snapshot = snapshot
        return snapshot

    def _recover_locked(self):
        if not self._needs_recovery:
            return
        floor = self.reducer.snapshot_version
        try:
            restored = self.store.restore_reducer(
                stale_seconds=self.stale_seconds, version_floor=floor, max_timeline_entries=0,
            )
            durable_cursor, = self.store.db.execute("SELECT coalesce(max(cursor_seq), 0) FROM events").fetchone()
            if (restored.cursor_seq != durable_cursor or self.store.cursor != durable_cursor
                    or restored.snapshot_version != max(floor, self.store.last_version())):
                raise RuntimeError("Rebuilt projection disagrees with durable state")
        except Exception as exc:
            raise RecoveryUnavailable("Relay recovery pending") from exc
        self.reducer = restored
        self._needs_recovery = False

    @contextmanager
    def _recover_on_failure(self):
        # Held under the writer lock (or during single-threaded startup).
        try:
            yield
        except Exception:
            self._deferred_wait_alerts.clear()
            self._needs_recovery = True
            self._cancel_normal()
            for queue in tuple(self.subscribers):
                self._disconnect(queue)
            self._snapshot = self.local_snapshot = None
            self._recover_locked()
            raise

    def _current_health(self) -> str:
        return link_health(
            utc_now(), self._snapshot["mac_last_seen_at"], stale_after_seconds=self.stale_seconds
        )

    def _latest_snapshot_locked(self) -> dict:
        """Called under the lock. Explicit reads get a current time-based summary."""
        with self._recover_on_failure():
            snapshot = self._build_snapshot()
            self.store.save_version(snapshot["snapshot_version"])
            return snapshot

    async def snapshot(self) -> dict:
        async with self.lock:
            self._recover_locked()
            return self._latest_snapshot_locked()

    async def health(self) -> dict:
        async with self.lock:
            self._recover_locked()
            view = self._snapshot
            if (view is None or view["cursor_seq"] != self.store.cursor
                    or view["link_health"] != self._current_health()):
                view = self._latest_snapshot_locked()
            return {
                "status": "ok", "read_only": True, "snapshot_version": view["snapshot_version"],
                "quarantined_count": self.store.quarantined_count,
                "authority_id": self.store.authority_id,
                "cursor_seq": view["cursor_seq"], "link_health": view["link_health"],
                "mac_last_seen_at": view["mac_last_seen_at"],
            }

    def _reset_reason(self, after_cursor, authority_id):
        if authority_id is not None and authority_id != self.store.authority_id:
            return "authority_mismatch"
        if after_cursor is not None and after_cursor > self.store.cursor:
            return "cursor_ahead"
        return None

    async def history(self, after_cursor: int, limit=100, tail=False, authority_id=None) -> dict:
        async with self.lock:
            self._recover_locked()
            valid = self._reset_reason(after_cursor, authority_id) is None
            entries = self._history_locked(after_cursor, limit, tail) if valid else []
            last = entries[-1]["cursor_seq"] if entries else after_cursor if valid else None
            return {"authority_id": self.store.authority_id, "events": entries,
                    "cursor_seq": self.store.cursor, "page_last_cursor": last,
                    "has_more": valid and not tail and last < self.store.cursor,
                    "cursor_valid": valid, "reset_required": not valid}

    def _history_locked(self, after_cursor, limit, tail=False) -> list[dict]:
        return [
            {"cursor_seq": cursor, "event": event, "received_at": received_at,
             "is_replay": True, "should_alert": False}
            for cursor, event, received_at in self.store.arrivals(after_cursor, limit=limit, tail=tail)
        ]

    async def ingest(self, events: list[dict], received_at: str, drain_more: bool = False) -> list[ApplyResult]:
        async with self._publication() as frames:
            self._recover_locked()
            positions = self.store.append(events, received_at)
            results = []
            critical = []
            defer_waits = drain_more or bool(self._deferred_wait_alerts)
            last_change = 0
            with self._recover_on_failure():
                for event, cursor in zip(events, positions, strict=True):
                    result = self.reducer.apply_event(event, received_at=received_at)
                    if result.cursor_seq != cursor:
                        raise RuntimeError("Durable and reduced cursors diverged")
                    results.append(result)
                    if result.applied:
                        last_change = cursor
                    if result.should_alert:
                        state = requested_wait(event)
                        if defer_waits and state:
                            p = event["payload"]
                            key = (p["run_id"], p["session_id"], p["turn_id"], p["request_id"], state)
                            if key not in self._deferred_wait_alerts:
                                self._deferred_wait_alerts[key] = DeferredWait(event, received_at)
                        else:
                            critical.append((event, self._build_snapshot(), received_at))
                critical = [edge for edge in critical if not requested_wait(edge[0])
                            or self.reducer.wait_is_pending(edge[0])]
                if self._deferred_wait_alerts and any(e["event_type"] != "collector.heartbeat" for e in events):
                    critical.extend(self._take_deferred(flush=not drain_more))
                    if self._deferred_wait_alerts:
                        self._drain_deadline = monotonic() + self.drain_defer_timeout_seconds
                        self._watch_wakeup.set()
                last_broadcast = self._stage_critical(critical, frames)
                if last_change > last_broadcast and self.normal_timer is None:
                    self.normal_timer = asyncio.create_task(self._flush_normal())
            return results

    def _take_deferred(self, *, flush):
        ready = []
        for key, wait in list(self._deferred_wait_alerts.items()):
            if not self.reducer.wait_is_pending(wait.event):
                del self._deferred_wait_alerts[key]
            elif flush:
                # A previous normal update may already have delivered this wait's
                # original cursor. Each alert needs a newly installable version.
                ready.append((wait.event, self._build_snapshot(), wait.received_at))
                del self._deferred_wait_alerts[key]
        return ready

    def _stage_critical(self, critical, frames):
        if not critical:
            return 0
        latest = critical[-1][1]
        self.store.save_version(latest["snapshot_version"])
        self._cancel_normal()
        for event, snapshot, received_at in critical:
            frames.append(self._frame("critical_update", snapshot, alert_event=event, server_received_at=received_at))
        return latest["cursor_seq"]

    def _cancel_normal(self):
        if self.normal_timer is not None:
            self.normal_timer.cancel()
            self.normal_timer = None

    async def _flush_normal(self):
        await asyncio.sleep(self.normal_seconds)
        async with self._publication() as frames:
            try:
                self._recover_locked()
                self._stage_normal(frames)
            except RecoveryUnavailable:
                pass  # The health watcher retries.
            finally:
                self.normal_timer = None

    async def _watch_link(self):
        interval = min(1.0, max(0.05, self.stale_seconds / 4))
        while True:
            deadline = self._drain_deadline if self._deferred_wait_alerts else float("inf")
            try:
                await asyncio.wait_for(self._watch_wakeup.wait(), min(interval, max(0, deadline - monotonic())))
            except (TimeoutError, asyncio.TimeoutError):
                pass
            self._watch_wakeup.clear()
            async with self._publication() as frames:
                try:
                    self._recover_locked()
                    with self._recover_on_failure():
                        if self._deferred_wait_alerts and monotonic() >= self._drain_deadline:
                            self._stage_critical(self._take_deferred(flush=True), frames)
                except Exception:
                    # A recovery failure leaves the next watcher tick or request to retry.
                    continue
                if (self._snapshot is not None and self.normal_timer is None
                        and self._current_health() != self.last_announced_health):
                    self._stage_normal(frames)

    def _stage_normal(self, frames):
        try:
            snapshot = self._latest_snapshot_locked()
        except Exception:
            # Recovery already closed subscribers. Keep the health watcher alive.
            logging.getLogger(__name__).error("Snapshot publication failed; subscribers must reconnect")
            return
        frames.append(self._frame("snapshot_update", snapshot))

    def _disconnect(self, queue):
        self.subscribers.discard(queue)
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(None)

    def _frame(self, kind: str, snapshot: dict, **fields):
        self.last_announced_health = snapshot["link_health"]
        return {
            "type": kind, "cursor_seq": snapshot["cursor_seq"], "snapshot": snapshot,
            "authority_id": self.store.authority_id,
            "server_broadcast_at": wire_time(), **fields,
        }

    @asynccontextmanager
    async def _publication(self):
        # Publish atomically under the state lock with non-blocking per-subscriber queues
        # so a slow consumer can never stall ingest() or healthy subscribers.
        async with self.lock:
            frames = []
            yield frames
            if frames:
                for queue in list(self.subscribers):
                    for frame in frames:
                        if queue.full():
                            self._disconnect(queue)
                            break
                        queue.put_nowait(frame)

    async def subscribe(self, after_cursor: int | None, authority_id=None, *, phone_id=None, session=None):
        async with self.lock:
            self._recover_locked()
            reason = self._reset_reason(after_cursor, authority_id)
            snapshot = self._latest_snapshot_locked()
            queue = asyncio.Queue(maxsize=self.subscriber_queue_size)
            self.subscribers.add(queue)
            if phone_id is not None:
                self._phone_subscribers[queue] = (phone_id, session)
            return self._initial_frames(after_cursor, reason, snapshot), queue

    def unsubscribe(self, queue):
        self.subscribers.discard(queue)
        self._phone_subscribers.pop(queue, None)

    async def begin_phone_revocation(self, phone_id: str):
        async with self.lock:
            targets = [(queue, session) for queue, (subscriber, session)
                       in self._phone_subscribers.items() if subscriber == phone_id]
            for queue, session in targets:
                self.unsubscribe(queue)
                if session is None:
                    self._disconnect(queue)
                else:
                    session.begin_revocation()
                    while not queue.empty():
                        queue.get_nowait()
            return targets

    async def finish_phone_revocation(self, targets) -> int:
        await asyncio.gather(*(session.closed.wait() for _, session in targets if session is not None))
        return len(targets)

    async def revoke_phone(self, phone_id: str) -> int:
        return await self.finish_phone_revocation(await self.begin_phone_revocation(phone_id))

    def _initial_frames(self, cursor, reason, snapshot):
        # The captured end and registered queue form one cut. The log is append-only.
        end = snapshot["cursor_seq"]
        common = {"authority_id": snapshot["authority_id"], "cursor_seq": end}
        if reason:
            yield {**common, "type": "cursor_reset_required", "reason": reason, "snapshot": snapshot}
        elif cursor is not None:
            while True:
                events = self._history_locked(cursor, min(100, end - cursor))
                yield {**common, "type": "replay_events", "events": events, "should_alert": False}
                if not events or events[-1]["cursor_seq"] == end:
                    break
                cursor = events[-1]["cursor_seq"]
        yield {**common, "type": "snapshot", "snapshot": snapshot, "server_broadcast_at": wire_time()}
