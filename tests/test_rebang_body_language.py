import json
from datetime import timedelta
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from rebang.chinese_news import public_item
from rebang.ingest.core import apply_translation, remote_items
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, news


CASES = json.loads((Path(__file__).parent / 'fixtures/rebang/body-language-cases.json').read_text())


def item(name, **fields):
    return news('bbc-world', 'current', name, title='合成标题', **fields)


@pytest.mark.parametrize('case', CASES, ids=[case['name'] for case in CASES])
def test_body_publication_gate(case):
    article = item(case['name'], body=case['body'], blocks=case.get('blocks', []))
    calls = []

    def fake(texts, src):
        calls.extend(texts)
        return [None] * len(texts)

    apply_translation([article], (fake, 'fake'))
    assert (public_item(article) is not None) == case['release']
    if case['release']:
        assert not calls


@pytest.mark.parametrize('title, native', [
    ('Review: 《书名》', False), ('Review: 《书名《卷二》续篇》', False), ('《书名》', True),
])
def test_book_title_through_subscription(tmp_path, title, native):
    payload = f'<rss version="2.0"><channel><title>Test</title><item><title>{escape(title)}</title><guid>synthetic</guid><pubDate>Sun, 15 Nov 2026 10:00:00 GMT</pubDate><link>https://example.test/story</link></item></channel></rss>'
    source = {'id': 'bbc-world', 'name': 'Synthetic', 'type': 'feed', 'url': 'https://example.test/feed'}
    (article,), _ = remote_items([('current', source)], NOW, NOW - timedelta(days=1), fetch=True,
                                 cache=tmp_path, http_get=lambda *_: payload.encode())
    assert article['title'] == title
    assert article['lang'] == ('zh' if native else 'en')
    assert (public_item(article) is not None) == native


@pytest.mark.parametrize('cover_only', [False, True])
def test_changed_image_invalidates_cached_blocks(tmp_path, cover_only):
    def story(url):
        return item('image', body='', image={'url': url} if cover_only else None,
                    blocks=[{'type': 'p', 'text': 'English paragraph.'},
                            {'type': 'img', 'src': 'https://example.test/embedded.png' if cover_only else url,
                             'alt': '合成图注。'}])

    old = story('https://example.test/old.png')
    translations = {'English paragraph.': '合成正文。'}
    apply_translation([old], (lambda texts, src: [translations.get(t) for t in texts], 'fake'), tmp_path)
    old_public = public_item(old)
    assert old_public['translation']['blocks'][1]['src'] == old['blocks'][1]['src']
    new = story('https://example.test/new.png')
    assert public_item({**new, 'translated': True, 'translation': old_public['translation']}) is None
    apply_translation([new], (lambda texts, src: [None] * len(texts), 'fake'), tmp_path)
    assert not (new.get('translation') or {}).get('blocks')
    assert public_item(new) is None


def test_exact_plain_projection_of_blocks_only_translates_prose():
    article = item('mirrored', body='English paragraph.\n\nprint(42)\n\nαβγδεζηθ',
                   blocks=[{'type': 'p', 'text': 'English paragraph.'}, {'type': 'pre', 'text': 'print(42)'},
                           {'type': 'p', 'text': 'αβγδεζηθ'}])
    calls = []

    def fake(texts, src):
        calls.extend(texts)
        return ['合成正文。' if text == 'English paragraph.' else None for text in texts]

    apply_translation([article], (fake, 'fake'))
    assert calls == ['English paragraph.']
    rendered = public_item(article)['translation']
    assert [b['text'] for b in rendered['blocks']] == ['合成正文。', 'print(42)', 'αβγδεζηθ']
    assert rendered['body'] == '合成正文。\n\nprint(42)\n\nαβγδεζηθ'


def test_held_body_absent_from_public_build(tmp_path, monkeypatch):
    monkeypatch.setattr(builder, '_run_archive', lambda *args: None)
    held = item('held', body='This unique English paragraph has not been translated.',
                blocks=[{'type': 'pre', 'text': 'print(42)'}])
    current = item('current', body='')
    apply_translation([held, current], (lambda texts, src: [None] * len(texts), 'fake'))
    inp, out = tmp_path / 'input', tmp_path / 'public'
    inp.mkdir()
    (inp / 'synthetic.json').write_text(json.dumps(envelope([held, current])))
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None)
    index = json.loads((out / 'data/id-index.json').read_text())
    assert set(index) == {current['id']}
    assert all(held['id'] not in path.read_text() and held['body'] not in path.read_text()
               for path in (out / 'data').rglob('*.json'))
