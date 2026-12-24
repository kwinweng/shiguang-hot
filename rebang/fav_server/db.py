"""SQLite 3.37.2 compatible storage layer and disk reserve guard (M2/M7).

Strict baselines from docs/fav-contract.md:
- PRAGMA journal_mode=DELETE (NO WAL on SQLite 3.37.2)
- PRAGMA synchronous=FULL
- PRAGMA foreign_keys=ON
- PRAGMA busy_timeout=5000
- Pre-write disk reserve guard (>= 2.5 GiB available, db size < 512 MiB) -> 507 DISK_GUARD_ACTIVE
"""
from __future__ import annotations

import os
import sqlite3
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from .config import FavConfig

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  token_sha256 TEXT PRIMARY KEY,
  device_label TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  idle_exp_at  TEXT NOT NULL,
  abs_exp_at   TEXT NOT NULL,
  revoked_at   TEXT
);

CREATE TABLE IF NOT EXISTS favorites (
  favorite_id   TEXT PRIMARY KEY,
  item_type     TEXT NOT NULL CHECK (item_type IN ('news', 'post', 'hot', 'legacy')),
  item_id       TEXT NOT NULL,
  canonical_url TEXT NOT NULL DEFAULT '',
  state         TEXT NOT NULL CHECK (state IN ('active', 'trashed')),
  rev           INTEGER NOT NULL DEFAULT 1,
  saved_at      TEXT,
  saved_at_kind TEXT NOT NULL CHECK (saved_at_kind IN ('exact', 'imported')),
  updated_at    TEXT NOT NULL,
  trashed_at    TEXT,
  backfilled_at TEXT,
  CHECK (item_type != 'hot' OR canonical_url != '')
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_fav_non_hot ON favorites(item_id) WHERE item_type != 'hot';
CREATE UNIQUE INDEX IF NOT EXISTS idx_fav_hot ON favorites(item_id, canonical_url) WHERE item_type = 'hot';
CREATE INDEX IF NOT EXISTS idx_fav_state_updated ON favorites(state, updated_at DESC, favorite_id DESC);

CREATE TABLE IF NOT EXISTS snapshots (
  snapshot_id       TEXT PRIMARY KEY,
  favorite_id       TEXT NOT NULL REFERENCES favorites(favorite_id) ON DELETE RESTRICT,
  snapshot_seq      INTEGER NOT NULL DEFAULT 1,
  is_current        INTEGER NOT NULL DEFAULT 1 CHECK (is_current IN (0, 1)),
  capture_source    TEXT NOT NULL CHECK (capture_source IN ('site_live', 'site_prev', 'import_backfill', 'client_card_unverified')),
  completeness      TEXT NOT NULL CHECK (completeness IN ('full_body', 'body_pending', 'preview_only', 'link_only', 'legacy_card', 'media_only_missing', 'pending_reconcile')),
  orig_status       TEXT NOT NULL CHECK (orig_status IN ('saved', 'not_applicable', 'missing')),
  media_saved_count INTEGER NOT NULL DEFAULT 0,
  media_total_count INTEGER NOT NULL DEFAULT 0,
  publication_id    TEXT,
  blogger_revision  TEXT,
  captured_at       TEXT NOT NULL,
  title             TEXT NOT NULL DEFAULT '',
  source_id         TEXT NOT NULL DEFAULT '',
  source_name       TEXT NOT NULL DEFAULT '',
  platform          TEXT NOT NULL DEFAULT '',
  author_name       TEXT NOT NULL DEFAULT '',
  author_handle     TEXT NOT NULL DEFAULT '',
  published_at      TEXT NOT NULL DEFAULT '',
  time_kind         TEXT NOT NULL DEFAULT '',
  payload_json      TEXT NOT NULL,
  UNIQUE (favorite_id, snapshot_seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_snap_current ON snapshots(favorite_id) WHERE is_current = 1;

CREATE TABLE IF NOT EXISTS media_blobs (
  sha256     TEXT PRIMARY KEY,
  mime       TEXT NOT NULL CHECK (mime IN ('image/jpeg', 'image/png', 'image/webp', 'image/gif')),
  byte_size  INTEGER NOT NULL CHECK (byte_size > 0 AND byte_size <= 2097152),
  width      INTEGER NOT NULL CHECK (width > 0 AND width <= 8192),
  height     INTEGER NOT NULL CHECK (height > 0 AND height <= 8192),
  data       BLOB NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshot_media (
  snapshot_id   TEXT NOT NULL REFERENCES snapshots(snapshot_id) ON DELETE RESTRICT,
  ord           INTEGER NOT NULL,
  role          TEXT NOT NULL CHECK (role IN ('cover', 'block', 'blogger_media', 'quote_media')),
  block_index   INTEGER,
  blob_sha256   TEXT REFERENCES media_blobs(sha256) ON DELETE RESTRICT,
  caption       TEXT NOT NULL DEFAULT '',
  orig_safe_url TEXT NOT NULL DEFAULT '',
  status        TEXT NOT NULL CHECK (status IN ('saved', 'remote_not_fetched', 'over_limit', 'missing_in_site', 'invalid_format')),
  PRIMARY KEY (snapshot_id, ord)
);
CREATE INDEX IF NOT EXISTS idx_snapshot_media_blob ON snapshot_media(blob_sha256) WHERE blob_sha256 IS NOT NULL;

CREATE TABLE IF NOT EXISTS ops (
  op_id       TEXT PRIMARY KEY,
  op_type     TEXT NOT NULL CHECK (op_type IN ('save', 'refill', 'trash', 'restore', 'import_batch')),
  favorite_id TEXT,
  status_code INTEGER NOT NULL,
  result_json TEXT NOT NULL,
  created_at  TEXT NOT NULL
);
"""


class DiskGuardError(Exception):
    """Raised when disk free space or DB cap breaches configured safety reserve."""

    def __init__(self, reason: str, details: dict[str, object]) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


class PermissionCheckError(Exception):
    """Raised when storage directory or file permissions violate 0700/0600 rules."""


def utc_iso(ts: float) -> str:
    """Format a POSIX timestamp as UTC ISO-8601 (Python 3.10 compatible)."""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_iso_ts(value: str) -> float:
    """Parse an ISO-8601 UTC/offset timestamp to POSIX seconds."""
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _check_private_dir_mode(path: Path) -> None:
    try:
        st = os.lstat(path)
    except OSError as exc:
        raise PermissionCheckError(f'cannot stat directory {path}: {exc.strerror}') from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise PermissionCheckError(f'not a real directory: {path}')
    if st.st_uid != os.getuid():
        raise PermissionCheckError(f'directory owner mismatch: {path}')
    mode = stat.S_IMODE(st.st_mode)
    if (mode & 0o077) != 0 or (mode & 0o700) != 0o700:
        raise PermissionCheckError(f'directory mode must be 0700, got {oct(mode)}: {path}')


def _check_private_file_mode(path: Path) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PermissionCheckError(f'cannot stat file {path}: {exc.strerror}') from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise PermissionCheckError(f'not a regular file: {path}')
    if st.st_uid != os.getuid():
        raise PermissionCheckError(f'file owner mismatch: {path}')
    mode = stat.S_IMODE(st.st_mode)
    if (mode & 0o077) != 0 or (mode & 0o400) == 0:
        raise PermissionCheckError(f'file mode must be owner-only (0600), got {oct(mode)}: {path}')


def verify_private_storage_permissions(db_path: Path, auth_path: Path) -> None:
    """Verify 0700 directories and 0600 files for db/ and auth/."""
    _check_private_dir_mode(db_path.parent)
    _check_private_file_mode(db_path)
    _check_private_dir_mode(auth_path.parent)
    _check_private_file_mode(auth_path)


def _default_free_bytes(folder: Path) -> int:
    stats = os.statvfs(folder)
    return int(stats.f_bavail) * int(stats.f_frsize)


class FavDatabase:
    """Thread-safe SQLite storage wrapper enforcing DELETE mode and disk guard."""

    def __init__(self, config: FavConfig) -> None:
        self.config = config
        self.db_path = Path(config.db_path)
        self._write_lock = threading.RLock()

    def init_db(self) -> None:
        """Create parent dir (0700), initialize schema, and enforce 0600 permissions."""
        parent = self.db_path.parent
        parent.mkdir(parents=True, exist_ok=True)
        if self.config.enforce_permissions:
            try:
                os.chmod(parent, 0o700)
            except OSError:
                pass
        with self._write_lock:
            conn = self.connect()
            try:
                conn.executescript(SCHEMA_DDL)
                conn.execute(
                    "INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('server_rev', '0')"
                )
                conn.commit()
            finally:
                conn.close()
            if self.config.enforce_permissions and self.db_path.exists():
                try:
                    os.chmod(self.db_path, 0o600)
                except OSError:
                    pass

    def connect(self, *, readonly: bool = False) -> sqlite3.Connection:
        """Open a SQLite connection with mandatory DELETE/FULL/FK/busy_timeout PRAGMAs."""
        if readonly:
            quoted_path = quote(self.db_path.as_posix(), safe='/')
            uri = f'file:{quoted_path}?mode=ro'
            conn = sqlite3.connect(uri, uri=True, timeout=5.0, isolation_level=None)
        else:
            conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            if not readonly:
                mode_row = conn.execute('PRAGMA journal_mode=DELETE;').fetchone()
                if not mode_row or str(mode_row[0]).lower() != 'delete':
                    raise RuntimeError(f'failed to set journal_mode=DELETE, got {mode_row}')
                conn.execute('PRAGMA synchronous=FULL;')
            conn.execute('PRAGMA foreign_keys=ON;')
            conn.execute('PRAGMA busy_timeout=5000;')
            return conn
        except BaseException:
            conn.close()
            raise

    def disk_guard_status(self, *, extra_bytes: int = 0) -> dict[str, object]:
        """Compute current disk reserve & DB size status (optionally projecting ``extra_bytes``)."""
        folder = self.db_path.parent
        free_fn = self.config.free_bytes_fn or _default_free_bytes
        try:
            available_bytes = int(free_fn(folder))
        except OSError:
            available_bytes = 0
        try:
            db_bytes = int(os.stat(self.db_path).st_size) if self.db_path.exists() else 0
        except OSError:
            db_bytes = 0

        projected_extra = max(0, int(extra_bytes))
        low_disk = (
            available_bytes < self.config.static_reserve_bytes
            or (projected_extra > 0 and (available_bytes - projected_extra) < self.config.static_reserve_bytes)
        )
        over_cap = (
            db_bytes >= self.config.db_cap_bytes
            or (projected_extra > 0 and (db_bytes + projected_extra) > self.config.db_cap_bytes)
        )
        active = low_disk or over_cap
        reason = ''
        if low_disk:
            reason = 'insufficient_disk_reserve'
        elif over_cap:
            reason = 'db_cap_reached'
        return {
            'active': active,
            'reason': reason,
            'available_bytes': available_bytes,
            'reserve_bytes': self.config.static_reserve_bytes,
            'db_bytes': db_bytes,
            'db_cap_bytes': self.config.db_cap_bytes,
            'projected_extra_bytes': projected_extra,
        }

    def assert_write_allowed(self, *, extra_bytes: int = 0) -> None:
        status = self.disk_guard_status(extra_bytes=extra_bytes)
        if status['active']:
            raise DiskGuardError(str(status['reason']), status)

    @contextmanager
    def read_connection(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect(readonly=True)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def write_transaction(
        self,
        *,
        check_disk_guard: bool = True,
        extra_bytes: int = 0,
        enforce_post_insert_cap: bool = False,
    ) -> Iterator[sqlite3.Connection]:
        """Serialized short SQLite write transaction with pre-write and pre-commit disk guard (B5/B6)."""
        with self._write_lock:
            initial_status = self.disk_guard_status(extra_bytes=extra_bytes)
            if check_disk_guard and initial_status['active']:
                raise DiskGuardError(str(initial_status['reason']), initial_status)
            initial_db_bytes = int(initial_status['db_bytes'])

            conn = self.connect(readonly=False)
            try:
                conn.execute('BEGIN IMMEDIATE')
                yield conn
                if check_disk_guard and enforce_post_insert_cap:
                    page_count = int(conn.execute('PRAGMA page_count;').fetchone()[0])
                    page_size = int(conn.execute('PRAGMA page_size;').fetchone()[0])
                    projected_db_bytes = page_count * page_size
                    delta_bytes = max(0, projected_db_bytes - initial_db_bytes)
                    live_status = self.disk_guard_status()
                    live_avail = int(live_status['available_bytes'])
                    # In DELETE mode, commit growth must keep final db <= db_cap and free space >= reserve
                    low_disk = (live_avail - delta_bytes) < self.config.static_reserve_bytes
                    over_cap = projected_db_bytes > self.config.db_cap_bytes
                    if low_disk or over_cap:
                        reason = 'insufficient_disk_reserve' if low_disk else 'db_cap_reached'
                        details = dict(live_status)
                        details['active'] = True
                        details['reason'] = reason
                        details['projected_db_bytes'] = projected_db_bytes
                        details['projected_delta_bytes'] = delta_bytes
                        conn.execute('ROLLBACK')
                        raise DiskGuardError(reason, details)
                conn.execute('COMMIT')
            except BaseException:
                try:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
                except sqlite3.Error:
                    pass
                raise
            finally:
                conn.close()

    def get_server_rev(self, conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT value FROM schema_meta WHERE key = 'server_rev'").fetchone()
        return int(row['value']) if row else 0

    def bump_server_rev(self, conn: sqlite3.Connection) -> int:
        current = self.get_server_rev(conn)
        nxt = current + 1
        conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES ('server_rev', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(nxt),),
        )
        return nxt

    def get_meta(self, conn: sqlite3.Connection, key: str) -> str | None:
        row = conn.execute('SELECT value FROM schema_meta WHERE key = ?', (key,)).fetchone()
        return str(row['value']) if row else None

    def backup_to(self, dest_path: Path) -> dict[str, object]:
        """Perform an online SQLite backup (DELETE mode compatible) and verify integrity."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        src_conn = self.connect(readonly=True)
        dst_conn = sqlite3.connect(str(dest), timeout=5.0)
        try:
            src_conn.backup(dst_conn, pages=64, sleep=0.01)
            dst_conn.execute('PRAGMA journal_mode=DELETE;')
            dst_conn.execute('PRAGMA synchronous=FULL;')
            dst_conn.execute('PRAGMA foreign_keys=ON;')
            integrity = [row[0] for row in dst_conn.execute('PRAGMA integrity_check;').fetchall()]
            fk_errors = dst_conn.execute('PRAGMA foreign_key_check;').fetchall()
            rev_row = dst_conn.execute("SELECT value FROM schema_meta WHERE key = 'server_rev'").fetchone()
            server_rev = int(rev_row[0]) if rev_row else 0
            return {
                'dest': str(dest),
                'integrity_ok': integrity == ['ok'],
                'foreign_keys_ok': len(fk_errors) == 0,
                'server_rev': server_rev,
                'byte_size': dest.stat().st_size,
            }
        finally:
            dst_conn.close()
            src_conn.close()
