#!/usr/bin/env python3
"""DO-side encrypted SQLite backup, rotation, and heartbeat writer (item:925 L3).

Strictly Python 3.10+ standard library only (DO runtime: Ubuntu 22.04.5 LTS / Python 3.10.12).

Security & reliability invariants:
- Never stores or accepts an age private key (rejects AGE-SECRET-KEY- in recipient file).
- Stages plaintext SQLite snapshots inside a 0700 temp dir under db_path.parent (never inside
  sgfav-ro readable backups_dir) and cleans up all temporary files in every exit path.
- Pre-checks disk space: free_bytes >= 2 * db_bytes + static_reserve (default 2.5 GiB).
- Uses sqlite3.Connection.backup() (DELETE mode safe) + PRAGMA integrity_check + foreign_key_check.
- Encrypts via `age -r <recipient> -o <out> <in>` and writes atomic .sqlite3.age + .sha256.
- Rotates DO backups to retain only the newest N (default 3) encrypted packages.
- Atomically updates status.json on EVERY run (even when server_rev has not changed).
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

DEFAULT_DB_PATH = Path('/srv/shiguang-fav/db/favorites.sqlite3')
DEFAULT_BACKUPS_DIR = Path('/srv/shiguang-fav/backups')
DEFAULT_RECIPIENT_FILE = Path('/etc/shiguang-fav/backup-recipient.pub')
DEFAULT_STATIC_RESERVE_BYTES = int(2.5 * 1024 * 1024 * 1024)  # 2.5 GiB
DEFAULT_KEEP_COUNT = 3
DEFAULT_AGE_TIMEOUT_SECONDS = 180
PLAIN_STAGING_DIR_NAME = '.fav-backup-staging'

BACKUP_NAME_RE = re.compile(r'^fav-(\d{8}T\d{6}Z)-rev(\d+)\.sqlite3\.age$')
AGE_RECIPIENT_RE = re.compile(r'^age1[0-9a-z]{58}$')
SHA256_HEX_RE = re.compile(r'^[0-9a-f]{64}$')


class _BackupTerminated(BaseException):
    """Raised on SIGTERM so finally blocks deterministically purge plaintext temps (B3)."""


def utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def utc_stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y%m%dT%H%M%SZ')


def parse_now_arg(raw: str | None) -> float:
    if not raw:
        return time.time()
    text = raw.strip()
    try:
        return float(text)
    except ValueError:
        pass
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _default_free_bytes(folder: Path) -> int:
    st = os.statvfs(folder)
    return int(st.f_bavail) * int(st.f_frsize)


def _reject_var_www(path: Path, label: str) -> None:
    resolved = Path(os.path.realpath(path))
    for candidate in (path, resolved):
        parts = candidate.parts
        if len(parts) >= 3 and parts[0] == '/' and parts[1] == 'var' and parts[2] == 'www':
            raise ValueError(f'{label}: refusing to write under /var/www: {path}')
        if len(parts) >= 4 and parts[0] == '/' and parts[1] == 'private' and parts[2] == 'var' and parts[3] == 'www':
            raise ValueError(f'{label}: refusing to write under /var/www: {path}')


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_bytes(dest: Path, data: bytes, *, mode: int = 0o640) -> None:
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    dir_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_CLOEXEC', 0))
    tmp_name: str | None = None
    try:
        for _ in range(8):
            candidate = f'.{dest.name}.{secrets.token_hex(6)}.tmp'
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                    mode,
                    dir_fd=dir_fd,
                )
            except FileExistsError:
                continue
            tmp_name = candidate
            break
        else:
            raise OSError(f'unable to allocate temp file in {parent}')
        try:
            os.fchmod(fd, mode)
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp_name, dest.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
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


def _atomic_write_json(dest: Path, payload: dict[str, Any], *, mode: int = 0o640) -> None:
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')
    _atomic_write_bytes(dest, raw, mode=mode)


def load_age_recipients(recipient_file: Path) -> list[str]:
    """Read and validate public age recipients; strictly reject any private key material."""
    try:
        st = os.lstat(recipient_file)
    except OSError as exc:
        raise ValueError(f'recipient file unreadable: {recipient_file} ({exc.strerror})') from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ValueError(f'recipient file must be a regular non-symlink file: {recipient_file}')
    if st.st_size > 65536:
        raise ValueError(f'recipient file unexpectedly large: {recipient_file}')

    text = recipient_file.read_text(encoding='utf-8')
    if 'AGE-SECRET-KEY-' in text:
        raise ValueError('REFUSED: private key (AGE-SECRET-KEY-) found in DO recipient file')

    recipients: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#'):
            continue
        if not AGE_RECIPIENT_RE.fullmatch(line):
            raise ValueError(f'invalid age public recipient format in {recipient_file}')
        recipients.append(line)
    if not recipients:
        raise ValueError(f'no age public recipient found in {recipient_file}')
    return recipients


def parse_backup_filename(name: str) -> tuple[str, int] | None:
    m = BACKUP_NAME_RE.fullmatch(name)
    if not m:
        return None
    return (m.group(1), int(m.group(2)))


def list_do_backups(backups_dir: Path) -> list[tuple[str, int, Path]]:
    """Return existing encrypted backups sorted newest first by (timestamp, rev, name)."""
    entries: list[tuple[str, int, Path]] = []
    if not backups_dir.is_dir():
        return entries
    for child in backups_dir.iterdir():
        if child.is_symlink() or not child.is_file():
            continue
        parsed = parse_backup_filename(child.name)
        if parsed is None:
            continue
        stamp, rev = parsed
        entries.append((stamp, rev, child))
    entries.sort(key=lambda item: (item[0], item[1], item[2].name), reverse=True)
    return entries


def rotate_do_backups(backups_dir: Path, *, keep: int = DEFAULT_KEEP_COUNT) -> list[str]:
    """Retain only the newest ``keep`` encrypted packages and prune older/orphaned files."""
    if keep < 1:
        raise ValueError('keep must be >= 1')
    entries = list_do_backups(backups_dir)
    kept_entries = entries[:keep]
    drop_entries = entries[keep:]
    kept_names = {p.name for _, _, p in kept_entries}

    for _, _, age_path in drop_entries:
        sha_path = backups_dir / (age_path.name + '.sha256')
        for p in (sha_path, age_path):
            try:
                p.unlink()
            except FileNotFoundError:
                pass

    # Clean orphaned .sha256 files whose .sqlite3.age was pruned or missing
    for child in backups_dir.iterdir():
        if child.is_symlink() or not child.is_file():
            continue
        if child.name.startswith('fav-') and child.name.endswith('.sqlite3.age.sha256'):
            age_name = child.name[:-len('.sha256')]
            if age_name not in kept_names:
                try:
                    child.unlink()
                except FileNotFoundError:
                    pass

    return [p.name for _, _, p in kept_entries]


def _remove_path_no_follow(path: Path) -> None:
    """Remove a file, symlink, or real directory without ever following symlinks."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError:
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        try:
            path.unlink()
        except OSError:
            pass
        return
    shutil.rmtree(path, ignore_errors=True)


def _cleanup_stale_temps(db_dir: Path, backups_dir: Path) -> None:
    """Purge orphan plaintext snapshots and staged temp files left by SIGKILL/OOM (B3).

    Caller MUST hold the exclusive .fav-backup.lock before invoking this function.
    """
    if db_dir.is_dir() and not db_dir.is_symlink():
        staging_dir = db_dir / PLAIN_STAGING_DIR_NAME
        try:
            st = os.lstat(staging_dir)
        except FileNotFoundError:
            st = None
        except OSError:
            st = None
        if st is not None:
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                _remove_path_no_follow(staging_dir)
            else:
                for child in list(staging_dir.iterdir()):
                    _remove_path_no_follow(child)
        for child in list(db_dir.iterdir()):
            if child.name.startswith('.fav-backup-plain-'):
                _remove_path_no_follow(child)

    if backups_dir.is_dir() and not backups_dir.is_symlink():
        for child in list(backups_dir.iterdir()):
            if child.name.startswith('.fav-') and child.name.endswith('.tmp'):
                _remove_path_no_follow(child)


def _read_existing_status(status_path: Path) -> dict[str, Any]:
    if not status_path.is_file() or status_path.is_symlink():
        return {}
    try:
        doc = json.loads(status_path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _read_db_meta(db_path: Path) -> tuple[int, int | None, str | None]:
    quoted = quote(db_path.as_posix(), safe='/')
    conn = sqlite3.connect(f'file:{quoted}?mode=ro', uri=True, timeout=5.0)
    try:
        conn.execute('PRAGMA busy_timeout=5000;')
        rows = dict(
            conn.execute(
                "SELECT key, value FROM schema_meta WHERE key IN ('server_rev', 'last_local_backup_rev', 'last_local_backup_at')"
            ).fetchall()
        )
        server_rev = int(rows.get('server_rev', '0'))
        raw_last_rev = rows.get('last_local_backup_rev')
        last_rev = int(raw_last_rev) if raw_last_rev is not None and str(raw_last_rev).strip() != '' else None
        raw_last_at = rows.get('last_local_backup_at')
        last_at = str(raw_last_at) if raw_last_at else None
        return server_rev, last_rev, last_at
    finally:
        conn.close()


def _update_db_backup_meta(db_path: Path, *, backup_rev: int, backup_at_iso: str) -> None:
    conn = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
    try:
        conn.execute('PRAGMA journal_mode=DELETE;')
        conn.execute('PRAGMA synchronous=FULL;')
        conn.execute('PRAGMA foreign_keys=ON;')
        conn.execute('PRAGMA busy_timeout=5000;')
        conn.execute('BEGIN IMMEDIATE')
        conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES ('last_local_backup_rev', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(backup_rev),),
        )
        conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES ('last_local_backup_at', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (backup_at_iso,),
        )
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


def _snapshot_and_verify_sqlite(src_db: Path, dest_sqlite: Path) -> int:
    """Create a consistent DELETE-mode snapshot via sqlite3.Connection.backup() and verify integrity."""
    quoted = quote(src_db.as_posix(), safe='/')
    src_conn = sqlite3.connect(f'file:{quoted}?mode=ro', uri=True, timeout=5.0)
    dst_conn = sqlite3.connect(str(dest_sqlite), timeout=5.0)
    try:
        src_conn.execute('PRAGMA busy_timeout=5000;')
        src_conn.backup(dst_conn, pages=64, sleep=0.01)
        dst_conn.execute('PRAGMA journal_mode=DELETE;')
        dst_conn.execute('PRAGMA synchronous=FULL;')
        dst_conn.execute('PRAGMA foreign_keys=ON;')
        integrity = [str(row[0]) for row in dst_conn.execute('PRAGMA integrity_check;').fetchall()]
        if integrity != ['ok']:
            raise RuntimeError(f'snapshot integrity_check failed: {integrity!r}')
        fk_errors = dst_conn.execute('PRAGMA foreign_key_check;').fetchall()
        if fk_errors:
            raise RuntimeError(f'snapshot foreign_key_check failed: {len(fk_errors)} violation(s)')
        row = dst_conn.execute("SELECT value FROM schema_meta WHERE key = 'server_rev'").fetchone()
        snap_rev = int(row[0]) if row else 0
        dst_conn.commit()
        return snap_rev
    finally:
        dst_conn.close()
        src_conn.close()


def _encrypt_with_age(
    *,
    age_bin: str,
    recipients: list[str],
    plaintext_path: Path,
    output_path: Path,
    timeout_seconds: int,
) -> None:
    cmd: list[str] = [age_bin]
    for recipient in recipients:
        cmd.extend(['-r', recipient])
    cmd.extend(['-o', str(output_path), str(plaintext_path)])
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except FileNotFoundError:
        raise RuntimeError(f'age binary not found: {age_bin}') from None
    try:
        stdout_data, stderr_data = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise RuntimeError(f'age encryption timed out after {timeout_seconds}s') from None
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    if proc.returncode != 0:
        err_msg = (stderr_data or stdout_data or '').strip()[:300]
        raise RuntimeError(f'age encryption failed (rc={proc.returncode}): {err_msg}')
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError('age encryption produced empty or missing output')


def run_do_backup(
    *,
    db_path: Path,
    backups_dir: Path,
    recipient_file: Path,
    keep: int = DEFAULT_KEEP_COUNT,
    static_reserve_bytes: int = DEFAULT_STATIC_RESERVE_BYTES,
    age_bin: str = 'age',
    age_timeout: int = DEFAULT_AGE_TIMEOUT_SECONDS,
    now_fn: Callable[[], float] | None = None,
    free_bytes_fn: Callable[[Path], int] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run one DO backup + rotation + status.json heartbeat cycle.

    Returns ``(exit_code, status_dict)``.
    """
    now_ts = now_fn() if now_fn is not None else time.time()
    checked_at = utc_iso(now_ts)
    free_fn = free_bytes_fn or _default_free_bytes

    _reject_var_www(backups_dir, 'backups_dir')
    _reject_var_www(db_path, 'db_path')
    if backups_dir.is_symlink():
        raise ValueError(f'backups_dir must not be a symlink: {backups_dir}')
    if keep < 1:
        raise ValueError('keep must be >= 1')

    backups_dir.mkdir(parents=True, exist_ok=True)
    status_path = backups_dir / 'status.json'
    prev_status = _read_existing_status(status_path)

    # Acquire exclusive lock in db_path.parent (private 0700 dir) to serialize backup runs
    db_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = db_path.parent / '.fav-backup.lock'
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, 'O_CLOEXEC', 0), 0o600)

    plain_tmp_dir: Path | None = None
    staged_age_tmp: Path | None = None
    staged_sha_tmp: Path | None = None
    prev_sigterm: Any = None
    sigterm_installed = False
    if threading.current_thread() is threading.main_thread():
        def _on_sigterm(_signum: int, _frame: Any) -> None:
            raise _BackupTerminated('received SIGTERM during backup')

        prev_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
        sigterm_installed = True
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            status = {
                'schema': 'rebang.fav-backup-status/1',
                'checked_at': checked_at,
                'ok': False,
                'error': 'backup_already_running',
                'backup_created': False,
                'server_rev': prev_status.get('server_rev'),
                'last_local_backup_rev': prev_status.get('last_local_backup_rev'),
                'last_local_backup_at': prev_status.get('last_local_backup_at'),
                'latest_file': prev_status.get('latest_file'),
                'latest_sha256': prev_status.get('latest_sha256'),
                'latest_rev': prev_status.get('latest_rev'),
                'db_bytes': prev_status.get('db_bytes'),
                'disk_free_bytes': prev_status.get('disk_free_bytes'),
            }
            return 4, status

        # B3: With exclusive lock held, always reclaim any orphan plaintext snapshots or
        # staged temp files from prior SIGKILL/OOM runs BEFORE measuring disk free space.
        _cleanup_stale_temps(db_path.parent, backups_dir)

        existing_backups = list_do_backups(backups_dir)
        latest_existing_name = existing_backups[0][2].name if existing_backups else None
        latest_existing_rev = existing_backups[0][1] if existing_backups else None
        latest_existing_sha: str | None = None
        if latest_existing_name:
            if prev_status.get('latest_file') == latest_existing_name and isinstance(prev_status.get('latest_sha256'), str):
                latest_existing_sha = prev_status['latest_sha256']
            else:
                sha_sidecar = backups_dir / (latest_existing_name + '.sha256')
                if sha_sidecar.is_file():
                    first_tok = sha_sidecar.read_text(encoding='utf-8', errors='ignore').strip().split()
                    if first_tok and SHA256_HEX_RE.fullmatch(first_tok[0]):
                        latest_existing_sha = first_tok[0]

        if not db_path.is_file() or db_path.is_symlink():
            disk_free = int(free_fn(backups_dir))
            status = {
                'schema': 'rebang.fav-backup-status/1',
                'checked_at': checked_at,
                'ok': False,
                'error': 'db_missing',
                'backup_created': False,
                'server_rev': None,
                'last_local_backup_rev': None,
                'last_local_backup_at': None,
                'latest_file': latest_existing_name,
                'latest_sha256': latest_existing_sha,
                'latest_rev': latest_existing_rev,
                'db_bytes': 0,
                'disk_free_bytes': disk_free,
            }
            _atomic_write_json(status_path, status)
            return 2, status

        db_bytes = int(db_path.stat().st_size)
        disk_free_bytes = min(int(free_fn(backups_dir)), int(free_fn(db_path.parent)))
        required_bytes = 2 * db_bytes + int(static_reserve_bytes)

        try:
            server_rev, last_backup_rev, last_backup_at = _read_db_meta(db_path)
        except (sqlite3.Error, ValueError, OSError) as exc:
            status = {
                'schema': 'rebang.fav-backup-status/1',
                'checked_at': checked_at,
                'ok': False,
                'error': f'db_meta_read_failed: {type(exc).__name__}',
                'backup_created': False,
                'server_rev': None,
                'last_local_backup_rev': None,
                'last_local_backup_at': None,
                'latest_file': latest_existing_name,
                'latest_sha256': latest_existing_sha,
                'latest_rev': latest_existing_rev,
                'db_bytes': db_bytes,
                'disk_free_bytes': disk_free_bytes,
            }
            _atomic_write_json(status_path, status)
            return 1, status

        # Mandatory pre-check: free >= 2 * db_size + static_reserve (2.5 GiB)
        if disk_free_bytes < required_bytes:
            _cleanup_stale_temps(db_path.parent, backups_dir)
            status = {
                'schema': 'rebang.fav-backup-status/1',
                'checked_at': checked_at,
                'ok': False,
                'error': 'insufficient_disk_space',
                'backup_created': False,
                'server_rev': server_rev,
                'last_local_backup_rev': last_backup_rev,
                'last_local_backup_at': last_backup_at,
                'latest_file': latest_existing_name,
                'latest_sha256': latest_existing_sha,
                'latest_rev': latest_existing_rev,
                'db_bytes': db_bytes,
                'disk_free_bytes': disk_free_bytes,
                'required_bytes': required_bytes,
                'kept_files': [p.name for _, _, p in existing_backups],
            }
            _atomic_write_json(status_path, status)
            return 3, status

        needs_backup = (
            last_backup_rev is None
            or server_rev > last_backup_rev
            or latest_existing_name is None
        )
        if not needs_backup:
            kept_files = rotate_do_backups(backups_dir, keep=keep)
            status = {
                'schema': 'rebang.fav-backup-status/1',
                'checked_at': checked_at,
                'ok': True,
                'error': None,
                'backup_created': False,
                'server_rev': server_rev,
                'last_local_backup_rev': last_backup_rev,
                'last_local_backup_at': last_backup_at,
                'latest_file': latest_existing_name,
                'latest_sha256': latest_existing_sha,
                'latest_rev': latest_existing_rev,
                'db_bytes': db_bytes,
                'disk_free_bytes': disk_free_bytes,
                'required_bytes': required_bytes,
                'kept_files': kept_files,
            }
            _atomic_write_json(status_path, status)
            return 0, status

        try:
            recipients = load_age_recipients(recipient_file)
            # Plaintext snapshot stays strictly inside private 0700 staging dir under db_path.parent
            staging_root = db_path.parent / PLAIN_STAGING_DIR_NAME
            staging_root.mkdir(mode=0o700, exist_ok=True)
            os.chmod(staging_root, 0o700)
            plain_tmp_dir = Path(tempfile.mkdtemp(prefix='run-', dir=str(staging_root)))
            os.chmod(plain_tmp_dir, 0o700)
            plain_snap_path = plain_tmp_dir / 'favorites.sqlite3'

            snap_rev = _snapshot_and_verify_sqlite(db_path, plain_snap_path)
            os.chmod(plain_snap_path, 0o600)

            stamp = utc_stamp(now_ts)
            age_name = f'fav-{stamp}-rev{snap_rev}.sqlite3.age'
            sha_name = age_name + '.sha256'
            token = secrets.token_hex(6)
            staged_age_tmp = backups_dir / f'.{age_name}.{token}.tmp'
            staged_sha_tmp = backups_dir / f'.{sha_name}.{token}.tmp'

            _encrypt_with_age(
                age_bin=age_bin,
                recipients=recipients,
                plaintext_path=plain_snap_path,
                output_path=staged_age_tmp,
                timeout_seconds=age_timeout,
            )
            os.chmod(staged_age_tmp, 0o640)
            age_sha256 = _sha256_file(staged_age_tmp)

            # Write sha256 sidecar and fsync both staged files before atomic rename
            sha_line = f'{age_sha256}  {age_name}\n'.encode()
            fd_sha = os.open(
                staged_sha_tmp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                0o640,
            )
            try:
                os.fchmod(fd_sha, 0o640)
                os.write(fd_sha, sha_line)
                os.fsync(fd_sha)
            finally:
                os.close(fd_sha)

            fd_age = os.open(staged_age_tmp, os.O_RDONLY)
            try:
                os.fsync(fd_age)
            finally:
                os.close(fd_age)

            final_age = backups_dir / age_name
            final_sha = backups_dir / sha_name
            os.replace(staged_age_tmp, final_age)
            staged_age_tmp = None
            os.replace(staged_sha_tmp, final_sha)
            staged_sha_tmp = None

            dir_fd = os.open(backups_dir, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            except OSError:
                pass
            finally:
                os.close(dir_fd)

            kept_files = rotate_do_backups(backups_dir, keep=keep)
            _update_db_backup_meta(db_path, backup_rev=snap_rev, backup_at_iso=checked_at)

            post_free_bytes = min(int(free_fn(backups_dir)), int(free_fn(db_path.parent)))
            status = {
                'schema': 'rebang.fav-backup-status/1',
                'checked_at': checked_at,
                'ok': True,
                'error': None,
                'backup_created': True,
                'server_rev': snap_rev,
                'last_local_backup_rev': snap_rev,
                'last_local_backup_at': checked_at,
                'latest_file': age_name,
                'latest_sha256': age_sha256,
                'latest_rev': snap_rev,
                'db_bytes': db_bytes,
                'disk_free_bytes': post_free_bytes,
                'required_bytes': required_bytes,
                'kept_files': kept_files,
            }
            _atomic_write_json(status_path, status)
            return 0, status
        except (sqlite3.Error, ValueError, OSError, RuntimeError) as exc:
            status = {
                'schema': 'rebang.fav-backup-status/1',
                'checked_at': checked_at,
                'ok': False,
                'error': f'{type(exc).__name__}: {exc}',
                'backup_created': False,
                'server_rev': server_rev,
                'last_local_backup_rev': last_backup_rev,
                'last_local_backup_at': last_backup_at,
                'latest_file': latest_existing_name,
                'latest_sha256': latest_existing_sha,
                'latest_rev': latest_existing_rev,
                'db_bytes': db_bytes,
                'disk_free_bytes': disk_free_bytes,
                'required_bytes': required_bytes,
                'kept_files': [p.name for _, _, p in existing_backups],
            }
            _atomic_write_json(status_path, status)
            return 1, status
    finally:
        if plain_tmp_dir is not None and plain_tmp_dir.exists():
            _remove_path_no_follow(plain_tmp_dir)
        for tmp_p in (staged_age_tmp, staged_sha_tmp):
            if tmp_p is not None and (tmp_p.exists() or tmp_p.is_symlink()):
                _remove_path_no_follow(tmp_p)
        if sigterm_installed:
            signal.signal(signal.SIGTERM, prev_sigterm)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description='DO encrypted SQLite backup, rotation, and status.json heartbeat for Shiguang favorites vault.'
    )
    p.add_argument('--db-path', type=Path, default=DEFAULT_DB_PATH)
    p.add_argument('--backups-dir', type=Path, default=DEFAULT_BACKUPS_DIR)
    p.add_argument('--recipient-file', type=Path, default=DEFAULT_RECIPIENT_FILE)
    p.add_argument('--keep', type=int, default=DEFAULT_KEEP_COUNT)
    p.add_argument('--static-reserve-bytes', type=int, default=DEFAULT_STATIC_RESERVE_BYTES)
    p.add_argument('--age-bin', default='age')
    p.add_argument('--age-timeout', type=int, default=DEFAULT_AGE_TIMEOUT_SECONDS)
    p.add_argument('--now', default=None, help='Override current UTC time (epoch or ISO-8601, for testing)')
    p.add_argument('--json', action='store_true', help='Print full status JSON to stdout')
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    now_val = parse_now_arg(args.now) if args.now else None
    try:
        rc, status = run_do_backup(
            db_path=args.db_path,
            backups_dir=args.backups_dir,
            recipient_file=args.recipient_file,
            keep=args.keep,
            static_reserve_bytes=args.static_reserve_bytes,
            age_bin=args.age_bin,
            age_timeout=args.age_timeout,
            now_fn=(lambda: now_val) if now_val is not None else None,
        )
    except _BackupTerminated:
        return 143
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        state_word = 'ok' if status.get('ok') else f"FAIL({status.get('error')})"
        print(
            f"[fav-backup-do] {state_word} rev={status.get('server_rev')} "
            f"created={status.get('backup_created')} latest={status.get('latest_file')} "
            f"free_bytes={status.get('disk_free_bytes')}"
        )
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
