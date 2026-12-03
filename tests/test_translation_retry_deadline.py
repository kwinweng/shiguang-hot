"""Check the cutoff between committed retry authorization and the HTTP call."""
import io
import json
from types import SimpleNamespace

import pytest

from rebang.translate import Cache
from rebang.translate.request_state import RequestStore
from tools import translate_deepseek as runner


@pytest.mark.parametrize('phase', ['after-commit', 'request-ready'])
@pytest.mark.parametrize('after_wait', [60, 61, 59], ids=['at-deadline', 'expired', 'in-time'])
def test_retry_rechecks_deadline_after_authorization(tmp_path, monkeypatch, capsys, phase, after_wait):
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
    claim_retry = RequestStore.claim_retry_batch
    first_key, missing_key = map(runner.row_request_key, rows)

    def advance_on_retry_commit(self, keys):
        nonlocal now
        tickets = claim_retry(self, keys)
        assert tickets[0] is not None
        commits.append((tickets[0].key, now))
        if phase == 'after-commit':
            now = after_wait
        return tickets

    monkeypatch.setattr(RequestStore, 'claim_retry_batch', advance_on_retry_commit)
    monkeypatch.setattr(runner, 'time', SimpleNamespace(time=lambda: now, strftime=runner.time.strftime))
    request_factory = runner.urllib.request.Request

    def build_request(*args, **kwargs):
        nonlocal now
        request = request_factory(*args, **kwargs)
        if commits and phase == 'request-ready':
            now = after_wait
        return request

    monkeypatch.setattr(runner.urllib.request, 'Request', build_request)
    calls = []

    def exchange(request, timeout):
        calls.append(json.loads(json.loads(request.data)['messages'][1]['content']))
        content, reason = ('{"1":"原译一","2":', 'length') if len(calls) == 1 else ('{"1":"补译二"}', 'stop')
        return io.BytesIO(json.dumps({
            'choices': [{'finish_reason': reason, 'message': {'content': content}}],
            'usage': {'prompt_tokens': 10 if len(calls) == 1 else 7},
        }).encode())

    monkeypatch.setattr(runner.OPENER, 'open', exchange)
    runner.main(['--cache', str(cache.path), '--max-minutes', '1', '--threads', '1'])
    summary = json.loads(capsys.readouterr().out)

    sent = after_wait < 60
    expected_calls = [{'1': 'First', '2': 'Second'}]
    if sent:
        expected_calls.append({'1': 'Second'})
    assert calls == expected_calls
    assert commits == [(missing_key, 0)]
    assert (summary['requests'], summary['prompt_tokens']) == ((2, 17) if sent else (1, 10))
    assert (summary['done'], summary['failed'], summary['errors']) == (1 + sent, 1 - sent, {'missing item': 1})
    assert store.private_result(first_key) == '原译一'
    assert Cache(cache.path).get('First', 'en')['zh'] == '原译一'
    assert store.private_result(missing_key) == ('补译二' if sent else None)
    assert store.state(missing_key).status == ('completed' if sent else 'unknown')
    assert claim_retry(store, [missing_key]) == [None]
