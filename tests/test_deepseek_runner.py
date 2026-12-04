"""Exercise the migrated runner with real pending/cache files and a fake HTTP boundary."""
import io
import json
import sqlite3
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, local

import pytest

from rebang.translate import Cache, list_pending
from rebang.translate.request_state import RequestStore, request_key
from tools import translate_deepseek as runner


@pytest.fixture
def configured(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'REPO', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REBANG_TRANSLATE_API_KEY', 'test-key-do-not-log')
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', 'deepseek-flash')
    monkeypatch.delenv('REBANG_TRANSLATE_KEY_ENV', raising=False)
    monkeypatch.delenv('REBANG_TRANSLATE_URL', raising=False)
    monkeypatch.delenv('REBANG_TRANSLATE_EFFORT', raising=False)
    cache = Cache(tmp_path / 'translate/cache.json')
    private = tmp_path / 'var/rebang/translate-private'
    private.mkdir(parents=True, mode=0o700)
    RequestStore.create(private / 'requests.sqlite3')
    return cache


@pytest.mark.parametrize('model', ['deepseek-pro', 'other-flash', 'deepseek-flash-pro'])
def test_refuses_every_model_except_approved_flash(configured, monkeypatch, capsys, model):
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', model)
    with pytest.raises(SystemExit) as stopped:
        runner.main(['--cache', str(configured.path)])
    assert stopped.value.code == 4
    assert 'test-key-do-not-log' not in capsys.readouterr().out
    assert not configured.path.exists()


def test_model_rejection_does_not_echo_the_value(configured, monkeypatch, capsys):
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', 'sk-accidentally-pasted-key')
    with pytest.raises(SystemExit):
        runner.main(['--cache', str(configured.path)])
    assert 'sk-accidentally-pasted-key' not in capsys.readouterr().out


def test_refuses_plain_http_endpoint(configured, monkeypatch, capsys):
    monkeypatch.setenv('REBANG_TRANSLATE_URL', 'http://api.deepseek.com/chat/completions')
    with pytest.raises(SystemExit) as stopped:
        runner.main(['--cache', str(configured.path)])
    assert stopped.value.code == 4
    assert not configured.path.exists()


def test_redirects_are_not_followed_so_the_key_stays_put():
    assert runner.NoRedirect().redirect_request(None, None, 302, 'Found', {}, 'https://evil.example/') is None
    assert any(isinstance(h, runner.NoRedirect) for h in runner.OPENER.handlers)


def test_usage_counts_failed_attempts(configured, monkeypatch, capsys):
    configured.want('One', 'en')
    configured.want('Two', 'en')
    configured.save()
    replies = iter([
        {'choices': [{'finish_reason': 'length', 'message': {'content': ''}}],
         'usage': {'prompt_tokens': 10, 'completion_tokens': 10}},
        {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"一"}'}}],
         'usage': {'prompt_tokens': 10, 'completion_tokens': 10}},
        {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"二"}'}}],
         'usage': {'prompt_tokens': 10, 'completion_tokens': 10}},
    ])
    monkeypatch.setattr(runner.OPENER, 'open', lambda request, timeout: io.BytesIO(json.dumps(next(replies)).encode()))
    assert runner.main(['--cache', str(configured.path), '--threads', '1']) == 2
    summary = json.loads(capsys.readouterr().out)
    assert (summary['done'], summary['requests'], summary['prompt_tokens']) == (0, 1, 10)


def test_missing_key_exits_before_creating_cache(configured, monkeypatch, capsys):
    monkeypatch.delenv('REBANG_TRANSLATE_API_KEY')
    with pytest.raises(SystemExit) as stopped:
        runner.main(['--cache', str(configured.path)])
    assert stopped.value.code == 4
    assert json.loads(capsys.readouterr().out)['error'] == 'api key env not set'
    assert not configured.path.exists()


def test_real_pending_is_filled_and_usage_logged(configured, monkeypatch, capsys, tmp_path):
    configured.want('New update', 'en', kind='title')
    configured.save()
    requests = []

    def urlopen(request, timeout):
        requests.append(request)
        body = json.loads(request.data)
        assert body['model'] == 'deepseek-flash'
        assert body['thinking'] == {'type': 'disabled'}
        assert json.loads(body['messages'][1]['content']) == {'1': 'New update'}
        assert request.get_header('Authorization') == 'Bearer test-key-do-not-log'
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"最新进展"}'}}],
            'usage': {'prompt_tokens': 12, 'completion_tokens': 5},
        }).encode())

    monkeypatch.setattr(runner.OPENER, 'open', urlopen)
    assert runner.main(['--cache', str(configured.path), '--threads', '1']) == 0
    output = capsys.readouterr().out
    assert 'test-key-do-not-log' not in output
    summary = json.loads(output)
    assert (summary['done'], summary['failed'], summary['remaining'], summary['requests']) == (1, 0, 0, 1)
    restored = Cache(configured.path)
    assert restored.get('New update', 'en')['zh'] == '最新进展'
    assert restored.get('New update', 'en')['engine'] == 'openai-compatible:deepseek-flash'
    log = tmp_path / 'var/rebang/logs/deepseek-usage.jsonl'
    assert json.loads(log.read_text()) == summary
    assert len(requests) == 1


def test_network_failure_keeps_pending_and_does_not_log_key(configured, monkeypatch, capsys):
    configured.want('New update', 'en', kind='title')
    configured.save()
    attempts = []

    def fail(*args, **kwargs):
        attempts.append(1)
        raise urllib.error.URLError('test-key-do-not-log')

    monkeypatch.setattr(runner.OPENER, 'open', fail)
    assert runner.main(['--cache', str(configured.path), '--threads', '1']) == 2
    output = capsys.readouterr().out
    assert 'test-key-do-not-log' not in output
    summary = json.loads(output)
    assert (summary['done'], summary['failed'], summary['remaining']) == (0, 1, 1)
    assert len(attempts) == 1
    restored = Cache(configured.path)
    assert restored.get('New update', 'en') is None
    assert len(restored.pending) == 1


def ordinary_rows(cache, *items):
    for text, source in items:
        cache.want(text, source)
    return list_pending(cache)


@pytest.mark.parametrize('first', ['ordinary', 'segment'])
def test_queues_race_for_one_committed_send(tmp_path, first):
    cache = Cache(tmp_path / 'cache.json')
    store = RequestStore.create(tmp_path / 'requests.sqlite3')
    segment = store.register_segment('Same source', 'en', 'zh')
    rows = ordinary_rows(cache, (segment.text, segment.source))
    sending, release = Event(), Event()
    calls = []

    def send(texts):
        calls.append(texts)
        assert RequestStore(store.path).state(segment.key).status == 'in_progress'
        sending.set()
        assert release.wait(5)
        return ['私有段落'], {}

    work = {
        'ordinary': lambda: runner.translate_batch(RequestStore(store.path), rows, send),
        'segment': lambda: runner.translate_segments(RequestStore(store.path), send),
    }
    other = 'segment' if first == 'ordinary' else 'ordinary'
    with ThreadPoolExecutor(1) as pool:
        winner = pool.submit(work[first])
        try:
            assert sending.wait(5)
            work[other]()
        finally:
            release.set()
        winner.result(timeout=5)
    assert calls == [[segment.text]]
    assert store.state(segment.key).status == 'completed'


@pytest.mark.parametrize('first', ['ordinary', 'segment'])
def test_unknown_from_one_queue_blocks_other_after_reopen(tmp_path, first):
    store = RequestStore.create(tmp_path / 'requests.sqlite3')
    segment = store.register_segment('Uncertain request', 'en', 'zh')
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), (segment.text, 'en'))
    calls = []

    def disconnect(texts):
        calls.append(texts)
        raise runner.CallError('connection lost')

    if first == 'ordinary':
        runner.translate_batch(store, rows, disconnect)
        runner.translate_segments(RequestStore(store.path), disconnect)
    else:
        runner.translate_segments(store, disconnect)
        runner.translate_batch(RequestStore(store.path), rows, disconnect)
    assert calls == [[segment.text]]
    assert store.state(segment.key).status == 'unknown'


@pytest.fixture
def offline_builder(tmp_path, monkeypatch):
    from rebang import archive
    from rebang.site import builder
    from tests.rebang_site_testdata import NOW

    build_archive = archive.build
    monkeypatch.setattr(archive, 'build', lambda items, out, **kwargs: build_archive(
        items, out, archive_dir=tmp_path / 'empty-archive', generated_at=NOW, **kwargs,
    ))
    return lambda out: builder.build(out, tmp_path / 'synthetic-inputs', now=NOW, use_fixture=True)


def test_segment_result_never_enters_ordinary_cache_or_public_build(configured, monkeypatch, tmp_path, offline_builder):
    before, after = tmp_path / 'before', tmp_path / 'after'
    offline_builder(before)
    store = RequestStore(tmp_path / 'var/rebang/translate-private/requests.sqlite3')
    segment = store.register_segment('Same exact text', 'en', 'zh')
    other_target = store.register_segment(segment.text, segment.source, 'fr')
    private_sends = []

    def send_private(self, texts):
        private_sends.append(texts)
        return ['私有译文不得出现'], {}

    monkeypatch.setattr(runner.DeepSeek, 'call', send_private)
    assert runner.main(['--segments', '--cache', str(configured.path)]) == 0
    assert private_sends == [[segment.text]]
    assert not configured.path.exists()
    assert store.state(other_target.key) is None
    assert store.private_result(segment.key) == '私有译文不得出现'
    ordinary_rows(configured, (segment.text, 'en'))
    configured.save()
    calls = []
    monkeypatch.setattr(runner.DeepSeek, 'call', lambda self, texts: calls.append(texts))
    runner.main(['--cache', str(configured.path)])
    assert not calls
    assert Cache(configured.path).get(segment.text, 'en') is None
    assert '私有译文不得出现' not in configured.path.read_text()
    offline_builder(after)

    def files(root):
        return {p.relative_to(root): p.read_bytes() for p in root.rglob('*') if p.is_file()}

    public = files(after)
    assert public and files(before) == public
    assert all('私有译文不得出现'.encode() not in payload for payload in public.values())


@pytest.mark.parametrize('damage', ['missing', 'corrupt'])
def test_unavailable_store_blocks_both_queues_without_blocking_build(tmp_path, damage, offline_builder):
    path = tmp_path / 'unavailable.sqlite3'
    if damage == 'corrupt':
        path.write_bytes(b'not sqlite')
        path.chmod(0o600)
    store = RequestStore(path)
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), ('Do not send', 'en'))
    calls = []
    runner.translate_batch(store, rows, calls.append)
    runner.translate_segments(store, calls.append)
    assert calls == []
    assert path.exists() == (damage == 'corrupt')
    out = tmp_path / 'out'
    offline_builder(out)
    assert (out / 'index.html').is_file()


def test_ordinary_late_reply_after_private_backfill_never_enters_cache(configured, monkeypatch, tmp_path):
    store = RequestStore(tmp_path / 'var/rebang/translate-private/requests.sqlite3')
    segment = store.register_segment('Late reply', 'en', 'zh')
    ordinary_rows(configured, (segment.text, segment.source))
    configured.save()

    def send(self, texts):
        assert texts == [segment.text]
        assert store.backfill(segment.key, store.state(segment.key).version, '私有回填')
        return ['旧回包'], {}

    monkeypatch.setattr(runner.DeepSeek, 'call', send)
    assert runner.main(['--cache', str(configured.path)]) == 2
    assert Cache(configured.path).get(segment.text, 'en') is None
    assert store.private_result(segment.key) == '私有回填'


def test_segment_failure_does_not_log_private_reply_detail(configured, monkeypatch, capsys, tmp_path):
    store = RequestStore(tmp_path / 'var/rebang/translate-private/requests.sqlite3')
    segment = store.register_segment('private source', 'en', 'zh')
    reply = {'choices': [{'finish_reason': 'private reply detail', 'message': {'content': ''}}]}
    monkeypatch.setattr(runner.OPENER, 'open', lambda request, timeout: io.BytesIO(json.dumps(reply).encode()))
    assert runner.main(['--segments']) == 2
    assert store.state(segment.key).status == 'unknown'
    assert 'private reply detail' not in capsys.readouterr().out
    assert 'private reply detail' not in (tmp_path / 'var/rebang/logs/deepseek-usage.jsonl').read_text()


def test_ordinary_distinguishes_exact_source_text_and_source_language(tmp_path):
    store = RequestStore.create(tmp_path / 'requests.sqlite3')
    store.register_segment('Same text', 'en', 'zh')
    runner.translate_segments(store, lambda texts: (['私有译文'], {}))
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), ('Same text', 'en'), ('Same text', 'fr'), ('Same text ', 'en'))
    replies, _, _ = runner.translate_batch(store, rows, lambda texts: (['普通译文'] * len(texts), {}))
    assert {(row['src'], row['src_lang']) for row, _ in replies} == {('Same text', 'fr'), ('Same text ', 'en')}


def test_unique_source_batch_still_translates_and_accounts_for_one_request(configured, monkeypatch, capsys):
    ordinary_rows(configured, ('First', 'en'), ('Second', 'en'))
    configured.save()
    calls = []

    def send(self, texts):
        calls.append(texts)
        return [{'First': '第一', 'Second': '第二'}[text] for text in texts], {'prompt_tokens': 19}

    monkeypatch.setattr(runner.DeepSeek, 'call', send)
    assert runner.main(['--cache', str(configured.path), '--threads', '1']) == 0
    assert len(calls) == 1 and set(calls[0]) == {'First', 'Second'}
    summary = json.loads(capsys.readouterr().out)
    assert (summary['done'], summary['requests'], summary['prompt_tokens']) == (2, 1, 19)
    cache = Cache(configured.path)
    assert cache.get('First', 'en')['zh'] == '第一'
    assert cache.get('Second', 'en')['zh'] == '第二'


@pytest.mark.parametrize('private', [False, True])
def test_backfill_before_batch_commit_excludes_only_finished_item(tmp_path, monkeypatch, private):
    store = RequestStore.create(tmp_path / 'requests.sqlite3')
    entries = [store.register_segment(text, 'en', 'zh') for text in ('One', 'Two')]
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), *((entry.text, 'en') for entry in entries))
    original = store.claim_batch

    def backfill_then_claim(keys):
        other = RequestStore(store.path)
        ticket = other.claim(entries[0].key).ticket
        assert other.backfill(ticket.key, ticket.version, '私有回填')
        return original(keys)

    monkeypatch.setattr(store, 'claim_batch', backfill_then_claim)
    calls = []

    def send(texts):
        calls.extend(texts)
        return ['普通结果'] * len(texts), {}

    if private:
        runner.translate_segments(store, send)
    else:
        runner.translate_batch(store, rows, send)
    assert calls == ['Two']
    assert store.private_result(entries[0].key) == '私有回填'
    assert store.state(entries[1].key).status == 'completed'


@pytest.mark.parametrize('private', [False, True])
def test_batch_commit_lock_timeout_leaves_all_rows_unclaimed(tmp_path, private):
    path = tmp_path / 'requests.sqlite3'
    store = RequestStore.create(path)
    entries = [store.register_segment(text, 'en', 'zh') for text in ('One', 'Two')]
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), *((entry.text, 'en') for entry in entries))
    store = RequestStore(path, timeout=0)
    calls = []

    def send(texts):
        calls.extend(texts)
        return ['结果'] * len(texts), {}

    def run():
        return runner.translate_segments(store, send) if private else runner.translate_batch(store, rows, send)

    # A reader permits BEGIN IMMEDIATE and inserts, but prevents the batch commit.
    with sqlite3.connect(path) as reader:
        reader.execute('BEGIN')
        reader.execute('SELECT * FROM requests').fetchall()
        assert run()[2]
    assert calls == []
    assert all(store.state(entry.key) is None for entry in entries)
    run()
    assert sorted(calls) == ['One', 'Two']


@pytest.mark.parametrize('private', [False, True])
def test_failure_insert_second_claim_rolls_back_first(tmp_path, monkeypatch, private):
    from rebang.translate import request_state

    store = RequestStore.create(tmp_path / 'requests.sqlite3')
    entries = [store.register_segment(text, 'en', 'zh') for text in ('One', 'Two')]
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), *((entry.text, 'en') for entry in entries))
    calls = []
    nonces = iter(['a' * 32])

    def nonce(n):
        token = next(nonces, None)
        if token is None:
            raise sqlite3.OperationalError('synthetic interrupted second insert')
        return token

    with monkeypatch.context() as patch:
        patch.setattr(request_state.secrets, 'token_hex', nonce)
        run = runner.translate_segments(store, calls.append) if private else runner.translate_batch(store, rows, calls.append)
        assert run[2]
    assert calls == []
    assert all(store.state(entry.key) is None for entry in entries)


@pytest.mark.parametrize('status', ['in_progress', 'unknown', 'failed', 'completed'])
def test_ordinary_limit_counts_only_unclaimed_rows(configured, monkeypatch, capsys, tmp_path, status):
    rows = ordinary_rows(configured, ('One', 'en'), ('Longer text', 'en'))
    configured.save()
    store = RequestStore(tmp_path / 'var/rebang/translate-private/requests.sqlite3')
    key = request_key(rows[0]['src'], 'en', 'zh')
    ticket = store.claim(key).ticket
    if status != 'in_progress':
        assert store.finish(ticket, status, '已完成' if status == 'completed' else None)
    calls = []

    def send(self, texts):
        calls.extend(texts)
        return ['新译文'], {}

    monkeypatch.setattr(runner.DeepSeek, 'call', send)
    assert runner.main(['--cache', str(configured.path), '--limit', '1']) == 0
    assert calls == [rows[1]['src']]
    assert json.loads(capsys.readouterr().out)['selected'] == 1
    assert Cache(configured.path).get(rows[1]['src'], 'en')['zh'] == '新译文'


@pytest.mark.parametrize('private', [False, True])
def test_lock_after_claim_commit_cannot_block_dispatch(tmp_path, monkeypatch, private):
    path = tmp_path / 'requests.sqlite3'
    store = RequestStore.create(path)
    entries = [store.register_segment(text, 'en', 'zh') for text in ('One', 'Two')]
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), *((entry.text, 'en') for entry in entries))
    store = RequestStore(path, timeout=0)
    claim = store.claim_batch
    calls = []
    with sqlite3.connect(path) as locker:
        def claim_then_lock(keys):
            claims = claim(keys)
            locker.execute('BEGIN EXCLUSIVE')
            return claims

        def send(texts):
            calls.extend(texts)
            locker.rollback()
            return ['合成译文'] * len(texts), {}

        monkeypatch.setattr(store, 'claim_batch', claim_then_lock)
        result = runner.translate_segments(store, send) if private else runner.translate_batch(store, rows, send)
    assert sorted(calls) == ['One', 'Two']
    assert result[2] is None
    assert all(store.state(entry.key).status == 'completed' for entry in entries)


@pytest.mark.parametrize('limit', [-1, 0])
@pytest.mark.parametrize('segments', [False, True])
def test_nonpositive_limit_sends_zero(configured, monkeypatch, capsys, tmp_path, segments, limit):
    store = RequestStore(tmp_path / 'var/rebang/translate-private/requests.sqlite3')
    entries = [store.register_segment(text, 'en', 'zh') for text in ('One', 'Two', 'Three')]
    ordinary_rows(configured, *((entry.text, 'en') for entry in entries))
    configured.save()
    calls = []

    def send(self, texts):
        calls.append(texts)
        return ['合成译文'] * len(texts), {}

    monkeypatch.setattr(runner.DeepSeek, 'call', send)
    args = ['--cache', str(configured.path), '--limit', str(limit)]
    assert runner.main(args + (['--segments'] if segments else [])) == 0
    assert not calls
    assert json.loads(capsys.readouterr().out)['selected'] == 0
    assert all(store.state(entry.key) is None for entry in entries)


def test_concurrent_settlement_preserves_all_80_replies_in_large_store(tmp_path, monkeypatch):
    from rebang.translate import request_state

    path = tmp_path / 'requests.sqlite3'
    store = RequestStore.create(path)
    store.claim_batch(request_key(f'Synthetic existing row {i}', 'en', 'zh') for i in range(50_000))
    batches = [ordinary_rows(Cache(tmp_path / f'cache{i}.json'),
                             *((f'Synthetic new row {i}:{j}', 'en') for j in range(20))) for i in range(4)]
    ready = Barrier(4, timeout=30)
    phase = local()
    scans, calls = [], []
    digest = request_state._digest

    def count_digest(db, **kwargs):
        if getattr(phase, 'settling', False):
            scans.append(1)
        return digest(db, **kwargs)

    def send(texts):
        calls.append(texts)
        ready.wait()
        phase.settling = True
        return [f'合成回包 {text}' for text in texts], {}

    monkeypatch.setattr(request_state, '_digest', count_digest)
    with ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(runner.translate_batch, RequestStore(path), rows, send) for rows in batches]
        results = [future.result(timeout=60) for future in futures]
    assert len(calls) == 4 and all(len(batch) == 20 for batch in calls)
    assert all(err is None for _, _, err in results)
    assert sum(zh is not None for replies, _, _ in results for _, zh in replies) == 80
    # One validation digest plus one new seal per successful batch transaction.
    assert len(scans) == 8
    with sqlite3.connect(path) as db:
        saved = dict(db.execute("SELECT key, translation FROM requests WHERE status = 'completed'"))
    assert saved == {request_key(row['src'], 'en', 'zh'): f"合成回包 {row['src']}"
                     for batch in batches for row in batch}


@pytest.mark.parametrize('release_on_retry', [True, False])
def test_reply_settlement_retries_only_local_lock_without_resending(tmp_path, monkeypatch, release_on_retry):
    from rebang.translate import request_state

    path = tmp_path / 'requests.sqlite3'
    RequestStore.create(path)
    store = RequestStore(path, timeout=0)
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), ('One', 'en'), ('Two', 'en'))
    sleeps, calls = [], []
    with sqlite3.connect(path) as locker:
        def send(texts):
            calls.append(texts)
            locker.execute('BEGIN IMMEDIATE')
            return ['一', '二'], {}

        def sleep(delay):
            sleeps.append(delay)
            if release_on_retry:
                locker.rollback()

        monkeypatch.setattr(request_state, 'sleep', sleep, raising=False)
        replies, usages, err = runner.translate_batch(store, rows, send)
    assert len(calls) == len(usages) == 1
    expected = ['一', '二'] if release_on_retry else [None, None]
    assert [zh for _, zh in replies] == expected
    assert len(sleeps) == (1 if release_on_retry else 2)
    assert (err is None) == release_on_retry
    assert {store.state(request_key(row['src'], 'en', 'zh')).status for row in rows} == {
        'completed' if release_on_retry else 'in_progress'}


def test_batch_settlement_rechecks_backfill_version_after_lock_retry(tmp_path, monkeypatch):
    from rebang.translate import request_state

    path = tmp_path / 'requests.sqlite3'
    RequestStore.create(path)
    store = RequestStore(path, timeout=0)
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), ('One', 'en'), ('Two', 'en'))
    key = request_key(rows[0]['src'], 'en', 'zh')
    with sqlite3.connect(path) as locker:
        def send(texts):
            locker.execute('BEGIN IMMEDIATE')
            return ['迟到回包', '正常译文'], {}

        def backfill(_delay):
            locker.rollback()
            assert RequestStore(path).backfill(key, 1, '私有回填')

        monkeypatch.setattr(request_state, 'sleep', backfill)
        replies, usages, err = runner.translate_batch(store, rows, send)
    assert [zh for _, zh in replies] == [None, '正常译文']
    assert len(usages) == 1 and err is None
    assert store.private_result(key) == '私有回填'


def test_bad_unicode_reply_does_not_rollback_other_settlements(tmp_path):
    store = RequestStore.create(tmp_path / 'requests.sqlite3')
    rows = ordinary_rows(Cache(tmp_path / 'cache.json'), ('One', 'en'), ('Two', 'en'))
    replies, _, _ = runner.translate_batch(store, rows, lambda texts: (['\ud800', '正常译文'], {}))
    assert [zh for _, zh in replies] == [None, '正常译文']
    assert [store.state(request_key(row['src'], 'en', 'zh')).status for row in rows] == ['unknown', 'completed']


def test_cache_save_holds_the_shared_lock(tmp_path):
    import fcntl
    import threading
    import time
    cache = Cache(tmp_path / 'translate/cache.json')
    cache.want('Queued by ingest', 'en')
    cache.path.parent.mkdir(parents=True)
    done = threading.Event()
    with open(cache.path.with_name('.cache.lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        worker = threading.Thread(target=lambda: (cache.save(), done.set()))
        worker.start()
        time.sleep(0.2)
        assert not done.is_set()  # 另一写入者持锁时必须等待
    worker.join(5)
    assert done.is_set()
    assert len(Cache(cache.path).pending) == 1


def test_refresh_keeps_site_when_build_cannot_start(tmp_path):
    import shutil
    import subprocess
    from pathlib import Path
    repo = Path(__file__).resolve().parents[1]
    (tmp_path / 'tools').mkdir()
    shutil.copy(repo / 'tools/rebang_refresh.sh', tmp_path / 'tools/')
    (tmp_path / 'site-v11').mkdir()
    (tmp_path / 'site-v11/index.html').write_text('previous')
    path = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'
    if not shutil.which('flock', path=path):
        pytest.skip('flock not installed')
    result = subprocess.run(['sh', 'tools/rebang_refresh.sh', '--no-fetch', '--no-publish'], cwd=tmp_path,
                            env={'PATH': path, 'HOME': str(tmp_path), 'BOX_PYTHON': str(tmp_path / 'missing-python')},
                            capture_output=True, text=True)
    assert result.returncode != 0
    assert (tmp_path / 'site-v11/index.html').read_text() == 'previous'
    assert not (tmp_path / 'site-v11.prev').exists()


def test_unreadable_cache_is_not_overwritten(tmp_path):
    import os
    if os.geteuid() == 0:
        pytest.skip('root can read mode-000 files')
    cache = Cache(tmp_path / 'translate/cache.json')
    cache.put('Old', 'en', '旧', 'x')
    cache.save()
    os.chmod(cache.path, 0)
    try:
        writer = Cache(cache.path)  # 读不了，内存里是空的
        writer.want('New', 'en')
        with pytest.raises(PermissionError):
            writer.save()
    finally:
        os.chmod(cache.path, 0o600)
    assert Cache(cache.path).get('Old', 'en')['zh'] == '旧'
    assert oct(cache.path.stat().st_mode & 0o777) == '0o600'


def test_save_keeps_file_mode_and_only_merges_own_changes(tmp_path):
    import os
    path = tmp_path / 'translate/cache.json'
    first = Cache(path)
    first.want('Title', 'en', kind='title')
    first.save()
    os.chmod(path, 0o600)
    stale = Cache(path)            # 拿到旧快照的另一写入者
    fresh = Cache(path)
    fresh.put('Title', 'en', '标题', 'x')
    fresh.save()
    stale.want('Other', 'en')
    stale.save()                   # 不能把已译的 Title 又排回待译
    final = Cache(path)
    assert final.get('Title', 'en')['zh'] == '标题'
    assert set(r['src'] for r in final.pending.values()) == {'Other'}
    assert oct(path.stat().st_mode & 0o777) == '0o600'


def test_pending_already_translated_is_dropped_on_load(tmp_path):
    import json as _json
    from rebang.translate import text_key
    path = tmp_path / 'cache.json'
    k = text_key('Done', 'en')
    path.write_text(_json.dumps({'entries': {k: {'src': 'Done', 'src_lang': 'en', 'zh': '完', 'engine': 'x'}}}))
    path.with_name('pending.json').write_text(_json.dumps({'pending': {k: {'src': 'Done', 'src_lang': 'en'}}}))
    assert Cache(path).pending == {}


def test_bad_usage_values_do_not_crash_accounting(configured, monkeypatch, capsys):
    configured.want('One', 'en')
    configured.save()
    reply = {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"1":"一"}'}}],
             'usage': {'prompt_tokens': 'unknown', 'completion_tokens': 7}}
    monkeypatch.setattr(runner.OPENER, 'open', lambda request, timeout: io.BytesIO(json.dumps(reply).encode()))
    assert runner.main(['--cache', str(configured.path), '--threads', '1']) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary['done'], summary['requests'], summary['prompt_tokens'], summary['completion_tokens']) == (1, 1, 0, 7)


def test_refresh_stops_when_old_prev_cannot_be_removed(tmp_path):
    import os
    import shutil
    import subprocess
    from pathlib import Path
    if os.geteuid() == 0:
        pytest.skip('root ignores directory permissions')
    path = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin'
    if not shutil.which('flock', path=path):
        pytest.skip('flock not installed')
    repo = Path(__file__).resolve().parents[1]
    (tmp_path / 'tools').mkdir()
    shutil.copy(repo / 'tools/rebang_refresh.sh', tmp_path / 'tools/')
    fake = tmp_path / 'fakepy'
    fake.write_text('#!/bin/sh\nwhile [ $# -gt 0 ]; do [ "$1" = --out ] && out=$2; shift; done\n'
                    'case "$out" in site-v11.tmp-*) mkdir -p "$out/data"; echo new > "$out/index.html"; echo {} > "$out/data/meta.json";; '
                    '*) mkdir -p "$(dirname "$out")"; echo {} > "$out";; esac\n')
    fake.chmod(0o755)
    (tmp_path / 'site-v11').mkdir()
    (tmp_path / 'site-v11/index.html').write_text('previous')
    prev = tmp_path / 'site-v11.prev'
    (prev / 'locked').mkdir(parents=True)
    (prev / 'locked/f').write_text('x')
    os.chmod(prev / 'locked', 0o555)
    try:
        result = subprocess.run(['sh', 'tools/rebang_refresh.sh', '--no-fetch', '--no-publish'], cwd=tmp_path,
                                env={'PATH': path, 'HOME': str(tmp_path), 'BOX_PYTHON': str(fake)},
                                capture_output=True, text=True)
    finally:
        os.chmod(prev / 'locked', 0o755)
    assert result.returncode != 0
    assert (tmp_path / 'site-v11/index.html').read_text() == 'previous'
    assert not (prev / 'site-v11').exists()
