"""Offline acceptance for first-round ordinary translations in damaged caches."""
import json

import pytest

from rebang.ingest.core import apply_translation
from rebang.translate import Cache, Translator, text_key
from rebang.translate.request_state import RequestStore, request_key
from tools import translate_deepseek as runner


TITLE = 'Synthetic launch announcement'
ZH = '合成发布公告'


@pytest.fixture
def ordinary_runner(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'REPO', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('REBANG_TRANSLATE_API_KEY', 'synthetic')
    monkeypatch.setenv('REBANG_TRANSLATE_MODEL', 'deepseek-flash')
    monkeypatch.setenv('REBANG_TRANSLATE_URL', 'https://example.invalid/chat/completions')
    monkeypatch.setenv('REBANG_TRANSLATE_EFFORT', 'none')
    monkeypatch.delenv('REBANG_TRANSLATE_KEY_ENV', raising=False)
    private = tmp_path / 'var/rebang/translate-private'
    private.mkdir(parents=True, mode=0o700)
    return RequestStore.create(private / 'requests.sqlite3')


def ingest(path, title=TITLE):
    translator = Translator('cache', cache=Cache(path))
    item = {'id': 'synthetic', 'title': title, 'summary': '', 'lang': 'en'}
    apply_translation([item], (translator.translate_detailed, translator.engine, translator.save))
    return item.get('translation')


def fill(path, store, monkeypatch, damage_during_send=None):
    calls = []

    def send(self, texts):
        calls.append(texts)
        if damage_during_send:
            damage_during_send()
        return [ZH] * len(texts), {}

    monkeypatch.setattr(runner.DeepSeek, 'call', send)
    assert runner.main(['--cache', str(path), '--threads', '1']) == 0
    assert calls == [[TITLE]]
    assert store.state(request_key(TITLE, 'en', runner.TARGET)).status == 'completed'
    assert Cache(path).get(TITLE, 'en')['zh'] == ZH
    assert ingest(path)['title'] == ZH


@pytest.mark.parametrize('damage', ['missing-engine', 'surrogate', 'truncated-json', 'invalid-utf8'])
def test_ingest_skips_bad_entry_and_first_fill_persists(tmp_path, monkeypatch, ordinary_runner, caplog, damage):
    cache = Cache(tmp_path / 'cache.json')
    cache.put('Healthy cached title', 'en', '已有健康译文', 'synthetic')
    cache.save()
    if damage == 'truncated-json':
        cache.path.write_text('{"entries": {', encoding='utf-8')
    elif damage == 'invalid-utf8':
        cache.path.write_bytes(b'{"entries": {"\xff": {}}}')
    else:
        doc = json.loads(cache.path.read_text(encoding='utf-8'))
        row = {'src': TITLE, 'src_lang': 'en', 'zh': '坏条目'}
        if damage == 'surrogate':
            row.update(zh='\ud800', engine='synthetic')
        doc['entries'][text_key(TITLE)] = row
        cache.path.write_text(json.dumps(doc), encoding='utf-8')

    assert ingest(cache.path) is None
    assert Cache(cache.path).pending[text_key(TITLE)]['src'] == TITLE
    assert any(record.levelname == 'WARNING' and record.name == 'rebang.translate' for record in caplog.records)
    assert TITLE not in caplog.text
    fill(cache.path, ordinary_runner, monkeypatch)
    if damage in ('missing-engine', 'surrogate'):
        assert ingest(cache.path, 'Healthy cached title')['title'] == '已有健康译文'


@pytest.mark.parametrize('field', ['kind', 'key'])
def test_bad_pending_field_does_not_block_first_fill(tmp_path, monkeypatch, ordinary_runner, caplog, field):
    cache = Cache(tmp_path / 'cache.json')
    cache.want(TITLE, 'en', 'title')
    cache.save()
    doc = json.loads(cache.pending_path.read_text(encoding='utf-8'))
    doc['pending'][text_key('Broken pending')] = {'src': 'Broken pending', 'src_lang': 'en', field: []}
    cache.pending_path.write_text(json.dumps(doc), encoding='utf-8')

    fill(cache.path, ordinary_runner, monkeypatch)
    assert any(record.levelname == 'WARNING' and record.name == 'rebang.translate' for record in caplog.records)


@pytest.mark.parametrize('blank', ['', ' \t\n', '　'])
def test_blank_pending_source_does_not_join_healthy_batch(tmp_path, monkeypatch, ordinary_runner, caplog, blank):
    cache = Cache(tmp_path / 'cache.json')
    cache.want(TITLE, 'en', 'title')
    cache.want(blank, 'en', 'title')
    cache.save()

    fill(cache.path, ordinary_runner, monkeypatch)
    assert ordinary_runner.state(request_key(blank, 'en', runner.TARGET)) is None
    assert any(record.levelname == 'WARNING' and record.name == 'rebang.translate' for record in caplog.records)


def test_unreadable_pending_is_preserved_after_translation_is_saved(tmp_path, monkeypatch):
    cache = Cache(tmp_path / 'cache.json')
    cache.want(TITLE, 'en', 'title')
    cache.save()
    before = cache.pending_path.read_bytes()
    inode = cache.pending_path.stat().st_ino
    read_text = type(cache.pending_path).read_text

    def unreadable(path, *args, **kwargs):
        if path == cache.pending_path:
            raise PermissionError('synthetic')
        return read_text(path, *args, **kwargs)

    cache.put(TITLE, 'en', ZH, 'synthetic')
    with monkeypatch.context() as patch:
        patch.setattr(type(cache.pending_path), 'read_text', unreadable)
        with pytest.raises(PermissionError):
            cache.save()
    assert cache.pending_path.read_bytes() == before
    assert cache.pending_path.stat().st_ino == inode
    assert Cache(cache.path).get(TITLE, 'en')['zh'] == ZH
    assert Cache(cache.path).pending == {}


@pytest.mark.parametrize('section', ['entries', 'pending'])
def test_deeply_nested_disk_damage_after_send_does_not_block_completed_translation(
        tmp_path, monkeypatch, ordinary_runner, caplog, section):
    cache = Cache(tmp_path / 'cache.json')
    cache.want(TITLE, 'en', 'title')
    cache.save()

    def damage_during_send():
        path = cache.path if section == 'entries' else cache.pending_path
        path.write_text('{"' + section + '": {"broken": ' + '[' * 2000 + 'null' + ']' * 2000 + '}}',
                        encoding='utf-8')

    fill(cache.path, ordinary_runner, monkeypatch, damage_during_send)
    assert any(record.levelname == 'WARNING' and record.name == 'rebang.translate' for record in caplog.records)
