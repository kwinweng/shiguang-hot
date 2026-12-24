"""Single-user authentication, sessions, rate limiting, and export tickets (K3/K7/M13).

- Single user owner.json (PBKDF2-SHA256 + random 16B salt, 0600 file in 0700 dir).
- 32-byte random session token in __Host-sg_fav cookie; DB stores SHA-256(token) only.
- Idle 30d / Absolute 180d expiry, session rotation on login, logout, revoke-all with re-auth.
- IP + global failure rate limiter using controlled X-Real-IP only (never X-Forwarded-For).
- Single-use, 60s, session-bound export download tickets.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import sqlite3
import stat
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .config import (
    DEFAULT_PBKDF2_ITERATIONS,
    MAX_PASSWORD_LENGTH,
    MIN_PASSWORD_LENGTH,
    FavConfig,
)
from .db import FavDatabase, parse_iso_ts, utc_iso

_DUMMY_SALT = b'\x00' * 16
_DUMMY_HASH_HEX = '0' * 64


@dataclass(frozen=True)
class SessionInfo:
    token_sha256: str
    device_label: str
    created_at: str
    last_seen_at: str
    idle_exp_at: str
    abs_exp_at: str


def hash_password(password: str, *, iterations: int = DEFAULT_PBKDF2_ITERATIONS, salt: bytes | None = None) -> str:
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH or len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f'password length must be between {MIN_PASSWORD_LENGTH} and {MAX_PASSWORD_LENGTH}')
    raw_salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), raw_salt, iterations)
    return f'pbkdf2_sha256${iterations}${raw_salt.hex()}${digest.hex()}'


def verify_password_hash(password: str, stored: str | None, *, fallback_iterations: int = DEFAULT_PBKDF2_ITERATIONS) -> bool:
    if not isinstance(password, str) or not password or len(password) > MAX_PASSWORD_LENGTH:
        # Constant-work dummy hash on bad input
        hashlib.pbkdf2_hmac('sha256', b'invalid', _DUMMY_SALT, fallback_iterations)
        return False
    if not isinstance(stored, str) or not stored:
        hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), _DUMMY_SALT, fallback_iterations)
        return False
    parts = stored.split('$')
    if len(parts) != 4 or parts[0] != 'pbkdf2_sha256':
        hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), _DUMMY_SALT, fallback_iterations)
        return False
    try:
        rounds = int(parts[1])
        salt = bytes.fromhex(parts[2])
        expected_hex = parts[3]
        if rounds < 10_000 or len(salt) < 16 or len(expected_hex) != 64:
            raise ValueError('weak parameters')
    except ValueError:
        hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), _DUMMY_SALT, fallback_iterations)
        return False
    got = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, rounds).hex()
    return hmac.compare_digest(got, expected_hex)


def write_owner_file(auth_path: Path, password: str, *, iterations: int = DEFAULT_PBKDF2_ITERATIONS, now_ts: float | None = None) -> None:
    """Atomically write single-user owner.json with 0700 parent dir and 0600 file permissions."""
    auth_path = Path(auth_path)
    parent = auth_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    os.chmod(parent, 0o700)

    ts = now_ts if now_ts is not None else 0.0
    if ts <= 0.0:
        import time
        ts = time.time()
    payload = {
        'version': 1,
        'password_hash': hash_password(password, iterations=iterations),
        'updated_at': utc_iso(ts),
    }
    raw = (json.dumps(payload, ensure_ascii=False, indent=2) + '\n').encode('utf-8')

    dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_CLOEXEC', 0))
    tmp_name: str | None = None
    try:
        for _ in range(8):
            candidate = f'.{auth_path.name}.{secrets.token_hex(8)}.tmp'
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                    0o600,
                    dir_fd=dir_fd,
                )
            except FileExistsError:
                continue
            tmp_name = candidate
            break
        else:
            raise OSError('could not allocate temporary owner file')
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(raw)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_name, auth_path.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        tmp_name = None
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name, dir_fd=dir_fd)
            except OSError:
                pass
        os.close(dir_fd)


def read_owner_hash(auth_path: Path, *, enforce_permissions: bool = True) -> str | None:
    """Safely read password_hash from owner.json without following symlinks."""
    auth_path = Path(auth_path)
    try:
        parent_st = os.lstat(auth_path.parent)
        if stat.S_ISLNK(parent_st.st_mode) or not stat.S_ISDIR(parent_st.st_mode):
            return None
        if enforce_permissions and (
            parent_st.st_uid != os.getuid() or (stat.S_IMODE(parent_st.st_mode) & 0o077) != 0
        ):
            return None
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)
        fd = os.open(auth_path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 16384:
            return None
        if enforce_permissions and (
            st.st_uid != os.getuid() or (stat.S_IMODE(st.st_mode) & 0o077) != 0
        ):
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 4096)
            if not buf:
                break
            total += len(buf)
            if total > 16384:
                return None
            chunks.append(buf)
    finally:
        os.close(fd)
    try:
        doc = json.loads(b''.join(chunks).decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(doc, dict) or doc.get('version') != 1:
        return None
    pw_hash = doc.get('password_hash')
    return pw_hash if isinstance(pw_hash, str) and pw_hash else None


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def normalize_rate_limit_ip(raw_ip: str) -> str:
    """Normalize IPv4 addresses as exact host and IPv6 addresses to their /64 prefix (B4)."""
    text = (raw_ip or '').strip()
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return text or 'unknown'
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        return str(ipaddress.IPv6Network((addr, 64), strict=False))
    return str(addr)


class AuthRateLimiter:
    """Bounded in-memory sliding-window per-IP hard limiter + global soft backoff tracker (K7/B4).

    Never hard-rejects a clean IP because other IPs failed: eliminates account-level self-lockout.
    """

    def __init__(self, *, window_seconds: int, per_ip_limit: int, global_limit: int, max_ips: int) -> None:
        self.window_seconds = window_seconds
        self.per_ip_limit = per_ip_limit
        self.global_limit = global_limit
        self.max_ips = max_ips
        self._lock = threading.Lock()
        self._by_ip: dict[str, deque[float]] = {}
        self._global: deque[float] = deque()

    def _prune_locked(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._global and self._global[0] <= cutoff:
            self._global.popleft()
        expired_ips: list[str] = []
        for ip, times in self._by_ip.items():
            while times and times[0] <= cutoff:
                times.popleft()
            if not times:
                expired_ips.append(ip)
        for ip in expired_ips:
            del self._by_ip[ip]

    def is_ip_limited(self, ip: str, now: float) -> bool:
        key = normalize_rate_limit_ip(ip)
        with self._lock:
            self._prune_locked(now)
            times = self._by_ip.get(key)
            return bool(times and len(times) >= self.per_ip_limit)

    def is_global_elevated(self, now: float) -> bool:
        with self._lock:
            self._prune_locked(now)
            return len(self._global) >= self.global_limit

    def record_failure(self, ip: str, now: float) -> None:
        key = normalize_rate_limit_ip(ip)
        with self._lock:
            self._prune_locked(now)
            self._global.append(now)
            if key not in self._by_ip:
                if len(self._by_ip) >= self.max_ips:
                    # Evict oldest-activity IP to keep RAM bounded
                    oldest_ip = min(self._by_ip.items(), key=lambda kv: kv[1][-1])[0]
                    del self._by_ip[oldest_ip]
                self._by_ip[key] = deque()
            self._by_ip[key].append(now)


class SessionRateLimiter:
    """Per-session sliding-window failure limiter for authenticated re-auth endpoints (B4)."""

    def __init__(self, *, window_seconds: int, per_session_limit: int, max_sessions: int = 256) -> None:
        self.window_seconds = window_seconds
        self.per_session_limit = per_session_limit
        self.max_sessions = max_sessions
        self._lock = threading.Lock()
        self._by_session: dict[str, deque[float]] = {}

    def _prune_locked(self, now: float) -> None:
        cutoff = now - self.window_seconds
        expired: list[str] = []
        for sid, times in self._by_session.items():
            while times and times[0] <= cutoff:
                times.popleft()
            if not times:
                expired.append(sid)
        for sid in expired:
            del self._by_session[sid]

    def is_limited(self, session_sha256: str, now: float) -> bool:
        with self._lock:
            self._prune_locked(now)
            times = self._by_session.get(session_sha256)
            return bool(times and len(times) >= self.per_session_limit)

    def record_failure(self, session_sha256: str, now: float) -> None:
        with self._lock:
            self._prune_locked(now)
            if session_sha256 not in self._by_session:
                if len(self._by_session) >= self.max_sessions:
                    oldest = min(self._by_session.items(), key=lambda kv: kv[1][-1])[0]
                    del self._by_session[oldest]
                self._by_session[session_sha256] = deque()
            self._by_session[session_sha256].append(now)


@dataclass(frozen=True)
class ExportTicket:
    ticket: str
    session_sha256: str
    expires_at: float


class ExportTicketStore:
    """Thread-safe single-use, session-bound export ticket store (60s TTL)."""

    def __init__(self, *, ttl_seconds: int, max_tickets: int = 64) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_tickets = max_tickets
        self._lock = threading.Lock()
        self._tickets: dict[str, ExportTicket] = {}

    def _purge_locked(self, now: float) -> None:
        expired = [k for k, v in self._tickets.items() if v.expires_at <= now]
        for k in expired:
            del self._tickets[k]

    def issue(self, session_sha256: str, now: float) -> ExportTicket:
        with self._lock:
            self._purge_locked(now)
            if len(self._tickets) >= self.max_tickets:
                oldest_key = min(self._tickets.items(), key=lambda kv: kv[1].expires_at)[0]
                del self._tickets[oldest_key]
            raw = secrets.token_hex(24)
            entry = ExportTicket(
                ticket=raw,
                session_sha256=session_sha256,
                expires_at=now + self.ttl_seconds,
            )
            self._tickets[raw] = entry
            return entry

    def consume(self, ticket: str, session_sha256: str, now: float) -> bool:
        """Atomically validate and consume a ticket if valid and bound to session."""
        if not isinstance(ticket, str) or not ticket:
            return False
        with self._lock:
            self._purge_locked(now)
            entry = self._tickets.get(ticket)
            if entry is None:
                return False
            if entry.expires_at <= now:
                del self._tickets[ticket]
                return False
            if not hmac.compare_digest(entry.session_sha256, session_sha256):
                # Do NOT consume or leak another session's ticket
                return False
            del self._tickets[ticket]
            return True


class AuthManager:
    """Manages single-user password verification, session lifecycle, rate limits, and tickets."""

    def __init__(self, config: FavConfig, db: FavDatabase) -> None:
        self.config = config
        self.db = db
        self.rate_limiter = AuthRateLimiter(
            window_seconds=config.rate_window_seconds,
            per_ip_limit=config.rate_limit_per_ip,
            global_limit=config.rate_limit_global,
            max_ips=config.rate_max_tracked_ips,
        )
        self.session_rate_limiter = SessionRateLimiter(
            window_seconds=config.rate_window_seconds,
            per_session_limit=config.rate_limit_per_session,
        )
        self._auth_concurrency = threading.BoundedSemaphore(config.max_auth_concurrency)
        self.export_tickets = ExportTicketStore(ttl_seconds=config.export_ticket_ttl_seconds)

    def verify_owner_password(self, password: str, *, apply_global_backoff: bool = False) -> bool:
        with self._auth_concurrency:
            if apply_global_backoff and self.rate_limiter.is_global_elevated(self.config.now_fn()):
                delay = self.config.global_backoff_seconds
                if delay > 0:
                    time.sleep(delay)
            stored = read_owner_hash(self.config.auth_path, enforce_permissions=self.config.enforce_permissions)
            return verify_password_hash(password, stored, fallback_iterations=self.config.pbkdf2_iterations)

    def check_rate_limit(self, client_ip: str) -> bool:
        """Per-IP hard limit only (B4: never locks out a clean IP due to other IPs' failures)."""
        return self.rate_limiter.is_ip_limited(client_ip, self.config.now_fn())

    def record_auth_failure(self, client_ip: str) -> None:
        self.rate_limiter.record_failure(client_ip, self.config.now_fn())

    def check_session_rate_limit(self, session_sha256: str) -> bool:
        return self.session_rate_limiter.is_limited(session_sha256, self.config.now_fn())

    def record_session_auth_failure(self, session_sha256: str) -> None:
        self.session_rate_limiter.record_failure(session_sha256, self.config.now_fn())

    def format_cookie(self, token: str, *, clear: bool = False) -> str:
        name = self.config.cookie_name
        secure_attr = '; Secure' if self.config.cookie_secure else ''
        if clear:
            return f'{name}=; Path=/; HttpOnly{secure_attr}; SameSite=Strict; Max-Age=0'
        max_age = self.config.abs_ttl_seconds
        return f'{name}={token}; Path=/; HttpOnly{secure_attr}; SameSite=Strict; Max-Age={max_age}'

    def create_session(self, device_label: str, *, replace_token: str | None = None) -> tuple[str, SessionInfo]:
        now = self.config.now_fn()
        now_iso = utc_iso(now)
        idle_exp = utc_iso(now + self.config.idle_ttl_seconds)
        abs_exp = utc_iso(now + self.config.abs_ttl_seconds)
        clean_label = _sanitize_device_label(device_label)
        token = secrets.token_hex(32)  # 32 random bytes
        token_hash = hash_session_token(token)
        old_hash = hash_session_token(replace_token) if _is_valid_token_format(replace_token) else None

        # B6: login session creation is exempt from db_cap / 2.5 GiB disk reserve guard
        # so the owner can always sign in, manage trash, and export data when full.
        with self.db.write_transaction(check_disk_guard=False) as conn:
            # Opportunistically prune already-revoked or expired sessions to keep table tiny
            conn.execute(
                'DELETE FROM sessions WHERE revoked_at IS NOT NULL OR idle_exp_at <= ? OR abs_exp_at <= ?',
                (now_iso, now_iso),
            )
            if old_hash is not None:
                conn.execute(
                    'UPDATE sessions SET revoked_at = ? WHERE token_sha256 = ? AND revoked_at IS NULL',
                    (now_iso, old_hash),
                )
            conn.execute(
                'INSERT INTO sessions (token_sha256, device_label, created_at, last_seen_at, idle_exp_at, abs_exp_at, revoked_at) '
                'VALUES (?, ?, ?, ?, ?, ?, NULL)',
                (token_hash, clean_label, now_iso, now_iso, idle_exp, abs_exp),
            )
        return token, SessionInfo(
            token_sha256=token_hash,
            device_label=clean_label,
            created_at=now_iso,
            last_seen_at=now_iso,
            idle_exp_at=idle_exp,
            abs_exp_at=abs_exp,
        )

    def authenticate_token(self, token: str | None, *, touch: bool = True) -> SessionInfo | None:
        if not _is_valid_token_format(token):
            return None
        assert token is not None
        token_hash = hash_session_token(token)
        now = self.config.now_fn()

        with self.db.read_connection() as conn:
            row = conn.execute(
                'SELECT token_sha256, device_label, created_at, last_seen_at, idle_exp_at, abs_exp_at, revoked_at '
                'FROM sessions WHERE token_sha256 = ?',
                (token_hash,),
            ).fetchone()
        if row is None or row['revoked_at'] is not None:
            return None
        idle_exp_ts = parse_iso_ts(row['idle_exp_at'])
        abs_exp_ts = parse_iso_ts(row['abs_exp_at'])
        if now >= idle_exp_ts or now >= abs_exp_ts:
            return None

        last_seen_str = str(row['last_seen_at'])
        idle_exp_str = str(row['idle_exp_at'])
        if touch:
            last_seen_ts = parse_iso_ts(last_seen_str)
            if now - last_seen_ts >= self.config.session_touch_interval_seconds:
                new_last_seen = utc_iso(now)
                new_idle_exp = utc_iso(min(now + self.config.idle_ttl_seconds, abs_exp_ts))
                # Best-effort sliding idle refresh; never break read endpoints if disk guard is active.
                if not self.db.disk_guard_status()['active']:
                    try:
                        with self.db.write_transaction(check_disk_guard=False) as conn:
                            conn.execute(
                                'UPDATE sessions SET last_seen_at = ?, idle_exp_at = ? '
                                'WHERE token_sha256 = ? AND revoked_at IS NULL',
                                (new_last_seen, new_idle_exp, token_hash),
                            )
                        last_seen_str = new_last_seen
                        idle_exp_str = new_idle_exp
                    except (sqlite3.Error, OSError):
                        # Non-fatal: sliding idle timestamp update can retry on next request
                        last_seen_str = str(row['last_seen_at'])

        return SessionInfo(
            token_sha256=str(row['token_sha256']),
            device_label=str(row['device_label']),
            created_at=str(row['created_at']),
            last_seen_at=last_seen_str,
            idle_exp_at=idle_exp_str,
            abs_exp_at=str(row['abs_exp_at']),
        )

    def revoke_session(self, token_sha256: str) -> None:
        now_iso = utc_iso(self.config.now_fn())
        # Logout/revoke must work even when disk guard is active so user can always sign out.
        with self.db.write_transaction(check_disk_guard=False) as conn:
            conn.execute(
                'UPDATE sessions SET revoked_at = ? WHERE token_sha256 = ? AND revoked_at IS NULL',
                (now_iso, token_sha256),
            )

    def revoke_all_sessions(self) -> int:
        now_iso = utc_iso(self.config.now_fn())
        with self.db.write_transaction(check_disk_guard=False) as conn:
            cur = conn.execute(
                'UPDATE sessions SET revoked_at = ? WHERE revoked_at IS NULL',
                (now_iso,),
            )
            return int(cur.rowcount)

    def issue_export_ticket(self, session: SessionInfo) -> ExportTicket:
        return self.export_tickets.issue(session.token_sha256, self.config.now_fn())

    def consume_export_ticket(self, ticket: str, session: SessionInfo) -> bool:
        return self.export_tickets.consume(ticket, session.token_sha256, self.config.now_fn())


def _is_valid_token_format(token: str | None) -> bool:
    if not isinstance(token, str) or len(token) != 64:
        return False
    try:
        int(token, 16)
    except ValueError:
        return False
    return True


def _sanitize_device_label(value: object) -> str:
    if not isinstance(value, str):
        return 'browser'
    cleaned = ''.join(ch for ch in value.strip() if 32 <= ord(ch) < 127 or ord(ch) > 159)
    cleaned = cleaned[:80].strip()
    return cleaned or 'browser'
