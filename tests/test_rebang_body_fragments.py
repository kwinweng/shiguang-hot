import json

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import public_item
from rebang.ingest.core import apply_translation
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, news


def article(body, blocks=None):
    return news('bbc-world', 'current', 'fragment', title='合成标题', body=body, blocks=blocks or [])


@pytest.mark.parametrize('body, blocks', [
    ('Officials said "We will act." Investors sold.', []),
    ('Officials spoke (as expected.) Investors sold.', []),
    ('Markets rose.Investors sold.', []),
    ('', [{'type': 'p', 'text': 'Markets rose.'}, {'type': 'p', 'text': 'Investors sold.'}]),
    ('', [{'type': 'ul', 'items': ['Markets rose.', 'Investors sold.']}]),
    ('市场动态：I, agree.', []),
    ('参见https://example.test/a"Markets rose"', []),
    ('Run. Stop. 中文。', []),
])
def test_unproven_sentence_coverage_is_pending_without_original(body, blocks):
    original = body or blocks_text(blocks)
    item = article(original, blocks)
    apply_translation([item], (lambda texts, src: ['市场上涨。'] * len(texts), 'test'))
    public = public_item(item)
    assert public is not None
    assert public['web_body_pending'] is True
    assert not public.get('body') and not public.get('blocks')
    assert not (public.get('translation') or {}).get('body')
    assert not (public.get('translation') or {}).get('blocks')
    assert original not in json.dumps(public, ensure_ascii=False)


@pytest.mark.parametrize('blocks', [
    [{'type': 'hr'}],
    [{'type': 'img', 'src': 'https://example.test/figure.png'}],
    [{'type': 'hr'}, {'type': 'img', 'src': 'https://example.test/figure.png', 'alt': ''}],
])
def test_public_build_does_not_send_structure_without_body_text(blocks, tmp_path, monkeypatch):
    monkeypatch.setattr(builder, '_run_archive', lambda *args: None)
    item = article('', blocks)
    incoming = tmp_path / 'incoming'
    incoming.mkdir()
    (incoming / 'story.json').write_text(json.dumps(envelope([item])))
    out = tmp_path / 'out'
    builder.build(out, incoming, now=NOW, web_dir=None, hot_archive_dir=None)
    data = out / 'data'
    path = json.loads((data / 'id-index.json').read_text())[item['id']]
    detail = next(row for row in json.loads((data / path).read_text())['items'] if row['id'] == item['id'])
    assert detail.get('blocks') == []
    assert not detail.get('web_body_pending')
    assert item['blocks'] == blocks
