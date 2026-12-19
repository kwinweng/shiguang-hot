"""Red-team synthetic regression tests for item:692 Wave 2 PR-2a (blocks-first export priority)."""
import json
from copy import deepcopy
from importlib import import_module

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import article_blocks_binding, public_item, site_item
from rebang.extract import extract_html
from rebang.ingest.core import apply_translation
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, news, site_items

LEAD = 'The published report describes several synthetic facts about the subject. ' * 12
TABLE_HTML = (
    '<figure class="wp-block-table"><table>'
    '<caption>Synthetic metrics</caption>'
    '<thead><tr><th>Metric</th><th>Value</th></tr></thead>'
    '<tbody><tr><th scope="row">Growth</th><td>12%</td></tr></tbody>'
    '</table></figure>'
)


def _web_article(source_blocks, *, source_id='bbc-world', channel='current', n=1,
                 url='https://www.bbc.com/news/synthetic-pr2a'):
    item = news(
        source_id, channel, n,
        url=url,
        title='English synthetic headline',
        summary='English synthetic summary.',
        body=blocks_text(source_blocks),
        blocks=deepcopy(source_blocks),
        lang='en',
        web_body_source='article',
    )
    return item


def _bound_translation(item, translated_blocks, *, plain_body, title='合成报道标题', summary='合成报道摘要。'):
    binding = article_blocks_binding(item, translated_blocks)
    tr = {
        'title': title,
        'summary': summary,
        'summary_source': item['summary'],
        'body': plain_body,
        'blocks': deepcopy(translated_blocks),
        'engine': 'test',
        'label': '机器翻译',
    }
    if binding is not None:
        tr['blocks_source'] = binding
    return tr


# 1. 自由意译不一致 → 优先保块（_complete_translation 与 _translated_body 同步输出完整 blocks）
def test_redteam_1_free_translation_divergence_preserves_blocks_and_parity(tmp_path):
    url = 'https://www.bbc.com/news/pr2a-free-translation'
    html = (
        f'<article>'
        f'<h2>Background</h2>'
        f'<p>{LEAD}</p>'
        f'<img src="/photo.png" alt="English caption">'
        f'<h3>Key Findings</h3>'
        f'<img src="/chart.png" alt="图表说明">'
        f'<ol><li>First verifiable fact</li><li>Second verifiable fact</li></ol>'
        f'</article>'
    )
    item = news('bbc-world', 'current', 101, url=url,
                title='English headline', summary='English summary.', lang='en')
    item.update(extract_html(html, url), web_body_source='article')

    plain_free = '整篇自由意译版本：该报告总结了核心背景、关键发现及两项已核实的公开事实。'
    mapping = {
        'English headline': '合成报道标题',
        'English summary.': '合成报道摘要。',
        item['body']: plain_free,
        'Background': '事件背景',
        LEAD.strip(): '报告开篇交代了若干可供查证的合成事实。',
        'Key Findings': '核心发现',
        'First verifiable fact': '第一项可核查事实已经公开。',
        'Second verifiable fact': '第二项可核查事实同步发布。',
    }

    assert apply_translation([item], (lambda texts, *_: [mapping[t] for t in texts], 'test'), tmp_path) == 1
    assert 'body' not in item['translation']
    assert item['translation']['blocks_source']
    expected_blocks_body = blocks_text(item['translation']['blocks'])
    assert expected_blocks_body.strip() != plain_free.strip()

    # Blocks-only output (W2b default) publishes full blocks and derives body from blocks.
    original = deepcopy(item)
    site, push = site_item(item), public_item(item)
    assert item == original
    assert site is not None and push is not None

    assert [b['type'] for b in site['blocks']] == ['h', 'p', 'img', 'h', 'img', 'ol']
    assert site['blocks'] == push['translation']['blocks']
    assert site['body'] == push['translation']['body'] == expected_blocks_body
    assert site['translation']['body'] == expected_blocks_body
    assert site['blocks'][0] == {'type': 'h', 'level': 2, 'text': '事件背景'}
    assert site['blocks'][3] == {'type': 'h', 'level': 3, 'text': '核心发现'}
    assert site['blocks'][2] == {'type': 'img', 'src': 'https://www.bbc.com/photo.png'}
    assert 'alt' not in site['blocks'][2]
    assert site['blocks'][4] == {'type': 'img', 'src': 'https://www.bbc.com/chart.png', 'alt': '图表说明'}

    # Even when a legacy divergent plain body is also present, valid bound blocks still take priority.
    with_divergent_plain = deepcopy(item)
    with_divergent_plain['translation']['body'] = plain_free
    site2, push2 = site_item(with_divergent_plain), public_item(with_divergent_plain)
    assert site2 is not None and push2 is not None
    assert site2['body'] == push2['translation']['body'] == expected_blocks_body
    assert site2['blocks'] == push2['translation']['blocks'] == site['blocks']


# 2. pre 代码块场景 → 合法代码跳过送译并保块，含未译英文散文注释则回退整篇不丢稿
def test_redteam_2a_pre_code_block_via_ingest_preserves_blocks_without_translating_pre(tmp_path):
    url = 'https://www.bbc.com/news/pr2a-pre-ingest'
    code = 'const server = createServer((req, res) => res.end("ok"));'
    html = f'<article><p>{LEAD}</p><pre>{code}</pre><p>The service runs locally.</p></article>'
    item = news('bbc-world', 'current', 201, url=url,
                title='English code headline', summary='English code summary.', lang='en')
    item.update(extract_html(html, url), web_body_source='article')

    plain_zh = '完整中文正文介绍了服务部署步骤，并在本地验证通过。'
    mapping = {
        'English code headline': '代码部署报道标题',
        'English code summary.': '代码部署报道摘要。',
        item['body']: plain_zh,
        LEAD.strip(): '正文开头说明了部署背景与合成事实。',
        'The service runs locally.': '该服务可在本地稳定运行。',
    }
    seen_blocks = []

    def fake_translate(texts, lang, kinds=None):
        for text, kind in zip(texts, kinds or [None] * len(texts)):
            if kind == 'web:block':
                seen_blocks.append(text)
        return [mapping[t] for t in texts]

    assert apply_translation([item], (fake_translate, 'test'), tmp_path) == 1
    assert code not in seen_blocks
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert [b['type'] for b in site['blocks']] == ['p', 'pre', 'p']
    assert site['blocks'][1] == {'type': 'pre', 'text': code}
    assert site['blocks'] == push['translation']['blocks']
    assert site['body'] == push['translation']['body'] == blocks_text(site['blocks'])


def test_redteam_2b_pre_block_with_untranslated_english_prose_falls_back_without_holding():
    source_blocks = [
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'pre', 'text': '# This comment explains the full deployment flow in plain English.\nprint("ok")'},
    ]
    item = _web_article(source_blocks, n=202)
    translated_blocks = [
        {'type': 'p', 'text': '正文开头说明了合成事实与部署背景。'},
        {'type': 'pre', 'text': '# This comment explains the full deployment flow in plain English.\nprint("ok")'},
    ]
    plain_zh = '完整中文正文介绍了服务部署流程与验收结论。'
    item.update(translated=True, translation=_bound_translation(item, translated_blocks, plain_body=plain_zh))
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert 'blocks' not in push['translation']
    assert site['body'] == push['translation']['body'] == plain_zh
    assert 'deployment flow' not in json.dumps(site, ensure_ascii=False)
    assert 'deployment flow' not in json.dumps(push['translation'], ensure_ascii=False)


# 3. 纯英文专名标题 / 纯数字列表 → 统一按 public_text 放行保块（纯数字跳过送译）
@pytest.mark.parametrize('variant', ['proper-heading', 'numeric-list'])
def test_redteam_3a_proper_heading_and_numeric_list_via_ingest_preserve_blocks(tmp_path, variant):
    url = f'https://www.bbc.com/news/pr2a-{variant}'
    if variant == 'proper-heading':
        html = f'<article><p>{LEAD}</p><h3>Visual Studio Code</h3><p>Developers adopted the release.</p></article>'
    else:
        html = f'<article><p>{LEAD}</p><ol><li>2026</li><li>100%</li></ol><p>Developers adopted the release.</p></article>'
    item = news('bbc-world', 'current', 301, url=url,
                title='English release headline', summary='English release summary.', lang='en')
    item.update(extract_html(html, url), web_body_source='article')

    plain_zh = '完整中文正文介绍了新版本的发布进展与开发者采用情况。'
    mapping = {
        'English release headline': '版本发布报道标题',
        'English release summary.': '版本发布报道摘要。',
        item['body']: plain_zh,
        LEAD.strip(): '正文开头说明了本次更新的核心背景。',
        'Visual Studio Code': 'Visual Studio Code',
        'Developers adopted the release.': '开发者已开始采用该新版本。',
    }
    seen_blocks = []

    def fake_translate(texts, lang, kinds=None):
        for text, kind in zip(texts, kinds or [None] * len(texts)):
            if kind == 'web:block':
                seen_blocks.append(text)
        return [mapping[t] for t in texts]

    assert apply_translation([item], (fake_translate, 'test'), tmp_path) == 1
    assert '2026' not in seen_blocks and '100%' not in seen_blocks
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    expected_types = ['p', 'h', 'p'] if variant == 'proper-heading' else ['p', 'ol', 'p']
    assert [b['type'] for b in site['blocks']] == expected_types
    assert site['blocks'] == push['translation']['blocks']
    assert site['body'] == push['translation']['body'] == blocks_text(site['blocks'])


def test_redteam_3b_bound_blocks_with_untranslated_english_heading_falls_back_without_holding():
    source_blocks = [
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'h', 'level': 3, 'text': 'How the new policy reshapes global markets'},
        {'type': 'p', 'text': 'Analysts revised their forecasts.'},
    ]
    item = _web_article(source_blocks, n=302)
    translated_blocks = [
        {'type': 'p', 'text': '正文开头介绍了本次政策调整的核心背景。'},
        {'type': 'h', 'level': 3, 'text': 'How the new policy reshapes global markets'},
        {'type': 'p', 'text': '分析人士据此调整了全年预期。'},
    ]
    plain_zh = '完整中文正文阐述了政策调整如何重塑全球市场格局以及分析机构的新预测。'
    item.update(translated=True, translation=_bound_translation(item, translated_blocks, plain_body=plain_zh))
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert 'blocks' not in push['translation']
    assert site['body'] == push['translation']['body'] == plain_zh
    assert 'reshapes global markets' not in json.dumps(site, ensure_ascii=False)
    assert 'reshapes global markets' not in json.dumps(push['translation'], ensure_ascii=False)


# 4. 带 table 场景 → 保持回退整篇
def test_redteam_4_table_block_keeps_plain_body_fallback():
    table_meta = {
        'caption': '合成指标',
        'columns': ['指标', '数值'],
        'rows': [[{'text': '增速', 'header': True}, {'text': '12%', 'header': False}]],
    }
    source_blocks = [
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'pre', 'text': '指标 | 数值\n增速 | 12%', 'table': table_meta},
        {'type': 'p', 'text': 'Additional context follows the table.'},
    ]
    item = _web_article(source_blocks, source_id='net-interest', channel='finance', n=401)
    translated_blocks = [
        {'type': 'p', 'text': '正文开头说明了合成财务事实。'},
        {'type': 'pre', 'text': '指标 | 数值\n增速 | 12%', 'table': table_meta},
        {'type': 'p', 'text': '表后正文补充了适用范围。'},
    ]
    plain_zh = '完整中文财经正文总结了报告中的增速指标与适用说明。'
    assert article_blocks_binding(item, translated_blocks) is None
    tr = _bound_translation(item, translated_blocks, plain_body=plain_zh)
    tr['blocks_source'] = 'forged-binding-hash'
    item.update(translated=True, translation=tr)

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert 'blocks' not in push['translation']
    assert site['body'] == push['translation']['body'] == plain_zh


# 5. 源 body 与源 blocks 文本不一致 → 保持回退整篇（绝不误拼错位图片）
def test_redteam_5_mismatched_source_body_and_blocks_falls_back_to_plain():
    source_blocks = [
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'img', 'src': 'https://www.bbc.com/misaligned.png'},
        {'type': 'p', 'text': 'Closing paragraph of version A.'},
    ]
    item = _web_article(source_blocks, n=501)
    translated_blocks = [
        {'type': 'p', 'text': '版本甲的正文开头说明了合成事实。'},
        {'type': 'img', 'src': 'https://www.bbc.com/misaligned.png'},
        {'type': 'p', 'text': '版本甲的结尾段落总结了结论。'},
    ]
    plain_zh = '版本乙的完整中文正文说明了最新修订后的事实与结论。'
    item.update(translated=True, translation=_bound_translation(item, translated_blocks, plain_body=plain_zh))
    assert item['translation']['blocks_source']

    # Mutate source body so it no longer matches source blocks_text.
    item['body'] = 'The cached source body belongs to version B with different text.'
    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert 'blocks' not in push['translation']
    assert site['body'] == push['translation']['body'] == plain_zh
    assert 'misaligned.png' not in json.dumps(site, ensure_ascii=False)
    assert 'misaligned.png' not in json.dumps(push['translation'], ensure_ascii=False)


# 6. 块译文含未过门禁英文 / 恶意 URL → 门禁零放宽
def test_redteam_6a_untranslated_english_in_blocks_falls_back_to_valid_plain():
    source_blocks = [
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'p', 'text': 'Second paragraph with extra details.'},
    ]
    item = _web_article(source_blocks, n=601)
    translated_blocks = [
        {'type': 'p', 'text': '第一段中文译文介绍了合成背景。'},
        {'type': 'p', 'text': 'This entire second paragraph remained untranslated in English.'},
    ]
    plain_zh = '第一段中文译文介绍了合成背景。\n\n第二段中文译文补充了额外事实。'
    item.update(translated=True, translation=_bound_translation(item, translated_blocks, plain_body=plain_zh))
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert 'blocks' not in push['translation']
    assert site['body'] == push['translation']['body'] == plain_zh
    assert 'remained untranslated' not in json.dumps(site, ensure_ascii=False)
    assert 'remained untranslated' not in json.dumps(push['translation'], ensure_ascii=False)


@pytest.mark.parametrize('bad_plain', [
    '中文导语。\nThis fallback body also stayed in English.',
    '合成报道摘要。',
    '',
])
def test_redteam_6b_both_blocks_and_plain_fail_gate_remain_held(bad_plain):
    source_blocks = [
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'p', 'text': 'Second paragraph with extra details.'},
    ]
    item = _web_article(source_blocks, n=602)
    translated_blocks = [
        {'type': 'p', 'text': '第一段中文译文介绍了合成背景。'},
        {'type': 'p', 'text': 'This block sentence remained untranslated in English.'},
    ]
    item.update(translated=True, translation=_bound_translation(item, translated_blocks, plain_body=bad_plain))
    assert item['translation']['blocks_source']

    assert site_item(item) is None
    assert public_item(item) is None


@pytest.mark.parametrize('bad_url', [
    'javascript:alert(1)',
    'data:image/svg+xml;base64,PHN2Zz4=',
    'vbscript:msgbox(1)',
    'file:///etc/passwd',
])
def test_redteam_6c_malicious_image_url_in_blocks_strictly_blocked(bad_url):
    source_blocks = [
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'img', 'src': bad_url},
        {'type': 'p', 'text': 'Closing paragraph.'},
    ]
    item = _web_article(source_blocks, n=603)
    translated_blocks = [
        {'type': 'p', 'text': '正文开头介绍了合成事实。'},
        {'type': 'img', 'src': bad_url},
        {'type': 'p', 'text': '正文结尾补充了核实结果。'},
    ]
    plain_zh = '完整中文正文说明了合成事实与核实结果。'
    assert article_blocks_binding(item, translated_blocks) is None
    tr = _bound_translation(item, translated_blocks, plain_body=plain_zh)
    tr['blocks_source'] = 'forged-hash'
    item.update(translated=True, translation=tr)

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert 'blocks' not in push['translation']
    assert site['body'] == push['translation']['body'] == plain_zh
    assert bad_url not in json.dumps(site, ensure_ascii=False)
    assert bad_url not in json.dumps(push['translation'], ensure_ascii=False)

    # Without valid plain fallback, malicious blocks alone must be held.
    no_plain = deepcopy(item)
    no_plain['translation']['body'] = ''
    assert site_item(no_plain) is None
    assert public_item(no_plain) is None


# 7. 电报（Telegram）与外文博主回归 → 零变化
def test_redteam_7_telegram_and_blogger_pipelines_unchanged():
    tg_blocks = [
        {'type': 'p', 'text': 'First synthetic Telegram paragraph.'},
        {'type': 'p', 'text': 'Second synthetic Telegram paragraph with extra facts.'},
    ]
    tg_item = dict(
        site_items()[-1],
        id='telegram-channel1:701',
        source_id='telegram-channel1',
        kind='post',
        lang='en',
        title='English TG headline',
        summary='English TG summary.',
        body=blocks_text(tg_blocks),
        blocks=deepcopy(tg_blocks),
        blogger={
            'platform': 'telegram',
            'handle': 'channel1',
            'display_name': 'Synthetic TG',
            'media': [{'type': 'image', 'url': 'https://example.test/tg-photo.jpg'}],
        },
        tg={
            'views': 1234,
            'media': [{'type': 'image', 'url': 'https://example.test/tg-photo.jpg'}],
        },
        translated=True,
        translation={
            'title': '电报合成标题',
            'summary': '电报合成摘要。',
            'body': '电报整篇意译正文：包含两段事实与补充说明。',
            'blocks': [
                {'type': 'p', 'text': '第一段电报合成块译文。'},
                {'type': 'p', 'text': '第二段电报合成块译文含额外事实。'},
            ],
            'engine': 'test',
            'label': '机器翻译',
        },
    )
    # Telegram is not web news: public_item returns untouched, site_item keeps pre-PR-2a plain-first behavior.
    assert public_item(tg_item) == tg_item
    tg_site = site_item(tg_item)
    assert tg_site is not None
    assert tg_site['body'] == '电报整篇意译正文：包含两段事实与补充说明。'
    assert tg_site['blocks'] == []
    assert tg_site['tg']['views'] == 1234
    assert tg_site['blogger']['media'] == [{'type': 'image', 'url': 'https://example.test/tg-photo.jpg'}]

    # Matching Telegram blocks still pass through identically.
    tg_matching = deepcopy(tg_item)
    tg_matching['translation']['body'] = '第一段电报合成块译文。\n第二段电报合成块译文含额外事实。'
    tg_site_match = site_item(tg_matching)
    assert tg_site_match is not None
    assert tg_site_match['blocks'] == tg_matching['translation']['blocks']

    # Foreign X post also retains exact pre-PR-2a plain-first behavior.
    x_item = dict(
        site_items()[-1],
        id='x-simonw:702',
        source_id='x-simonw',
        lang='en',
        title='English X post',
        summary='English X summary.',
        body='First X paragraph.\nSecond X paragraph with extra facts.',
        blocks=[
            {'type': 'p', 'text': 'First X paragraph.'},
            {'type': 'p', 'text': 'Second X paragraph with extra facts.'},
        ],
        translated=True,
        translation={
            'title': '推文合成标题',
            'summary': '推文合成摘要。',
            'body': '推文整篇意译正文，包含完整事实。',
            'blocks': [
                {'type': 'p', 'text': '推文第一段块译文。'},
                {'type': 'p', 'text': '推文第二段块译文。'},
            ],
            'engine': 'test',
            'label': '机器翻译',
        },
    )
    assert public_item(x_item) == x_item
    x_site = site_item(x_item)
    assert x_site is not None
    assert x_site['body'] == '推文整篇意译正文，包含完整事实。'
    assert x_site['blocks'] == []


# 8. Liberty Street BibTeX 尾注与端到端 builder.build() 导出验证
def test_redteam_8_liberty_citation_and_end_to_end_build(tmp_path, monkeypatch):
    # 8a: Liberty Street blocks containing untranslated BibTeX citation footer fall back to stripped plain body.
    citation = (
        'How to cite this post:\n'
        'Jane Doe, “Synthetic Policy Note,” Federal Reserve Bank of New York Liberty Street Economics, '
        'November 15, 2026, https://doi.org/10.59576/lse.20261115\n'
        'BibTeX: View'
    )
    source_blocks = [
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'p', 'text': citation},
    ]
    lse_item = _web_article(source_blocks, source_id='liberty-street-economics', channel='finance', n=801)
    translated_blocks = [
        {'type': 'p', 'text': '纽约联储博客正文介绍了合成政策研究结果。'},
        {'type': 'p', 'text': citation},
    ]
    plain_with_citation = '纽约联储博客整篇中文译文介绍了合成政策研究结果。\n\n' + citation
    lse_item.update(
        translated=True,
        translation=_bound_translation(lse_item, translated_blocks, plain_body=plain_with_citation),
    )
    lse_site = site_item(lse_item)
    assert lse_site is not None
    assert lse_site['blocks'] == []
    assert lse_site['body'] == '纽约联储博客整篇中文译文介绍了合成政策研究结果。'
    assert 'BibTeX' not in json.dumps(lse_site, ensure_ascii=False)

    # 8b: End-to-end site build exports divergent free-translation article with full structured blocks and zero leaks.
    good_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Overview'},
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'img', 'src': 'https://www.bbc.com/figure-802.png', 'alt': 'Untranslated English alt'},
    ]
    good_item = _web_article(good_blocks, n=802)
    good_translated = [
        {'type': 'h', 'level': 2, 'text': '核心概览'},
        {'type': 'p', 'text': '块级意译段落清晰呈现了全部合成事实。'},
        {'type': 'img', 'src': 'https://www.bbc.com/figure-802.png', 'alt': 'Untranslated English alt'},
    ]
    good_item.update(
        translated=True,
        translation=_bound_translation(
            good_item, good_translated, plain_body='整篇不同措辞译文：呈现了全部合成事实与补充背景。'),
    )

    monkeypatch.setattr(import_module('rebang.archive.build'), 'DEFAULT_ARCHIVE_DIR', tmp_path / 'archive')
    inp, out = tmp_path / 'in', tmp_path / 'out'
    inp.mkdir()
    (inp / 'ingest.json').write_text(json.dumps(envelope([good_item]), ensure_ascii=False), encoding='utf-8')
    builder.build(out, inp, now=NOW, web_dir=None, hot_archive_dir=None, brief_archive_dir=None)

    id_index = json.loads((out / 'data/id-index.json').read_text(encoding='utf-8'))
    assert set(id_index) == {good_item['id']}
    page_data = json.loads((out / 'data' / id_index[good_item['id']]).read_text(encoding='utf-8'))
    published = next(row for row in page_data['items'] if row['id'] == good_item['id'])
    assert [b['type'] for b in published['blocks']] == ['h', 'p', 'img']
    assert published['body'] == blocks_text(published['blocks'])
    assert 'alt' not in published['blocks'][2]
    exported_all = '\n'.join(
        p.read_text(encoding='utf-8') for p in (out / 'data').rglob('*.json') if p.is_file()
    )
    exported_non_orig = '\n'.join(
        p.read_text(encoding='utf-8') for p in (out / 'data').rglob('*.json')
        if p.is_file() and not p.is_relative_to(out / 'data' / 'orig')
    )
    assert 'Untranslated English alt' not in exported_all
    assert 'blocks_source' not in exported_all
    assert 'English synthetic headline' not in exported_non_orig
    assert 'orig_ref' in published
    orig_doc = json.loads((out / 'data' / 'orig' / f'{published["orig_ref"]}.json').read_text(encoding='utf-8'))
    assert orig_doc['texts'] == ['Overview', LEAD.strip()]
