"""End-to-end retry acceptance with local stores and a fake translator only."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from rebang.translate import Cache
from rebang.translate.request_state import RequestStore, request_key
from tools import translate_deepseek as runner


@pytest.fixture
def run_queue(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner, 'REPO', str(tmp_path))
    monkeypatch.setenv('REBANG_TRANSLATE_API_KEY', 'synthetic')
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', runner.MODEL)
    monkeypatch.setenv('REBANG_TRANSLATE_URL', 'https://example.invalid/chat/completions')
    monkeypatch.delenv('REBANG_TRANSLATE_KEY_ENV', raising=False)
    private = tmp_path / 'var/rebang/translate-private'
    private.mkdir(parents=True)
    store = RequestStore.create(private / 'requests.sqlite3')
    cache = Cache(tmp_path / 'cache.json')

    def run(texts, replies, *, segments=False, fail_limit=6, batch_items=20):
        args = ['--threads', '1', '--max-consecutive-fail', str(fail_limit)]
        if segments:
            for text in texts:
                store.register_segment(text, 'en', 'zh')
            args += ['--segments']
        else:
            for text in texts:
                cache.want(text, 'en', 'title')
            cache.save()
            args += ['--cache', str(cache.path)]
        args += ['--batch-items', str(batch_items)]
        calls = []
        replies = iter(replies)

        def send(self, texts, *, retry_deadline=None):
            calls.append(texts)
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        monkeypatch.setattr(runner.DeepSeek, 'call', send)
        code = runner.main(args)
        return code, calls, json.loads(capsys.readouterr().out)

    return store, cache.path, run


@pytest.mark.parametrize('segments', [False, True])
@pytest.mark.parametrize('retry_succeeds', [False, True])
def test_only_missing_segment_is_retried_once(run_queue, segments, retry_succeeds):
    store, cache_path, run = run_queue
    original = ['Synthetic Alpha', 'Synthetic Beta (longer)']
    if segments:
        original.sort(key=lambda text: request_key(text, 'en', 'zh'))
    done, missing = original
    first = runner.PartialCallError(['首轮译文', None], {'prompt_tokens': 11})
    second = (['补发译文'], {'prompt_tokens': 7}) if retry_succeeds else (
        runner.PartialCallError([None], {'prompt_tokens': 7}))
    code, calls, stats = run(original, [first, second], segments=segments)
    assert code == 0
    assert calls == [original, [missing]]
    assert (stats['requests'], stats['prompt_tokens']) == (2, 18)
    assert (stats['selected'], stats['done'], stats['failed']) == (
        (2, 2, 0) if retry_succeeds else (2, 1, 1))
    assert len(stats['failed_keys']) == (0 if segments or retry_succeeds else 1)
    assert store.private_result(request_key(done, 'en', 'zh')) == '首轮译文'
    missing_key = request_key(missing, 'en', 'zh')
    assert store.state(missing_key).status == ('completed' if retry_succeeds else 'unknown')
    assert run([], [], segments=segments)[1] == []  # main opens the same SQLite file again
    if not segments:
        assert Cache(cache_path).get(done, 'en')['zh'] == '首轮译文'
        translation = Cache(cache_path).get(missing, 'en')
        assert (translation and translation['zh']) == ('补发译文' if retry_succeeds else None)
    else:
        assert not cache_path.exists()


@pytest.mark.parametrize('segments', [False, True])
def test_failure_limit_prevents_retry_claim_and_further_dispatch(run_queue, segments):
    store, _, run = run_queue
    texts = ['Synthetic Alpha', 'Synthetic Beta (longer)', 'Synthetic Gamma (even longer)']
    if segments:
        texts.sort(key=lambda text: request_key(text, 'en', 'zh'))
    code, calls, stats = run(texts, [runner.PartialCallError(['首轮译文', None], {})],
                             segments=segments, fail_limit=1, batch_items=2)
    assert (code, calls, stats['stopped']) == (2, [texts[:2]], 'consecutive failures')
    assert stats['requests'] == 1
    assert store.state(request_key(texts[1], 'en', 'zh')).version == 2
    assert store.state(request_key(texts[2], 'en', 'zh')) is None


def test_retry_failure_counts_towards_the_same_streak(run_queue):
    _, _, run = run_queue
    texts = ['Synthetic Alpha', 'Synthetic Beta (longer)', 'Synthetic Gamma (even longer)']
    code, calls, stats = run(texts, [runner.PartialCallError(['首轮译文', None], {}),
                                     runner.CallError('network')], fail_limit=2, batch_items=2)
    assert (code, calls, stats['stopped']) == (2, [texts[:2], texts[1:2]], 'consecutive failures')
    assert stats['requests'] == 2


@pytest.mark.parametrize('reply', [runner.CallError('missing item'), runner.PartialCallError([None], {})])
def test_whole_batch_failure_never_enters_retry_queue(run_queue, reply):
    _, _, run = run_queue
    text = 'Synthetic Alpha'
    _, calls, stats = run([text], [reply])
    assert (calls, stats['requests']) == ([[text]], 1)


def test_same_missing_segment_cannot_be_claimed_twice_even_after_reopen(tmp_path):
    store = RequestStore.create(tmp_path / 'requests.sqlite3')
    key = request_key('Synthetic Alpha', 'en', 'zh')
    first = store.claim(key).ticket
    assert store.finish(first, 'unknown')

    def retry(_):
        return RequestStore(store.path).claim_retry_batch([key])[0]

    with ThreadPoolExecutor(max_workers=2) as pool:
        granted = [ticket for ticket in pool.map(retry, range(2)) if ticket is not None]
    assert len(granted) == 1
    assert not store.finish(first, 'completed', '迟到的首轮译文')
    assert store.finish(granted[0], 'unknown')
    assert store.claim_retry_batch([key])[0] is None
    assert retry(None) is None
