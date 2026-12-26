"""Reserve-first atomic ledger, 2-hour timestamped preflight check, structured JSONL logging, and 3-day zero-output health.

Addresses A5, A7, A8:
- Exclusive fcntl.flock lock around reserve and finalize phases.
- Reserve-before-request: writes 1 run + estimated input/output-cap tokens and item_id before any network call.
- On success: reconciles with actual sanitized usage. On failure/timeout/SIGKILL: keeps estimate and never retries same item today.
- Corrupted ledger fails closed (never overwrites corrupted file, returns 0 safely).
- Short-window preflight: strictly inspects lines with valid timestamps within the last 2 hours (ignores untimestamped lines).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any

BEIJING = timezone(timedelta(hours=8))

LEDGER_SCHEMA = 'rebang.longform-points-ledger/1'
LEDGER_FILENAME = 'ledger.json'
LEDGER_LOCK_FILENAME = '.ledger.lock'
STATUS_FILENAME = 'status.json'
RUNS_LOG_FILENAME = 'runs.jsonl'

MAX_PER_RUN = 1
MAX_PER_DAY = 6
MAX_PER_SOURCE_PER_DAY = 1
MAX_DAILY_TOKENS = 55_000
MAX_COMPLETION_TOKENS = 500
ESTIMATE_PROMPT_OVERHEAD_TOKENS = 650

PREFLIGHT_LOOKBACK_HOURS = 2
LEDGER_RETENTION_DAYS = 14
ZERO_OUTPUT_ALERT_DAYS = 3
_MAX_TAIL_BYTES = 128 * 1024
_MAX_TAIL_LINES = 800

_ALLOWED_ENTRY_STATUSES = frozenset({'reserved', 'ok', 'error', 'timeout', 'rejected'})
_DEGRADED_ERROR_CODES = frozenset({'RATE_LIMIT_EXCEEDED', 'GATEWAY_BUDGET_EXCEEDED'})
_TEXT_TS_RE = re.compile(
    r'(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)'
)
_TEXT_DEGRADED_RE = re.compile(
    r'http[_ ]?429|status[=:]\s*429|RATE_LIMIT_EXCEEDED|GATEWAY_BUDGET_EXCEEDED|'
    r'gateway_fallback|too many requests|circuit_tripped',
    re.IGNORECASE,
)


class LedgerCorruptedError(RuntimeError):
    """Raised when ledger.json is unreadable, symlinked, malformed, or schema-invalid."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def normalize_beijing(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc).astimezone(BEIJING)
    if now.tzinfo is None:
        return now.replace(tzinfo=BEIJING)
    return now.astimezone(BEIJING)


def write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(path) and path.is_symlink():
        raise OSError(f'refusing to overwrite symlink: {path}')
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_json_atomic(path: Path, data: Any) -> None:
    write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')


@contextmanager
def ledger_lock(archive_dir: Path):
    """Acquire an exclusive fcntl.flock on archive_dir/.ledger.lock."""
    archive_dir.mkdir(parents=True, exist_ok=True)
    lock_path = archive_dir / LEDGER_LOCK_FILENAME
    if os.path.lexists(lock_path) and lock_path.is_symlink():
        raise LedgerCorruptedError('ledger_lock_symlink')
    fd = os.open(
        str(lock_path),
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
        0o600,
    )
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _validate_ledger_entry(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise LedgerCorruptedError('ledger_entry_not_dict')
    run_id = entry.get('run_id')
    date_str = entry.get('date')
    item_id = entry.get('item_id')
    source_key = entry.get('source_key')
    status = entry.get('status')
    hour = entry.get('hour')
    estimated_tokens = entry.get('estimated_tokens')
    total_tokens = entry.get('total_tokens')
    if (
        not isinstance(run_id, str) or not run_id
        or not isinstance(date_str, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date_str)
        or not isinstance(item_id, str) or not item_id
        or not isinstance(source_key, str) or not source_key
        or not isinstance(status, str) or status not in _ALLOWED_ENTRY_STATUSES
        or type(estimated_tokens) is not int or estimated_tokens < 0
        or type(total_tokens) is not int or total_tokens < 0
    ):
        raise LedgerCorruptedError('ledger_entry_invalid_fields')
    if hour is not None and (type(hour) is not int or not (0 <= hour <= 23)):
        raise LedgerCorruptedError('ledger_entry_invalid_hour')
    return entry


def load_ledger(ledger_path: Path) -> dict[str, Any]:
    """Load and strictly validate ledger.json; raises LedgerCorruptedError on any anomaly."""
    if not os.path.lexists(ledger_path):
        return {'schema': LEDGER_SCHEMA, 'entries': []}
    if ledger_path.is_symlink() or not ledger_path.is_file():
        raise LedgerCorruptedError('ledger_not_regular_file')
    try:
        raw_bytes = ledger_path.read_bytes()
        raw = json.loads(raw_bytes.decode('utf-8'))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        raise LedgerCorruptedError('ledger_invalid_json') from None
    if not isinstance(raw, dict) or raw.get('schema') != LEDGER_SCHEMA:
        raise LedgerCorruptedError('ledger_invalid_schema')
    entries = raw.get('entries')
    if not isinstance(entries, list):
        raise LedgerCorruptedError('ledger_invalid_entries')
    for entry in entries:
        _validate_ledger_entry(entry)
    return raw


def _prune_old_entries(entries: list[dict[str, Any]], today_bj: str) -> list[dict[str, Any]]:
    cutoff = (datetime.fromisoformat(today_bj) - timedelta(days=LEDGER_RETENTION_DAYS)).date().isoformat()
    return [entry for entry in entries if entry['date'] >= cutoff]


def summarize_daily_ledger(
    ledger: Mapping[str, Any],
    *,
    now: datetime,
    max_runs: int = MAX_PER_DAY,
    max_tokens: int = MAX_DAILY_TOKENS,
) -> dict[str, Any]:
    now_bj = normalize_beijing(now)
    today = now_bj.date().isoformat()
    today_entries = [e for e in ledger.get('entries', []) if e.get('date') == today]
    runs_used = len(today_entries)
    tokens_used = sum(int(e.get('total_tokens', 0)) for e in today_entries)
    attempted_items = {e['item_id'] for e in today_entries if isinstance(e.get('item_id'), str)}
    used_sources: dict[str, int] = {}
    used_hours: set[int] = set()
    for e in today_entries:
        sk = e.get('source_key')
        if isinstance(sk, str) and sk:
            used_sources[sk] = used_sources.get(sk, 0) + 1
        hr = e.get('hour')
        if type(hr) is int and e.get('mode') == 'scheduled':
            used_hours.add(hr)
    return {
        'date': today,
        'runs_used': runs_used,
        'runs_remaining': max(0, max_runs - runs_used),
        'max_runs': max_runs,
        'tokens_used': tokens_used,
        'tokens_remaining': max(0, max_tokens - tokens_used),
        'max_tokens': max_tokens,
        'attempted_items': attempted_items,
        'used_sources': used_sources,
        'used_hours': used_hours,
    }


def reserve_budget(
    archive_dir: Path,
    *,
    run_id: str,
    now: datetime,
    item_id: str,
    source_key: str,
    estimated_tokens: int,
    mode: str,
    max_runs: int = MAX_PER_DAY,
    max_tokens: int = MAX_DAILY_TOKENS,
    max_per_source: int = MAX_PER_SOURCE_PER_DAY,
    enforce_hour_slot: bool = True,
) -> tuple[bool, str | None, dict[str, Any]]:
    """Atomically check caps and reserve 1 run + estimated_tokens under exclusive fcntl lock.

    Returns (reserved_ok, skip_reason, daily_summary).
    Raises LedgerCorruptedError if ledger.json is damaged.
    """
    now_bj = normalize_beijing(now)
    today = now_bj.date().isoformat()
    ledger_path = archive_dir / LEDGER_FILENAME

    with ledger_lock(archive_dir):
        ledger = load_ledger(ledger_path)
        summary = summarize_daily_ledger(ledger, now=now_bj, max_runs=max_runs, max_tokens=max_tokens)

        if enforce_hour_slot and now_bj.hour in summary['used_hours']:
            return False, 'hour_slot_already_used', summary
        if summary['runs_used'] >= max_runs:
            return False, 'daily_run_cap_reached', summary
        if item_id in summary['attempted_items']:
            return False, 'item_already_attempted_today', summary
        if summary['used_sources'].get(source_key, 0) >= max_per_source:
            return False, 'source_daily_cap_reached', summary
        if summary['tokens_used'] + estimated_tokens > max_tokens:
            return False, 'daily_token_cap_reached', summary

        entries = _prune_old_entries(list(ledger['entries']), today)
        entries.append({
            'run_id': run_id,
            'date': today,
            'hour': now_bj.hour,
            'mode': mode,
            'at': now_bj.isoformat(timespec='seconds'),
            'item_id': item_id,
            'source_key': source_key,
            'status': 'reserved',
            'counted': True,
            'estimated_tokens': int(estimated_tokens),
            'prompt_tokens': 0,
            'completion_tokens': 0,
            'total_tokens': int(estimated_tokens),
            'points_count': 0,
        })
        new_ledger = {'schema': LEDGER_SCHEMA, 'entries': entries}
        write_json_atomic(ledger_path, new_ledger)
        updated = summarize_daily_ledger(new_ledger, now=now_bj, max_runs=max_runs, max_tokens=max_tokens)
        return True, None, updated


def finalize_budget(
    archive_dir: Path,
    *,
    run_id: str,
    now: datetime,
    status: str,
    usage: Mapping[str, int] | None = None,
    points_count: int = 0,
    reason: str | None = None,
    max_runs: int = MAX_PER_DAY,
    max_tokens: int = MAX_DAILY_TOKENS,
) -> dict[str, Any]:
    """Reconcile a previously reserved ledger entry under exclusive lock.

    - On status == 'ok' or 'rejected' (model replied): updates total_tokens to actual usage if > 0; else keeps estimate.
    - On status == 'error' or 'timeout': ALWAYS retains the reserved estimated_tokens (never drops to 0).
    """
    now_bj = normalize_beijing(now)
    ledger_path = archive_dir / LEDGER_FILENAME
    clean_usage = usage or {}
    prompt_t = int(clean_usage.get('prompt_tokens', 0) or 0)
    completion_t = int(clean_usage.get('completion_tokens', 0) or 0)
    total_t = int(clean_usage.get('total_tokens', 0) or 0)
    if total_t <= 0 and (prompt_t > 0 or completion_t > 0):
        total_t = prompt_t + completion_t

    with ledger_lock(archive_dir):
        ledger = load_ledger(ledger_path)
        for entry in ledger['entries']:
            if entry.get('run_id') != run_id:
                continue
            entry['status'] = status if status in _ALLOWED_ENTRY_STATUSES else 'error'
            entry['finished_at'] = now_bj.isoformat(timespec='seconds')
            entry['points_count'] = max(0, int(points_count))
            if reason:
                entry['reason'] = str(reason)[:80]
            if status in ('ok', 'rejected') and total_t > 0:
                entry['prompt_tokens'] = prompt_t
                entry['completion_tokens'] = completion_t
                entry['total_tokens'] = total_t
            else:
                # Failure / timeout / missing usage MUST preserve reserved estimate (A7).
                entry['prompt_tokens'] = prompt_t
                entry['completion_tokens'] = completion_t
                entry['total_tokens'] = max(int(entry.get('estimated_tokens', 0)), total_t)
            break
        write_json_atomic(ledger_path, ledger)
        return summarize_daily_ledger(ledger, now=now_bj, max_runs=max_runs, max_tokens=max_tokens)


def estimate_request_tokens(article_visible_chars: int) -> int:
    """Estimate conservative upper-bound tokens (input chars + overhead + output cap)."""
    return max(0, int(article_visible_chars)) + ESTIMATE_PROMPT_OVERHEAD_TOKENS + MAX_COMPLETION_TOKENS


# ---------- Short-window timestamped preflight log check (A8) ----------

def _read_tail_lines(path: Path) -> tuple[bool, list[str]]:
    if not os.path.lexists(path) or path.is_symlink() or not path.is_file():
        return False, []
    try:
        size = path.stat().st_size
        with path.open('rb') as handle:
            if size > _MAX_TAIL_BYTES:
                handle.seek(size - _MAX_TAIL_BYTES)
                handle.readline()  # discard partial first line
            data = handle.read(_MAX_TAIL_BYTES)
    except OSError:
        return False, []
    lines = data.decode('utf-8', errors='replace').splitlines()
    return True, lines[-_MAX_TAIL_LINES:]


def _parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BEIJING)
    return dt


def _extract_json_timestamp(obj: Mapping[str, Any]) -> datetime | None:
    for key in ('at', 'ts', 'timestamp', 'generated_at', 'created_at', 'time', 'ended_at', 'started_at'):
        dt = _parse_iso_timestamp(obj.get(key))
        if dt is not None:
            return dt
    return None


def _detect_json_degradation(obj: Mapping[str, Any]) -> str | None:
    if obj.get('event') == 'gateway_fallback':
        return 'gateway_fallback'
    if obj.get('circuit_tripped') is True:
        return 'circuit_tripped'
    if obj.get('http_status') == 429:
        return 'http_429'
    err_code = obj.get('error_code')
    if isinstance(err_code, str) and err_code in _DEGRADED_ERROR_CODES:
        return err_code.lower()
    gw_fb = obj.get('gateway_fallbacks')
    if type(gw_fb) is int and gw_fb > 0:
        return 'translate_gateway_fallbacks'
    reason = obj.get('reason')
    if isinstance(reason, str):
        low = reason.lower()
        if any(tok in low for tok in ('429', 'budget_exceeded', 'rate_limit', 'gateway_fallback')):
            return 'reason_degraded'
    return None


def default_preflight_log_paths(
    *,
    logs_dir: Path | None = None,
    archive_dir: Path | None = None,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> list[tuple[str, Path]]:
    targets: list[tuple[str, Path]] = []
    if logs_dir is not None:
        targets.extend([
            ('brief_log', logs_dir / 'brief.jsonl'),
            ('deepseek_usage_log', logs_dir / 'deepseek-usage.jsonl'),
            ('translate_usage_log', logs_dir / 'translate-usage.jsonl'),
            ('translate_log', logs_dir / 'translate.log'),
        ])
    if archive_dir is not None:
        targets.append(('longform_runs_log', archive_dir / RUNS_LOG_FILENAME))
    if root is not None:
        targets.append(('mini_sibling_translate_log', root.resolve().parent / 'log' / 'translate.log'))
    environ = os.environ if env is None else env
    env_log = (environ.get('REBANG_TRANSLATE_LOG') or '').strip()
    if env_log:
        targets.append(('env_translate_log', Path(env_log)))
    return targets


def check_preflight_logs(
    *,
    now: datetime,
    log_paths: Sequence[Path | str] | None = None,
    logs_dir: Path | None = None,
    archive_dir: Path | None = None,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
    lookback_hours: float = PREFLIGHT_LOOKBACK_HOURS,
) -> dict[str, Any]:
    """Check recent 429/degradation signals strictly within the last `lookback_hours` (default 2h).

    CRITICAL (A8): Lines without a valid parseable timestamp are ALWAYS ignored so old untimestamped
    text lines can never permanently stall the feature.
    """
    now_utc = normalize_beijing(now).astimezone(timezone.utc)
    cutoff_utc = now_utc - timedelta(hours=lookback_hours)
    future_limit_utc = now_utc + timedelta(minutes=5)

    raw_targets: list[tuple[str, Path]] = []
    if log_paths is not None:
        for idx, p in enumerate(log_paths, 1):
            raw_targets.append((f'log_{idx}', Path(p)))
    else:
        raw_targets.extend(default_preflight_log_paths(
            logs_dir=logs_dir,
            archive_dir=archive_dir,
            root=root,
            env=env,
        ))

    seen: set[Path] = set()
    targets: list[tuple[str, Path]] = []
    for label, path in raw_targets:
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen:
            continue
        seen.add(key)
        targets.append((label, path))

    checked_sources: list[str] = []
    signals: list[dict[str, str]] = []

    for label, path in targets:
        readable, lines = _read_tail_lines(path)
        if not readable:
            continue
        checked_sources.append(label)
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            parsed = None
            if line.startswith('{') and line.endswith('}'):
                try:
                    candidate = json.loads(line)
                    if isinstance(candidate, dict):
                        parsed = candidate
                except ValueError:
                    parsed = None
            if parsed is not None:
                rec_dt = _extract_json_timestamp(parsed)
                if rec_dt is None:
                    # Strictly ignore untimestamped JSON records (A8).
                    continue
                rec_utc = rec_dt.astimezone(timezone.utc)
                if rec_utc < cutoff_utc or rec_utc > future_limit_utc:
                    continue
                sig = _detect_json_degradation(parsed)
                if sig is not None:
                    signals.append({'source': label, 'signal': sig, 'at': rec_dt.isoformat()})
            else:
                ts_match = _TEXT_TS_RE.search(line)
                if ts_match is None:
                    # Strictly ignore untimestamped plain-text lines (A8).
                    continue
                rec_dt = _parse_iso_timestamp(ts_match.group('ts'))
                if rec_dt is None:
                    continue
                rec_utc = rec_dt.astimezone(timezone.utc)
                if rec_utc < cutoff_utc or rec_utc > future_limit_utc:
                    continue
                if _TEXT_DEGRADED_RE.search(line):
                    signals.append({'source': label, 'signal': 'log_text_degradation', 'at': rec_dt.isoformat()})

    if signals:
        return {
            'ok': False,
            'reason': 'preflight_gateway_degraded',
            'lookback_hours': lookback_hours,
            'checked_sources': checked_sources,
            'signals': signals[:10],
        }
    return {
        'ok': True,
        'reason': None,
        'lookback_hours': lookback_hours,
        'checked_sources': checked_sources,
        'signals': [],
    }


# ---------- Structured JSONL run log & 3-day zero-output health (A8) ----------

def append_run_log(log_path: Path, record: Mapping[str, Any]) -> None:
    """Append one structured JSONL line; ignores symlinks and never raises to break callers."""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(log_path) and log_path.is_symlink():
            return
        with log_path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(dict(record), ensure_ascii=False) + '\n')
    except OSError:
        pass


def compute_zero_output_health(
    archive_dir: Path,
    *,
    now: datetime,
    log_path: Path | None = None,
    alert_days: int = ZERO_OUTPUT_ALERT_DAYS,
    pending_date: str | None = None,
    pending_has_output: bool = False,
) -> dict[str, Any]:
    """Compute sanitized health summary including consecutive zero-output day streak (A8)."""
    now_bj = normalize_beijing(now)
    today_date = now_bj.date()
    enabled_path = archive_dir / 'ENABLED'
    enabled_stat = None
    try:
        st = os.lstat(enabled_path)
        if stat.S_ISREG(st.st_mode):
            enabled_stat = st
    except OSError:
        enabled_stat = None
    enabled = enabled_stat is not None

    active_dates: set[str] = set()
    output_dates: set[str] = set()
    last_run_at: str | None = None
    last_output_date: str | None = None
    if isinstance(pending_date, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', pending_date):
        active_dates.add(pending_date)
        if pending_has_output:
            output_dates.add(pending_date)

    # 1. Inspect ledger.json (if readable)
    ledger_path = archive_dir / LEDGER_FILENAME
    try:
        ledger = load_ledger(ledger_path)
        for entry in ledger.get('entries', []):
            d = entry.get('date')
            if isinstance(d, str):
                active_dates.add(d)
                if entry.get('status') == 'ok' and int(entry.get('points_count', 0)) > 0:
                    output_dates.add(d)
    except LedgerCorruptedError:
        pass

    # 2. Inspect runs.jsonl (both archive_dir/runs.jsonl and optional external log_path)
    candidate_logs = [archive_dir / RUNS_LOG_FILENAME]
    if log_path is not None and log_path not in candidate_logs:
        candidate_logs.append(log_path)
    for lp in candidate_logs:
        readable, lines = _read_tail_lines(lp)
        if not readable:
            continue
        for raw_line in lines:
            raw_line = raw_line.strip()
            if not raw_line.startswith('{'):
                continue
            try:
                rec = json.loads(raw_line)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            rec_date = rec.get('date')
            rec_at = rec.get('at')
            if isinstance(rec_at, str) and (last_run_at is None or rec_at > last_run_at):
                last_run_at = rec_at
            if isinstance(rec_date, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', rec_date):
                if rec.get('reason') != 'disabled':
                    active_dates.add(rec_date)
                if rec.get('status') == 'ok' and int(rec.get('points_count', 0) or 0) > 0:
                    output_dates.add(rec_date)

    if output_dates:
        last_output_date = max(output_dates)

    # Count consecutive Beijing days (walking back from today, or yesterday if today hasn't run yet)
    # where the feature was active and produced 0 valid outputs.
    streak = 0
    if enabled or active_dates:
        today_str = today_date.isoformat()
        start_offset = 0 if (today_str in active_dates or today_str in output_dates) else 1
        for offset in range(start_offset, LEDGER_RETENTION_DAYS):
            day_str = (today_date - timedelta(days=offset)).isoformat()
            if day_str in output_dates:
                break
            if day_str in active_dates:
                streak += 1
            else:
                # Stop streak if there is no run history on that day (feature wasn't running yet).
                break

    # N3: If ENABLED has been active for >= alert_days with zero outputs over recent alert_days
    # (including silent startup crashes that never wrote a run log), flag the zero-output alert.
    if enabled_stat is not None:
        enabled_mtime = datetime.fromtimestamp(enabled_stat.st_mtime, tz=timezone.utc)
        elapsed_days = int((now_bj.astimezone(timezone.utc) - enabled_mtime).total_seconds() // 86400)
        if elapsed_days >= alert_days:
            silent_streak = 0
            for offset in range(min(elapsed_days, LEDGER_RETENTION_DAYS)):
                day_str = (today_date - timedelta(days=offset)).isoformat()
                if day_str in output_dates:
                    break
                silent_streak += 1
            if silent_streak >= alert_days:
                streak = max(streak, silent_streak)

    alert = bool(enabled and streak >= alert_days)
    status = 'disabled' if not enabled else ('alert' if alert else 'ok')
    return {
        'enabled': enabled,
        'status': status,
        'zero_output_streak_days': streak,
        'zero_output_3d_alert': alert,
        'last_output_date': last_output_date,
        'last_run_at': last_run_at,
    }
