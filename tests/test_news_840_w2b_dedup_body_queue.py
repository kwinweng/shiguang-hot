"""Red-team and regression tests for item:840 Wave 2b (PR-W2b): stop body+blocks double queueing with single fallback."""
import json
from copy import deepcopy

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import (
    _block_texts,
    _orig_text_block_shape,
    article_blocks_binding,
    has_effective_article_blocks,
    orig_text_payload,
    public_item,
    site_item,
)
from rebang.ingest.core import _blocks_texts, _sha, apply_translation
from rebang.translate import Cache, Translator
from tests.rebang_site_testdata import news


def _make_article(source_blocks, *, n=1, source_id='bbc-world', channel='current',
                  url='https://www.bbc.com/news/synthetic-w2b', body=None):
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
# 1. Core dedup: valid blocks article queues ONLY web:block, ZERO web:article-body
# ---------------------------------------------------------------------------

def test_w2b_effective_blocks_article_queues_only_blocks_zero_article_body_spy(tmp_path):
    code = 'const server = createServer((req, res) => res.end("ok"));'
    source_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Background Overview'},
        {'type': 'p', 'text': '•'},
        {'type': 'p', 'text': 'Researchers published an updated evaluation of open models.'},
        {'type': 'img', 'src': 'https://example.test/chart.png', 'alt': 'Benchmark chart'},
        {'type': 'pre', 'text': code},
        {'type': 'ol', 'items': ['First verified metric', 'Second verified metric']},
    ]
    item = _make_article(source_blocks, n=101)
    assert has_effective_article_blocks(item) is True

    mapping = {
        item['title']: '模型评测更新标题',
        item['summary']: '模型评测更新摘要。',
        'Background Overview': '背景概览',
        'Researchers published an updated evaluation of open models.': '研究人员发布了开放模型的最新评测结果。',
        'First verified metric': '第一项已核验指标',
        'Second verified metric': '第二项已核验指标',
    }
    seen_kinds = []

    def spy_translate(texts, lang, kinds=None):
        assert lang == 'en'
        seen_kinds.extend(kinds or [])
        for text, kind in zip(texts, kinds or [None] * len(texts)):
            assert kind != 'web:article-body', f'Must not queue web:article-body for effective blocks: {text[:40]}'
        return [mapping[t] for t in texts]

    assert apply_translation([item], (spy_translate, 'test'), tmp_path) == 1
    assert 'web:article-body' not in seen_kinds
    assert seen_kinds.count('web:block') == 4
    assert 'body' not in item['translation']
    assert item['translation']['blocks_source']
    assert not item['translation'].get('body_pending')


def test_w2b_effective_blocks_cache_pending_has_only_block_zero_body(tmp_path):
    source_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Key Findings'},
        {'type': 'p', 'text': 'First synthetic English paragraph with details.'},
        {'type': 'img', 'src': 'https://example.test/photo.jpg'},
        {'type': 'p', 'text': 'Second synthetic English paragraph with results.'},
    ]
    item = _make_article(source_blocks, n=102)

    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['title'], 'en', '合成研究标题', 'test')
    cache.put(item['summary'], 'en', '合成研究摘要。', 'test')
    cache.save()

    tr = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([item], (tr.translate_detailed, 'cache', tr.save), tmp_path) == 1

    pending = {(p['src'], p['src_lang'], p['kind']) for p in tr.cache.pending.values()}
    assert pending == {
        ('Key Findings', 'en', 'block'),
        ('First synthetic English paragraph with details.', 'en', 'block'),
        ('Second synthetic English paragraph with results.', 'en', 'block'),
    }
    assert all(kind == 'block' for _, _, kind in pending)
    assert item['translation']['body_pending'] is True
    assert 'body' not in item['translation']
    assert 'blocks' not in item['translation']


def test_w2b_partial_block_cache_hit_does_not_trigger_premature_body_fallback(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'First paragraph already cached.'},
        {'type': 'p', 'text': 'Second paragraph still waiting in queue.'},
        {'type': 'p', 'text': 'Third paragraph still waiting in queue.'},
    ]
    item = _make_article(source_blocks, n=103)

    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['title'], 'en', '分批命中标题', 'test')
    cache.put(item['summary'], 'en', '分批命中摘要。', 'test')
    cache.put('First paragraph already cached.', 'en', '第一段已命中中文缓存。', 'test')
    cache.save()

    run1 = deepcopy(item)
    tr1 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run1], (tr1.translate_detailed, 'cache', tr1.save), tmp_path) == 1
    pending = {(p['src'], p['kind']) for p in tr1.cache.pending.values()}
    assert pending == {
        ('Second paragraph still waiting in queue.', 'block'),
        ('Third paragraph still waiting in queue.', 'block'),
    }
    assert run1['translation']['body_pending'] is True
    store = json.loads((tmp_path / 'translations.json').read_text(encoding='utf-8'))
    assert not store[_store_key(item)].get('blocks_fallback')

    # Once remaining blocks arrive, run 2 publishes blocks without ever queuing body.
    cache2 = Cache(tmp_path / 'field-cache.json')
    cache2.put('Second paragraph still waiting in queue.', 'en', '第二段中文译文到位。', 'test')
    cache2.put('Third paragraph still waiting in queue.', 'en', '第三段中文译文到位。', 'test')
    cache2.save()

    run2 = deepcopy(item)
    tr2 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run2], (tr2.translate_detailed, 'cache', tr2.save), tmp_path) == 1
    assert tr2.cache.pending == {}
    assert not run2['translation'].get('body_pending')
    assert 'body' not in run2['translation']
    assert run2['translation']['blocks_source']


# ---------------------------------------------------------------------------
# 2. Pure blocks-only hit E2E (W2-4 mandatory): no body_pending, 0 requeue,
#    public_item / site_item derive body from blocks, orig_text_payload 1:1 texts
# ---------------------------------------------------------------------------

def test_w2b_blocks_only_hit_e2e_public_item_and_orig_text_payload_parity(tmp_path):
    code = 'python3 -m pytest -q'
    source_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Architecture Summary'},
        {'type': 'p', 'text': 'The pipeline separates extraction from translation scheduling.'},
        {'type': 'img', 'src': 'https://example.test/diagram.png', 'alt': '架构流程图'},
        {'type': 'pre', 'text': code},
        {'type': 'ul', 'items': ['Lower translation token spend', 'Preserve headings and images']},
    ]
    item = _make_article(source_blocks, n=201)

    translated_blocks = [
        {'type': 'h', 'level': 2, 'text': '架构概览'},
        {'type': 'p', 'text': '该流水线将正文抽取与翻译调度解耦处理。'},
        {'type': 'img', 'src': 'https://example.test/diagram.png', 'alt': '架构流程图'},
        {'type': 'pre', 'text': code},
        {'type': 'ul', 'items': ['降低翻译词元开销', '保留小标题与正文配图']},
    ]
    binding = article_blocks_binding(item, translated_blocks)
    assert binding

    # Seed translations.json with ONLY blocks (no 'body' key).
    (tmp_path / 'translations.json').write_text(
        json.dumps({
            _store_key(item): {
                'title': '流水线调度改造标题',
                'summary': '流水线调度改造摘要。',
                'summary_source': item['summary'],
                'blocks': translated_blocks,
                'blocks_source': binding,
                'engine': 'test',
            }
        }),
        encoding='utf-8',
    )

    # Re-run must NOT call translator at all and must NOT set body_pending.
    def fail_if_called(*_args, **_kwargs):
        pytest.fail('Pure blocks hit must never invoke translator or requeue web:article-body')

    run1 = deepcopy(item)
    assert apply_translation([run1], (fail_if_called, 'test'), tmp_path) == 1
    trans = run1['translation']
    assert 'body' not in trans
    assert not trans.get('body_pending')
    assert trans['blocks'] == translated_blocks
    assert trans['blocks_source'] == binding

    # Also verify with real cache Translator: 0 pending items on rerun.
    tr_cache = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    run2 = deepcopy(item)
    assert apply_translation([run2], (tr_cache.translate_detailed, 'cache', tr_cache.save), tmp_path) == 1
    assert tr_cache.cache.pending == {}
    assert not run2['translation'].get('body_pending')

    # public_item and site_item both derive non-empty Chinese body directly from blocks.
    expected_body = blocks_text(translated_blocks)
    site = site_item(run2)
    push = public_item(run2)
    assert site is not None and push is not None
    assert site['body'] == expected_body
    assert site['translation']['body'] == expected_body
    assert push['translation']['body'] == expected_body
    assert [b['type'] for b in site['blocks']] == ['h', 'p', 'img', 'pre', 'ul']
    assert site['blocks'] == push['translation']['blocks']
    assert not site.get('web_body_pending')
    assert not push.get('web_body_pending')

    # orig_text_payload must take the texts branch with strict 1:1 shape parity.
    orig = orig_text_payload(run2, site)
    assert orig is not None
    assert 'texts' in orig and 'body' not in orig
    src_texts = list(_block_texts(source_blocks))
    pub_texts = list(_block_texts(site['blocks']))
    assert orig['texts'] == src_texts
    assert len(orig['texts']) == len(pub_texts) == 5
    assert _orig_text_block_shape(source_blocks) == _orig_text_block_shape(site['blocks'])


# ---------------------------------------------------------------------------
# 3. Table article: has_effective_article_blocks is False -> queues web:article-body
# ---------------------------------------------------------------------------

def test_w2b_table_article_queues_article_body_without_pending_loop(tmp_path):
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
    item = _make_article(source_blocks, source_id='net-interest', channel='finance', n=301)
    assert has_effective_article_blocks(item) is False

    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['title'], 'en', '表格文章标题', 'test')
    cache.put(item['summary'], 'en', '表格文章摘要。', 'test')
    cache.save()

    # Run 1: queues web:article-body only (0 block entries).
    run1 = deepcopy(item)
    tr1 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run1], (tr1.translate_detailed, 'cache', tr1.save), tmp_path) == 1
    assert [(p['src'], p['src_lang'], p['kind']) for p in tr1.cache.pending.values()] == [
        (item['body'], 'en', 'body'),
    ]
    assert run1['translation']['body_pending'] is True

    # Run 2: body arrives -> clears body_pending, 0 pending.
    cache2 = Cache(tmp_path / 'field-cache.json')
    cache2.put(item['body'], 'en', '完整中文财经正文总结了增速指标与背景说明。', 'test')
    cache2.save()

    run2 = deepcopy(item)
    tr2 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run2], (tr2.translate_detailed, 'cache', tr2.save), tmp_path) == 1
    assert tr2.cache.pending == {}
    assert not run2['translation'].get('body_pending')
    assert 'blocks' not in run2['translation']

    site, push = site_item(run2), public_item(run2)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert site['body'] == push['translation']['body'] == '完整中文财经正文总结了增速指标与背景说明。'

    # Run 3: no repeated translator calls, no body_pending loop.
    run3 = deepcopy(item)
    assert apply_translation(
        [run3],
        (lambda *_: pytest.fail('Table article must not requeue once body is cached'), 'test'),
        tmp_path,
    ) == 1
    assert not run3['translation'].get('body_pending')


# ---------------------------------------------------------------------------
# 4. Single fallback: all blocks returned but fail public_text -> discard blocks,
#    queue web:article-body once, clear body_pending on arrival, 0 calls next run
# ---------------------------------------------------------------------------

def test_w2b_blocks_fail_public_text_single_fallback_and_zero_repeat_calls(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'First English paragraph about markets.'},
        {'type': 'p', 'text': 'Second English paragraph remained completely untranslated.'},
    ]
    item = _make_article(source_blocks, n=401)
    assert has_effective_article_blocks(item) is True

    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['title'], 'en', '单次回退标题', 'test')
    cache.put(item['summary'], 'en', '单次回退摘要。', 'test')
    cache.put('First English paragraph about markets.', 'en', '第一段中文市场分析。', 'test')
    cache.put(
        'Second English paragraph remained completely untranslated.',
        'en',
        'Second English paragraph remained completely untranslated.',
        'test',
    )
    cache.save()

    # Run 1: all blocks returned but fail public_text -> discard blocks, queue 1 web:article-body.
    run1 = deepcopy(item)
    tr1 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run1], (tr1.translate_detailed, 'cache', tr1.save), tmp_path) == 1
    assert [(p['src'], p['src_lang'], p['kind']) for p in tr1.cache.pending.values()] == [
        (item['body'], 'en', 'body'),
    ]
    assert run1['translation']['body_pending'] is True
    assert 'blocks' not in run1['translation']
    assert 'blocks_source' not in run1['translation']

    # Run 2 (before body arrives): stays on body fallback without retrying blocks.
    seen_kinds_run2 = []

    def spy_wait(texts, lang, kinds=None):
        seen_kinds_run2.extend(kinds or [])
        return None

    run2 = deepcopy(item)
    assert apply_translation([run2], (spy_wait, 'cache'), tmp_path) == 1
    assert set(seen_kinds_run2) == {'web:article-body'}
    assert 'web:block' not in seen_kinds_run2
    assert run2['translation']['body_pending'] is True

    # Run 3: web:article-body arrives -> populates body, clears body_pending, 0 pending.
    cache3 = Cache(tmp_path / 'field-cache.json')
    cache3.put(item['body'], 'en', '完整中文降级正文涵盖了第一段与第二段的全部市场分析要点。', 'test')
    cache3.save()

    run3 = deepcopy(item)
    tr3 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run3], (tr3.translate_detailed, 'cache', tr3.save), tmp_path) == 1
    assert tr3.cache.pending == {}
    assert not run3['translation'].get('body_pending')
    assert 'blocks' not in run3['translation']
    assert 'blocks_source' not in run3['translation']
    assert run3['translation']['body'] == '完整中文降级正文涵盖了第一段与第二段的全部市场分析要点。'

    site, push = site_item(run3), public_item(run3)
    assert site is not None and push is not None
    assert site['blocks'] == []
    assert site['body'] == push['translation']['body'] == '完整中文降级正文涵盖了第一段与第二段的全部市场分析要点。'

    # Run 4: 0 repeated translator calls and 0 pending!
    run4 = deepcopy(item)
    assert apply_translation(
        [run4],
        (lambda *_: pytest.fail('Fallback article must have zero translator calls once body is cached'), 'test'),
        tmp_path,
    ) == 1
    assert not run4['translation'].get('body_pending')
    assert 'blocks' not in run4['translation']


def test_w2b_zero_translatable_blocks_with_english_prose_pre_falls_back_cleanly(tmp_path):
    """Red-team edge case: _blocks_texts returns [] (only punctuation + pre prose) -> must NOT stall forever."""
    prose_pre = '# This comment explains the full deployment flow in plain English.\nprint("ok")'
    source_blocks = [
        {'type': 'p', 'text': '•'},
        {'type': 'pre', 'text': prose_pre},
        {'type': 'img', 'src': 'https://example.test/only-img.png'},
    ]
    item = _make_article(source_blocks, n=402)
    assert has_effective_article_blocks(item) is True
    assert _blocks_texts(source_blocks) == ([], [])

    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['title'], 'en', '代码块回退标题', 'test')
    cache.put(item['summary'], 'en', '代码块回退摘要。', 'test')
    cache.save()

    # Run 1: immediately falls back to web:article-body instead of stalling forever.
    run1 = deepcopy(item)
    tr1 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run1], (tr1.translate_detailed, 'cache', tr1.save), tmp_path) == 1
    assert [(p['src'], p['src_lang'], p['kind']) for p in tr1.cache.pending.values()] == [
        (item['body'], 'en', 'body'),
    ]
    assert run1['translation']['body_pending'] is True

    # Run 2: body arrives -> clears body_pending, publishes cleanly, next run 0 calls.
    cache2 = Cache(tmp_path / 'field-cache.json')
    cache2.put(item['body'], 'en', '完整中文降级正文说明了代码注释中的部署流程与核验结果。', 'test')
    cache2.save()

    run2 = deepcopy(item)
    tr2 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run2], (tr2.translate_detailed, 'cache', tr2.save), tmp_path) == 1
    assert tr2.cache.pending == {}
    assert not run2['translation'].get('body_pending')

    site, push = site_item(run2), public_item(run2)
    assert site is not None and push is not None
    assert site['body'] == push['translation']['body'] == '完整中文降级正文说明了代码注释中的部署流程与核验结果。'

    run3 = deepcopy(item)
    assert apply_translation(
        [run3],
        (lambda *_: pytest.fail('Must not call translator after fallback body arrived'), 'test'),
        tmp_path,
    ) == 1


def test_w2b_blocks_echoing_summary_rejected_by_usable_check_and_falls_back(tmp_path):
    """Red-team: blocks pass public_text individually but merely echo title/summary -> must fallback, not drop silently."""
    source_blocks = [
        {'type': 'p', 'text': 'Detailed technical paragraph one.'},
        {'type': 'p', 'text': 'Detailed technical paragraph two.'},
    ]
    item = _make_article(source_blocks, n=403)

    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['title'], 'en', '合成回显测试标题', 'test')
    cache.put(item['summary'], 'en', '合成回显测试摘要。', 'test')
    cache.put('Detailed technical paragraph one.', 'en', '合成回显测试标题', 'test')
    cache.put('Detailed technical paragraph two.', 'en', '合成回显测试摘要。', 'test')
    cache.save()

    run1 = deepcopy(item)
    tr1 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run1], (tr1.translate_detailed, 'cache', tr1.save), tmp_path) == 1
    assert [(p['src'], p['src_lang'], p['kind']) for p in tr1.cache.pending.values()] == [
        (item['body'], 'en', 'body'),
    ]
    assert 'blocks' not in run1['translation']
    assert run1['translation']['body_pending'] is True

    cache2 = Cache(tmp_path / 'field-cache.json')
    cache2.put(item['body'], 'en', '完整中文技术正文补充了两段详尽的实现细节与基准结果。', 'test')
    cache2.save()

    run2 = deepcopy(item)
    tr2 = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([run2], (tr2.translate_detailed, 'cache', tr2.save), tmp_path) == 1
    assert tr2.cache.pending == {}
    assert not run2['translation'].get('body_pending')
    assert public_item(run2)['translation']['body'] == '完整中文技术正文补充了两段详尽的实现细节与基准结果。'


def test_w2b_fallback_rejects_unpublishable_leaking_body_and_recovers_on_fix(tmp_path):
    """Red-team: if fallback body still leaks an English sentence, never poison translations.json permanently."""
    source_blocks = [
        {'type': 'p', 'text': 'Detailed policy paragraph about trade.'},
    ]
    item = _make_article(source_blocks, n=404)

    bad_map = {
        item['title']: '贸易政策标题',
        item['summary']: '贸易政策摘要。',
        item['body']: '第一段中文。This English sentence leaked completely untranslated.',
    }
    run1 = deepcopy(item)
    assert apply_translation([run1], (lambda texts, *_: [bad_map[t] for t in texts], 'test'), tmp_path) == 1
    assert run1['translation']['body_pending'] is True
    assert 'body' not in run1['translation']
    assert site_item(run1) is None and public_item(run1) is None

    good_map = {
        **bad_map,
        item['body']: '这篇完整中文贸易政策正文系统分析了关税调整与供应链转移。',
    }
    run2 = deepcopy(item)
    assert apply_translation([run2], (lambda texts, *_: [good_map[t] for t in texts], 'test'), tmp_path) == 1
    assert not run2['translation'].get('body_pending')
    site, push = site_item(run2), public_item(run2)
    assert site is not None and push is not None
    assert site['body'] == push['translation']['body'] == good_map[item['body']]


# ---------------------------------------------------------------------------
# 5. Legacy cache backward compatibility (ZERO historical re-translation cost)
# ---------------------------------------------------------------------------

def test_w2b_legacy_cache_body_and_blocks_hit_zero_calls_zero_pending(tmp_path):
    source_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Legacy Heading'},
        {'type': 'p', 'text': 'Legacy English paragraph with cached body and blocks.'},
    ]
    item = _make_article(source_blocks, n=501)
    translated_blocks = [
        {'type': 'h', 'level': 2, 'text': '历史小标题'},
        {'type': 'p', 'text': '历史缓存段落包含完整的中文正文与块译文。'},
    ]
    binding = article_blocks_binding(item, translated_blocks)
    (tmp_path / 'translations.json').write_text(
        json.dumps({
            _store_key(item): {
                'title': '历史缓存标题',
                'summary': '历史缓存摘要。',
                'summary_source': item['summary'],
                'body': '历史缓存整篇中文正文。',
                'blocks': translated_blocks,
                'blocks_source': binding,
                'engine': 'legacy',
            }
        }),
        encoding='utf-8',
    )

    tr = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    run1 = deepcopy(item)
    assert apply_translation([run1], (tr.translate_detailed, 'cache', tr.save), tmp_path) == 1
    assert tr.cache.pending == {}
    assert not run1['translation'].get('body_pending')

    run2 = deepcopy(item)
    assert apply_translation(
        [run2],
        (lambda *_: pytest.fail('Legacy body+blocks cache hit must make 0 translator calls'), 'test'),
        tmp_path,
    ) == 1
    site, push = site_item(run2), public_item(run2)
    assert site is not None and push is not None
    assert site['blocks'] == push['translation']['blocks'] == translated_blocks


def test_w2b_legacy_cache_body_only_without_cached_blocks_queues_zero_new_pending(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'Legacy article paragraph one not present in field cache.'},
        {'type': 'p', 'text': 'Legacy article paragraph two not present in field cache.'},
    ]
    item = _make_article(source_blocks, n=502)
    legacy_body = '历史缓存仅存纯文本中文正文，不应触发任何新增块翻译排队。'
    (tmp_path / 'translations.json').write_text(
        json.dumps({
            _store_key(item): {
                'title': '老缓存纯正文标题',
                'summary': '老缓存纯正文摘要。',
                'summary_source': item['summary'],
                'body': legacy_body,
                'engine': 'legacy',
            }
        }),
        encoding='utf-8',
    )

    # Empty field cache: must NOT enqueue web:block for an already-cached legacy body article.
    tr = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    run1 = deepcopy(item)
    assert apply_translation([run1], (tr.translate_detailed, 'cache', tr.save), tmp_path) == 1
    assert tr.cache.pending == {}
    assert not run1['translation'].get('body_pending')
    assert run1['translation']['body'] == legacy_body

    site, push = site_item(run1), public_item(run1)
    assert site is not None and push is not None
    assert site['body'] == push['translation']['body'] == legacy_body
    assert site['blocks'] == []


def test_w2b_unverified_mismatched_blocks_falls_back_to_article_body_queue(tmp_path):
    source_blocks = [
        {'type': 'p', 'text': 'Block text version A.'},
    ]
    item = _make_article(source_blocks, n=503, body='Body text version B that differs from blocks.')
    assert has_effective_article_blocks(item) is False

    cache = Cache(tmp_path / 'field-cache.json')
    cache.put(item['title'], 'en', '失配正文标题', 'test')
    cache.put(item['summary'], 'en', '失配正文摘要。', 'test')
    cache.save()

    tr = Translator(engine='cache', cache=Cache(tmp_path / 'field-cache.json'))
    assert apply_translation([item], (tr.translate_detailed, 'cache', tr.save), tmp_path) == 1
    assert [(p['src'], p['src_lang'], p['kind']) for p in tr.cache.pending.values()] == [
        (item['body'], 'en', 'body'),
    ]
    assert item['translation']['body_pending'] is True
