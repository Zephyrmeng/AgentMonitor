"""Transactional LAN pairing offers, viewer credentials and rate limits."""
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import hashlib
import ipaddress
import math
from pathlib import Path
import secrets
import sqlite3
import time
from uuid import uuid4

from shared.protocol.control import CONTROL_SCOPES, validate_scope

from .pairing_uri import _OFFER_TTL, base64url, uuid4_string, valid_32_byte_token, valid_name, valid_offer_secret

_WINDOW = 60
_IP_LIMIT = 5
_GLOBAL_LIMIT = 30


class PairingForbidden(Exception):
    pass


class PairingRateLimited(Exception):
    def __init__(self, retry_after):
        self.retry_after = retry_after
        super().__init__("Pairing rate limit exceeded")


@dataclass(frozen=True)
class PairingOffer:
    secret: str = field(repr=False)
    exp: int
    initial_scope: str = "read_only"


@dataclass(frozen=True)
class ViewerCredential:
    phone_id: str
    viewer_token: str = field(repr=False)


def _digest(text):
    return hashlib.sha256(text.encode("ascii")).digest()


def _peer_address(peer):
    try:
        address = ipaddress.ip_address(peer.split("%", 1)[0])
        return str(getattr(address, "ipv4_mapped", None) or address)
    except (AttributeError, ValueError):
        return "unknown"


class PairingStore:
    def __init__(self, path, *, clock=time.time, device_id=None):
        if device_id is not None and not uuid4_string(device_id):
            raise ValueError("Invalid desktop device_id")
        self.path = Path(path).absolute()
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.clock = clock
        self.device_id = device_id
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS paired_phones (
                    phone_id TEXT PRIMARY KEY, device_name TEXT NOT NULL, token_hash BLOB UNIQUE,
                    created_at INTEGER NOT NULL, last_seen_at INTEGER, revoked_at INTEGER,
                    scope TEXT NOT NULL DEFAULT 'read_only'
                );
                CREATE TABLE IF NOT EXISTS pairing_offers (
                    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
                    secret_hash BLOB NOT NULL, exp INTEGER NOT NULL,
                    initial_scope TEXT NOT NULL DEFAULT 'read_only'
                );
                CREATE TABLE IF NOT EXISTS pairing_attempts (peer TEXT NOT NULL, seen REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS pairing_attempts_time ON pairing_attempts(seen);
            """)
            cols = {row[1] for row in db.execute("PRAGMA table_info(paired_phones)").fetchall()}
            if "scope" not in cols:
                db.execute("ALTER TABLE paired_phones ADD COLUMN scope TEXT NOT NULL DEFAULT 'read_only'")
            offer_cols = {row[1] for row in db.execute("PRAGMA table_info(pairing_offers)").fetchall()}
            if "initial_scope" not in offer_cols:
                db.execute("ALTER TABLE pairing_offers ADD COLUMN initial_scope TEXT NOT NULL DEFAULT 'read_only'")

    def _connect(self):
        return sqlite3.connect(self.path, isolation_level=None, timeout=2)

    @contextmanager
    def _write(self):
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db

    def create_offer(self, *, initial_scope="read_only"):
        scope = validate_scope(initial_scope)
        secret = base64url(secrets.token_bytes(32))
        while not valid_offer_secret(secret):
            secret = base64url(secrets.token_bytes(32))
        offer = PairingOffer(secret, int(self.clock()) + _OFFER_TTL, scope)
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO pairing_offers(singleton, secret_hash, exp, initial_scope) "
                       "VALUES (1, ?, ?, ?)", (_digest(offer.secret), offer.exp, offer.initial_scope))
        return offer

    def cancel_offer(self):
        with self._write() as db:
            db.execute("DELETE FROM pairing_offers")

    def _record_attempt(self, db, peer_ip):
        now = self.clock()
        peer = _peer_address(peer_ip)
        db.execute("DELETE FROM pairing_attempts WHERE seen <= ?", (now - _WINDOW,))
        all_attempts = db.execute("SELECT peer, seen FROM pairing_attempts ORDER BY seen").fetchall()
        by_peer = [seen for address, seen in all_attempts if address == peer]
        blocked_until = []
        if len(all_attempts) >= _GLOBAL_LIMIT:
            blocked_until.append(all_attempts[-_GLOBAL_LIMIT][1] + _WINDOW)
        if len(by_peer) >= _IP_LIMIT:
            blocked_until.append(by_peer[-_IP_LIMIT] + _WINDOW)
        if blocked_until:
            return max(1, math.ceil(max(blocked_until) - now))
        db.execute("INSERT INTO pairing_attempts VALUES (?, ?)", (peer, now))
        return None

    def check_rate_limit(self, peer_ip):
        with self._write() as db:
            retry = self._record_attempt(db, peer_ip)
        if retry is not None:
            raise PairingRateLimited(retry)

    def bind_device(self, device_id):
        if not uuid4_string(device_id):
            raise ValueError("Invalid desktop device_id")
        if self.device_id is not None and not secrets.compare_digest(self.device_id, device_id):
            raise ValueError("Pairing store bound to a different device_id")
        self.device_id = device_id

    def has_established_credentials(self):
        with closing(self._connect()) as db:
            now = int(self.clock())
            phones = db.execute("SELECT 1 FROM paired_phones WHERE revoked_at IS NULL LIMIT 1").fetchone()
            offers = db.execute("SELECT 1 FROM pairing_offers WHERE exp > ? LIMIT 1", (now,)).fetchone()
            return bool(phones or offers)

    def redeem_offer(self, secret, device_name="Android Phone", peer_ip="", *, device_id=None):
        self.check_rate_limit(peer_ip)
        return self._consume_offer(secret, device_name, device_id=device_id)

    def _consume_offer(self, secret, device_name="Android Phone", *, device_id=None):
        if not valid_offer_secret(secret) or not valid_name(device_name):
            raise ValueError("Invalid pairing request")
        if device_id is None or not uuid4_string(device_id):
            raise ValueError("Invalid pairing device_id")
        if self.device_id is None or not secrets.compare_digest(device_id, self.device_id):
            raise PairingForbidden("Pairing offer unavailable")
        with self._write() as db:
            offer = db.execute("SELECT secret_hash, exp, initial_scope FROM pairing_offers WHERE singleton=1").fetchone()
            now = int(self.clock())
            if offer is None or offer[1] <= now or not secrets.compare_digest(offer[0], _digest(secret)):
                raise PairingForbidden("Pairing offer unavailable")
            offer_scope = offer[2] if offer[2] in CONTROL_SCOPES else "read_only"
            credential = ViewerCredential(str(uuid4()), "amv_" + base64url(secrets.token_bytes(32)))
            db.execute("DELETE FROM pairing_offers")
            db.execute(
                "INSERT INTO paired_phones"
                "(phone_id, device_name, token_hash, created_at, last_seen_at, revoked_at, scope) "
                "VALUES (?, ?, ?, ?, NULL, NULL, ?)",
                (credential.phone_id, device_name, _digest(credential.viewer_token), now, offer_scope),
            )
        return credential

    def authenticate_viewer(self, token):
        if not isinstance(token, str) or not token.startswith("amv_") or not valid_32_byte_token(token[4:]):
            return None
        with self._write() as db:
            row = db.execute("SELECT phone_id, last_seen_at FROM paired_phones WHERE token_hash=? AND revoked_at IS NULL",
                             (_digest(token),)).fetchone()
            if row is None:
                return None
            if row[1] != (now := int(self.clock())):
                db.execute("UPDATE paired_phones SET last_seen_at=? WHERE phone_id=?", (now, row[0]))
            return row[0]

    def list_phones(self):
        with closing(self._connect()) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("""
                SELECT phone_id, device_name, created_at, last_seen_at, revoked_at, scope FROM paired_phones
                ORDER BY created_at, phone_id
            """)]

    def revoke_phone(self, phone_id):
        with self._write() as db:
            return bool(db.execute("""
                UPDATE paired_phones SET token_hash=NULL, revoked_at=? WHERE phone_id=? AND revoked_at IS NULL
            """, (int(self.clock()), phone_id)).rowcount)

    def update_phone_scope(self, phone_id: str, scope: str) -> bool:
        scope = validate_scope(scope)
        with self._write() as db:
            return bool(db.execute(
                "UPDATE paired_phones SET scope=? WHERE phone_id=? AND revoked_at IS NULL",
                (scope, phone_id)).rowcount)

    def get_phone_scope(self, phone_id: str) -> str | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT scope FROM paired_phones WHERE phone_id=? AND revoked_at IS NULL",
                             (phone_id,)).fetchone()
        return row[0] if row else None

    def has_controllable_phone(self) -> bool:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT 1 FROM paired_phones WHERE revoked_at IS NULL "
                "AND scope IN ('answer_only', 'control') LIMIT 1"
            ).fetchone()
        return row is not None

    def invalidate_credentials(self):
        with self._write() as db:
            db.execute("DELETE FROM pairing_offers")
            db.execute("UPDATE paired_phones SET token_hash=NULL, revoked_at=? WHERE revoked_at IS NULL",
                       (int(self.clock()),))
