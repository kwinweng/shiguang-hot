import hashlib
import sqlite3
import traceback

import pytest

from rebang.translate.request_state import RequestStore, StoreUnavailable, request_key


TEXT = '  A synthetic paragraph.\nCafé\x00 🚀 end.  '


class Rewritten(str):
    def __str__(self):
        return 'SYNTHETIC_REWRITTEN'


class Unconvertible(str):
    def __str__(self):
        raise AssertionError('custom conversion must not run')

    def __bool__(self):
        raise AssertionError('custom truth test must not run')


class NotText:
    @property
    def __class__(self):
        return str

    def __repr__(self):
        return 'SYNTHETIC_PRIVATE_INPUT'

    __str__ = __repr__


@pytest.fixture
def store(tmp_path):
    return RequestStore.create(tmp_path / 'requests.sqlite3')


def test_registration_preserves_exact_text_and_ordered_languages_across_reopen(store):
    inputs = [(TEXT, 'en', 'zh'), (TEXT.strip(), 'en', 'zh'),
              (TEXT.replace('é', 'é'), 'en', 'zh'), (TEXT, 'fr', 'zh'),
              (TEXT, 'en', 'ja'), (TEXT, 'zh', 'en')]
    keys = [store.register_segment(*values).key for values in inputs]
    assert keys == [request_key(*values) for values in inputs]
    assert len(set(keys)) == len(inputs)
    reopened = RequestStore(store.path)
    for key, values in zip(keys, inputs):
        assert reopened.state(key) is None
        entry = reopened.segment(key)
        assert (entry.text, entry.source, entry.target) == values
        assert reopened.register_segment(*values) == entry
    assert [entry.key for entry in reopened.pending_segments()] == sorted(keys)
    assert reopened.segment('absent') is None


@pytest.mark.parametrize('subclass', [Rewritten, Unconvertible])
@pytest.mark.parametrize('index', range(3))
def test_registration_uses_the_exact_backing_value_of_str_subclasses(store, subclass, index):
    originals = (TEXT, '  é🚀 ', '  中́🚀 ')
    inputs = list(originals)
    inputs[index] = subclass(inputs[index])
    assert request_key(*inputs) == request_key(*originals)

    entry = store.register_segment(*inputs)
    assert entry.key == request_key(*originals)
    assert (entry.text, entry.source, entry.target) == originals
    assert all(type(value) is str for value in (entry.text, entry.source, entry.target))
    assert store.register_segment(*originals) == entry
    reopened = RequestStore(store.path)
    assert reopened.segment(entry.key) == entry
    assert reopened.register_segment(*inputs) == entry
    assert reopened.pending_segments() == [entry]
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT COUNT(*) FROM segments').fetchone() == (1,)


@pytest.mark.parametrize('outcome', ['in_progress', 'completed', 'unknown', 'failed'])
@pytest.mark.parametrize('register_first', [True, False])
def test_pending_is_derived_from_the_shared_request_state(store, outcome, register_first):
    key = request_key(TEXT, 'en', 'zh')
    if register_first:
        assert store.register_segment(TEXT, 'en', 'zh').key == key
        assert [entry.key for entry in store.pending_segments()] == [key]
    ticket = store.claim(key).ticket
    assert ticket is not None
    if outcome != 'in_progress':
        assert store.finish(ticket, outcome, '合成译文' if outcome == 'completed' else None)
    reopened = RequestStore(store.path)
    entry = reopened.register_segment(TEXT, 'en', 'zh')
    refused = outcome == 'failed'  # Nothing was translated or billed, so it stays pending.
    assert reopened.pending_segments() == ([entry] if refused else [])
    assert reopened.segment(key) == entry
    assert reopened.state(key).status == outcome
    assert (reopened.claim(key).ticket is not None) == refused


@pytest.mark.parametrize('damage', ['delete', 'text', 'drop'])
def test_queue_damage_does_not_disappear_or_allow_claim(store, damage):
    entry = store.register_segment(TEXT, 'en', 'zh')
    statement = {'delete': 'DELETE FROM segments', 'text': "UPDATE segments SET text = 'altered'",
                 'drop': 'DROP TABLE segments'}[damage]
    with sqlite3.connect(store.path) as db:
        db.execute(statement)
    with pytest.raises(StoreUnavailable):
        store.pending_segments()
    with pytest.raises(StoreUnavailable):
        store.segment(entry.key)
    with pytest.raises(StoreUnavailable):
        store.register_segment(TEXT, 'en', 'zh')
    with pytest.raises(StoreUnavailable):
        store.claim(entry.key)


def test_legacy_store_keeps_shared_state_but_queue_does_not_initialize_it(store):
    # Simulate the exact original empty-store schema/seal, then record a request.
    with sqlite3.connect(store.path) as db:
        db.execute('DROP TABLE segments')
        db.execute('UPDATE seal SET digest = ?', (hashlib.sha256().hexdigest(),))
    key = request_key(TEXT, 'en', 'zh')
    assert store.finish(store.claim(key).ticket, 'unknown')
    before = store.path.read_bytes()
    with pytest.raises(StoreUnavailable):
        store.register_segment(TEXT, 'en', 'zh')
    with pytest.raises(StoreUnavailable):
        store.pending_segments()
    with pytest.raises(StoreUnavailable):
        store.segment(key)
    assert store.path.read_bytes() == before
    assert store.state(key).status == 'unknown'
    assert store.claim(key).ticket is None


@pytest.mark.parametrize('values', [('', 'en', 'zh'), (TEXT, '', 'zh'), (TEXT, 'en', ''),
                                    (TEXT, None, 'zh'), ('\ud800', 'en', 'zh')])
def test_invalid_queue_input_is_rejected_without_registration(store, values):
    with pytest.raises(ValueError):
        store.register_segment(*values)
    assert store.pending_segments() == []


@pytest.mark.parametrize('table, column', [('segments', 'text'), ('segments', 'source'),
                                            ('segments', 'target'), ('requests', 'translation')])
@pytest.mark.parametrize('sqlite_type', ['TEXT', 'BLOB'])
def test_malformed_private_fields_fail_closed_without_exposing_text(store, table, column, sqlite_type):
    entry = store.register_segment(TEXT, 'en', 'zh')
    assert store.finish(store.claim(entry.key).ticket, 'completed', '合成译文')
    marker = b'SYNTHETIC_PRIVATE_MARKER'
    with sqlite3.connect(store.path) as db:
        db.execute(f'UPDATE {table} SET {column} = CAST(? AS {sqlite_type})', (marker + b'\xff',))
        assert db.execute('PRAGMA quick_check').fetchall() == [('ok',)]

    for read in (lambda: store.state('absent'), lambda: store.claim('absent'),
                 lambda: store.segment(entry.key), store.pending_segments):
        try:
            read()
        except StoreUnavailable as exc:
            assert marker.decode() not in traceback.format_exc()
            assert exc.__cause__ is None and exc.__context__ is None
        else:
            pytest.fail('malformed private field was accepted')


@pytest.mark.parametrize('index', range(3))
@pytest.mark.parametrize('kind', ['unicode', 'unicode-subclass', 'bytes', 'not-text'])
def test_invalid_input_is_not_retained_in_errors(store, index, kind):
    marker = 'SYNTHETIC_PRIVATE_INPUT'
    invalid = {'unicode': marker + '\ud800', 'unicode-subclass': Unconvertible(marker + '\udfff'),
               'bytes': marker.encode(), 'not-text': NotText()}
    values = [TEXT, 'en', 'zh']
    values[index] = invalid[kind]
    before = store.path.read_bytes()
    with pytest.raises(ValueError) as rejected:
        store.register_segment(*values)
    error = rejected.value
    assert error.__cause__ is None
    assert error.__context__ is None
    assert marker not in str(error)
    assert marker not in repr(error)
    assert marker not in ''.join(traceback.format_exception_only(type(error), error))
    assert store.path.read_bytes() == before
    assert store.pending_segments() == []


def test_registration_commit_failure_leaves_no_queue_entry(store):
    with sqlite3.connect(store.path) as reader:
        reader.execute('BEGIN')
        reader.execute('SELECT * FROM requests').fetchall()
        with pytest.raises(StoreUnavailable) as failure:
            RequestStore(store.path, timeout=0).register_segment(TEXT, 'en', 'zh')
        assert failure.value.__cause__.sqlite_errorcode == sqlite3.SQLITE_BUSY
    assert store.pending_segments() == []
    assert store.segment(request_key(TEXT, 'en', 'zh')) is None
