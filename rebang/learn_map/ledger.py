"""Shared trial budget ledger, single-instance lock, and 2-hour preflight guard for `#/learn`.

PURE STDLIB ONLY (zero third-party imports).

Hard invariants (spec-v2-locked §1, §5.1, §5.4):
- Unique trial identity `TRIAL_ID = "news-1041-trial-20261227-20270110"`.
- Separate `.ledger.initialized` marker + `.ledger.lock` (`0700`/`0600` + `O_NOFOLLOW`).
- First initialization idempotently seeds 2026-12-27 historical spend (`20,009 + 3,260 = 23,269`)
  and locks `day_modes["2026-12-27"] = "sample_and_calib"`.
- Missing/corrupted/symlinked/seed-tampered ledger after init -> fail-closed `LedgerCorruptedError`.
- Zero entry pruning across all 15 trial days (`2026-12-27` .. `2027-01-10`).
- Under exclusive lock: `(run_id, stage, item_id)` dedupe, same-day `extract`/`assemble` mutual
  exclusion, triple hard caps (`<= 30,000/day`, `<= 150,000/7d`, `<= 300,000/trial`),
  `MAX_EXTRACT_PER_DAY = 4` (no 10-article cold-start exception).
- Failure/timeout/SIGKILL/non-`stop`/malformed usage retains full `est_reserve`;
  rejects bool/negative/contradictory usage; `actual > est_reserve` charges higher actual and
  triggers `daily_budget_overrun_halt` for the rest of that Beijing day.
- 2h preflight inspects default logs + `var/rebang/logs/learn-map.jsonl`.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import errno
import fcntl
import json
import math
import os
from pathlib import Path
import re
import secrets
import stat
from typing import Any

from rebang.learn_map.schema import (
    BEIJING,
    LEDGER_SCHEMA,
    MAX_SAFE_USAGE_INT,
    TRIAL_FIRST_DATE,
    TRIAL_ID,
    SafePathError,
    StrictJSONError,
    is_strict_int,
    open_dir_nofollow,
    read_regular_file_nofollow,
    strict_json_loads,
    to_beijing,
)

LEDGER_FILENAME = 'ledger.json'
LEDGER_LOCK_FILENAME = '.ledger.lock'
LEDGER_INITIALIZED_FILENAME = '.ledger.initialized'
RUN_LOCK_FILENAME = '.run.lock'
LEARN_MAP_LOG_FILENAME = 'learn-map.jsonl'

DAILY_TOKEN_CAP = 30_000
ROLLING_7D_TOKEN_CAP = 150_000
TRIAL_TOTAL_TOKEN_CAP = 300_000
MAX_EXTRACT_PER_DAY = 4
MAX_EXTRACT_PER_WEEK = 20

PREFLIGHT_LOOKBACK_HOURS = 2.0
_MAX_TAIL_BYTES = 128 * 1024
_MAX_TAIL_LINES = 800

SEED_SAMPLE_RUN_ID = 'seed_sample_20261227'
SEED_SAMPLE_TOKENS = 20_009
SEED_CALIB_RUN_ID = 'seed_calib_20261227'
SEED_CALIB_TOKENS = 3_260
SEED_COMBINED_TOKENS = SEED_SAMPLE_TOKENS + SEED_CALIB_TOKENS  # 23,269

_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_ALLOWED_MODES = frozenset({'extract', 'assemble', 'sample_and_calib'})
_ALLOWED_STATUSES = frozenset({'reserved', 'ok', 'error', 'timeout', 'rejected'})
_DEGRADED_ERROR_CODES = frozenset({'RATE_LIMIT_EXCEEDED', 'GATEWAY_BUDGET_EXCEEDED'})
_TEXT_TS_RE = re.compile(
    r'(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)'
)
_TEXT_DEGRADED_RE = re.compile(
    r'http[_ ]?429|status[=:]\s*429|RATE_LIMIT_EXCEEDED|GATEWAY_BUDGET_EXCEEDED|'
    r'gateway_fallback|too many requests|circuit_tripped|daily_budget_overrun_halt',
    re.IGNORECASE,
)


class LedgerCorruptedError(RuntimeError):
    """Raised when ledger.json or its lock/init marker is missing, symlinked, tampered, or corrupt."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class RunLockBusyError(RuntimeError):
    """Raised when another learn_map process already holds `.run.lock`."""

    def __init__(self, code: str = 'run_lock_busy') -> None:
        super().__init__(code)
        self.code = code


# ---------- Secure Atomic File I/O (dir_fd + O_NOFOLLOW + 0700/0600) ----------

def write_bytes_atomic_secure(
    path: Path | str,
    data: bytes,
    *,
    dir_mode: int = 0o700,
    file_mode: int = 0o600,
) -> None:
    """Atomically write bytes into a verified non-symlink directory with strict permissions."""
    abs_path = Path(os.path.abspath(os.fspath(path)))
    parent_fd = open_dir_nofollow(abs_path.parent, create=True, mode=dir_mode)
    name = abs_path.name
    tmp_name: str | None = None
    try:
        # Refuse overwriting an existing symlink at target name
        try:
            existing_st = os.lstat(name, dir_fd=parent_fd)
            if stat.S_ISLNK(existing_st.st_mode) or not stat.S_ISREG(existing_st.st_mode):
                raise SafePathError('target_not_regular_file')
            if existing_st.st_nlink != 1:
                raise SafePathError('target_hard_link_forbidden')
        except FileNotFoundError:
            pass

        for _ in range(12):
            candidate = f'.{name}.{secrets.token_hex(8)}.tmp'
            try:
                fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                    file_mode,
                    dir_fd=parent_fd,
                )
            except FileExistsError:
                continue
            tmp_name = candidate
            break
        else:
            raise SafePathError('cannot_create_temp_file')

        try:
            os.fchmod(fd, file_mode)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)

        os.replace(tmp_name, name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        tmp_name = None
        try:
            os.fsync(parent_fd)
        except OSError:
            pass
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name, dir_fd=parent_fd)
            except OSError:
                pass
        os.close(parent_fd)


def write_json_atomic_secure(
    path: Path | str,
    payload: Any,
    *,
    dir_mode: int = 0o700,
    file_mode: int = 0o600,
    compact: bool = False,
) -> None:
    if compact:
        text = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2) + '\n'
    write_bytes_atomic_secure(path, text.encode('utf-8'), dir_mode=dir_mode, file_mode=file_mode)


# ---------- Exclusive Locks (`.ledger.lock` & `.run.lock`) ----------

@contextmanager
def _open_exclusive_lock(
    archive_dir: Path,
    filename: str,
    *,
    nonblocking: bool,
    busy_exc_cls: type[Exception],
    corrupt_code: str,
):
    try:
        dir_fd = open_dir_nofollow(archive_dir, create=True, mode=0o700)
    except SafePathError as exc:
        raise LedgerCorruptedError(f'{corrupt_code}:{exc.code}') from None

    fd: int | None = None
    try:
        try:
            fd = os.open(
                filename,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
                0o600,
                dir_fd=dir_fd,
            )
        except OSError:
            raise LedgerCorruptedError(f'{corrupt_code}:open_failed') from None

        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise LedgerCorruptedError(f'{corrupt_code}:not_regular')
        if st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) != 0o600:
            os.fchmod(fd, 0o600)

        flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
        try:
            fcntl.flock(fd, flags)
        except OSError as exc:
            if nonblocking and exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise busy_exc_cls('run_lock_busy') from None
            raise LedgerCorruptedError(f'{corrupt_code}:flock_failed') from None
    except BaseException:
        if fd is not None:
            os.close(fd)
        os.close(dir_fd)
        raise

    try:
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
            os.close(dir_fd)


@contextmanager
def ledger_lock(archive_dir: Path | str):
    """Exclusive blocking fcntl lock on `<archive_dir>/.ledger.lock` (0700/0600 + O_NOFOLLOW)."""
    with _open_exclusive_lock(
        Path(archive_dir),
        LEDGER_LOCK_FILENAME,
        nonblocking=False,
        busy_exc_cls=LedgerCorruptedError,
        corrupt_code='ledger_lock',
    ):
        yield


@contextmanager
def run_lock(archive_dir: Path | str, *, nonblocking: bool = True):
    """Single-instance lock `<archive_dir>/.run.lock` covering both extract and assemble modes."""
    with _open_exclusive_lock(
        Path(archive_dir),
        RUN_LOCK_FILENAME,
        nonblocking=nonblocking,
        busy_exc_cls=RunLockBusyError,
        corrupt_code='run_lock',
    ):
        yield


# ---------- Conservative Pre-Call Token Estimation & Strict Usage Validation ----------

def estimate_input_tokens(messages: Sequence[Mapping[str, Any]]) -> int:
    """Upper-bound input token estimate: ceil(len(serialized_messages_text) * 1.0) + 256."""
    serialized = json.dumps(list(messages), ensure_ascii=False, separators=(',', ':'))
    return math.ceil(len(serialized) * 1.0) + 256


def estimate_reserve_tokens(messages: Sequence[Mapping[str, Any]], max_tokens: int) -> int:
    """Single-call conservative reservation covering worst-case input + max_tokens output."""
    if not is_strict_int(max_tokens) or max_tokens <= 0:
        raise ValueError('invalid_max_tokens')
    return estimate_input_tokens(messages) + max_tokens


def validate_and_compute_actual_tokens(
    raw_usage: Any,
) -> tuple[dict[str, int] | None, int | None, str | None]:
    """Strictly validate gateway usage and compute actual billed tokens without double-counting.

    Rejects: non-mapping, missing required fields, bool values, negative ints, values > 2^53-1,
    `total_tokens < prompt_tokens + completion_tokens`, and contradictory `reasoning_tokens`.
    """
    if not isinstance(raw_usage, Mapping):
        return None, None, 'usage_missing_or_not_mapping'

    required = ('prompt_tokens', 'completion_tokens', 'total_tokens')
    parsed: dict[str, int] = {}
    for field in required:
        if field not in raw_usage:
            return None, None, f'usage_missing_{field}'
        val = raw_usage.get(field)
        if not is_strict_int(val) or val < 0 or val > MAX_SAFE_USAGE_INT:
            return None, None, f'usage_invalid_{field}'
        parsed[field] = val

    p_tok = parsed['prompt_tokens']
    c_tok = parsed['completion_tokens']
    t_tok = parsed['total_tokens']

    if t_tok < p_tok + c_tok:
        return None, None, 'usage_total_less_than_sum'

    # Inspect optional reasoning_tokens (top-level or completion_tokens_details.reasoning_tokens)
    rt_val: Any = None
    has_rt = False
    if 'reasoning_tokens' in raw_usage and raw_usage['reasoning_tokens'] is not None:
        rt_val = raw_usage['reasoning_tokens']
        has_rt = True
    details = raw_usage.get('completion_tokens_details')
    if details is not None:
        if not isinstance(details, Mapping):
            return None, None, 'usage_invalid_completion_details'
        if 'reasoning_tokens' in details and details['reasoning_tokens'] is not None:
            det_rt = details['reasoning_tokens']
            if has_rt and det_rt != rt_val:
                return None, None, 'usage_conflicting_reasoning_tokens'
            rt_val = det_rt
            has_rt = True

    if has_rt:
        if not is_strict_int(rt_val) or rt_val < 0 or rt_val > MAX_SAFE_USAGE_INT:
            return None, None, 'usage_invalid_reasoning_tokens'
        if t_tok == p_tok + c_tok:
            if c_tok < rt_val:
                return None, None, 'usage_contradictory_reasoning_tokens'
            # Reasoning tokens already included inside completion_tokens: NEVER add twice.
            actual = t_tok
        elif t_tok == p_tok + c_tok + rt_val:
            actual = t_tok
        else:
            return None, None, 'usage_contradictory_reasoning_tokens'
        parsed['reasoning_tokens'] = rt_val
    else:
        actual = max(t_tok, p_tok + c_tok)

    return parsed, actual, None


# ---------- Ledger Schema, Seeding, Loading & Validation ----------

def _build_initial_ledger() -> dict[str, Any]:
    return {
        'schema': LEDGER_SCHEMA,
        'trial_id': TRIAL_ID,
        'day_modes': {
            TRIAL_FIRST_DATE: 'sample_and_calib',
        },
        'halted_dates': {},
        'entries': [
            {
                'run_id': SEED_SAMPLE_RUN_ID,
                'stage': 'seed_sample',
                'item_id': 'seed:sample_card_20261227',
                'date': TRIAL_FIRST_DATE,
                'mode': 'sample_and_calib',
                'at': '2026-12-27T03:54:12+08:00',
                'status': 'ok',
                'finish_reason': 'stop',
                'calls': 7,
                'est_reserve': SEED_SAMPLE_TOKENS,
                'prompt_tokens': 15_486,
                'completion_tokens': 4_523,
                'actual_tokens': SEED_SAMPLE_TOKENS,
                'charged_tokens': SEED_SAMPLE_TOKENS,
                'overrun': False,
            },
            {
                'run_id': SEED_CALIB_RUN_ID,
                'stage': 'seed_calib',
                'item_id': 'seed:calib_38flash_20261227',
                'date': TRIAL_FIRST_DATE,
                'mode': 'sample_and_calib',
                'at': '2026-12-27T12:32:31+08:00',
                'status': 'ok',
                'finish_reason': 'stop',
                'calls': 3,
                'est_reserve': SEED_CALIB_TOKENS,
                'prompt_tokens': 2_913,
                'completion_tokens': 347,
                'actual_tokens': SEED_CALIB_TOKENS,
                'charged_tokens': SEED_CALIB_TOKENS,
                'overrun': False,
            },
        ],
    }


def _validate_ledger_entry(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise LedgerCorruptedError('ledger_entry_not_dict')
    for str_key in ('run_id', 'stage', 'item_id', 'date', 'mode', 'status'):
        val = entry.get(str_key)
        if not isinstance(val, str) or not val:
            raise LedgerCorruptedError(f'ledger_entry_invalid_{str_key}')
    if not _DATE_RE.fullmatch(entry['date']):
        raise LedgerCorruptedError('ledger_entry_invalid_date_format')
    if entry['mode'] not in _ALLOWED_MODES:
        raise LedgerCorruptedError('ledger_entry_invalid_mode')
    if entry['status'] not in _ALLOWED_STATUSES:
        raise LedgerCorruptedError('ledger_entry_invalid_status')
    for int_key in ('est_reserve', 'charged_tokens'):
        val = entry.get(int_key)
        if not is_strict_int(val) or val < 0 or val > MAX_SAFE_USAGE_INT:
            raise LedgerCorruptedError(f'ledger_entry_invalid_{int_key}')
    actual = entry.get('actual_tokens')
    if actual is not None and (not is_strict_int(actual) or actual < 0 or actual > MAX_SAFE_USAGE_INT):
        raise LedgerCorruptedError('ledger_entry_invalid_actual_tokens')
    for opt_int in ('prompt_tokens', 'completion_tokens', 'calls'):
        if opt_int in entry and entry[opt_int] is not None:
            v = entry[opt_int]
            if not is_strict_int(v) or v < 0 or v > MAX_SAFE_USAGE_INT:
                raise LedgerCorruptedError(f'ledger_entry_invalid_{opt_int}')
    return entry


def _validate_ledger_doc(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise LedgerCorruptedError('ledger_root_not_dict')
    if raw.get('schema') != LEDGER_SCHEMA:
        raise LedgerCorruptedError('ledger_invalid_schema')
    if raw.get('trial_id') != TRIAL_ID:
        raise LedgerCorruptedError('ledger_trial_id_mismatch')
    day_modes = raw.get('day_modes')
    if not isinstance(day_modes, dict):
        raise LedgerCorruptedError('ledger_invalid_day_modes')
    for d_key, m_val in day_modes.items():
        if not isinstance(d_key, str) or not _DATE_RE.fullmatch(d_key):
            raise LedgerCorruptedError('ledger_invalid_day_mode_date')
        if not isinstance(m_val, str) or m_val not in _ALLOWED_MODES:
            raise LedgerCorruptedError('ledger_invalid_day_mode_value')
    halted_dates = raw.get('halted_dates')
    if not isinstance(halted_dates, dict):
        raise LedgerCorruptedError('ledger_invalid_halted_dates')
    entries = raw.get('entries')
    if not isinstance(entries, list):
        raise LedgerCorruptedError('ledger_invalid_entries')

    seen_keys: set[tuple[str, str, str]] = set()
    seed_sample_ok = False
    seed_calib_ok = False
    first_day_total = 0

    for entry in entries:
        _validate_ledger_entry(entry)
        dedupe_key = (entry['run_id'], entry['stage'], entry['item_id'])
        if dedupe_key in seen_keys:
            raise LedgerCorruptedError('ledger_duplicate_dedupe_key')
        seen_keys.add(dedupe_key)
        if entry['date'] == TRIAL_FIRST_DATE:
            first_day_total += entry['charged_tokens']
        if (
            entry['run_id'] == SEED_SAMPLE_RUN_ID
            and entry['date'] == TRIAL_FIRST_DATE
            and entry['charged_tokens'] >= SEED_SAMPLE_TOKENS
        ):
            seed_sample_ok = True
        if (
            entry['run_id'] == SEED_CALIB_RUN_ID
            and entry['date'] == TRIAL_FIRST_DATE
            and entry['charged_tokens'] >= SEED_CALIB_TOKENS
        ):
            seed_calib_ok = True

    if not (seed_sample_ok and seed_calib_ok and first_day_total >= SEED_COMBINED_TOKENS):
        raise LedgerCorruptedError('ledger_seed_missing_or_tampered')
    if day_modes.get(TRIAL_FIRST_DATE) != 'sample_and_calib':
        raise LedgerCorruptedError('ledger_seed_day_mode_tampered')

    return raw


def _read_and_validate_init_marker(init_path: Path) -> None:
    try:
        raw_bytes = read_regular_file_nofollow(init_path, max_bytes=4096, require_single_link=True)
    except SafePathError as exc:
        raise LedgerCorruptedError(f'init_marker_{exc.code}') from None
    try:
        doc = strict_json_loads(raw_bytes, max_bytes=4096)
    except StrictJSONError as exc:
        raise LedgerCorruptedError(f'init_marker_{exc.code}') from None
    if not isinstance(doc, dict) or doc.get('trial_id') != TRIAL_ID or doc.get('schema') != LEDGER_SCHEMA:
        raise LedgerCorruptedError('init_marker_mismatch')


def _ensure_or_load_ledger_unlocked(archive_dir: Path, *, allow_init: bool) -> dict[str, Any]:
    ledger_path = archive_dir / LEDGER_FILENAME
    init_path = archive_dir / LEDGER_INITIALIZED_FILENAME

    init_exists = os.path.lexists(init_path)
    ledger_exists = os.path.lexists(ledger_path)

    if init_exists:
        _read_and_validate_init_marker(init_path)

    if not init_exists and not ledger_exists:
        if not allow_init:
            return _build_initial_ledger()
        initial = _build_initial_ledger()
        write_json_atomic_secure(ledger_path, initial, dir_mode=0o700, file_mode=0o600)
        write_json_atomic_secure(
            init_path,
            {'schema': LEDGER_SCHEMA, 'trial_id': TRIAL_ID},
            dir_mode=0o700,
            file_mode=0o600,
        )
        return initial

    if init_exists and not ledger_exists:
        # Critical fail-closed guard: initialized marker exists but ledger.json was removed.
        raise LedgerCorruptedError('ledger_missing_after_init')

    # ledger_exists is True: read and strictly validate.
    try:
        raw_bytes = read_regular_file_nofollow(ledger_path, require_single_link=True)
    except SafePathError as exc:
        raise LedgerCorruptedError(f'ledger_{exc.code}') from None
    try:
        raw = strict_json_loads(raw_bytes)
    except StrictJSONError as exc:
        raise LedgerCorruptedError(f'ledger_{exc.code}') from None
    doc = _validate_ledger_doc(raw)

    if not init_exists and allow_init:
        write_json_atomic_secure(
            init_path,
            {'schema': LEDGER_SCHEMA, 'trial_id': TRIAL_ID},
            dir_mode=0o700,
            file_mode=0o600,
        )
    return doc


def load_ledger(archive_dir: Path | str) -> dict[str, Any]:
    """Read-only strict load of ledger.json (fails closed on any corruption or missing post-init file)."""
    return _ensure_or_load_ledger_unlocked(Path(archive_dir), allow_init=False)


def initialize_ledger(archive_dir: Path | str) -> dict[str, Any]:
    """Idempotently initialize (or strictly verify existing) trial ledger under exclusive lock."""
    arch = Path(archive_dir)
    with ledger_lock(arch):
        return _ensure_or_load_ledger_unlocked(arch, allow_init=True)


# ---------- Budget Accounting & Summary ----------

def summarize_ledger(ledger: Mapping[str, Any], *, now: datetime) -> dict[str, Any]:
    """Compute Beijing daily, rolling 7-day, and full 15-day trial usage summaries."""
    now_bj = to_beijing(now)
    today_date = now_bj.date()
    today_str = today_date.isoformat()
    week_start = (today_date - timedelta(days=6)).isoformat()

    entries = ledger.get('entries') or ()
    daily_used = 0
    rolling_7d_used = 0
    trial_total_used = 0
    extracted_items_today: set[str] = set()
    extracted_items_7d: set[str] = set()

    for entry in entries:
        e_date = entry['date']
        tokens = int(entry['charged_tokens'])
        trial_total_used += tokens
        if e_date == today_str:
            daily_used += tokens
            if entry.get('stage') == 'stage1':
                extracted_items_today.add(entry['item_id'])
        if week_start <= e_date <= today_str:
            rolling_7d_used += tokens
            if entry.get('stage') == 'stage1':
                extracted_items_7d.add(entry['item_id'])

    day_modes = ledger.get('day_modes') or {}
    halted_dates = ledger.get('halted_dates') or {}

    return {
        'trial_id': TRIAL_ID,
        'date': today_str,
        'day_mode': day_modes.get(today_str),
        'daily_halted': today_str in halted_dates,
        'daily_used': daily_used,
        'daily_cap': DAILY_TOKEN_CAP,
        'daily_remaining': max(0, DAILY_TOKEN_CAP - daily_used),
        'rolling_7d_used': rolling_7d_used,
        'rolling_7d_cap': ROLLING_7D_TOKEN_CAP,
        'rolling_7d_remaining': max(0, ROLLING_7D_TOKEN_CAP - rolling_7d_used),
        'trial_total_used': trial_total_used,
        'trial_total_cap': TRIAL_TOTAL_TOKEN_CAP,
        'trial_total_remaining': max(0, TRIAL_TOTAL_TOKEN_CAP - trial_total_used),
        'extracted_today_count': len(extracted_items_today),
        'max_extract_per_day': MAX_EXTRACT_PER_DAY,
        'extracted_7d_count': len(extracted_items_7d),
        'max_extract_per_week': MAX_EXTRACT_PER_WEEK,
        'entry_count': len(entries),
    }


def reserve_call(
    archive_dir: Path | str,
    *,
    run_id: str,
    stage: str,
    item_id: str,
    mode: str,
    now: datetime,
    est_reserve: int,
) -> tuple[bool, str | None, dict[str, Any]]:
    """Atomically validate all caps/locks and reserve `est_reserve` BEFORE any network call.

    Returns `(reserved_ok, skip_reason, summary)`.
    Raises `LedgerCorruptedError` on any ledger anomaly.
    """
    if mode not in ('extract', 'assemble'):
        raise ValueError('invalid_mode')
    if not isinstance(run_id, str) or not run_id or not isinstance(stage, str) or not stage:
        raise ValueError('invalid_call_key')
    if not isinstance(item_id, str) or not item_id:
        raise ValueError('invalid_item_id')
    if not is_strict_int(est_reserve) or est_reserve <= 0:
        raise ValueError('invalid_est_reserve')

    now_bj = to_beijing(now)
    today_str = now_bj.date().isoformat()
    arch = Path(archive_dir)

    with ledger_lock(arch):
        ledger = _ensure_or_load_ledger_unlocked(arch, allow_init=True)
        summary = summarize_ledger(ledger, now=now_bj)

        # 1. Daily overrun halt check
        if today_str in ledger['halted_dates']:
            return False, 'daily_budget_overrun_halt', summary

        # 2. (run_id, stage, item_id) dedupe check
        for entry in ledger['entries']:
            if (
                entry['run_id'] == run_id
                and entry['stage'] == stage
                and entry['item_id'] == item_id
            ):
                return False, 'duplicate_call_key', summary

        # 3. Same-day extract/assemble mutual exclusion
        existing_mode = ledger['day_modes'].get(today_str)
        if existing_mode is not None and existing_mode != mode:
            return False, f'day_mode_conflict:{existing_mode}', summary

        # 4. Daily extract article cap (MAX_EXTRACT_PER_DAY = 4, no cold-start exception)
        if mode == 'extract' and stage == 'stage1':
            if summary['extracted_today_count'] >= MAX_EXTRACT_PER_DAY:
                return False, 'daily_extract_cap_reached', summary

        # 5. Triple hard caps (daily <= 30k, rolling 7d <= 150k, 15-day trial <= 300k)
        if summary['daily_used'] + est_reserve > DAILY_TOKEN_CAP:
            return False, 'daily_token_cap_reached', summary
        if summary['rolling_7d_used'] + est_reserve > ROLLING_7D_TOKEN_CAP:
            return False, 'rolling_7d_token_cap_reached', summary
        if summary['trial_total_used'] + est_reserve > TRIAL_TOTAL_TOKEN_CAP:
            return False, 'trial_total_token_cap_reached', summary

        # 6. Atomic commit (15-day no pruning!)
        ledger['day_modes'][today_str] = mode
        ledger['entries'].append({
            'run_id': run_id,
            'stage': stage,
            'item_id': item_id,
            'date': today_str,
            'mode': mode,
            'at': now_bj.isoformat(timespec='seconds'),
            'status': 'reserved',
            'finish_reason': None,
            'calls': 1,
            'est_reserve': est_reserve,
            'prompt_tokens': 0,
            'completion_tokens': 0,
            'actual_tokens': None,
            'charged_tokens': est_reserve,
            'overrun': False,
        })
        write_json_atomic_secure(arch / LEDGER_FILENAME, ledger, dir_mode=0o700, file_mode=0o600)
        return True, None, summarize_ledger(ledger, now=now_bj)


def finalize_call(
    archive_dir: Path | str,
    *,
    run_id: str,
    stage: str,
    item_id: str,
    now: datetime,
    ok: bool,
    finish_reason: str | None,
    raw_usage: Any,
    status: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Reconcile a reserved call under exclusive lock.

    - Only when `ok=True`, `finish_reason == "stop"`, and `raw_usage` passes strict validation
      with `actual_tokens > 0` may `charged_tokens` reconcile down to `actual_tokens`.
    - On failure, timeout, SIGKILL, non-`stop`, rejected output, or malformed usage:
      ALWAYS retains full `est_reserve` (or higher `actual_tokens` if overrun).
    - If `actual_tokens > est_reserve`: charges `actual_tokens` AND triggers
      `daily_budget_overrun_halt` for that Beijing day.
    """
    now_bj = to_beijing(now)
    arch = Path(archive_dir)

    parsed_usage, actual_tokens, usage_err = validate_and_compute_actual_tokens(raw_usage)
    usage_ok = usage_err is None and parsed_usage is not None and actual_tokens is not None and actual_tokens > 0

    overrun_halted = False
    with ledger_lock(arch):
        ledger = _ensure_or_load_ledger_unlocked(arch, allow_init=True)
        target: dict[str, Any] | None = None
        for entry in ledger['entries']:
            if (
                entry['run_id'] == run_id
                and entry['stage'] == stage
                and entry['item_id'] == item_id
            ):
                target = entry
                break
        if target is None:
            raise LedgerCorruptedError('finalize_missing_reserved_entry')

        est_reserve = int(target['est_reserve'])
        entry_date = target['date']
        target['finished_at'] = now_bj.isoformat(timespec='seconds')
        target['finish_reason'] = finish_reason if isinstance(finish_reason, str) else None
        if reason:
            target['reason'] = str(reason)[:100]
        if usage_err and not reason:
            target['reason'] = usage_err

        if usage_ok:
            assert parsed_usage is not None and actual_tokens is not None
            target['prompt_tokens'] = parsed_usage['prompt_tokens']
            target['completion_tokens'] = parsed_usage['completion_tokens']
            if 'reasoning_tokens' in parsed_usage:
                target['reasoning_tokens'] = parsed_usage['reasoning_tokens']
            target['actual_tokens'] = actual_tokens

            if actual_tokens > est_reserve:
                # Overrun: charge higher actual_tokens AND halt further calls today!
                target['charged_tokens'] = actual_tokens
                target['overrun'] = True
                overrun_halted = True
                ledger['halted_dates'][entry_date] = {
                    'reason': 'daily_budget_overrun_halt',
                    'at': now_bj.isoformat(timespec='seconds'),
                    'run_id': run_id,
                    'stage': stage,
                    'item_id': item_id,
                    'est_reserve': est_reserve,
                    'actual_tokens': actual_tokens,
                }
            elif ok and finish_reason == 'stop':
                target['charged_tokens'] = actual_tokens
            else:
                # Non-stop or rejected/error: keep full est_reserve!
                target['charged_tokens'] = est_reserve
        else:
            # Malformed/missing/zero usage: keep full est_reserve!
            target['actual_tokens'] = None
            target['charged_tokens'] = est_reserve

        if status in _ALLOWED_STATUSES:
            target['status'] = status
        elif ok and finish_reason == 'stop' and usage_ok:
            target['status'] = 'ok'
        else:
            target['status'] = 'error'

        write_json_atomic_secure(arch / LEDGER_FILENAME, ledger, dir_mode=0o700, file_mode=0o600)
        summary = summarize_ledger(ledger, now=now_bj)
        summary['overrun_halted'] = overrun_halted
        summary['usage_valid'] = usage_ok
        summary['usage_error'] = usage_err
        summary['charged_tokens'] = target['charged_tokens']
        return summary


# ---------- 2-Hour Timestamped Preflight Log Guard (including learn-map.jsonl) ----------

def _read_tail_lines_safe(path: Path) -> tuple[str, list[str]]:
    """Read last lines of a log file walking ancestors with dir_fd + O_NOFOLLOW.

    Returns (state, lines) where state is 'ok', 'missing', or 'unreadable'.
    """
    abs_path = Path(os.path.abspath(os.fspath(path)))
    if not os.path.lexists(abs_path):
        # Still check if parent exists as symlink when parent itself is missing vs symlink
        return 'missing', []
    try:
        dir_fd = open_dir_nofollow(abs_path.parent, create=False)
    except SafePathError:
        return 'unreadable', []

    try:
        try:
            fd = os.open(
                abs_path.name,
                os.O_RDONLY
                | os.O_NOFOLLOW
                | getattr(os, 'O_NONBLOCK', 0)
                | getattr(os, 'O_CLOEXEC', 0)
                | getattr(os, 'O_NOCTTY', 0),
                dir_fd=dir_fd,
            )
        except FileNotFoundError:
            return 'missing', []
        except OSError:
            return 'unreadable', []
    finally:
        os.close(dir_fd)

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            os.close(fd)
            return 'unreadable', []
        os.set_blocking(fd, True)
        with os.fdopen(fd, 'rb') as handle:
            if st.st_size > _MAX_TAIL_BYTES:
                handle.seek(st.st_size - _MAX_TAIL_BYTES)
                handle.readline()
            data = handle.read(_MAX_TAIL_BYTES)
    except OSError:
        return 'unreadable', []
    lines = data.decode('utf-8', errors='replace').splitlines()
    return 'ok', lines[-_MAX_TAIL_LINES:]


def _parse_log_timestamp(value: Any) -> datetime | None:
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


def _extract_json_ts(obj: Mapping[str, Any]) -> datetime | None:
    for key in ('at', 'ts', 'timestamp', 'generated_at', 'created_at', 'time', 'ended_at', 'started_at'):
        dt = _parse_log_timestamp(obj.get(key))
        if dt is not None:
            return dt
    return None


def _detect_json_degradation(obj: Mapping[str, Any]) -> str | None:
    if obj.get('event') == 'gateway_fallback':
        return 'gateway_fallback'
    if obj.get('circuit_tripped') is True:
        return 'circuit_tripped'
    if obj.get('overrun_halted') is True:
        return 'daily_budget_overrun_halt'
    if obj.get('http_status') == 429:
        return 'http_429'
    err_code = obj.get('error_code')
    if isinstance(err_code, str) and err_code in _DEGRADED_ERROR_CODES:
        return err_code.lower()
    gw_fb = obj.get('gateway_fallbacks')
    if is_strict_int(gw_fb) and gw_fb > 0:
        return 'translate_gateway_fallbacks'
    reason = obj.get('reason')
    if isinstance(reason, str):
        low = reason.lower()
        if any(tok in low for tok in ('429', 'budget_exceeded', 'rate_limit', 'gateway_fallback', 'overrun_halt')):
            return 'reason_degraded'
    return None


def default_preflight_log_paths(
    *,
    logs_dir: Path | None = None,
    longform_dir: Path | None = None,
    learn_map_log_path: Path | None = None,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> list[tuple[str, Path, bool]]:
    """Return `(label, path, allow_missing)` tuples for 2h preflight including learn-map.jsonl."""
    targets: list[tuple[str, Path, bool]] = []
    if logs_dir is not None:
        targets.extend([
            ('brief_log', logs_dir / 'brief.jsonl', True),
            ('deepseek_usage_log', logs_dir / 'deepseek-usage.jsonl', True),
            ('translate_usage_log', logs_dir / 'translate-usage.jsonl', True),
            ('translate_log', logs_dir / 'translate.log', True),
            ('learn_map_log', logs_dir / LEARN_MAP_LOG_FILENAME, True),
        ])
    if learn_map_log_path is not None:
        targets.append(('learn_map_log_explicit', learn_map_log_path, True))
    if longform_dir is not None:
        targets.append(('longform_runs_log', longform_dir / 'runs.jsonl', True))
    elif root is not None:
        targets.append(('longform_runs_log', root / 'var' / 'rebang' / 'longform-points' / 'runs.jsonl', True))
    if root is not None:
        targets.append(('mini_sibling_translate_log', root.resolve().parent / 'log' / 'translate.log', True))
    environ = os.environ if env is None else env
    env_log = (environ.get('REBANG_TRANSLATE_LOG') or '').strip()
    if env_log:
        targets.append(('env_translate_log', Path(env_log), True))
    return targets


def check_preflight_logs(
    *,
    now: datetime,
    log_paths: Sequence[Path | str] | None = None,
    required_log_paths: Sequence[Path | str] | None = None,
    logs_dir: Path | None = None,
    longform_dir: Path | None = None,
    learn_map_log_path: Path | None = None,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
    lookback_hours: float = PREFLIGHT_LOOKBACK_HOURS,
) -> dict[str, Any]:
    """Check recent 429/degradation signals within the last `lookback_hours` (default 2h).

    - Explicitly includes `var/rebang/logs/learn-map.jsonl` (missing on first run is allowed).
    - Existing unreadable/symlinked logs or missing `required_log_paths` fail closed.
    - Untimestamped lines are ignored so legacy text lines never permanently stall execution.
    """
    now_utc = to_beijing(now).astimezone(timezone.utc)
    cutoff_utc = now_utc - timedelta(hours=lookback_hours)
    future_limit_utc = now_utc + timedelta(minutes=5)

    raw_targets: list[tuple[str, Path, bool]] = []
    if log_paths is not None:
        for idx, p in enumerate(log_paths, 1):
            raw_targets.append((f'log_{idx}', Path(p), True))
        if learn_map_log_path is not None:
            raw_targets.append(('learn_map_log', Path(learn_map_log_path), True))
    else:
        raw_targets.extend(default_preflight_log_paths(
            logs_dir=logs_dir,
            longform_dir=longform_dir,
            learn_map_log_path=learn_map_log_path,
            root=root,
            env=env,
        ))
    if required_log_paths is not None:
        for idx, p in enumerate(required_log_paths, 1):
            raw_targets.append((f'required_log_{idx}', Path(p), False))

    seen: set[str] = set()
    targets: list[tuple[str, Path, bool]] = []
    for label, path, allow_missing in raw_targets:
        key = os.path.abspath(os.fspath(path))
        if key in seen:
            continue
        seen.add(key)
        targets.append((label, path, allow_missing))

    checked_sources: list[str] = []
    unreadable_sources: list[str] = []
    signals: list[dict[str, str]] = []

    for label, path, allow_missing in targets:
        state, lines = _read_tail_lines_safe(path)
        if state == 'missing':
            if not allow_missing:
                unreadable_sources.append(label)
            continue
        if state == 'unreadable':
            unreadable_sources.append(label)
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
                rec_dt = _extract_json_ts(parsed)
                if rec_dt is None:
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
                    continue
                rec_dt = _parse_log_timestamp(ts_match.group('ts'))
                if rec_dt is None:
                    continue
                rec_utc = rec_dt.astimezone(timezone.utc)
                if rec_utc < cutoff_utc or rec_utc > future_limit_utc:
                    continue
                if _TEXT_DEGRADED_RE.search(line):
                    signals.append({'source': label, 'signal': 'log_text_degradation', 'at': rec_dt.isoformat()})

    if unreadable_sources:
        return {
            'ok': False,
            'reason': 'preflight_log_unreadable',
            'lookback_hours': lookback_hours,
            'checked_sources': checked_sources,
            'unreadable_sources': unreadable_sources,
            'signals': signals[:10],
        }
    if signals:
        return {
            'ok': False,
            'reason': 'preflight_gateway_degraded',
            'lookback_hours': lookback_hours,
            'checked_sources': checked_sources,
            'unreadable_sources': [],
            'signals': signals[:10],
        }
    return {
        'ok': True,
        'reason': None,
        'lookback_hours': lookback_hours,
        'checked_sources': checked_sources,
        'unreadable_sources': [],
        'signals': [],
    }


def append_learn_map_log(log_path: Path | str, record: Mapping[str, Any]) -> None:
    """Append one sanitized JSONL line without following symlinks (preserves shared log dir mode; 0600 file)."""
    abs_path = Path(os.path.abspath(os.fspath(log_path)))
    try:
        dir_fd = open_dir_nofollow(abs_path.parent, create=True, mode=None)
    except SafePathError:
        return
    try:
        fd = os.open(
            abs_path.name,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
            0o600,
            dir_fd=dir_fd,
        )
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                return
            line = (json.dumps(dict(record), ensure_ascii=False) + '\n').encode('utf-8')
            os.write(fd, line)
        finally:
            os.close(fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def parse_bj_date_str(value: str) -> date:
    if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
        raise ValueError('invalid_date_str')
    return date.fromisoformat(value)
