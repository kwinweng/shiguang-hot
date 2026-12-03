import json

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import public_item
from rebang.ingest.core import apply_translation
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, news


def article(body, blocks=None):
    return news('bbc-world', 'current', 'fragment', title='合成标题', body=body, blocks=blocks or [])


@pytest.mark.parametrize('body', ['市场动态 Markets rose.', '市场动态。Markets rose.投资者继续观望。'])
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
