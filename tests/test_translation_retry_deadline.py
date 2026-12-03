"""Check the cutoff between committed retry authorization and the HTTP call."""
import io
import json
from contextlib import contextmanager

import pytest

from rebang.translate import Cache
from rebang.translate.request_state import RequestStore
from tools import translate_deepseek as runner


@pytest.mark.parametrize('after_commit', [60, 61, 59], ids=['at-deadline', 'expired', 'in-time'])
def test_retry_rechecks_deadline_after_authorization(tmp_path, monkeypatch, after_commit):
    store_dir = tmp_path / 'var/rebang/translate-private'
    store_dir.mkdir(parents=True, mode=0o700)
    store = RequestStore.create(store_dir / 'requests.sqlite3')
    cache = Cache(tmp_path / 'translations/cache.json')
    rows = [{'src': text} for text in ('First', 'Second')]
    for row in rows:
        cache.want(row['src'], 'en')
    cache.save()

    monkeypatch.setattr(runner, 'REPO', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REBANG_TRANSLATE_API_KEY', 'synthetic-test-key')
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', 'deepseek-flash')
    monkeypatch.setenv('REBANG_TRANSLATE_URL', 'https://example.test/translate')
    monkeypatch.setenv('REBANG_TRANSLATE_EFFORT', 'none')
    monkeypatch.delenv('REBANG_TRANSLATE_KEY_ENV', raising=False)

    now = 0
    commits = []
    transaction = RequestStore._transaction
    first_key, missing_key = map(runner.row_request_key, rows)

    @contextmanager
    def advance_on_retry_commit(self, **kwargs):
        with transaction(self, **kwargs) as db:
            if not kwargs.get('write'):
                yield db
                return
            before = db.execute('SELECT status, nonce FROM requests WHERE key = ?', (missing_key,)).fetchone()
            yield db
            after = db.execute('SELECT status, nonce FROM requests WHERE key = ?', (missing_key,)).fetchone()
        if before and after and before[0] == after[0] == 'in_progress' and before[1] != after[1]:
            nonlocal now
            commits.append(now)
            now = after_commit

    monkeypatch.setattr(RequestStore, '_transaction', advance_on_retry_commit)
    monkeypatch.setattr(runner, 'monotonic', lambda: now, raising=False)
    calls = []

    def exchange(request, timeout):
        calls.append(json.loads(json.loads(request.data)['messages'][1]['content']))
        content, reason = ('{"1":"原译一","2":', 'length') if len(calls) == 1 else ('{"2":"补译二"}', 'stop')
        return io.BytesIO(json.dumps({'choices': [{'finish_reason': reason, 'message': {'content': content}}]}).encode())

    monkeypatch.setattr(runner.OPENER, 'open', exchange)
    runner.main(['--cache', str(cache.path), '--max-minutes', '1', '--threads', '1'])

    expected_calls = [{'1': 'First', '2': 'Second'}]
    if after_commit < 60:
        expected_calls.append({'2': 'Second'})
    assert calls == expected_calls
    assert commits == [0]
    assert store.private_result(first_key) == '原译一'
    assert Cache(cache.path).get('First', 'en')['zh'] == '原译一'
    assert store.private_result(missing_key) == ('补译二' if after_commit < 60 else None)
    assert store.state(missing_key).status == ('completed' if after_commit < 60 else 'unknown')
