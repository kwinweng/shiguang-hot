"""Tests for `rebang.learn_map.ledger`, pure stdlib invariants, caps, overrun halt, and 2h preflight."""
from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import stat
import sys
import pytest

from rebang.learn_map.ledger import (
    DAILY_TOKEN_CAP,
    LEDGER_FILENAME,
    LEDGER_INITIALIZED_FILENAME,
    LEDGER_LOCK_FILENAME,
    MAX_EXTRACT_PER_DAY,
    ROLLING_7D_TOKEN_CAP,
    SEED_COMBINED_TOKENS,
    TRIAL_TOTAL_TOKEN_CAP,
    LedgerCorruptedError,
    RunLockBusyError,
    append_learn_map_log,
    check_preflight_logs,
    estimate_reserve_tokens,
    finalize_call,
    initialize_ledger,
    load_ledger,
    reserve_call,
    run_lock,
    summarize_ledger,
    validate_and_compute_actual_tokens,
)
from rebang.learn_map.schema import TRIAL_ID, SafePathError, read_regular_file_nofollow

ROOT = Path(__file__).resolve().parents[1]


def _dt(day: str, hhmm: str = '10:40:00') -> datetime:
    return datetime.fromisoformat(f'{day}T{hhmm}+08:00')


# ---------- Pure Stdlib Invariant for schema.py, ledger.py, _worker.py ----------

def test_core_modules_pure_stdlib_only():
    stdlib = sys.stdlib_module_names
    allowed_internal = {'rebang'}
    for rel in ('rebang/learn_map/schema.py', 'rebang/learn_map/ledger.py', 'rebang/learn_map/_worker.py'):
        tree = ast.parse((ROOT / rel).read_text(encoding='utf-8'), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split('.')[0]
                    assert top in stdlib or top in allowed_internal, f'{rel} imported non-stdlib {top}'
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    top = node.module.split('.')[0]
                    assert top in stdlib or top in allowed_internal, f'{rel} imported non-stdlib {top}'


# ---------- Idempotent Init, Permissions, and Fail-Closed Corruption ----------

def test_ledger_init_idempotent_and_permissions(tmp_path):
    arch = tmp_path.resolve() / 'learn-map'
    doc1 = initialize_ledger(arch)
    doc2 = initialize_ledger(arch)
    assert doc1 == doc2
    assert doc1['trial_id'] == TRIAL_ID
    assert doc1['day_modes']['2026-12-27'] == 'sample_and_calib'

    summary = summarize_ledger(doc1, now=_dt('2026-12-27'))
    assert summary['daily_used'] == SEED_COMBINED_TOKENS == 23_269
    assert summary['trial_total_used'] == 23_269

    # Verify strict 0700 dir and 0600 files
    assert stat.S_IMODE((arch).lstat().st_mode) == 0o700
    assert stat.S_IMODE((arch / LEDGER_FILENAME).lstat().st_mode) == 0o600
    assert stat.S_IMODE((arch / LEDGER_INITIALIZED_FILENAME).lstat().st_mode) == 0o600
    assert stat.S_IMODE((arch / LEDGER_LOCK_FILENAME).lstat().st_mode) == 0o600


def test_ledger_fail_closed_on_missing_corrupt_symlink_or_tampered_seed(tmp_path):
    arch = tmp_path.resolve() / 'learn-map'
    initialize_ledger(arch)

    # 1. Delete ledger.json while .ledger.initialized exists -> MUST fail-closed (never recreate!)
    (arch / LEDGER_FILENAME).unlink()
    with pytest.raises(LedgerCorruptedError, match='ledger_missing_after_init'):
        reserve_call(
            arch,
            run_id='r1',
            stage='stage1',
            item_id='a1',
            mode='extract',
            now=_dt('2026-12-28'),
            est_reserve=2000,
        )
    assert not (arch / LEDGER_FILENAME).exists()

    # 2. Tampered seed total -> fail-closed
    arch2 = tmp_path.resolve() / 'learn-map-2'
    doc = initialize_ledger(arch2)
    doc['entries'][0]['charged_tokens'] = 100
    (arch2 / LEDGER_FILENAME).write_text(json.dumps(doc), encoding='utf-8')
    with pytest.raises(LedgerCorruptedError, match='ledger_seed_missing_or_tampered'):
        load_ledger(arch2)

    # 3. Symlinked ledger.json -> fail-closed
    arch3 = tmp_path.resolve() / 'learn-map-3'
    initialize_ledger(arch3)
    real_copy = tmp_path.resolve() / 'real.json'
    real_copy.write_bytes((arch3 / LEDGER_FILENAME).read_bytes())
    (arch3 / LEDGER_FILENAME).unlink()
    (arch3 / LEDGER_FILENAME).symlink_to(real_copy)
    with pytest.raises(LedgerCorruptedError):
        load_ledger(arch3)

    # 4. Duplicate JSON key in ledger.json -> fail-closed
    arch4 = tmp_path.resolve() / 'learn-map-4'
    initialize_ledger(arch4)
    (arch4 / LEDGER_FILENAME).write_text('{"schema":"a","schema":"b"}', encoding='utf-8')
    with pytest.raises(LedgerCorruptedError, match='duplicate_json_key'):
        load_ledger(arch4)


# ---------- Dedupe, Same-Day Mutual Exclusion, Extract Cap & 15-Day No Pruning ----------

def test_dedupe_mode_mutex_extract_cap_and_no_pruning(tmp_path):
    arch = tmp_path.resolve() / 'learn-map'
    initialize_ledger(arch)

    # 2026-12-27 is locked by sample_and_calib -> cannot extract or assemble on 2026-12-27
    ok, reason, _ = reserve_call(
        arch, run_id='r0', stage='stage1', item_id='i0', mode='extract', now=_dt('2026-12-27'), est_reserve=2000
    )
    assert ok is False and reason == 'day_mode_conflict:sample_and_calib'

    # 2026-12-28: extract succeeds, duplicate (run_id, stage, item_id) rejected
    ok1, r1, _ = reserve_call(
        arch, run_id='r1', stage='stage1', item_id='i1', mode='extract', now=_dt('2026-12-28'), est_reserve=3000
    )
    assert ok1 is True and r1 is None

    ok_dup, r_dup, _ = reserve_call(
        arch, run_id='r1', stage='stage1', item_id='i1', mode='extract', now=_dt('2026-12-28'), est_reserve=3000
    )
    assert ok_dup is False and r_dup == 'duplicate_call_key'

    # Same day assemble conflicts with extract
    ok_asm, r_asm, _ = reserve_call(
        arch, run_id='r2', stage='stage3a', item_id='issue:2026-12-28:3a', mode='assemble',
        now=_dt('2026-12-28'), est_reserve=5000
    )
    assert ok_asm is False and r_asm == 'day_mode_conflict:extract'

    # Fill up to MAX_EXTRACT_PER_DAY = 4 (items i2, i3, i4), then 5th MUST be rejected (no 10-article exception!)
    for n in (2, 3, 4):
        ok_n, r_n, _ = reserve_call(
            arch, run_id='r1', stage='stage1', item_id=f'i{n}', mode='extract',
            now=_dt('2026-12-28'), est_reserve=3000
        )
        assert ok_n is True and r_n is None
    assert MAX_EXTRACT_PER_DAY == 4
    ok_5, r_5, _ = reserve_call(
        arch, run_id='r1', stage='stage1', item_id='i5', mode='extract', now=_dt('2026-12-28'), est_reserve=3000
    )
    assert ok_5 is False and r_5 == 'daily_extract_cap_reached'

    # Reserve on 2027-01-10 (day 15): 2026-12-27 seeds MUST NOT be pruned!
    ok_last, _, _ = reserve_call(
        arch, run_id='r-last', stage='stage3a', item_id='issue:2027-01-10:3a', mode='assemble',
        now=_dt('2027-01-10'), est_reserve=5000
    )
    assert ok_last is True
    doc = load_ledger(arch)
    dates_present = {e['date'] for e in doc['entries']}
    assert '2026-12-27' in dates_present and '2026-12-28' in dates_present and '2027-01-10' in dates_present


# ---------- Triple Hard Caps (30k/day, 150k/7d, 300k/15d) Exact & +1 Boundaries ----------

def test_triple_hard_caps_exact_and_plus_one(tmp_path):
    # 1. Daily 30,000 exact & +1
    arch1 = tmp_path.resolve() / 'cap-daily'
    ok, _, _ = reserve_call(
        arch1, run_id='d1', stage='stage3a', item_id='a', mode='assemble',
        now=_dt('2026-12-28'), est_reserve=DAILY_TOKEN_CAP
    )
    assert ok is True
    ok_over, reason, _ = reserve_call(
        arch1, run_id='d1', stage='stage3b', item_id='b', mode='assemble',
        now=_dt('2026-12-28'), est_reserve=1
    )
    assert ok_over is False and reason == 'daily_token_cap_reached'

    # 2. Rolling 7-day 150,000 exact & +1 (includes 2026-12-27 seed 23,269)
    arch2 = tmp_path.resolve() / 'cap-7d'
    initialize_ledger(arch2)
    # 2026-12-27 has 23,269. Add 4 days of 30,000 = 120,000 (total 143,269)
    for d in ('2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31'):
        ok_d, _, _ = reserve_call(
            arch2, run_id=f'r-{d}', stage='stage3a', item_id=f'x-{d}', mode='assemble',
            now=_dt(d), est_reserve=30_000
        )
        assert ok_d is True
    rem_7d = ROLLING_7D_TOKEN_CAP - (SEED_COMBINED_TOKENS + 120_000)  # 6,731
    ok_exact, _, _ = reserve_call(
        arch2, run_id='r-exact', stage='stage3a', item_id='x-exact', mode='assemble',
        now=_dt('2027-01-01'), est_reserve=rem_7d
    )
    assert ok_exact is True
    ok_plus1, r_7d, _ = reserve_call(
        arch2, run_id='r-exact', stage='stage3b', item_id='x-over', mode='assemble',
        now=_dt('2027-01-01'), est_reserve=1
    )
    assert ok_plus1 is False and r_7d == 'rolling_7d_token_cap_reached'

    # 3. Full 15-day trial cap 300,000 exact & +1
    arch3 = tmp_path.resolve() / 'cap-total'
    initialize_ledger(arch3)
    # 2026-12-27 has 23,269; add 9 days of 30,000 (= 270,000, total 293,269) spaced to stay <= 150k/7d
    # Schedule: Dec 28,29,30,31 (4*30k=120k; 7d with seed=143,269), then Jan 3,4,5,6,7 (5*30k=150k)
    for d in ('2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31',
              '2027-01-03', '2027-01-04', '2027-01-05', '2027-01-06', '2027-01-07'):
        ok_t, _, _ = reserve_call(
            arch3, run_id=f'r-{d}', stage='stage3a', item_id=f'x-{d}', mode='assemble',
            now=_dt(d), est_reserve=30_000
        )
        assert ok_t is True
    rem_trial = TRIAL_TOTAL_TOKEN_CAP - (SEED_COMBINED_TOKENS + 270_000)  # 6,731
    ok_tr, _, _ = reserve_call(
        arch3, run_id='r-final', stage='stage3a', item_id='x-final', mode='assemble',
        now=_dt('2027-01-10'), est_reserve=rem_trial
    )
    assert ok_tr is True
    ok_tr_over, r_tr, _ = reserve_call(
        arch3, run_id='r-final', stage='stage3b', item_id='x-final-over', mode='assemble',
        now=_dt('2027-01-10'), est_reserve=1
    )
    assert ok_tr_over is False and r_tr == 'trial_total_token_cap_reached'


# ---------- Strict Usage Validation, Reserve Retention & Overrun Halt ----------

def test_usage_validation_and_finalize_overrun_halt(tmp_path):
    # Valid normal usage (3.8-flash calibration shape)
    u, actual, err = validate_and_compute_actual_tokens(
        {'prompt_tokens': 833, 'completion_tokens': 79, 'total_tokens': 912}
    )
    assert err is None and actual == 912 and u['total_tokens'] == 912

    # Valid reasoning_tokens included inside completion_tokens -> NEVER double-counted!
    u2, actual2, err2 = validate_and_compute_actual_tokens(
        {'prompt_tokens': 800, 'completion_tokens': 200, 'total_tokens': 1000, 'reasoning_tokens': 120}
    )
    assert err2 is None and actual2 == 1000 and u2['reasoning_tokens'] == 120

    # Reject bools, negatives, missing fields, >2^53-1, total < p+c, contradictory reasoning_tokens
    for bad in (
        None,
        {'prompt_tokens': True, 'completion_tokens': 10, 'total_tokens': 11},
        {'prompt_tokens': -1, 'completion_tokens': 10, 'total_tokens': 9},
        {'prompt_tokens': 10, 'completion_tokens': 10},  # missing total_tokens
        {'prompt_tokens': 100, 'completion_tokens': 50, 'total_tokens': 120},  # total < p+c
        {'prompt_tokens': 100, 'completion_tokens': 50, 'total_tokens': 150, 'reasoning_tokens': 80},  # c < rt
        {'prompt_tokens': 1 << 53, 'completion_tokens': 0, 'total_tokens': 1 << 53},
    ):
        pu, act, u_err = validate_and_compute_actual_tokens(bad)
        assert pu is None and act is None and u_err is not None

    # Finalize rules: non-stop / failure / malformed usage retains full est_reserve; overrun charges higher & halts day!
    arch = tmp_path.resolve() / 'finalize'
    now = _dt('2026-12-28')

    # Case A: finish_reason == "length" keeps full est_reserve (3000) even with valid lower usage (900)
    reserve_call(arch, run_id='r1', stage='stage1', item_id='a1', mode='extract', now=now, est_reserve=3000)
    fin_len = finalize_call(
        arch, run_id='r1', stage='stage1', item_id='a1', now=now,
        ok=False, finish_reason='length',
        raw_usage={'prompt_tokens': 700, 'completion_tokens': 200, 'total_tokens': 900},
    )
    assert fin_len['charged_tokens'] == 3000 and fin_len['overrun_halted'] is False

    # Case B: normal stop reconciles down to actual (1000)
    reserve_call(arch, run_id='r1', stage='stage1', item_id='a2', mode='extract', now=now, est_reserve=3000)
    fin_ok = finalize_call(
        arch, run_id='r1', stage='stage1', item_id='a2', now=now,
        ok=True, finish_reason='stop',
        raw_usage={'prompt_tokens': 900, 'completion_tokens': 100, 'total_tokens': 1000},
    )
    assert fin_ok['charged_tokens'] == 1000 and fin_ok['overrun_halted'] is False

    # Case C: actual (4500) > est_reserve (2000) -> charges 4500 AND triggers daily_budget_overrun_halt!
    reserve_call(arch, run_id='r1', stage='stage1', item_id='a3', mode='extract', now=now, est_reserve=2000)
    fin_over = finalize_call(
        arch, run_id='r1', stage='stage1', item_id='a3', now=now,
        ok=True, finish_reason='stop',
        raw_usage={'prompt_tokens': 3000, 'completion_tokens': 1500, 'total_tokens': 4500},
    )
    assert fin_over['charged_tokens'] == 4500 and fin_over['overrun_halted'] is True
    assert fin_over['daily_used'] == 3000 + 1000 + 4500

    # Subsequent reservation on same day is blocked by daily_budget_overrun_halt!
    ok_after, reason_after, _ = reserve_call(
        arch, run_id='r1', stage='stage1', item_id='a4', mode='extract', now=now, est_reserve=1000
    )
    assert ok_after is False and reason_after == 'daily_budget_overrun_halt'


# ---------- Concurrency, Run Lock & 2h Preflight ----------

def test_concurrent_reserves_respect_daily_cap_and_run_lock(tmp_path):
    arch = tmp_path.resolve() / 'conc'
    initialize_ledger(arch)
    now = _dt('2026-12-28')

    def _try(i: int) -> bool:
        ok, _, _ = reserve_call(
            arch, run_id='conc', stage='stage3a', item_id=f'k-{i}', mode='assemble',
            now=now, est_reserve=10_000
        )
        return ok

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_try, range(6)))
    assert sum(results) == 3  # 3 * 10,000 == 30,000 exact cap

    # Single-instance .run.lock rejects concurrent acquisition
    with run_lock(arch, nonblocking=True):
        with pytest.raises(RunLockBusyError):
            with run_lock(arch, nonblocking=True):
                pass


def test_preflight_logs_includes_learn_map_jsonl_and_ignores_stale_or_untimestamped(tmp_path):
    logs = tmp_path.resolve() / 'logs'
    logs.mkdir()
    now = _dt('2026-12-28', '10:40:00')

    # First run with missing learn-map.jsonl explicitly allowed
    pre0 = check_preflight_logs(now=now, logs_dir=logs)
    assert pre0['ok'] is True

    # Old (> 2h) and untimestamped 429 lines ignored
    lm_log = logs / 'learn-map.jsonl'
    old_ts = (now - timedelta(hours=3)).isoformat()
    lm_log.write_text(
        json.dumps({'at': old_ts, 'http_status': 429}) + '\n'
        + 'unformatted legacy 429 line without timestamp\n',
        encoding='utf-8',
    )
    pre1 = check_preflight_logs(now=now, logs_dir=logs)
    assert pre1['ok'] is True

    # Recent (< 2h) 429 in learn-map.jsonl blocks!
    recent_ts = (now - timedelta(minutes=20)).isoformat()
    with lm_log.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps({'at': recent_ts, 'http_status': 429, 'reason': 'http_429'}) + '\n')
    pre2 = check_preflight_logs(now=now, logs_dir=logs)
    assert pre2['ok'] is False and pre2['reason'] == 'preflight_gateway_degraded'

    # Symlinked log fails closed
    bad_log = logs / 'brief.jsonl'
    bad_log.symlink_to(lm_log)
    pre3 = check_preflight_logs(now=now, logs_dir=logs)
    assert pre3['ok'] is False and pre3['reason'] == 'preflight_log_unreadable'


def test_estimate_reserve_formula():
    msgs = [{'role': 'system', 'content': 'hello'}, {'role': 'user', 'content': 'world'}]
    est = estimate_reserve_tokens(msgs, 1024)
    serialized_len = len(json.dumps(msgs, ensure_ascii=False, separators=(',', ':')))
    assert est == serialized_len + 256 + 1024


def test_append_log_preserves_shared_dir_mode_and_fifo_never_blocks(tmp_path):
    # N2: Shared logs directory pre-created at 0755 MUST remain 0755 after append_learn_map_log
    shared_logs = tmp_path.resolve() / 'shared-logs'
    shared_logs.mkdir(mode=0o755)
    os.chmod(shared_logs, 0o755)
    log_file = shared_logs / 'learn-map.jsonl'

    append_learn_map_log(log_file, {'at': '2026-12-28T10:40:00+08:00', 'status': 'ok'})
    assert stat.S_IMODE(shared_logs.lstat().st_mode) == 0o755
    assert stat.S_IMODE(log_file.lstat().st_mode) == 0o600

    # N3: FIFO at file path must fail fast without hanging (O_NONBLOCK + S_ISREG check)
    fifo_path = tmp_path.resolve() / 'trap.fifo'
    os.mkfifo(fifo_path)
    with pytest.raises(SafePathError, match='not_regular_file'):
        read_regular_file_nofollow(fifo_path)
