"""Regression tests and counterexamples for item:1096 store write-lock serialization and deferred settlement."""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from rebang.site.health import check_translation_health
from rebang.translate import Cache
from rebang.translate import request_state
from rebang.translate.request_state import RequestStore, StoreUnavailable, request_key
from tools import translate_deepseek as runner


@pytest.fixture
def env_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'REPO', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REBANG_TRANSLATE_API_KEY', 'synthetic-test-key')
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', runner.MODEL)
    monkeypatch.setenv('REBANG_TRANSLATE_URL', 'https://example.invalid/chat/completions')
    monkeypatch.setenv('REBANG_TRANSLATE_EFFORT', 'none')
    monkeypatch.delenv('REBANG_TRANSLATE_KEY_ENV', raising=False)
    monkeypatch.delenv('REBANG_AI_GATEWAY_URL', raising=False)
    monkeypatch.delenv('REBANG_AI_GATEWAY_TOKEN', raising=False)
    private = tmp_path / 'var/rebang/translate-private'
    private.mkdir(parents=True, mode=0o700)
    store = RequestStore.create(private / 'requests.sqlite3')
    cache = Cache(tmp_path / 'translate/cache.json')
    return tmp_path, store, cache


def _queue_texts(cache, texts):
    for text in texts:
        cache.want(text, 'en', kind='title')
    cache.save()


def test_slow_tx_4_threads_preserves_all_replies_and_sends_once(env_setup, monkeypatch, capsys):
    """Core regression: slow write transactions + 4 threads must serialize cleanly, save all replies, and send once."""
    tmp_path, store, cache = env_setup
    texts = [f'Synthetic slow-lock item {i:02d}' for i in range(40)]
    _queue_texts(cache, texts)

    orig_digest = request_state._digest
    orig_store_init = RequestStore.__init__

    def slow_digest(db, *, has_queue):
        time.sleep(0.12)
        return orig_digest(db, has_queue=has_queue)

    def tight_timeout_init(self, path, *, timeout=5, **kwargs):
        orig_store_init(self, path, timeout=0.35, **kwargs)

    sent_items = []

    def fake_send(self, batch_texts, *, retry_deadline=None):
        sent_items.extend(batch_texts)
        time.sleep(0.02)
        return [f'合成译文:{t}' for t in batch_texts], {'prompt_tokens': 10, 'completion_tokens': 8}

    monkeypatch.setattr(request_state, '_digest', slow_digest)
    monkeypatch.setattr(RequestStore, '__init__', tight_timeout_init)
    monkeypatch.setattr(runner.DeepSeek, 'call', fake_send)

    rc = runner.main(['--cache', str(cache.path), '--threads', '4', '--batch-items', '5'])
    summary = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert (summary['done'], summary['failed'], summary['remaining'], summary['errors']) == (40, 0, 0, {})
    assert len(sent_items) == 40
    assert set(sent_items) == set(texts)
    reloaded = Cache(cache.path)
    for text in texts:
        assert reloaded.get(text, 'en')['zh'] == f'合成译文:{text}'
        assert store.state(request_key(text, 'en', 'zh')).status == 'completed'


def test_slow_tx_4_threads_finish_race_drops_no_paid_replies(env_setup, monkeypatch, capsys):
    """Exact 21:24 repro: 4 threads finish send() together and race on slow finish_batch; old code drops paid replies."""
    from threading import Barrier

    tmp_path, store, cache = env_setup
    texts = [f'Synthetic finish-race item {i:02d}' for i in range(20)]
    _queue_texts(cache, texts)

    orig_digest = request_state._digest
    orig_store_init = RequestStore.__init__
    in_finish = False
    ready = Barrier(4, timeout=15)
    sent_items = []

    def slow_digest(db, *, has_queue):
        if in_finish:
            time.sleep(0.10)
        return orig_digest(db, has_queue=has_queue)

    def tight_timeout_init(self, path, *, timeout=5, **kwargs):
        orig_store_init(self, path, timeout=0.12, **kwargs)

    def fake_send(self, batch_texts, *, retry_deadline=None):
        nonlocal in_finish
        sent_items.extend(batch_texts)
        ready.wait()
        in_finish = True
        return [f'合成译文:{t}' for t in batch_texts], {'prompt_tokens': 10, 'completion_tokens': 8}

    monkeypatch.setattr(request_state, '_digest', slow_digest)
    monkeypatch.setattr(RequestStore, '__init__', tight_timeout_init)
    monkeypatch.setattr(runner.DeepSeek, 'call', fake_send)

    rc = runner.main(['--cache', str(cache.path), '--threads', '4', '--batch-items', '5'])
    summary = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert (summary['done'], summary['failed'], summary['remaining'], summary['errors']) == (20, 0, 0, {})
    assert len(sent_items) == 20 and set(sent_items) == set(texts)
    reloaded = Cache(cache.path)
    for text in texts:
        assert reloaded.get(text, 'en')['zh'] == f'合成译文:{text}'
        assert store.state(request_key(text, 'en', 'zh')).status == 'completed'


def test_deferred_save_recovers_paid_replies_before_round_exit(env_setup, monkeypatch, capsys):
    """When finish_batch exhausts local lock retries mid-run, retain replies and save before round exit without resending."""
    tmp_path, store, cache = env_setup
    texts = ['Synthetic defer A', 'Synthetic defer B', 'Synthetic defer C', 'Synthetic defer D']
    _queue_texts(cache, texts)

    orig_store_init = RequestStore.__init__

    def zero_timeout_init(self, path, *, timeout=5, **kwargs):
        orig_store_init(self, path, timeout=0, **kwargs)

    locker = sqlite3.connect(store.path, check_same_thread=False)
    sent_calls = []
    locked_once = False

    def fake_send(self, batch_texts, *, retry_deadline=None):
        nonlocal locked_once
        sent_calls.append(list(batch_texts))
        if not locked_once:
            locked_once = True
            locker.execute('BEGIN EXCLUSIVE')
        return [f'合成译文:{t}' for t in batch_texts], {'prompt_tokens': 10, 'completion_tokens': 5}

    orig_finish = RequestStore.finish_batch
    finish_calls = 0

    def release_after_first_failed_finish(self, outcomes):
        nonlocal finish_calls
        finish_calls += 1
        try:
            return orig_finish(self, outcomes)
        except StoreUnavailable:
            if finish_calls == 1:
                locker.rollback()
            raise

    monkeypatch.setattr(RequestStore, '__init__', zero_timeout_init)
    monkeypatch.setattr(RequestStore, 'finish_batch', release_after_first_failed_finish)
    monkeypatch.setattr(request_state, 'sleep', lambda _d: None)
    monkeypatch.setattr(runner.DeepSeek, 'call', fake_send)

    try:
        rc = runner.main(['--cache', str(cache.path), '--threads', '1', '--batch-items', '2'])
    finally:
        locker.close()

    summary = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert (summary['done'], summary['failed'], summary['remaining'], summary['errors']) == (4, 0, 0, {})
    assert (summary['deferred_saves'], summary['deferred_saved']) == (1, 1)
    assert sum(len(c) for c in sent_calls) == 4
    assert {t for c in sent_calls for t in c} == set(texts)
    reloaded = Cache(cache.path)
    for text in texts:
        assert reloaded.get(text, 'en')['zh'] == f'合成译文:{text}'
        assert store.state(request_key(text, 'en', 'zh')).status == 'completed'


def test_deferred_save_respects_backfill_and_never_caches_stale_reply(env_setup, monkeypatch, capsys):
    """End-of-round deferred save must honor RequestStore CAS version/nonce checks after backfill."""
    tmp_path, store, cache = env_setup
    texts = ['Synthetic backfill A', 'Synthetic backfill B']
    _queue_texts(cache, texts)
    key_a = request_key(texts[0], 'en', 'zh')

    orig_store_init = RequestStore.__init__
    monkeypatch.setattr(
        RequestStore,
        '__init__',
        lambda self, path, *, timeout=5, **kwargs: orig_store_init(self, path, timeout=0, **kwargs),
    )

    locker = sqlite3.connect(store.path, check_same_thread=False)
    orig_finish = RequestStore.finish_batch
    attempts = 0

    def fake_send(self, batch_texts, *, retry_deadline=None):
        locker.execute('BEGIN EXCLUSIVE')
        mapping = {texts[0]: '旧译文A', texts[1]: '正常译文B'}
        return [mapping[t] for t in batch_texts], {'prompt_tokens': 8, 'completion_tokens': 4}

    def release_and_backfill(self, outcomes):
        nonlocal attempts
        attempts += 1
        try:
            return orig_finish(self, outcomes)
        except StoreUnavailable:
            if attempts == 1:
                locker.rollback()
                assert RequestStore(store.path).backfill(key_a, 1, '可信私有回填')
            raise

    monkeypatch.setattr(RequestStore, 'finish_batch', release_and_backfill)
    monkeypatch.setattr(request_state, 'sleep', lambda _d: None)
    monkeypatch.setattr(runner.DeepSeek, 'call', fake_send)

    try:
        rc = runner.main(['--cache', str(cache.path), '--threads', '1', '--batch-items', '2'])
    finally:
        locker.close()

    summary = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert (summary['done'], summary['failed']) == (1, 1)
    assert store.private_result(key_a) == '可信私有回填'
    reloaded = Cache(cache.path)
    assert reloaded.get(texts[0], 'en') is None
    assert reloaded.get(texts[1], 'en')['zh'] == '正常译文B'


def test_noop_run_with_zero_selected_does_not_rewrite_cache_json(env_setup, monkeypatch, capsys):
    """When selected==0 and cache has no changes, cache.json and pending.json must not be rewritten."""
    tmp_path, store, cache = env_setup
    stuck = 'Synthetic already unknown item'
    _queue_texts(cache, [stuck])
    ticket = store.claim(request_key(stuck, 'en', 'zh')).ticket
    assert store.finish(ticket, 'unknown')

    cache_stat_before = cache.path.stat()
    pending_stat_before = cache.pending_path.stat()
    cache_bytes_before = cache.path.read_bytes()
    pending_bytes_before = cache.pending_path.read_bytes()

    called = []
    monkeypatch.setattr(runner.DeepSeek, 'call', lambda self, texts, **kw: called.append(texts))

    rc = runner.main(['--cache', str(cache.path), '--threads', '1'])
    summary = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert (summary['pending_before'], summary['selected'], summary['done'], summary['remaining']) == (1, 0, 0, 1)
    assert not called
    cache_stat_after = cache.path.stat()
    pending_stat_after = cache.pending_path.stat()
    assert (cache_stat_after.st_ino, cache_stat_after.st_mtime_ns) == (
        cache_stat_before.st_ino,
        cache_stat_before.st_mtime_ns,
    )
    assert (pending_stat_after.st_ino, pending_stat_after.st_mtime_ns) == (
        pending_stat_before.st_ino,
        pending_stat_before.st_mtime_ns,
    )
    assert cache.path.read_bytes() == cache_bytes_before
    assert cache.pending_path.read_bytes() == pending_bytes_before


def test_log_distinguishes_lock_timeout_from_other_store_error_without_leaks(env_setup, monkeypatch, capsys):
    """Logs distinguish lock timeout vs other store errors, leak no text/path, and keep health.py alert compatible."""
    tmp_path, store, cache = env_setup
    secret_text = 'SYNTHETIC_SECRET_SOURCE_TEXT'
    _queue_texts(cache, [secret_text])

    orig_store_init = RequestStore.__init__
    monkeypatch.setattr(
        RequestStore,
        '__init__',
        lambda self, path, *, timeout=5, **kwargs: orig_store_init(self, path, timeout=0, **kwargs),
    )
    monkeypatch.setattr(request_state, 'sleep', lambda _d: None)

    # 1) Lock timeout on claim_batch (unlocked during startup claimable_keys, locked when claim_batch runs)
    locker = sqlite3.connect(store.path, check_same_thread=False)
    orig_claim_batch = RequestStore.claim_batch

    def lock_before_claim(self, keys):
        locker.execute('BEGIN EXCLUSIVE')
        return orig_claim_batch(self, keys)

    monkeypatch.setattr(RequestStore, 'claim_batch', lock_before_claim)
    try:
        rc1 = runner.main(['--cache', str(cache.path), '--threads', '1'])
    finally:
        locker.close()
    out1 = capsys.readouterr().out
    sum1 = json.loads(out1)
    assert rc1 == 2
    assert sum1['errors'] == {'private request store unavailable: lock timeout': 1}
    assert secret_text not in out1
    assert str(tmp_path) not in out1

    # health.py compatibility check
    log_file = tmp_path / 'translate.log'
    log_file.write_text(out1, encoding='utf-8')
    health1 = check_translation_health(store_path=store.path, log_path=log_file)
    assert 'private_request_store_unavailable' in health1['alerts']

    # 2) Non-lock store error (seal mismatch) on claim_batch
    def tamper_before_claim(self, keys):
        with sqlite3.connect(store.path) as db:
            db.execute("UPDATE seal SET digest = 'tampered'")
        return orig_claim_batch(self, keys)

    monkeypatch.setattr(RequestStore, 'claim_batch', tamper_before_claim)
    rc2 = runner.main(['--cache', str(cache.path), '--threads', '1'])
    out2 = capsys.readouterr().out
    sum2 = json.loads(out2)
    assert rc2 == 2
    assert sum2['errors'] == {'private request store unavailable: store error': 1}
    assert secret_text not in out2
    assert str(tmp_path) not in out2

    log_file.write_text(out2, encoding='utf-8')
    health2 = check_translation_health(store_path=store.path, log_path=log_file)
    assert 'private_request_store_unavailable' in health2['alerts']


def test_lock_wait_bounded_by_max_minutes_deadline(env_setup, monkeypatch, capsys):
    """Total lock waiting must respect --max-minutes deadline even when default store timeout is much larger."""
    tmp_path, store, cache = env_setup
    _queue_texts(cache, ['Synthetic deadline lock A', 'Synthetic deadline lock B'])

    locker = sqlite3.connect(store.path, check_same_thread=False)
    orig_claim = RequestStore.claim_batch

    def lock_after_claim(self, keys):
        claims = orig_claim(self, keys)
        locker.execute('BEGIN EXCLUSIVE')
        return claims

    monkeypatch.setattr(RequestStore, 'claim_batch', lock_after_claim)
    monkeypatch.setattr(
        runner.DeepSeek,
        'call',
        lambda self, texts, **kw: ([f'译:{t}' for t in texts], {'prompt_tokens': 5}),
    )

    t0 = time.monotonic()
    try:
        # 0.01 min = 0.6s deadline, while default RequestStore timeout is >= 5s
        rc = runner.main(['--cache', str(cache.path), '--threads', '1', '--max-minutes', '0.01'])
    finally:
        locker.close()
    elapsed = time.monotonic() - t0
    summary = json.loads(capsys.readouterr().out)

    assert rc == 2
    assert elapsed < 3.0
    assert summary['errors'] == {'private request result was not saved: lock timeout': 1}


def test_counterexample_external_lock_timeout_leaves_in_progress_and_never_resends(env_setup, monkeypatch, capsys):
    """Counterexample 1: persistent external lock times out cleanly, keeps in_progress, and never resends on next run."""
    tmp_path, store, cache = env_setup
    texts = ['Synthetic ext-lock 1', 'Synthetic ext-lock 2']
    _queue_texts(cache, texts)

    orig_store_init = RequestStore.__init__
    monkeypatch.setattr(
        RequestStore,
        '__init__',
        lambda self, path, *, timeout=5, **kwargs: orig_store_init(self, path, timeout=0, **kwargs),
    )
    monkeypatch.setattr(request_state, 'sleep', lambda _d: None)

    locker = sqlite3.connect(store.path, check_same_thread=False)
    sent = []

    def fake_send(self, batch_texts, *, retry_deadline=None):
        sent.append(list(batch_texts))
        locker.execute('BEGIN EXCLUSIVE')
        return ['译文一', '译文二'], {'prompt_tokens': 12, 'completion_tokens': 6}

    monkeypatch.setattr(runner.DeepSeek, 'call', fake_send)
    try:
        rc1 = runner.main(['--cache', str(cache.path), '--threads', '1'])
    finally:
        locker.close()
    out1 = capsys.readouterr().out
    sum1 = json.loads(out1)

    assert rc1 == 2
    assert sum1['done'] == 0 and sum1['failed'] == 2
    assert (sum1['deferred_saves'], sum1['deferred_saved']) == (1, 0)
    assert sum1['errors'] == {'private request result was not saved: lock timeout': 1}
    assert '译文一' not in out1 and str(tmp_path) not in out1
    assert len(sent) == 1
    for t in texts:
        assert store.state(request_key(t, 'en', 'zh')).status == 'in_progress'
        assert Cache(cache.path).get(t, 'en') is None

    # Next run must NOT auto-resend the in_progress items
    sent2 = []
    monkeypatch.setattr(runner.DeepSeek, 'call', lambda self, batch_texts, **kw: sent2.append(batch_texts))
    rc2 = runner.main(['--cache', str(cache.path), '--threads', '1'])
    sum2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0
    assert (sum2['selected'], sum2['done'], sum2['remaining']) == (0, 0, 2)
    assert sent2 == []


def test_counterexample_killed_mid_save_never_resends(env_setup, monkeypatch, capsys):
    """Counterexample 2: SIGKILL mid-save leaves DB seal intact, rows in_progress, and next run never auto-resends."""
    tmp_path, store, cache = env_setup
    texts = ['Synthetic kill-mid-save 1', 'Synthetic kill-mid-save 2']
    _queue_texts(cache, texts)

    ready_flag = tmp_path / 'ready-to-kill'
    repo_root = Path(__file__).resolve().parents[1]
    child_script = tmp_path / 'run_and_pause_in_finish.py'
    child_script.write_text(
        'import os, sys, time\n'
        'from pathlib import Path\n'
        f'sys.path.insert(0, {str(repo_root)!r})\n'
        'from rebang.translate import request_state\n'
        'from tools import translate_deepseek as runner\n'
        f'runner.REPO = {str(tmp_path)!r}\n'
        'orig_digest = request_state._digest\n'
        'writes = 0\n'
        'def pause_on_finish_digest(db, *, has_queue):\n'
        '    global writes\n'
        '    res = orig_digest(db, has_queue=has_queue)\n'
        '    # On finish_batch second digest (inside uncommitted write tx), signal parent and stall\n'
        '    if db.total_changes > 0:\n'
        '        writes += 1\n'
        '        if writes == 2:\n'
        f'            Path({str(ready_flag)!r}).write_text("ready")\n'
        '            time.sleep(30)\n'
        '    return res\n'
        'request_state._digest = pause_on_finish_digest\n'
        'runner.DeepSeek.call = lambda self, texts, **kw: ([f"译:{t}" for t in texts], {"prompt_tokens": 5})\n'
        f'sys.exit(runner.main(["--cache", {str(cache.path)!r}, "--threads", "1"]))\n',
        encoding='utf-8',
    )

    child_env = {
        **os.environ,
        'REBANG_TRANSLATE_API_KEY': 'synthetic-test-key',
        'REBANG_TRANSLATE_MODEL': runner.MODEL,
        'REBANG_TRANSLATE_URL': 'https://example.invalid/chat/completions',
        'REBANG_TRANSLATE_EFFORT': 'none',
    }
    child_env.pop('REBANG_AI_GATEWAY_URL', None)
    child_env.pop('REBANG_AI_GATEWAY_TOKEN', None)

    proc = subprocess.Popen([sys.executable, str(child_script)], env=child_env)
    try:
        deadline = time.monotonic() + 15
        while not ready_flag.exists():
            assert proc.poll() is None, f'child exited unexpectedly with {proc.returncode}'
            assert time.monotonic() < deadline, 'child did not reach mid-save point'
            time.sleep(0.05)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    assert proc.returncode == -signal.SIGKILL
    # DB must remain intact and rows remain in_progress (uncommitted finish rolled back by SQLite)
    reopened = RequestStore(store.path)
    for t in texts:
        assert reopened.state(request_key(t, 'en', 'zh')).status == 'in_progress'
        assert Cache(cache.path).get(t, 'en') is None

    # Subsequent run must NOT auto-resend
    resent = []
    monkeypatch.setattr(runner.DeepSeek, 'call', lambda self, batch_texts, **kw: resent.append(batch_texts))
    rc = runner.main(['--cache', str(cache.path), '--threads', '1'])
    summary = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert (summary['selected'], summary['done'], summary['remaining']) == (0, 0, 2)
    assert resent == []


def test_counterexample_seal_mismatch_fails_closed_without_lock_retry(env_setup, monkeypatch, capsys):
    """Counterexample 3: seal mismatch during finish_batch fails closed as store error with 0 lock-retry sleeps."""
    tmp_path, store, cache = env_setup
    texts = ['Synthetic seal-bad 1']
    _queue_texts(cache, texts)

    sleeps = []
    monkeypatch.setattr(request_state, 'sleep', lambda d: sleeps.append(d))

    def send_then_tamper(self, batch_texts, *, retry_deadline=None):
        with sqlite3.connect(store.path) as db:
            db.execute("UPDATE seal SET digest = 'corrupted-seal'")
            assert db.execute('PRAGMA quick_check').fetchall() == [('ok',)]
        return ['合成译文'], {'prompt_tokens': 6}

    monkeypatch.setattr(runner.DeepSeek, 'call', send_then_tamper)
    rc = runner.main(['--cache', str(cache.path), '--threads', '1'])
    out = capsys.readouterr().out
    summary = json.loads(out)

    assert rc == 2
    assert sleeps == []
    assert summary['done'] == 0 and summary['failed'] == 1
    assert summary['errors'] == {'private request result was not saved: store error': 1}
    assert Cache(cache.path).get(texts[0], 'en') is None
    assert str(tmp_path) not in out
    with pytest.raises(StoreUnavailable):
        RequestStore(store.path).state(request_key(texts[0], 'en', 'zh'))


def test_counterexample_disk_write_failure_fails_closed_without_lock_retry(env_setup, monkeypatch, capsys):
    """Counterexample 4: unwritable DB file fails closed as store error with 0 lock-retry sleeps and preserves state."""
    if os.geteuid() == 0:
        pytest.skip('root ignores chmod read-only restrictions')
    tmp_path, store, cache = env_setup
    texts = ['Synthetic disk-ro 1']
    _queue_texts(cache, texts)

    sleeps = []
    monkeypatch.setattr(request_state, 'sleep', lambda d: sleeps.append(d))

    def send_then_readonly(self, batch_texts, *, retry_deadline=None):
        os.chmod(store.path, 0o400)
        os.chmod(store.path.parent, 0o500)
        return ['合成译文'], {'prompt_tokens': 6}

    monkeypatch.setattr(runner.DeepSeek, 'call', send_then_readonly)
    try:
        rc = runner.main(['--cache', str(cache.path), '--threads', '1'])
    finally:
        os.chmod(store.path.parent, 0o700)
        os.chmod(store.path, 0o600)

    out = capsys.readouterr().out
    summary = json.loads(out)

    assert rc == 2
    assert sleeps == []
    assert summary['done'] == 0 and summary['failed'] == 1
    assert summary['errors'] == {'private request result was not saved: store error': 1}
    assert Cache(cache.path).get(texts[0], 'en') is None
    assert store.state(request_key(texts[0], 'en', 'zh')).status == 'in_progress'

    # After permissions recover, next run must not resend in_progress item
    resent = []
    monkeypatch.setattr(runner.DeepSeek, 'call', lambda self, batch_texts, **kw: resent.append(batch_texts))
    rc2 = runner.main(['--cache', str(cache.path), '--threads', '1'])
    sum2 = json.loads(capsys.readouterr().out)
    assert rc2 == 0 and sum2['selected'] == 0 and resent == []


def test_segments_deferred_save_recovers_without_leaking_to_cache_or_log(env_setup, monkeypatch, capsys):
    """In --segments mode, deferred save still recovers paid private translations without touching cache or logs."""
    tmp_path, store, cache = env_setup
    seg = store.register_segment('Private synthetic text', 'en', 'zh')

    orig_store_init = RequestStore.__init__
    monkeypatch.setattr(
        RequestStore,
        '__init__',
        lambda self, path, *, timeout=5, **kwargs: orig_store_init(self, path, timeout=0, **kwargs),
    )

    locker = sqlite3.connect(store.path, check_same_thread=False)
    orig_finish = RequestStore.finish_batch
    attempts = 0

    def fake_send(self, batch_texts, *, retry_deadline=None):
        locker.execute('BEGIN EXCLUSIVE')
        return ['绝对私有合成译文'], {'prompt_tokens': 7, 'completion_tokens': 4}

    def release_after_first_fail(self, outcomes):
        nonlocal attempts
        attempts += 1
        try:
            return orig_finish(self, outcomes)
        except StoreUnavailable:
            if attempts == 1:
                locker.rollback()
            raise

    monkeypatch.setattr(RequestStore, 'finish_batch', release_after_first_fail)
    monkeypatch.setattr(request_state, 'sleep', lambda _d: None)
    monkeypatch.setattr(runner.DeepSeek, 'call', fake_send)

    try:
        rc = runner.main(['--segments', '--cache', str(cache.path), '--threads', '1'])
    finally:
        locker.close()

    out = capsys.readouterr().out
    summary = json.loads(out)
    assert rc == 0
    assert (summary['done'], summary['failed'], summary['remaining'], summary['errors']) == (1, 0, 0, {})
    assert (summary['deferred_saves'], summary['deferred_saved']) == (1, 1)
    assert '绝对私有合成译文' not in out
    assert not cache.path.exists()
    assert store.private_result(seg.key) == '绝对私有合成译文'


def test_b1_write_lock_then_read_lock_respects_deadline(env_setup, monkeypatch, capsys):
    """B1 regression: external write lock on BEGIN IMMEDIATE then external read lock on COMMIT must share one deadline."""
    import threading

    tmp_path, store, cache = env_setup
    texts = ['Synthetic B1 lock-chain A', 'Synthetic B1 lock-chain B']
    _queue_texts(cache, texts)

    writer = sqlite3.connect(store.path, check_same_thread=False)
    reader = sqlite3.connect(store.path, check_same_thread=False)
    orig_digest = request_state._digest
    in_finish = False
    reader_locked = False
    release_thread = None

    def slow_digest_with_reader(db, *, has_queue):
        nonlocal reader_locked
        if in_finish:
            if not reader_locked:
                reader_locked = True
                # Acquire SHARED read lock right after BEGIN IMMEDIATE succeeds, so COMMIT blocks on EXCLUSIVE.
                reader.execute('BEGIN')
                reader.execute('SELECT key FROM requests LIMIT 1').fetchall()
            time.sleep(0.10)
        return orig_digest(db, has_queue=has_queue)

    def fake_send(self, batch_texts, *, retry_deadline=None):
        nonlocal in_finish, release_thread
        writer.execute('BEGIN EXCLUSIVE')
        in_finish = True

        def release_writer():
            time.sleep(1.4)
            writer.rollback()

        release_thread = threading.Thread(target=release_writer, daemon=True)
        release_thread.start()
        return [f'译:{t}' for t in batch_texts], {'prompt_tokens': 8, 'completion_tokens': 4}

    monkeypatch.setattr(request_state, '_digest', slow_digest_with_reader)
    monkeypatch.setattr(runner.DeepSeek, 'call', fake_send)

    t0 = time.monotonic()
    try:
        # 2.0s deadline (2/60 min) with default timeout=10s: BEGIN IMMEDIATE uses ~1.4s, COMMIT must only get ~0.4s left.
        rc = runner.main(['--cache', str(cache.path), '--threads', '1', '--max-minutes', str(2.0 / 60.0)])
    finally:
        if release_thread is not None:
            release_thread.join(timeout=5)
        try:
            reader.rollback()
        except sqlite3.Error:
            pass
        reader.close()
        writer.close()

    elapsed = time.monotonic() - t0
    summary = json.loads(capsys.readouterr().out)

    assert reader_locked is True
    assert rc == 2
    assert elapsed < 2.6, f'COMMIT waited beyond deadline: elapsed={elapsed:.2f}s (deadline=2.0s)'
    assert summary['errors'] == {'private request result was not saved: lock timeout': 1}
    for text in texts:
        assert store.state(request_key(text, 'en', 'zh')).status == 'in_progress'
        assert Cache(cache.path).get(text, 'en') is None


def test_noop_unreadable_cache_exits_nonzero(env_setup, monkeypatch, capsys):
    """Non-blocking 4: when selected==0 and cache.json is unreadable, runner must exit non-zero without leaking path."""
    if os.geteuid() == 0:
        pytest.skip('root ignores chmod 000')
    tmp_path, store, cache = env_setup
    stuck = 'Synthetic unreadable-cache item'
    _queue_texts(cache, [stuck])
    ticket = store.claim(request_key(stuck, 'en', 'zh')).ticket
    assert store.finish(ticket, 'unknown')
    before = cache.path.read_bytes()

    os.chmod(cache.path, 0o000)
    try:
        with pytest.raises(SystemExit) as stopped:
            runner.main(['--cache', str(cache.path), '--threads', '1'])
    finally:
        os.chmod(cache.path, 0o600)

    out = capsys.readouterr().out
    assert stopped.value.code == 2
    assert json.loads(out) == {'error': 'translation cache unreadable'}
    assert str(tmp_path) not in out
    assert cache.path.read_bytes() == before


def test_log_records_deferred_save_counts_and_keeps_exit_code_2_on_consecutive_stop(env_setup, monkeypatch, capsys):
    """Non-blocking 6: summary logs deferred_saves and deferred_saved counts without changing exit code 2 behavior."""
    tmp_path, store, cache = env_setup
    texts = [f'Synthetic defer-count {i:02d}' for i in range(6)]
    _queue_texts(cache, texts)

    orig_store_init = RequestStore.__init__
    monkeypatch.setattr(
        RequestStore,
        '__init__',
        lambda self, path, *, timeout=5, **kwargs: orig_store_init(self, path, timeout=0, **kwargs),
    )

    locker = sqlite3.connect(store.path, check_same_thread=False)
    orig_finish = RequestStore.finish_batch
    finish_attempts = 0

    def fake_send(self, batch_texts, *, retry_deadline=None):
        locker.execute('BEGIN EXCLUSIVE')
        return [f'译文:{t}' for t in batch_texts], {'prompt_tokens': 5, 'completion_tokens': 3}

    def release_after_each_in_loop_fail(self, outcomes):
        nonlocal finish_attempts
        finish_attempts += 1
        try:
            return orig_finish(self, outcomes)
        except StoreUnavailable:
            if finish_attempts <= 6:
                locker.rollback()
            raise

    monkeypatch.setattr(RequestStore, 'finish_batch', release_after_each_in_loop_fail)
    monkeypatch.setattr(request_state, 'sleep', lambda _d: None)
    monkeypatch.setattr(runner.DeepSeek, 'call', fake_send)

    try:
        rc = runner.main([
            '--cache', str(cache.path), '--threads', '1', '--batch-items', '1', '--max-consecutive-fail', '6',
        ])
    finally:
        locker.close()

    out = capsys.readouterr().out
    summary = json.loads(out)
    assert rc == 2
    assert summary['stopped'] == 'consecutive failures'
    assert (summary['done'], summary['failed'], summary['errors']) == (6, 0, {})
    assert (summary['deferred_saves'], summary['deferred_saved']) == (6, 6)
    assert '译文:' not in out and str(tmp_path) not in out
