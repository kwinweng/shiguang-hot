import multiprocessing
import os
import sqlite3
import stat

import pytest

from rebang.translate.request_state import ClaimTicket, RequestStore, StoreUnavailable, request_key


KEY = 'A synthetic source sentence.', 'en', 'zh'


@pytest.fixture
def store(tmp_path):
    return RequestStore.create(tmp_path / 'requests.sqlite3')


def _claim(path, ready, start, results):
    store = RequestStore(path)
    ready.put(True)
    if not start.wait(15):
        raise TimeoutError('claim race did not start')
    results.put(store.claim(request_key(*KEY)))


@pytest.mark.parametrize('refused_before', [False, True])
def test_one_committed_claim_across_spawned_processes(store, refused_before):
    if refused_before:
        assert store.finish(store.claim(request_key(*KEY)).ticket, 'failed')
    ctx = multiprocessing.get_context('spawn')
    ready, results = ctx.Queue(), ctx.Queue()
    start = ctx.Event()
    workers = [ctx.Process(target=_claim, args=(store.path, ready, start, results))
               for _ in range(4)]
    try:
        for worker in workers:
            worker.start()
        for _ in workers:
            assert ready.get(timeout=15)
        start.set()
        claims = [results.get(timeout=15) for _ in workers]
    finally:
        for worker in workers:
            if worker.pid is not None:
                worker.join(timeout=2)
                if worker.is_alive():
                    worker.terminate()
                    worker.join(timeout=2)
        ready.close()
        results.close()
    assert all(worker.exitcode == 0 for worker in workers)
    assert len([claim for claim in claims if claim.ticket is not None]) == 1
    assert {claim.state for claim in claims} == {store.state(request_key(*KEY))}
    assert claims[0].state.status == 'in_progress'


def test_key_preserves_exact_text_and_language_pair():
    assert request_key(*KEY) == request_key(*KEY)
    assert len({request_key(*KEY), request_key(KEY[0] + ' ', 'en', 'zh'),
                request_key(KEY[0], 'fr', 'zh'), request_key(KEY[0], 'en', 'ja'),
                request_key('a\u0000b', 'c', 'd'), request_key('a', 'b\u0000c', 'd'),
                request_key('\U0001f642', 'en', 'zh'),
                request_key(chr(0xD83D) + chr(0xDE42), 'en', 'zh')}) == 8


@pytest.mark.parametrize('damage', ['missing', 'empty', 'corrupt', 'foreign', 'schema', 'locked', 'wide'])
def test_unavailable_storage_rejects_claim(tmp_path, damage):
    path = tmp_path / 'requests.sqlite3'
    lock = None
    if damage in {'schema', 'locked', 'wide'}:
        RequestStore.create(path)
        with sqlite3.connect(path) as db:
            if damage == 'schema':
                db.execute('DROP TABLE requests')
        if damage == 'locked':
            lock = sqlite3.connect(path)
            lock.execute('BEGIN EXCLUSIVE')
        if damage == 'wide':
            path.chmod(0o644)
    elif damage != 'missing':
        path.write_bytes(b'corrupt database' if damage == 'corrupt' else b'')
        path.chmod(0o600)
        if damage == 'foreign':
            with sqlite3.connect(path) as db:
                db.execute('CREATE TABLE another_app (value TEXT)')
    try:
        with pytest.raises(StoreUnavailable):
            RequestStore(path, timeout=0).claim(request_key(*KEY))
    finally:
        if lock is not None:
            lock.close()
    if damage == 'missing':
        assert not path.exists()


@pytest.mark.parametrize('damage', ['bit_flip', 'delete_row', 'change_state', 'change_result'])
def test_structurally_valid_damage_rejects_claim(store, damage):
    key = request_key(*KEY)
    ticket = store.claim(key).ticket
    if damage == 'change_result':
        assert store.finish(ticket, 'completed', '合成译文')
    else:
        assert store.finish(ticket, 'unknown')
    if damage == 'bit_flip':
        data = store.path.read_bytes()
        encoded = key.encode('ascii')
        offset = key.index('a')
        mutated = encoded[:offset] + b'c' + encoded[offset + 1:]
        assert data.count(encoded) == 1
        store.path.write_bytes(data.replace(encoded, mutated))
    else:
        statements = {
            'delete_row': 'DELETE FROM requests',
            'change_state': "UPDATE requests SET status = 'failed'",
            'change_result': "UPDATE requests SET translation = '改写译文'",
        }
        with sqlite3.connect(store.path) as db:
            db.execute(statements[damage])
    with sqlite3.connect(store.path) as db:
        assert db.execute('PRAGMA quick_check').fetchall() == [('ok',)]
    # Reject even an unrelated new key; do not reseal or repair the damaged store.
    for requested in (key, request_key('Another source.', 'en', 'zh')):
        with pytest.raises(StoreUnavailable):
            RequestStore(store.path).claim(requested)


def test_commit_failure_returns_no_ticket_and_rolls_back(store):
    key = request_key(*KEY)
    reader = sqlite3.connect(store.path)
    try:
        reader.execute('BEGIN')
        reader.execute('SELECT * FROM requests').fetchall()
        with pytest.raises(StoreUnavailable) as failure:
            RequestStore(store.path, timeout=0).claim(key)
        assert failure.value.__cause__.sqlite_errorcode == sqlite3.SQLITE_BUSY
    finally:
        reader.close()
    assert store.state(key) is None
    assert store.claim(key).ticket is not None


def test_explicit_creation_cannot_replace_existing_state(store):
    key = request_key(*KEY)
    assert store.state(key) is None
    ticket = store.claim(key).ticket
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    with pytest.raises(StoreUnavailable):
        RequestStore.create(store.path)
    assert store.claim(key).ticket is None
    assert store.state(key).version == ticket.version


def test_unknown_cannot_be_reclaimed_after_reopen(store):
    key = request_key(*KEY)
    ticket = store.claim(key).ticket
    assert store.finish(ticket, 'unknown')
    reopened = RequestStore(store.path)
    claim = reopened.claim(key)
    assert claim.state.status == 'unknown'
    assert claim.state.version == ticket.version + 1
    assert claim.ticket is None
    assert not reopened.finish(ticket, 'completed', '迟到回包')


def test_abandonment_requires_confirmed_exit_and_current_version(store):
    key = request_key(*KEY)
    ticket = store.claim(key).ticket
    assert not store.mark_abandoned(key, ticket.version, executor_exited=False)
    assert not store.mark_abandoned(key, ticket.version + 1, executor_exited=True)
    assert store.state(key).status == 'in_progress'
    assert not store.finish(ClaimTicket(key, ticket.version, 'wrong'), 'unknown')
    assert store.mark_abandoned(key, ticket.version, executor_exited=True)
    assert RequestStore(store.path).claim(key).state.status == 'unknown'
    assert not store.finish(ticket, 'completed', '迟到回包')


@pytest.mark.parametrize(('status', 'translation'), [
    ('completed', None), ('completed', ''), ('failed', 'unexpected'), ('unknown', 'unexpected'),
    ('in_progress', None),
])
def test_invalid_finish_leaves_claim_intact(store, status, translation):
    key = request_key(*KEY)
    ticket = store.claim(key).ticket
    with pytest.raises(ValueError):
        store.finish(ticket, status, translation)
    assert store.state(key).version == ticket.version
    assert store.state(key).status == 'in_progress'


@pytest.mark.parametrize('reply', [('completed', '旧回包'), ('failed', None), ('unknown', None)])
def test_backfill_first_rejects_any_old_reply(store, reply):
    key = request_key(*KEY)
    ticket = store.claim(key).ticket
    assert store.backfill(key, ticket.version, '较新回填')
    assert not store.finish(ticket, *reply)
    assert not store.backfill(key, ticket.version, '过期回填')
    assert not store.mark_abandoned(key, ticket.version + 1, executor_exited=True)
    assert store.private_result(key) == '较新回填'


def test_reply_first_rejects_stale_backfill_and_late_failure(store):
    key = request_key(*KEY)
    ticket = store.claim(key).ticket
    assert store.finish(ticket, 'completed', '较新回包')
    assert not store.backfill(key, ticket.version, '过期回填')
    assert not store.finish(ticket, 'failed')
    assert store.private_result(key) == '较新回包'
    assert store.backfill(key, ticket.version + 1, '当前版本的回填')
    assert store.private_result(key) == '当前版本的回填'
    assert store.state(key).version == ticket.version + 2


@pytest.mark.parametrize('terminal', ['unknown', 'failed'])
def test_backfill_can_resolve_current_terminal_state(store, terminal):
    key = request_key(*KEY)
    ticket = store.claim(key).ticket
    assert store.finish(ticket, terminal)
    assert not store.backfill(key, ticket.version, '旧版本回填')
    assert store.backfill(key, ticket.version + 1, '可信回填')
    assert store.state(key).status == 'completed'
    assert store.claim(key).ticket is None
    assert not store.finish(ticket, 'failed')


def test_private_translation_is_absent_from_ordinary_state_and_cache(store, tmp_path):
    from dataclasses import asdict

    from rebang.translate import Cache, Translator

    key = request_key(*KEY)
    ticket = store.claim(key).ticket
    assert store.finish(ticket, 'completed', '私有的合成译文')
    reopened = RequestStore(store.path)
    assert reopened.private_result(key) == '私有的合成译文'
    assert asdict(reopened.state(key)) == {'status': 'completed', 'version': 2}
    assert reopened.claim(key).ticket is None
    cache = Cache(tmp_path / 'ordinary' / 'cache.json')
    translator = Translator(engine='cache', cache=cache)
    translator.translate([KEY[0]], src_lang=KEY[1])
    translator.save()
    assert Cache(cache.path).get(KEY[0], KEY[1]) is None
    assert all('私有的合成译文' not in path.read_text() for path in cache.path.parent.glob('*.json'))


def test_private_state_leaves_fixed_clock_public_build_byte_identical(tmp_path, monkeypatch):
    from rebang import archive
    from rebang.site import builder
    from tests.rebang_site_testdata import NOW

    archive_build = archive.build
    monkeypatch.setattr(archive, 'build', lambda items, out, **kwargs: archive_build(
        items, out, archive_dir=tmp_path / 'archive', generated_at=NOW, **kwargs,
    ))

    def snapshot(name):
        out = tmp_path / name
        builder.build(out, tmp_path / 'empty-input', now=NOW, use_fixture=True)
        return {path.relative_to(out): path.read_bytes() for path in out.rglob('*') if path.is_file()}

    before = snapshot('before')
    assert before
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    store = RequestStore.create(private / 'requests.sqlite3')
    key = request_key(*KEY)
    assert store.finish(store.claim(key).ticket, 'completed', '固定时钟对照的私有结果')
    assert snapshot('after') == before
    assert all('固定时钟对照的私有结果'.encode() not in content for content in before.values())
