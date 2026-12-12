"""Ordering evidence for independent V1 producer streams and display fields."""
from __future__ import annotations

from bisect import insort_right
from dataclasses import dataclass, field
from datetime import datetime
from operator import attrgetter

from .telemetry import _utc

IPC_SETTLEMENT_PRODUCER = "desktop-hook-settlement"


@dataclass(frozen=True)
class _Stamp:
    stream: tuple[str, str]
    seq: int
    at: datetime

    @classmethod
    def from_event(cls, event):
        return cls((event["producer_id"], event["producer_epoch"]), event["seq"], _utc(event["observed_at"]))

    def after_resolution(self, resolved):
        if self.stream == resolved.stream and resolved.stream[0] != IPC_SETTLEMENT_PRODUCER:
            return self.seq > resolved.seq
        return self.at > resolved.at

    def insert_by_time(self, openings):
        insort_right(openings, self, key=attrgetter("at"))

    def settles(self, opened, *, companion):
        if companion or self.stream != opened.stream:
            return self.at >= opened.at
        return self.seq > opened.seq


@dataclass
class _UnkeyedResolutions:
    """Each stream fences older sequences locally and older observation times in other streams."""

    streams: dict = field(default_factory=dict)

    def record(self, stamp):
        previous = self.streams.get(stamp.stream, stamp)
        self.streams[stamp.stream] = _Stamp(stamp.stream, max(previous.seq, stamp.seq), max(previous.at, stamp.at))

    def allows(self, opening):
        return all(opening.after_resolution(resolved) for resolved in self.streams.values())


@dataclass
class _Order:
    """Local sequences fence each stream. Time breaks ties between incomparable streams."""

    seq: dict = field(default_factory=dict)
    last: _Stamp | None = None

    def allows(self, stamp):
        if stamp.seq <= self.seq.get(stamp.stream, 0):
            return False
        return self.last is None or self.last.stream == stamp.stream or stamp.at > self.last.at

    def record(self, stamp):
        self.seq[stamp.stream] = stamp.seq
        self.last = stamp


@dataclass
class _DisplayField:
    value: str | None = None
    applied: _Stamp | None = None
    seen_seq: dict[tuple[str, str], int] = field(default_factory=dict)

    def observe(self, value, stamp, *, group_label):
        previous = self.seen_seq.get(stamp.stream, 0)
        self.seen_seq[stamp.stream] = max(previous, stamp.seq)
        changed = True
        if self.applied is not None:
            if stamp.seq <= previous or (stamp.stream != self.applied.stream and stamp.at <= self.applied.at):
                return False
            # Refreshing an identical group label can change which run supplies it.
            changed = self.value != value or (group_label and self.applied.at != stamp.at)
        self.value, self.applied = value, stamp
        return changed
