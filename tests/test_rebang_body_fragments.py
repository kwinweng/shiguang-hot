import json

import pytest

from rebang.archive import build as build_archive

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import public_item
from rebang.ingest.core import apply_translation
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, news


def article(body, blocks=None):
    return news('bbc-world', 'current', 'fragment', title='合成标题', body=body, blocks=blocks or [])


@pytest.mark.parametrize('body', [
    '市场动态 Markets rose.', '市场动态。Markets rose.投资者继续观望。',
    '市场动态。I agree.', '市场动态 Markets rose.', '市场动态 Markets　rose.',
    '市场动态 Markets rose.', '参见https://example.com/a“Markets rose”',
])
def test_untranslated_inline_prose_has_no_public_entry(body, tmp_path, monkeypatch):
    monkeypatch.setattr(builder, '_run_archive', lambda *args: None)
    incoming = tmp_path / 'incoming'
    incoming.mkdir()
    item = article(body)
    (incoming / 'story.json').write_text(json.dumps(envelope([item])))
    out = tmp_path / 'out'
    builder.build(out, incoming, now=NOW, web_dir=None, hot_archive_dir=None)
    assert item['id'] not in json.loads((out / 'data/id-index.json').read_text())


@pytest.mark.parametrize('mirror', [True, False])
def test_multiline_block_requires_each_translation_in_order(mirror, tmp_path):
    blocks = [{'type': 'p', 'text': 'Markets rose.\nRTX 5090\nInvestors sold.'}]
    body = blocks_text(blocks) if mirror else '独立的中文正文。'
    item = article(body, blocks)
    answers = {'Markets rose.': '市场上涨。', blocks[0]['text']: '市场上涨。'}
    batches = []

    def fake(texts, src):
        batches.append(list(texts))
        return [answers.get(text) for text in texts]

    apply_translation([item], (fake, 'test'), tmp_path)
    assert public_item(item) is None
    assert batches == [['Markets rose.', 'Investors sold.']]

    answers['Investors sold.'] = '投资者抛售。'
    apply_translation([item], (fake, 'test'), tmp_path)
    translation = public_item(item)['translation']
    assert translation['blocks'][0]['text'] == '市场上涨。\nRTX 5090\n投资者抛售。'
    if mirror:
        assert translation['body'] == translation['blocks'][0]['text']
    else:
        assert translation['body'] == body

    new_blocks = [{'type': 'p', 'text': blocks[0]['text'].replace('RTX 5090', 'RTX 4090')}]
    current = {**item, 'blocks': new_blocks, 'body': blocks_text(new_blocks) if mirror else body}
    assert public_item(current) is None


@pytest.mark.parametrize('mirror', [True, False])
def test_single_line_block_requires_each_sentence_and_preserves_model(mirror):
    text = 'The RTX 5090 was tested. Investors sold.'
    blocks = [{'type': 'p', 'text': text}]
    body = text if mirror else '另一份中文正文。'
    answers = {text: '已完成测试。', 'The RTX 5090 was tested.': '已完成测试。'}
    fake = lambda texts, src: [answers.get(line) for line in texts]
    item = article(body, blocks)
    apply_translation([item], (fake, 'test'))
    assert public_item(item) is None
    answers['Investors sold.'] = '投资者抛售。'
    apply_translation([item], (fake, 'test'))
    assert public_item(item) is None
    answers['The RTX 5090 was tested.'] = '已测试 RTX 5090。'
    apply_translation([item], (fake, 'test'))
    assert public_item(item)['translation']['blocks'][0]['text'] == '已测试 RTX 5090。 投资者抛售。'


@pytest.mark.parametrize('cover', [True, False])
def test_localized_images_publish_with_search_without_private_paths(cover, tmp_path, monkeypatch):
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: build_archive(items, out, tmp_path / 'archive'))
    image = tmp_path / 'synthetic.png'
    image.write_bytes(b'fake image')
    local = {'rel': 'synthetic/image.png', 'path': str(image)}
    blocks = [{'type': 'p', 'text': 'Markets rose.\nInvestors sold.'}]
    if not cover:
        blocks.append({'type': 'img', 'src': 'https://example.test/old.png', 'local': local})
    item = article(blocks_text(blocks), blocks)
    if cover:
        item['image_local'] = local
    answers = {'Markets rose.': '市场上涨。', 'Investors sold.': '投资者抛售。'}
    apply_translation([item], (lambda texts, src: [answers.get(t) for t in texts], 'test'))
    assert public_item(item) is not None
    if cover:
        assert public_item({**item, 'image_local': {**local, 'rel': 'synthetic/new.png'}}) is None
    incoming = tmp_path / 'input'
    incoming.mkdir()
    (incoming / 'story.json').write_text(json.dumps(envelope([item])))
    out = tmp_path / 'public'
    builder.build(out, incoming, now=NOW, web_dir=None, hot_archive_dir=None)
    data = out / 'data'
    path = json.loads((data / 'id-index.json').read_text())[item['id']]
    page = json.loads((data / path).read_text())
    detail = next(row for row in page['items'] if row['id'] == item['id'])
    entries = json.loads((data / 'search-index.json').read_text())['entries']
    assert [entry['id'] for entry in entries] == [item['id']]
    if cover:
        assert entries[0]['image']['url'] == detail['image']['url'] == 'media/synthetic/image.png'
    else:
        assert detail['blocks'][1]['src'] == detail['translation']['blocks'][1]['src'] == 'media/synthetic/image.png'
    assert all(str(image) not in path.read_text() for path in data.rglob('*.json'))
