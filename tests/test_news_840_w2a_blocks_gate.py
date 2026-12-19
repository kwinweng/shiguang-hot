"""Red-team and regression tests for item:840 Wave 2a (PR-W2a): unified blocks gate & zero-cost cache rescue."""
import json
from copy import deepcopy

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import (
    _block_texts,
    has_effective_article_blocks,
    orig_text_payload,
    public_item,
    public_text,
    site_item,
)
from rebang.ingest.core import _blocks_texts, _sha, apply_translation
from rebang.translate import Cache, Translator
from tests.rebang_site_testdata import news


def _make_article(source_blocks, *, n=1, source_id='bbc-world', channel='current',
                  url='https://www.bbc.com/news/synthetic-w2a', body=None):
    return news(
        source_id,
        channel,
        n,
        url=url,
        title='English synthetic headline',
        summary='English synthetic summary.',
        body=blocks_text(source_blocks) if body is None else body,
        blocks=deepcopy(source_blocks),
        lang='en',
        web_body_source='article',
    )


def _store_key(item):
    return _sha('\n'.join([item['id'], item['title'], item['summary'], item.get('body') or '']))


# ---------------------------------------------------------------------------
# 1. Negative samples: NEVER leak untranslated English prose
# ---------------------------------------------------------------------------

def test_w2a_negative_49_chinese_plus_1_untranslated_english_sentence_blocked(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': f'Synthetic paragraph number {i} with verifiable facts.'}
        for i in range(49)
    ] + [
        {'type': 'p', 'text': 'This single English sentence remained completely untranslated in the article.'},
    ]
    item = _make_article(source_blocks, n=101)
    plain_zh = '完整中文降级正文汇总了全部五十段已核实事实。'
    mapping = {
        item['title']: '合成长文标题',
        item['summary']: '合成长文摘要。',
        item['body']: plain_zh,
        **{
            f'Synthetic paragraph number {i} with verifiable facts.': f'第{i}段中文正文说明了可供核查的合成事实。'
            for i in range(49)
        },
        'This single English sentence remained completely untranslated in the article.': (
            'This single English sentence remained completely untranslated in the article.'
        ),
    }

    assert apply_translation([item], (lambda texts, *_: [mapping[t] for t in texts], 'test'), tmp_path) == 1
    assert 'blocks' not in item['translation']
    assert 'blocks_source' not in item['translation']
    assert not item['translation'].get('body_pending')

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert 'blocks' not in push['translation']
    assert site['body'] == push['translation']['body'] == plain_zh
    assert 'completely untranslated' not in json.dumps(site, ensure_ascii=False)
    assert 'completely untranslated' not in json.dumps(push['translation'], ensure_ascii=False)


def test_w2a_negative_multiple_english_sentences_mixed_block_blocked(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'Opening paragraph with factual context.'},
        {'type': 'p', 'text': 'First English sentence here. Second English sentence follows immediately.'},
        {'type': 'p', 'text': 'Closing paragraph with final figures.'},
    ]
    item = _make_article(source_blocks, n=102)
    plain_zh = '完整中文降级正文涵盖了背景说明与最终统计数字。'
    mapping = {
        item['title']: '合成混合报道标题',
        item['summary']: '合成混合报道摘要。',
        item['body']: plain_zh,
        'Opening paragraph with factual context.': '首段中文正文介绍了事件背景。',
        'First English sentence here. Second English sentence follows immediately.': (
            '中段导语。First English sentence here. Second English sentence follows immediately.'
        ),
        'Closing paragraph with final figures.': '末段中文正文补充了最终数据。',
    }

    assert apply_translation([item], (lambda texts, *_: [mapping[t] for t in texts], 'test'), tmp_path) == 1
    assert 'blocks' not in item['translation']
    assert 'blocks_source' not in item['translation']

    site, push = site_item(item), public_item(item)
    assert site['blocks'] == []
    assert site['body'] == push['translation']['body'] == plain_zh


def test_w2a_negative_pre_block_with_english_prose_comment_rejected_and_falls_back(tmp_path):
    prose_pre = '# This comment explains the full deployment flow in plain English.\nprint("ok")'
    source_blocks = [
        {'type': 'p', 'text': 'Opening paragraph with deployment overview.'},
        {'type': 'pre', 'text': prose_pre},
        {'type': 'p', 'text': 'Closing paragraph with release notes.'},
    ]
    item = _make_article(source_blocks, n=103)
    plain_zh = '完整中文正文介绍了部署流程与发布说明。'
    seen_blocks = []
    mapping = {
        item['title']: '合成代码注释标题',
        item['summary']: '合成代码注释摘要。',
        item['body']: plain_zh,
        'Opening paragraph with deployment overview.': '开篇中文正文说明了部署概览。',
        'Closing paragraph with release notes.': '结尾中文正文补充了发布说明。',
    }

    def fake(texts, lang, kinds=None):
        for text, kind in zip(texts, kinds or [None] * len(texts)):
            if kind == 'web:block':
                seen_blocks.append(text)
        return [mapping[t] for t in texts]

    assert apply_translation([item], (fake, 'test'), tmp_path) == 1
    assert prose_pre not in seen_blocks
    assert 'blocks' not in item['translation']
    assert 'blocks_source' not in item['translation']

    site, push = site_item(item), public_item(item)
    assert site['blocks'] == []
    assert site['body'] == push['translation']['body'] == plain_zh
    assert 'deployment flow' not in json.dumps(site, ensure_ascii=False)


def test_w2a_negative_cached_bad_blocks_evicted_from_translations_store(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'First paragraph.'},
        {'type': 'p', 'text': 'Second paragraph.'},
    ]
    item = _make_article(source_blocks, n=104)
    plain_zh = '完整中文降级正文写明了全部核查细节。'
    bad_cached_blocks = [
        {'type': 'p', 'text': '第一段中文正文。'},
        {'type': 'p', 'text': 'This cached block stayed completely untranslated in English.'},
    ]
    (tmp_path / 'translations.json').write_text(
        json.dumps({
            _store_key(item): {
                'title': '合成缓存标题',
                'summary': '合成缓存摘要。',
                'summary_source': item['summary'],
                'body': plain_zh,
                'blocks': bad_cached_blocks,
                'blocks_source': 'stale-hash',
                'engine': 'test',
            }
        }),
        encoding='utf-8',
    )
    cache = Cache(tmp_path / 'field-cache.json')
    cache.put('First paragraph.', 'en', '第一段中文正文。', 'test')
    cache.put('Second paragraph.', 'en', 'This cached block stayed completely untranslated in English.', 'test')
    translate = (Translator(engine='cache', cache=cache).translate_detailed, 'cache')

    assert apply_translation([item], translate, tmp_path) == 1
    assert 'blocks' not in item['translation']
    assert 'blocks_source' not in item['translation']
    assert cache.pending == {}

    site, push = site_item(item), public_item(item)
    assert site['blocks'] == []
    assert site['body'] == push['translation']['body'] == plain_zh


# ---------------------------------------------------------------------------
# 2. Positive samples: rescue 73.4% multi-image / headings / proper names / pre
# ---------------------------------------------------------------------------

def test_w2a_positive_android_authority_bullets_and_images_rescued_with_zero_bullet_queue(tmp_path):
    source_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Key Specifications'},
        {'type': 'p', 'text': '•'},
        {'type': 'p', 'text': '·'},
        {'type': 'img', 'src': 'https://example.test/aa-hero.jpg', 'alt': 'Device photo'},
        {'type': 'p', 'text': 'The handset introduces a faster processor and brighter screen.'},
        {'type': 'img', 'src': 'https://example.test/aa-detail.jpg', 'alt': '机身细节图'},
        {'type': 'p', 'text': 'https://example.test/spec-sheet.pdf'},
    ]
    item = _make_article(source_blocks, n=201)
    source_snapshot = deepcopy(item)
    plain_zh = '降级纯文本摘要版正文说明了核心硬件规格。'
    mapping = {
        item['title']: '安卓设备评测标题',
        item['summary']: '安卓设备评测摘要。',
        item['body']: plain_zh,
        'Key Specifications': '核心规格',
        'The handset introduces a faster processor and brighter screen.': '该手机搭载了更快的处理器与更亮的屏幕。',
    }
    seen_blocks = []

    def fake(texts, lang, kinds=None):
        for text, kind in zip(texts, kinds or [None] * len(texts)):
            if kind == 'web:block':
                seen_blocks.append(text)
        return [mapping[t] for t in texts]

    assert apply_translation([item], (fake, 'test'), tmp_path) == 1
    assert seen_blocks == [
        'Key Specifications',
        'The handset introduces a faster processor and brighter screen.',
    ]
    assert item['blocks'] == source_snapshot['blocks']
    assert item['body'] == source_snapshot['body']
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert [b['type'] for b in site['blocks']] == ['h', 'p', 'p', 'img', 'p', 'img', 'p']
    assert site['blocks'][1] == {'type': 'p', 'text': '•'}
    assert site['blocks'][2] == {'type': 'p', 'text': '·'}
    assert site['blocks'][6] == {'type': 'p', 'text': 'https://example.test/spec-sheet.pdf'}
    assert site['blocks'] == push['translation']['blocks']
    assert site['body'] == push['translation']['body'] == blocks_text(site['blocks'])

    orig = orig_text_payload(item, site)
    assert orig is not None
    assert orig['texts'] == list(_block_texts(source_blocks))
    assert len(orig['texts']) == len(list(_block_texts(site['blocks'])))


def test_w2a_positive_mit_news_author_name_and_email_rescued(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'Jordan'},
        {'type': 'p', 'text': 'jordan@mit.edu'},
        {'type': 'p', 'text': 'Researchers demonstrated a compact optical chip in lab tests.'},
    ]
    item = _make_article(source_blocks, n=202)
    mapping = {
        item['title']: '光学芯片研究标题',
        item['summary']: '光学芯片研究摘要。',
        item['body']: '降级正文说明了光学芯片实验结果。',
        'Jordan': 'Jordan',
        'jordan@mit.edu': 'jordan@mit.edu',
        'Researchers demonstrated a compact optical chip in lab tests.': '研究人员在实验室测试中展示了紧凑型光学芯片。',
    }

    assert apply_translation([item], (lambda texts, *_: [mapping[t] for t in texts], 'test'), tmp_path) == 1
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert [b['text'] for b in site['blocks']] == [
        'Jordan',
        'jordan@mit.edu',
        '研究人员在实验室测试中展示了紧凑型光学芯片。',
    ]
    assert site['blocks'] == push['translation']['blocks']


def test_w2a_positive_apple_bbc_cna_proper_names_and_credits_rescued(tmp_path):
    source_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Apple Pencil Pro'},
        {'type': 'img', 'src': 'https://example.test/pencil.jpg'},
        {'type': 'p', 'text': 'via Getty Images'},
        {'type': 'p', 'text': 'JPEG (1.60 MB)'},
        {'type': 'h', 'level': 3, 'text': 'ChatGPT for Marketing'},
        {'type': 'p', 'text': 'Megaspeed International Indonesia'},
        {'type': 'p', 'text': 'The announcement outlined new creative workflows for enterprise teams.'},
    ]
    item = _make_article(source_blocks, n=203)
    mapping = {
        item['title']: '科技新品发布标题',
        item['summary']: '科技新品发布摘要。',
        item['body']: '降级正文介绍了企业创意工作流更新。',
        'Apple Pencil Pro': 'Apple Pencil Pro',
        'via Getty Images': 'via Getty Images',
        'JPEG (1.60 MB)': 'JPEG (1.60 MB)',
        'ChatGPT for Marketing': 'ChatGPT for Marketing',
        'Megaspeed International Indonesia': 'Megaspeed International Indonesia',
        'The announcement outlined new creative workflows for enterprise teams.': '公告阐述了面向企业团队的全新创意工作流。',
    }

    assert apply_translation([item], (lambda texts, *_: [mapping[t] for t in texts], 'test'), tmp_path) == 1
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert [b['type'] for b in site['blocks']] == ['h', 'img', 'p', 'p', 'h', 'p', 'p']
    assert site['blocks'] == push['translation']['blocks']
    assert site['body'] == push['translation']['body'] == blocks_text(site['blocks'])


def test_w2a_positive_openai_blog_pre_js_and_markdown_skipped_and_rescued(tmp_path):
    js_code = 'import OpenAI from "openai";\nconst client = new OpenAI();\nconst server = createServer((req, res) => res.end("ok"));'
    md_code = '# Config\n- model: gpt-5\n- mode: json'
    source_blocks = [
        {'type': 'p', 'text': 'This guide demonstrates calling the new responses interface.'},
        {'type': 'pre', 'text': js_code},
        {'type': 'img', 'src': 'https://example.test/arch.png'},
        {'type': 'pre', 'text': md_code},
        {'type': 'p', 'text': 'All local verification checks passed without errors.'},
    ]
    item = _make_article(source_blocks, n=204)
    mapping = {
        item['title']: '模型接口指南标题',
        item['summary']: '模型接口指南摘要。',
        item['body']: '降级正文介绍了接口调用和本地验证结果。',
        'This guide demonstrates calling the new responses interface.': '本文演示如何调用新版响应接口。',
        'All local verification checks passed without errors.': '所有本地核验检查均已无误通过。',
    }
    seen_blocks = []

    def fake(texts, lang, kinds=None):
        for text, kind in zip(texts, kinds or [None] * len(texts)):
            if kind == 'web:block':
                seen_blocks.append(text)
        return [mapping[t] for t in texts]

    assert apply_translation([item], (fake, 'test'), tmp_path) == 1
    assert js_code not in seen_blocks
    assert md_code not in seen_blocks
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert [b['type'] for b in site['blocks']] == ['p', 'pre', 'img', 'pre', 'p']
    assert site['blocks'][1]['text'] == js_code
    assert site['blocks'][3]['text'] == md_code
    assert site['blocks'] == push['translation']['blocks']

    orig = orig_text_payload(item, site)
    assert orig is not None
    assert orig['texts'] == list(_block_texts(source_blocks))
    assert len(orig['texts']) == len(list(_block_texts(site['blocks'])))


@pytest.mark.parametrize(('heading', 'expected_admitted'), [
    ('The Big Picture', True),
    ('Visual Studio Code', True),
    ('How the new policy reshapes global markets', False),
])
def test_w2a_title_case_heading_boundary_matches_public_text_exact(tmp_path, heading, expected_admitted):
    source_blocks = [
        {'type': 'h', 'level': 2, 'text': heading},
        {'type': 'p', 'text': 'The report analyzes structural shifts across regional markets.'},
    ]
    item = _make_article(source_blocks, n=205)
    plain_zh = '完整中文正文分析了区域市场的结构性变化。'
    mapping = {
        item['title']: '市场分析标题',
        item['summary']: '市场分析摘要。',
        item['body']: plain_zh,
        heading: heading,
        'The report analyzes structural shifts across regional markets.': '报告分析了各区域市场的结构性变化。',
    }

    expected_by_ruler = public_text(f'{heading}\n\n报告分析了各区域市场的结构性变化。')
    assert expected_by_ruler is expected_admitted

    assert apply_translation([item], (lambda texts, *_: [mapping[t] for t in texts], 'test'), tmp_path) == 1
    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    if expected_admitted:
        assert item['translation']['blocks_source']
        assert [b['type'] for b in site['blocks']] == ['h', 'p']
        assert site['blocks'][0]['text'] == heading
    else:
        assert 'blocks' not in item['translation']
        assert 'blocks_source' not in item['translation']
        assert site['blocks'] == []
        assert site['body'] == push['translation']['body'] == plain_zh


# ---------------------------------------------------------------------------
# 3. Zero-new-cost old-cache rescue (0 new pending, no -x-web-repair loop)
# ---------------------------------------------------------------------------

def test_w2a_old_cache_rescues_blocks_with_zero_new_pending(tmp_path):
    js_code = 'const client = new OpenAI();'
    source_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Apple Pencil Pro'},
        {'type': 'p', 'text': '•'},
        {'type': 'p', 'text': 'Jordan'},
        {'type': 'img', 'src': 'https://example.test/old-cache.jpg'},
        {'type': 'p', 'text': 'via Getty Images'},
        {'type': 'p', 'text': 'JPEG (1.60 MB)'},
        {'type': 'h', 'level': 3, 'text': 'ChatGPT for Marketing'},
        {'type': 'p', 'text': 'Megaspeed International Indonesia'},
        {'type': 'pre', 'text': js_code},
        {'type': 'p', 'text': 'The company published full technical details in its quarterly update.'},
    ]
    item = _make_article(source_blocks, n=301)
    plain_zh = '此前仅存纯文本的旧缓存正文介绍了季度技术更新。'

    # Simulate legacy translations.json where blocks were previously dropped by strict chinese_text.
    (tmp_path / 'translations.json').write_text(
        json.dumps({
            _store_key(item): {
                'title': '旧缓存标题',
                'summary': '旧缓存摘要。',
                'summary_source': item['summary'],
                'body': plain_zh,
                'engine': 'legacy-cache',
            }
        }),
        encoding='utf-8',
    )

    # Pre-existing field cache holds block translations (note '•' and pre code are absent from cache).
    cache = Cache(tmp_path / 'field-cache.json')
    for src, zh in [
        ('Apple Pencil Pro', 'Apple Pencil Pro'),
        ('Jordan', 'Jordan'),
        ('via Getty Images', 'via Getty Images'),
        ('JPEG (1.60 MB)', 'JPEG (1.60 MB)'),
        ('ChatGPT for Marketing', 'ChatGPT for Marketing'),
        ('Megaspeed International Indonesia', 'Megaspeed International Indonesia'),
        ('The company published full technical details in its quarterly update.', '该公司在季度更新中公布了完整技术细节。'),
    ]:
        cache.put(src, 'en', zh, 'legacy-cache')
    cache.save()

    translator = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    first = deepcopy(item)
    assert apply_translation([first], (translator.translate_detailed, 'cache', translator.save), tmp_path) == 1
    assert first['translation']['blocks_source']
    assert translator.cache.pending == {}

    site, push = site_item(first), public_item(first)
    assert site is not None and push is not None
    assert [b['type'] for b in site['blocks']] == ['h', 'p', 'p', 'img', 'p', 'p', 'h', 'p', 'pre', 'p']
    assert site['blocks'] == push['translation']['blocks']
    assert site['body'] == push['translation']['body'] == blocks_text(site['blocks'])

    orig = orig_text_payload(first, site)
    assert orig is not None
    assert orig['texts'] == list(_block_texts(source_blocks))

    # Second run reuses rescued blocks from translations.json with zero new pending.
    translator2 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    second = deepcopy(item)
    assert apply_translation([second], (translator2.translate_detailed, 'cache', translator2.save), tmp_path) == 1
    assert second['translation']['blocks'] == first['translation']['blocks']
    assert second['translation']['blocks_source'] == first['translation']['blocks_source']
    assert translator2.cache.pending == {}


def test_w2a_translate_cache_still_repairs_bad_web_title_and_summary(tmp_path):
    cache = Cache(tmp_path / 'field-cache.json')
    cache.put('English headline', 'en', 'English headline', 'test')
    cache.put('Apple Pencil Pro', 'en', 'Apple Pencil Pro', 'test')
    cache.save()

    translator = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    # web:block reuses cached proper noun without enqueuing -x-web-repair
    assert translator.translate_detailed(['Apple Pencil Pro'], 'en', ['web:block']) == (['Apple Pencil Pro'], 'test')
    assert translator.cache.pending == {}
    # web:title still enforces chinese_text and queues one -x-web-repair
    assert translator.translate_detailed(['English headline'], 'en', ['web:title']) is None
    assert [(p['src'], p['src_lang'], p['kind']) for p in translator.cache.pending.values()] == [
        ('English headline', 'en-x-web-repair', 'title'),
    ]


# ---------------------------------------------------------------------------
# 4. Effective blocks definition & clean fallback (W2-4(a)(c))
# ---------------------------------------------------------------------------

def test_w2a_table_blocks_skip_block_translation_and_fallback_cleanly_to_body(tmp_path):
    table_meta = {
        'caption': 'Synthetic metrics',
        'columns': ['Metric', 'Value'],
        'rows': [[{'text': 'Growth', 'header': True}, {'text': '12%', 'header': False}]],
    }
    source_blocks = [
        {'type': 'p', 'text': 'Opening financial analysis paragraph.'},
        {'type': 'pre', 'text': 'Metric | Value\nGrowth | 12%', 'table': table_meta},
        {'type': 'p', 'text': 'Closing financial context paragraph.'},
    ]
    item = _make_article(source_blocks, source_id='net-interest', channel='finance', n=401)
    assert has_effective_article_blocks(item) is False

    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['title'], 'en', '财经表格标题', 'test')
    cache.put(item['summary'], 'en', '财经表格摘要。', 'test')
    cache.put(item['body'], 'en', '完整中文财经正文总结了增速指标与背景说明。', 'test')
    cache.save()

    translator = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([item], (translator.translate_detailed, 'cache', translator.save), tmp_path) == 1
    assert translator.cache.pending == {}
    assert 'blocks' not in item['translation']
    assert 'blocks_source' not in item['translation']
    assert not item['translation'].get('body_pending')

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert site['body'] == push['translation']['body'] == '完整中文财经正文总结了增速指标与背景说明。'


def test_w2a_blocks_failing_public_text_fallback_to_body_without_pending_stall(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'First English paragraph.'},
        {'type': 'p', 'text': 'Second English paragraph remained untranslated.'},
    ]
    item = _make_article(source_blocks, n=402)
    assert has_effective_article_blocks(item) is True

    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['title'], 'en', '降级测试标题', 'test')
    cache.put(item['summary'], 'en', '降级测试摘要。', 'test')
    cache.put('First English paragraph.', 'en', '第一段中文正文。', 'test')
    cache.put('Second English paragraph remained untranslated.', 'en', 'Second English paragraph remained untranslated.', 'test')
    cache.save()

    # Run 1: blocks fail public_text; web:article-body is still queued cleanly (PR-W2a keeps body queue).
    run1 = deepcopy(item)
    tr1 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    apply_translation([run1], (tr1.translate_detailed, 'cache', tr1.save), tmp_path)
    assert [(p['src'], p['src_lang'], p['kind']) for p in tr1.cache.pending.values()] == [
        (item['body'], 'en', 'body'),
    ]
    assert run1['translation']['body_pending'] is True

    # Once web:article-body arrives, run 2 publishes cleanly via body with 0 new pending.
    cache2 = Cache(tmp_path / 'field-cache.json')
    cache2.put(item['body'], 'en', '完整中文降级正文涵盖了第一段与第二段的全部要点。', 'test')
    cache2.save()

    run2 = deepcopy(item)
    tr2 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run2], (tr2.translate_detailed, 'cache', tr2.save), tmp_path) == 1
    assert tr2.cache.pending == {}
    assert not run2['translation'].get('body_pending')
    assert 'blocks' not in run2['translation']
    assert 'blocks_source' not in run2['translation']

    site, push = site_item(run2), public_item(run2)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert site['body'] == push['translation']['body'] == '完整中文降级正文涵盖了第一段与第二段的全部要点。'


def test_w2a_pure_chinese_bullet_url_and_pre_skipped_while_english_block_translates(tmp_path):
    code = 'const server = createServer((req, res) => res.end("ok"));'
    source_blocks = [
        {'type': 'p', 'text': '这是一段原生中文说明。'},
        {'type': 'p', 'text': '•'},
        {'type': 'p', 'text': 'https://example.test/docs/api'},
        {'type': 'pre', 'text': code},
        {'type': 'p', 'text': 'The benchmark completed within two seconds.'},
    ]
    item = _make_article(source_blocks, n=403)
    assert _blocks_texts(source_blocks) == ([(4, 'text')], ['The benchmark completed within two seconds.'])

    seen_blocks = []

    def fake(texts, lang, kinds=None):
        for text, kind in zip(texts, kinds or [None] * len(texts)):
            if kind == 'web:block':
                seen_blocks.append(text)
        mapping = {
            item['title']: '代码说明标题',
            item['summary']: '代码说明摘要。',
            item['body']: '降级纯文本说明。',
            'The benchmark completed within two seconds.': '基准测试在两秒内顺利完成。',
        }
        return [mapping[t] for t in texts]

    assert apply_translation([item], (fake, 'test'), tmp_path) == 1
    assert seen_blocks == ['The benchmark completed within two seconds.']
    assert item['translation']['blocks_source']

    site, push = site_item(item), public_item(item)
    assert site is not None and push is not None
    assert [b['type'] for b in site['blocks']] == ['p', 'p', 'p', 'pre', 'p']
    assert site['blocks'][0]['text'] == '这是一段原生中文说明。'
    assert site['blocks'][1]['text'] == '•'
    assert site['blocks'][2]['text'] == 'https://example.test/docs/api'
    assert site['blocks'][3]['text'] == code
    assert site['blocks'][4]['text'] == '基准测试在两秒内顺利完成。'
    assert site['blocks'] == push['translation']['blocks']
    orig = orig_text_payload(item, site)
    assert orig is not None
    assert orig['texts'] == list(_block_texts(source_blocks))
