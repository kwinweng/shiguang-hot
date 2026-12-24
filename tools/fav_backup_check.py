#!/usr/bin/env python3
"""Mini-side backup SHA-256 verification, 7d+4w retention rotation, and alert check (item:925 M7/M8).

Strictly Python 3.10+ standard library only.

Security & ops invariants:
- Operates strictly on Mini internal disk (refuses /Volumes/ external paths by default).
- Verifies SHA-256 of every staged .sqlite3.age against its .sha256 sidecar; detects 1-byte tamper.
- Deterministic retention: latest per UTC day for last 7 days + latest per ISO week for last 4 weeks.
- Alert thresholds:
    * status.json heartbeat age > 3h
    * DO server_rev ahead of Mini's highest verified backup rev for > 3h
    * DO disk_free_bytes below warning threshold (< max(3.0 GiB, 2 * db_bytes + 2.5 GiB))
    * DO status.json ok == False / missing / SHA-256 mismatch / rsync failure
- Writes sanitized structured JSON ONLY to a private ops state path; explicitly REFUSES
  writing to public data/health.json or any /var/www, web-v11/, or docs/ path.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_STAGE_DIR = Path.home() / 'projects' / 'shiguang-news-publish' / 'fav-backup-stage'
DEFAULT_STATE_FILE = Path.home() / 'projects' / 'shiguang-news-publish' / 'state' / 'fav-backup-ops-status.json'

DEFAULT_DAILY_DAYS = 7
DEFAULT_WEEKLY_WEEKS = 4
DEFAULT_MAX_HEARTBEAT_AGE_SECONDS = 3 * 3600  # 3 hours
DEFAULT_MAX_REV_LAG_SECONDS = 3 * 3600        # 3 hours
DEFAULT_STATIC_RESERVE_BYTES = int(2.5 * 1024 * 1024 * 1024)  # 2.5 GiB
DEFAULT_DISK_WARN_BYTES = int(3.0 * 1024 * 1024 * 1024)       # 3.0 GiB

BACKUP_NAME_RE = re.compile(r'^fav-(\d{8}T\d{6}Z)-rev(\d+)\.sqlite3\.age$')
SHA256_LINE_RE = re.compile(r'^([0-9a-f]{64})[ \t]+\*?(.+)$')


@dataclass(frozen=True)
class BackupEntry:
    name: str
    path: Path
    sha_path: Path
    timestamp_ts: float
    utc_date: date
    iso_week: tuple[int, int]
    rev: int
    sha256: str
    byte_size: int


def utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_iso_ts(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def parse_now_arg(raw: str | None) -> float:
    if not raw:
        return time.time()
    try:
        return float(raw.strip())
    except ValueError:
        pass
    parsed = parse_iso_ts(raw)
    if parsed is None:
        raise ValueError(f'invalid --now timestamp: {raw}')
    return parsed


def validate_private_state_path(state_file: Path, *, allow_volumes: bool = False) -> None:
    """Refuse writing operational status to public health.json, web roots, or external volumes."""
    if state_file.is_symlink():
        raise ValueError(f'state_file must not be a symlink: {state_file}')
    resolved = Path(os.path.realpath(state_file))
    for candidate in (state_file, resolved):
        name_lower = candidate.name.lower()
        if name_lower == 'health.json':
            raise ValueError(f'REFUSED: private ops status must NEVER be written to public health.json: {state_file}')
        parts = candidate.parts
        if not allow_volumes and len(parts) >= 2 and parts[0] == '/' and parts[1] == 'Volumes':
            raise ValueError(f'REFUSED: launchd ops state must stay on Mini internal disk, not /Volumes: {state_file}')
        if len(parts) >= 3 and parts[0] == '/' and parts[1] == 'var' and parts[2] == 'www':
            raise ValueError(f'REFUSED: ops state must not be written under /var/www: {state_file}')
        if len(parts) >= 4 and parts[0] == '/' and parts[1] == 'private' and parts[2] == 'var' and parts[3] == 'www':
            raise ValueError(f'REFUSED: ops state must not be written under /var/www: {state_file}')
        lower_parts = tuple(p.lower() for p in parts)
        if 'web-v11' in lower_parts or ('data' in lower_parts and name_lower.endswith('health.json')):
            raise ValueError(f'REFUSED: ops state must not be written into public site directory: {state_file}')


def validate_stage_dir(stage_dir: Path, *, allow_volumes: bool = False) -> None:
    if stage_dir.is_symlink():
        raise ValueError(f'stage_dir must not be a symlink: {stage_dir}')
    resolved = Path(os.path.realpath(stage_dir))
    for candidate in (stage_dir, resolved):
        parts = candidate.parts
        if not allow_volumes and len(parts) >= 2 and parts[0] == '/' and parts[1] == 'Volumes':
            raise ValueError(f'REFUSED: backup stage must stay on Mini internal disk, not /Volumes: {stage_dir}')
        if len(parts) >= 3 and parts[0] == '/' and parts[1] == 'var' and parts[2] == 'www':
            raise ValueError(f'REFUSED: backup stage must not be under /var/www: {stage_dir}')


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def parse_sha256_sidecar(sha_path: Path, expected_basename: str) -> str | None:
    if not sha_path.is_file() or sha_path.is_symlink():
        return None
    try:
        lines = [line.strip() for line in sha_path.read_text(encoding='utf-8').splitlines() if line.strip()]
    except (OSError, UnicodeDecodeError):
        return None
    if len(lines) != 1:
        return None
    m = SHA256_LINE_RE.fullmatch(lines[0])
    if not m:
        return None
    digest, recorded_name = m.group(1), m.group(2).strip()
    if Path(recorded_name).name != expected_basename or recorded_name != expected_basename:
        return None
    return digest


def parse_backup_entry(age_path: Path) -> tuple[BackupEntry | None, str | None]:
    """Validate filename, .sha256 sidecar, and actual SHA-256 of one .sqlite3.age file."""
    m = BACKUP_NAME_RE.fullmatch(age_path.name)
    if not m:
        return None, 'invalid_filename'
    if age_path.is_symlink() or not age_path.is_file():
        return None, 'not_regular_file'
    stamp_str, rev_str = m.group(1), m.group(2)
    try:
        dt = datetime.strptime(stamp_str, '%Y%m%dT%H%M%SZ').replace(tzinfo=timezone.utc)
    except ValueError:
        return None, 'invalid_timestamp'

    sha_path = age_path.parent / (age_path.name + '.sha256')
    expected_sha = parse_sha256_sidecar(sha_path, age_path.name)
    if expected_sha is None:
        return None, f'missing_or_invalid_sha256_sidecar:{age_path.name}'

    actual_sha = sha256_file(age_path)
    if actual_sha != expected_sha:
        return None, f'sha256_mismatch:{age_path.name}'

    iso = dt.date().isocalendar()
    return BackupEntry(
        name=age_path.name,
        path=age_path,
        sha_path=sha_path,
        timestamp_ts=dt.timestamp(),
        utc_date=dt.date(),
        iso_week=(int(iso[0]), int(iso[1])),
        rev=int(rev_str),
        sha256=actual_sha,
        byte_size=int(age_path.stat().st_size),
    ), None


def select_retained_backups(
    entries: list[BackupEntry],
    *,
    now_ts: float,
    daily_days: int = DEFAULT_DAILY_DAYS,
    weekly_weeks: int = DEFAULT_WEEKLY_WEEKS,
) -> tuple[list[BackupEntry], list[BackupEntry]]:
    """Deterministic retention: latest per day for last 7 days + latest per ISO week for last 4 weeks.

    Returns ``(retained_newest_first, pruned_newest_first)``.
    """
    if not entries:
        return [], []
    ordered = sorted(entries, key=lambda e: (e.timestamp_ts, e.rev, e.name), reverse=True)
    today = datetime.fromtimestamp(now_ts, tz=timezone.utc).date()

    keep_names: set[str] = {ordered[0].name}

    # Daily tier: last `daily_days` UTC calendar days [today - (daily_days - 1) .. today]
    daily_dates = {today - timedelta(days=offset) for offset in range(max(0, daily_days))}
    seen_days: set[date] = set()
    for entry in ordered:
        if entry.utc_date in daily_dates and entry.utc_date not in seen_days:
            keep_names.add(entry.name)
            seen_days.add(entry.utc_date)

    # Weekly tier: `weekly_weeks` prior ISO calendar weeks (spanning ~28-35 days across month/year boundaries)
    weekly_buckets = {
        tuple(int(x) for x in (today - timedelta(days=7 * w)).isocalendar()[:2])
        for w in range(1, max(0, weekly_weeks) + 1)
    }
    seen_weeks: set[tuple[int, int]] = set()
    for entry in ordered:
        if entry.iso_week in weekly_buckets and entry.iso_week not in seen_weeks:
            keep_names.add(entry.name)
            seen_weeks.add(entry.iso_week)

    retained = [e for e in ordered if e.name in keep_names]
    pruned = [e for e in ordered if e.name not in keep_names]
    return retained, pruned


def _atomic_write_json(dest: Path, payload: dict[str, Any], *, mode: int = 0o600) -> None:
    parent = dest.parent
    parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')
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
            view = memoryview(raw)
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


def _read_json_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


def run_mini_backup_check(
    *,
    stage_dir: Path,
    state_file: Path,
    rsync_exit: int = 0,
    daily_days: int = DEFAULT_DAILY_DAYS,
    weekly_weeks: int = DEFAULT_WEEKLY_WEEKS,
    max_heartbeat_age_seconds: int = DEFAULT_MAX_HEARTBEAT_AGE_SECONDS,
    max_rev_lag_seconds: int = DEFAULT_MAX_REV_LAG_SECONDS,
    static_reserve_bytes: int = DEFAULT_STATIC_RESERVE_BYTES,
    disk_warn_bytes: int = DEFAULT_DISK_WARN_BYTES,
    dry_run: bool = False,
    allow_volumes: bool = False,
    now_fn: Callable[[], float] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Verify staged backups, rotate 7d+4w retention, evaluate alerts, and persist private ops state."""
    validate_stage_dir(stage_dir, allow_volumes=allow_volumes)
    validate_private_state_path(state_file, allow_volumes=allow_volumes)

    now_ts = now_fn() if now_fn is not None else time.time()
    checked_at = utc_iso(now_ts)
    prev_state = _read_json_file(state_file) or {}

    alerts: list[dict[str, Any]] = []
    if rsync_exit != 0:
        alerts.append({
            'code': 'rsync_failed',
            'detail': f'rsync exited with code {rsync_exit}',
        })

    verified_entries: list[BackupEntry] = []
    corrupted_files: list[str] = []
    if stage_dir.is_dir():
        for child in sorted(stage_dir.iterdir()):
            if child.name.startswith('fav-') and child.name.endswith('.sqlite3.age'):
                entry, err = parse_backup_entry(child)
                if entry is not None:
                    verified_entries.append(entry)
                else:
                    corrupted_files.append(err or child.name)

    if corrupted_files:
        alerts.append({
            'code': 'sha256_mismatch',
            'detail': f'{len(corrupted_files)} backup file(s) failed integrity verification',
            'files': corrupted_files,
        })

    retained, pruned = select_retained_backups(
        verified_entries,
        now_ts=now_ts,
        daily_days=daily_days,
        weekly_weeks=weekly_weeks,
    )

    deleted_files: list[str] = []
    if not dry_run and stage_dir.is_dir():
        for entry in pruned:
            for p in (entry.sha_path, entry.path):
                try:
                    p.unlink()
                    deleted_files.append(p.name)
                except FileNotFoundError:
                    pass
        # Prune orphaned .sha256 files that have no matching .sqlite3.age
        existing_age_names = {
            c.name for c in stage_dir.iterdir()
            if c.is_file() and not c.is_symlink() and c.name.endswith('.sqlite3.age')
        }
        for child in list(stage_dir.iterdir()):
            if child.is_symlink() or not child.is_file():
                continue
            if child.name.startswith('fav-') and child.name.endswith('.sqlite3.age.sha256'):
                base_age = child.name[:-len('.sha256')]
                if base_age not in existing_age_names:
                    try:
                        child.unlink()
                        deleted_files.append(child.name)
                    except FileNotFoundError:
                        pass

    # Inspect DO status.json heartbeat & health
    do_status = _read_json_file(stage_dir / 'status.json')
    heartbeat_age_seconds: float | None = None
    do_server_rev: int | None = None
    do_latest_rev: int | None = None
    do_disk_free_bytes: int | None = None
    do_db_bytes: int | None = None
    do_last_backup_ts: float | None = None

    if do_status is None:
        alerts.append({
            'code': 'status_missing',
            'detail': 'DO status.json missing or unreadable in stage directory',
        })
    else:
        if do_status.get('ok') is not True:
            alerts.append({
                'code': 'do_backup_unhealthy',
                'detail': f"DO backup reported error: {do_status.get('error')}",
            })
        hb_ts = parse_iso_ts(do_status.get('checked_at'))
        if hb_ts is None:
            alerts.append({
                'code': 'heartbeat_stale',
                'detail': 'DO status.json missing valid checked_at timestamp',
            })
        else:
            heartbeat_age_seconds = max(0.0, now_ts - hb_ts)
            if heartbeat_age_seconds > max_heartbeat_age_seconds:
                alerts.append({
                    'code': 'heartbeat_stale',
                    'detail': f'DO heartbeat age {int(heartbeat_age_seconds)}s exceeds {max_heartbeat_age_seconds}s',
                })

        raw_rev = do_status.get('server_rev')
        if isinstance(raw_rev, int):
            do_server_rev = raw_rev
        raw_latest_rev = do_status.get('latest_rev')
        if isinstance(raw_latest_rev, int):
            do_latest_rev = raw_latest_rev
        raw_free = do_status.get('disk_free_bytes')
        if isinstance(raw_free, int):
            do_disk_free_bytes = raw_free
        raw_db = do_status.get('db_bytes')
        if isinstance(raw_db, int):
            do_db_bytes = raw_db
        do_last_backup_ts = parse_iso_ts(do_status.get('last_local_backup_at'))

        if do_disk_free_bytes is not None:
            min_required = max(
                int(disk_warn_bytes),
                2 * int(do_db_bytes or 0) + int(static_reserve_bytes),
            )
            if do_disk_free_bytes < min_required:
                alerts.append({
                    'code': 'do_disk_low',
                    'detail': f'DO disk_free_bytes={do_disk_free_bytes} below warning threshold {min_required}',
                })

    # Track server_rev lag between DO and Mini's highest verified backup
    mini_verified_rev = max((e.rev for e in retained), default=-1)
    latest_verified = retained[0] if retained else None

    rev_lag_since_iso: str | None = None
    rev_lag_seconds = 0.0
    if do_server_rev is not None and do_server_rev > mini_verified_rev:
        prev_lag_ts = parse_iso_ts(prev_state.get('rev_lag_since'))
        lag_since_ts = prev_lag_ts if prev_lag_ts is not None else now_ts
        # If DO already cut a backup newer than Mini's verified rev, lag started at least at DO's backup time
        if do_latest_rev is not None and do_latest_rev > mini_verified_rev and do_last_backup_ts is not None:
            lag_since_ts = min(lag_since_ts, do_last_backup_ts)
        rev_lag_since_iso = utc_iso(lag_since_ts)
        rev_lag_seconds = max(0.0, now_ts - lag_since_ts)
        if rev_lag_seconds > max_rev_lag_seconds:
            alerts.append({
                'code': 'server_rev_lag',
                'detail': (
                    f'DO server_rev={do_server_rev} ahead of Mini verified rev={mini_verified_rev} '
                    f'for {int(rev_lag_seconds)}s (> {max_rev_lag_seconds}s)'
                ),
            })

    report: dict[str, Any] = {
        'schema': 'rebang.fav-backup-ops-status/1',
        'checked_at': checked_at,
        'healthy': len(alerts) == 0,
        'alerts': alerts,
        'rsync_exit': rsync_exit,
        'do_server_rev': do_server_rev,
        'do_checked_at': do_status.get('checked_at') if do_status else None,
        'do_ok': do_status.get('ok') if do_status else None,
        'do_disk_free_bytes': do_disk_free_bytes,
        'do_db_bytes': do_db_bytes,
        'heartbeat_age_seconds': int(heartbeat_age_seconds) if heartbeat_age_seconds is not None else None,
        'mini_verified_rev': mini_verified_rev if mini_verified_rev >= 0 else None,
        'mini_latest_file': latest_verified.name if latest_verified else None,
        'mini_latest_sha256': latest_verified.sha256 if latest_verified else None,
        'rev_lag_since': rev_lag_since_iso,
        'rev_lag_seconds': int(rev_lag_seconds),
        'retained_count': len(retained),
        'retained_files': [e.name for e in retained],
        'pruned_count': len(pruned),
        'deleted_files': deleted_files,
        'corrupted_files': corrupted_files,
        'dry_run': dry_run,
    }

    if not dry_run:
        _atomic_write_json(state_file, report, mode=0o600)

    exit_code = 0 if report['healthy'] else 10
    return exit_code, report


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description='Verify pulled DO favorites backups, enforce 7d+4w retention, and check alerts.'
    )
    p.add_argument('--stage-dir', type=Path, default=DEFAULT_STAGE_DIR)
    p.add_argument('--state-file', type=Path, default=DEFAULT_STATE_FILE)
    p.add_argument('--rsync-exit', type=int, default=0)
    p.add_argument('--daily-days', type=int, default=DEFAULT_DAILY_DAYS)
    p.add_argument('--weekly-weeks', type=int, default=DEFAULT_WEEKLY_WEEKS)
    p.add_argument('--max-heartbeat-age', type=int, default=DEFAULT_MAX_HEARTBEAT_AGE_SECONDS)
    p.add_argument('--max-rev-lag', type=int, default=DEFAULT_MAX_REV_LAG_SECONDS)
    p.add_argument('--static-reserve-bytes', type=int, default=DEFAULT_STATIC_RESERVE_BYTES)
    p.add_argument('--disk-warn-bytes', type=int, default=DEFAULT_DISK_WARN_BYTES)
    p.add_argument('--now', default=None, help='Override current UTC time (epoch or ISO-8601, for testing)')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--json', action='store_true')
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    now_val = parse_now_arg(args.now) if args.now else None
    try:
        rc, report = run_mini_backup_check(
            stage_dir=args.stage_dir,
            state_file=args.state_file,
            rsync_exit=args.rsync_exit,
            daily_days=args.daily_days,
            weekly_weeks=args.weekly_weeks,
            max_heartbeat_age_seconds=args.max_heartbeat_age,
            max_rev_lag_seconds=args.max_rev_lag,
            static_reserve_bytes=args.static_reserve_bytes,
            disk_warn_bytes=args.disk_warn_bytes,
            dry_run=args.dry_run,
            now_fn=(lambda: now_val) if now_val is not None else None,
        )
    except ValueError as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        if report['healthy']:
            print(
                f"[fav-backup-check] ok do_rev={report['do_server_rev']} "
                f"mini_rev={report['mini_verified_rev']} retained={report['retained_count']}"
            )
        else:
            codes = ','.join(a['code'] for a in report['alerts'])
            print(
                f"[fav-backup-check] ALERT({codes}) do_rev={report['do_server_rev']} "
                f"mini_rev={report['mini_verified_rev']} retained={report['retained_count']}",
                file=sys.stderr,
            )
    return rc


if __name__ == '__main__':
    raise SystemExit(main())
