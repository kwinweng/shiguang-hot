"""HTTP 402 -> top up -> next run, with a real store and a fake HTTP boundary only."""
import fcntl
import io
import json
import stat
import urllib.error
from threading import Barrier

import pytest

from rebang.translate import Cache
from rebang.translate.request_state import RequestStore, StoreUnavailable, request_key
from tools import recover_refused_translations as recovery
from tools import translate_deepseek as runner


class Env:
    def __init__(self, root, monkeypatch, capsys):
        self.capsys, self.patch = capsys, monkeypatch
        self.store = RequestStore.create(root / 'var/rebang/translate-private/requests.sqlite3')
        self.cache_path = root / 'translate/cache.json'
        self.log = root / 'translate.log'

    def want(self, *texts):
        cache = Cache(self.cache_path)
        for text in texts:
            cache.want(text, 'en', 'title')
        cache.save()

    def run(self, server, *args):
        """server(texts) returns an HTTP status, an exception, a reply dict, or None for success."""
        sent = []

        def urlopen(request, timeout):
            payload = json.loads(json.loads(request.data)['messages'][1]['content'])
            sent.append(list(payload.values()))
            answer = server(list(payload.values()))
            if isinstance(answer, int):
                raise urllib.error.HTTPError(request.full_url, answer, 'synthetic', {}, None)
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps(answer or reply({k: '译' + v for k, v in payload.items()})).encode())

        self.patch.setattr(runner.OPENER, 'open', urlopen)
        code = runner.main(['--cache', str(self.cache_path), '--threads', '1', *args])
        line = self.capsys.readouterr().out.splitlines()[-1]
        with self.log.open('a') as log:
            log.write(line + '\n')
        return code, sent, json.loads(line)

    def state(self, text):
        return self.store.state(request_key(text, 'en', 'zh'))

    def recover(self, *args):
        code = recovery.main(['--log', str(self.log), '--cache', str(self.cache_path), *args])
        return code, json.loads(self.capsys.readouterr().out)


def reply(slots, finish='stop', content=None):
    return {'choices': [{'finish_reason': finish,
                         'message': {'content': content or json.dumps(slots, ensure_ascii=False)}}]}


def succeed(texts):
    return None


@pytest.fixture
def env(tmp_path, monkeypatch, capsys):
    for module in (runner, recovery):
        monkeypatch.setattr(module, 'REPO', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REBANG_TRANSLATE_API_KEY', 'synthetic')
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', runner.MODEL)
    monkeypatch.setenv('REBANG_TRANSLATE_URL', 'https://example.invalid/chat/completions')
    monkeypatch.delenv('REBANG_TRANSLATE_KEY_ENV', raising=False)
    (tmp_path / 'var/rebang/translate-private').mkdir(parents=True, mode=0o700)
    return Env(tmp_path, monkeypatch, capsys)


@pytest.mark.parametrize('segments', [False, True])
@pytest.mark.parametrize('status', [401, 402, 429])
def test_refused_rows_finish_on_the_next_run_after_recovery(env, status, segments):
    texts = [f'Synthetic {i}' for i in range(5)]
    args = ['--batch-items', '2'] + (['--segments'] if segments else [])
    if segments:
        for text in texts:
            env.store.register_segment(text, 'en', 'zh')
    else:
        env.want(*texts)
    for _ in range(8):  # Long outages neither exhaust the rows nor send more than one batch per run.
        code, sent, stats = env.run(lambda _: status, *args)
        assert (code, len(sent), stats['stopped']) == (2, 1, 'request refused')
        assert (stats['failed'], stats['refused'], stats['remaining']) == (2, 2, 5)
    code, sent, stats = env.run(succeed, *args)
    assert (code, stats['done'], stats['remaining'], stats['refused']) == (0, 5, 0, 0)
    assert sorted(sum(sent, [])) == texts
    assert env.run(succeed, *args)[1] == []


@pytest.mark.parametrize('answer', [
    301, 400, 403, 404, 408, 413, 422, 500, 502, 503, 504, TimeoutError(), ConnectionResetError(),
    urllib.error.URLError('synthetic'), reply({}, 'content_filter'), reply({}, content='not json'),
], ids=lambda a: str(a)[:40] if isinstance(a, (int, dict)) else type(a).__name__)
def test_possibly_billed_or_hopeless_requests_are_never_resent(env, answer):
    env.want('Synthetic')
    _, sent, stats = env.run(lambda _: answer)
    assert (len(sent), stats['failed'], stats['refused']) == (1, 1, 0)
    assert env.state('Synthetic').status == 'unknown'
    assert env.run(succeed)[1] == []


def test_parallel_refusals_send_at_most_one_batch_per_thread(env):
    env.want(*(f'Synthetic {i:02}' for i in range(40)))
    together = Barrier(4, timeout=10)

    def refuse(_):
        together.wait()
        return 402

    code, sent, stats = env.run(refuse, '--threads', '4', '--batch-items', '1')
    assert (code, len(sent), stats['refused']) == (2, 4, 4)


def test_balance_running_out_mid_run_keeps_finished_rows(env):
    env.want('A', 'BB', 'CCC')
    code, sent, stats = env.run(lambda texts: 402 if texts == ['BB'] else None, '--batch-items', '1')
    assert (code, sent, stats['done'], stats['refused']) == (2, [['A'], ['BB']], 1, 1)
    assert env.run(succeed, '--batch-items', '1')[1] == [['BB'], ['CCC']]


def test_consecutive_failure_stop_is_unchanged(env):
    env.want(*(f'Synthetic {i}' for i in range(9)))
    code, sent, stats = env.run(lambda _: 500, '--batch-items', '1')
    assert (code, len(sent), stats['stopped']) == (2, 6, 'consecutive failures')


def truncated(texts):
    return reply({}, 'length', '{"1":"首轮译文","2":"未完') if len(texts) == 2 else reply({}, 'length', '{"1":"未完')


def test_refusal_does_not_spend_the_single_truncation_retry(env):
    env.want('A', 'BB')
    env.run(lambda _: 402)
    _, sent, stats = env.run(lambda texts: truncated(texts) if len(texts) == 2 else None)
    assert (sent, stats['done'], stats['remaining']) == ([['A', 'BB'], ['BB']], 2, 0)


def test_refused_truncation_retry_is_resent_without_gaining_another(env):
    env.want('A', 'BB')
    _, sent, _ = env.run(lambda texts: truncated(texts) if len(texts) == 2 else 402)
    assert sent == [['A', 'BB'], ['BB']]
    assert env.state('BB').status == 'failed'
    assert env.run(truncated)[1] == [['BB']]  # Possibly billed now, and the retry is spent.
    key = request_key('BB', 'en', 'zh')
    assert env.store.state(key).status == 'unknown'
    assert env.store.claim_retry_batch([key]) == [None]
    assert env.run(succeed)[1] == []


def test_versions_grow_so_an_old_ticket_cannot_settle_a_new_claim(env):
    key = request_key('Synthetic', 'en', 'zh')
    old = env.store.claim(key).ticket
    assert env.store.finish(old, 'failed')
    new = env.store.claim(key).ticket
    assert new.version > old.version + 1
    assert not env.store.finish(old, 'completed', '迟到回包')
    assert not env.store.backfill(key, old.version, '过期回填')
    assert not env.store.mark_abandoned(key, old.version, executor_exited=True)
    assert env.store.finish(new, 'completed', '译文')


# One-time recovery of rows an older runner left as unknown.

def legacy_round(env, texts, answer, **overrides):
    """Reproduce the old runner: every failure is unknown and the summary has no 'refused'."""
    env.want(*texts)
    with env.patch.context() as patch:
        patch.setattr(runner, 'REFUSED_HTTP', frozenset())
        before = env.log.read_text() if env.log.exists() else ''
        stats = env.run(lambda _: answer)[2]
    del stats['refused']
    env.log.write_text(before + json.dumps({**stats, **overrides}) + '\n')


@pytest.fixture
def stuck(env):
    """45 rows stuck on 402 (the log samples 20) and 3 that must never be resent."""
    legacy_round(env, ['Filtered A', 'Filtered B'], reply({}, 'content_filter'))
    legacy_round(env, [f'Refused {i:02}' for i in range(45)], 402)
    legacy_round(env, ['Timed out'], TimeoutError())
    assert env.run(succeed)[1] == []  # The reported bug: nothing is selected after the top-up.
    return env


def test_preview_changes_nothing_and_execution_recovers_only_402_rows(stuck):
    path = stuck.store.path
    before, info = path.read_bytes(), path.stat()
    code, report = stuck.recover()
    assert (code, report['mode'], report['recoverable'], report['excluded']) == (0, 'preview', 45, 3)
    assert path.read_bytes() == before
    assert stuck.recover('--execute', '44')[0] == 2
    assert path.read_bytes() == before
    assert stuck.recover('--execute', '45')[0] == 0
    after = path.stat()
    assert (after.st_ino, stat.S_IMODE(after.st_mode)) == (info.st_ino, 0o600)
    _, sent, stats = stuck.run(succeed)
    assert sorted(sum(sent, [])) == [f'Refused {i:02}' for i in range(45)]
    assert (stats['done'], stats['remaining']) == (45, 3)
    assert stuck.recover('--execute', '45')[0] == 2  # Repeating it cannot release anything.


def test_recovery_still_works_after_the_new_runner_met_402(stuck):
    stuck.want('New row')
    assert stuck.run(lambda _: 402)[2]['refused'] == 1
    assert stuck.recover()[1]['recoverable'] == 45


@pytest.mark.parametrize('damage', ['unlogged', 'mixed', 'lost-round', 'repeated-round', 'sample'])
def test_recovery_refuses_when_the_log_does_not_explain_every_row(stuck, damage):
    if damage == 'unlogged':  # A run killed after settling but before printing its summary.
        stuck.want('Killed run')
        key = request_key('Killed run', 'en', 'zh')
        stuck.store.finish(stuck.store.claim(key).ticket, 'unknown')
    elif damage == 'mixed':
        legacy_round(stuck, [f'Mixed {i}' for i in range(21)], 402, errors={'http 402': 1, 'network TimeoutError': 1})
    else:
        lines = stuck.log.read_text().splitlines()
        if damage == 'lost-round':
            del lines[1]
        elif damage == 'repeated-round':
            lines.append(lines[1])
        else:
            stats = json.loads(lines[1])
            stats['failed_keys'][0] = 'f' * 32
            lines[1] = json.dumps(stats)
        stuck.log.write_text('\n'.join(lines) + '\n')
    before = stuck.store.path.read_bytes()
    assert stuck.recover('--execute', '45')[0] == 2
    assert stuck.store.path.read_bytes() == before


def test_recovery_yields_to_a_running_translation_and_creates_nothing(stuck, tmp_path, monkeypatch):
    with open(tmp_path / 'var/rebang/translate/.translate.lock') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert stuck.recover('--execute', '45')[0] == 3
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    monkeypatch.setattr(recovery, 'REPO', str(elsewhere))
    assert stuck.recover()[0] == 4
    assert list(elsewhere.iterdir()) == []


def test_mark_refused_is_all_or_nothing(env):
    keys = [request_key(text, 'en', 'zh') for text in ('One', 'Two')]
    tickets = [claim.ticket for claim in env.store.claim_batch(keys)]
    assert env.store.finish(tickets[0], 'unknown')
    with pytest.raises(StoreUnavailable):
        env.store.mark_refused(keys)
    assert [env.store.state(key).status for key in keys] == ['unknown', 'in_progress']
    assert env.store.claim(keys[0]).ticket is None
