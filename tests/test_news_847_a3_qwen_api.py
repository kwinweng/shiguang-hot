"""Offline unit, integration, and red-team tests for PR-847-A3 (Qwen public JSON adapter / B5)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import public_item, site_item
from rebang.contract import load_channels, schema, source_adapter, validate_items_envelope
from rebang.ingest import core
from rebang.ingest.adapters import (
    QWEN_API_MAX_BYTES,
    SKIP_EXTRACTION_KEY,
    build_qwen_article_url,
    collect_qwen_api,
    parse_qwen_articles,
    validate_qwen_api_url,
)
from rebang.site import builder
from shiguang.ingest import http

BEIJING = ZoneInfo('Asia/Shanghai')
NOW = datetime(2026, 12, 20, 10, 0, 0, tzinfo=BEIJING)
QWEN_API_URL = 'https://qwen.ai/api/v2/article/retrieval?type=qwen_ai&language=zh-CN'


def _zh_body_html(
    topic: str,
    *,
    with_code: bool = True,
    with_image: bool = True,
    with_bibtex: bool = False,
    extra_html: str = '',
) -> str:
    para1 = (
        f'我们正式发布 {topic}，围绕中文推理、工具调用、长上下文理解与多模态协作能力进行系统升级。'
        '本次更新在多项开源基准评测与工程真实工作流中保持稳定表现，同时提供完整的本地部署与接口说明。'
        '在架构设计上，团队优化了注意力计算效率与推理显存占用，显著降低了长文档处理与代码库检索的响应延迟。'
        '针对企业与个人开发者普遍关注的可控性、可复现性与部署成本问题，新版本在量化推理与端侧适配方面也完成了全面验证。'
    )
    para2 = (
        f'面向开发者场景，{topic} 改进了结构化输出、函数调用稳定性以及复杂任务的规划与纠错机制。'
        '通过更细粒度的训练数据筛选与强化学习对齐，模型能够在多轮交互中持续保持准确的指令遵循与上下文一致性。'
        '在代码生成、自动化测试修复与跨文件重构任务中，模型可以结合检索工具逐步定位依赖关系并输出可验证的改动方案。'
        '以下章节展示了核心能力评测、实践示例与典型工程接入方式，帮助研发团队快速完成验证与集成。'
    )
    para3 = (
        f'在开源生态方面，{topic} 继续提供完整的权重文件、推理脚本与多语言技术文档，方便社区开展二次微调与评测复现。'
        '我们将在后续版本中持续公开消融实验细节与长程任务评测集，欢迎开发者在真实项目中反馈使用体验与改进建议。'
    )
    code_part = (
        '<h2>快速上手<a class="anchor" href="#快速上手">#</a></h2>'
        '<pre><code>def run_demo(prompt):\n    return {"model": "qwen", "ok": True}\n</code></pre>'
        if with_code else ''
    )
    img_part = (
        '<p><img src="https://img.alicdn.com/qwen/bench-chart.png" alt="评测图" /></p>'
        if with_image else ''
    )
    bibtex_part = (
        '<h2>Citation<a class="anchor" href="#citation">#</a></h2>'
        '<pre><code>@article{qwen2026,\n  title={Qwen Technical Report},\n  author={Qwen Team},\n  year={2026}\n}</code></pre>'
        if with_bibtex else ''
    )
    return (
        '<!doctype html><html lang="zh"><head><title>噪声页标题 | Qwen</title>'
        '<style>body{color:#000}</style><script>window.__x=1;</script></head>'
        '<body><header><nav><ul><li>Blog</li><li>Try Qwen Chat</li></ul></nav></header>'
        f'<article><header class="post-header"><h1>{topic}</h1></header>'
        f'<div class="post-content"><p>{para1}</p>{img_part}<p>{para2}</p><p>{para3}</p>{code_part}{extra_html}{bibtex_part}</div>'
        '</article><footer>Copyright Qwen</footer></body></html>'
    )


def _article(
    slug: str,
    title: str,
    iso_date: str,
    *,
    language: str = 'zh-CN',
    content: str | None = None,
    introduction: str = '通义千问发布新一代开源模型与完整中文技术解读。',
    cover_small: str | None = 'https://img.alicdn.com/qwen/cover.png',
    extra_fields: dict | None = None,
    article_extra_top: dict | None = None,
) -> dict:
    extra = {
        'date': iso_date,
        'introduction': introduction,
        'description': '',
        'cover_small': cover_small,
        'git_url': f'https://code.alibaba-inc.com/internal/qwen-blog/{slug}/index.md',
    }
    if extra_fields:
        extra.update(extra_fields)
    row = {
        'id': f'uuid-{slug}',
        'type': 'qwen_ai',
        'title': title,
        'path': slug,
        'language': language,
        'content': content if content is not None else _zh_body_html(title),
        'extra': extra,
    }
    if article_extra_top:
        row.update(article_extra_top)
    return row


def _qwen_source_cfg() -> dict:
    return next(s for c in load_channels()['channels'] for s in c['sources'] if s['id'] == 'qwen-blog')


# ---------------------------------------------------------------------------
# 1. Production config & schema contract verification
# ---------------------------------------------------------------------------

def test_production_channels_qwen_blog_config_and_schema_validation():
    cfg = _qwen_source_cfg()
    assert source_adapter(cfg) == 'qwen_api'
    assert 'qwen_api' in schema.SELF_BODIED_ADAPTERS
    assert cfg['url'] == QWEN_API_URL
    assert cfg['lang_hint'] == 'zh'
    assert cfg['source_group'] == 'official-blog'
    assert cfg['article_hosts'] == ['qwen.ai']
    assert cfg['adapter_config']['provides_blocks'] is True
    assert cfg['adapter_config']['max_items_per_run'] == 5
    assert 'summary_only' not in cfg['adapter_config']
    assert 'require_full' not in cfg['adapter_config']


def test_schema_enforces_qwen_api_host_language_and_mutually_exclusive_flags(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, 'HERE', tmp_path)

    def load_one(source_dict):
        schema._load.cache_clear()
        payload = {
            'channels': [{'slug': 'tools', 'name': '工具与项目', 'order': 1, 'sources': [source_dict]}],
            'excluded_sources': [],
        }
        (tmp_path / 'channels.json').write_text(json.dumps(payload), encoding='utf-8')
        return schema.load_channels()

    base = {
        'id': 'qwen-test',
        'name': 'Qwen Test',
        'type': 'feed',
        'adapter': 'qwen_api',
        'url': QWEN_API_URL,
        'article_hosts': ['qwen.ai'],
        'adapter_config': {'provides_blocks': True, 'max_items_per_run': 5},
    }
    try:
        assert load_one(base)['channels'][0]['sources'][0]['adapter'] == 'qwen_api'

        invalid_cases = [
            # en-US rejected (zero en/zh duplication)
            ({**base, 'url': 'https://qwen.ai/api/v2/article/retrieval?type=qwen_ai&language=en-US'}, r'language=zh-CN'),
            # missing language param rejected
            ({**base, 'url': 'https://qwen.ai/api/v2/article/retrieval?type=qwen_ai'}, r'language=zh-CN'),
            # non-qwen.ai API host rejected
            ({**base, 'url': 'https://evil.example.test/api/v2/article/retrieval?language=zh-CN'}, r'仅允许'),
            # non-HTTPS rejected
            ({**base, 'url': 'http://qwen.ai/api/v2/article/retrieval?type=qwen_ai&language=zh-CN'}, r'HTTPS'),
            # missing article_hosts rejected
            ({k: v for k, v in base.items() if k != 'article_hosts'}, r'article_hosts 不能为空'),
            # article_hosts without qwen.ai rejected
            ({**base, 'article_hosts': ['example.test']}, r'article_hosts 必须包含 qwen\.ai'),
            # summary_only conflicts with self-bodied qwen_api even without provides_blocks
            ({**base, 'adapter_config': {'summary_only': True}}, r'summary_only=true 与 provides_blocks=true 互斥'),
            # require_full conflicts with self-bodied qwen_api
            ({**base, 'adapter_config': {'require_full': True}}, r'禁止同时配置 require_full=true'),
        ]
        for bad, pattern in invalid_cases:
            with pytest.raises(schema.ContractError, match=pattern):
                load_one(bad)
    finally:
        schema._load.cache_clear()


# ---------------------------------------------------------------------------
# 2. Normal response: 10 unsorted zh-CN articles -> newest 5, single page, blocks
# ---------------------------------------------------------------------------

def test_normal_response_caps_to_newest_5_ignores_pagination_and_produces_self_bodied_blocks(tmp_path, monkeypatch):
    # 10 articles in deliberately scrambled order (newest is day=19, oldest is day=10).
    order = [12, 18, 10, 19, 14, 17, 11, 16, 13, 15]
    articles = [
        _article(
            f'qwen-post-{day}',
            f'通义千问 Qwen 第 {day} 期更新',
            f'2026-12-{day:02d}T12:00:00+08:00',
            content=_zh_body_html(
                f'Qwen 第 {day} 期模型',
                with_code=(day == 19),
                with_image=True,
                with_bibtex=(day == 19),
            ),
            introduction=f'第 {day} 期核心中文摘要。',
        )
        for day in order
    ]
    raw_json = json.dumps({
        'success': True,
        'request_id': 'req-123',
        'next': 'https://qwen.ai/api/v2/article/retrieval?page=2&language=zh-CN',
        'next_url': 'https://evil.example.test/page2',
        'data': {
            'articles': articles,
            'next_page': 'https://qwen.ai/api/v2/article/retrieval?page=2&language=zh-CN',
            'cursor': 'opaque-next-cursor',
            'has_more': True,
        },
    }, ensure_ascii=False).encode('utf-8')

    fetch_calls: list[tuple[str, object, int]] = []

    def fake_fetch(url, *, allowed_hosts=None, max_bytes=None):
        fetch_calls.append((url, allowed_hosts, max_bytes))
        return raw_json

    cfg = _qwen_source_cfg()
    entries = collect_qwen_api(cfg, fetch_fn=fake_fetch, now=NOW)

    # Strictly 1 request, locked to qwen.ai and 10 MB cap; never follows pagination.
    assert len(fetch_calls) == 1
    assert fetch_calls[0] == (QWEN_API_URL, ['qwen.ai'], QWEN_API_MAX_BYTES)
    assert QWEN_API_MAX_BYTES == 10 * 1024 * 1024

    # Strictly capped to newest 5 in descending publication order.
    assert [e['url'] for e in entries] == [
        'https://qwen.ai/blog?id=qwen-post-19',
        'https://qwen.ai/blog?id=qwen-post-18',
        'https://qwen.ai/blog?id=qwen-post-17',
        'https://qwen.ai/blog?id=qwen-post-16',
        'https://qwen.ai/blog?id=qwen-post-15',
    ]
    assert [e['id'] for e in entries] == [e['url'] for e in entries]

    newest = entries[0]
    block_types = [b['type'] for b in newest['blocks']]
    assert 'p' in block_types
    assert 'h' in block_types
    assert 'pre' in block_types
    assert 'img' in block_types
    # Header/nav chrome and Hugo '#' anchor and trailing BibTeX must be stripped.
    joined_text = blocks_text(newest['blocks'])
    assert 'Try Qwen Chat' not in joined_text
    assert '@article{qwen2026' not in joined_text
    assert all(not (b.get('type') == 'h' and b.get('text', '').endswith('#')) for b in newest['blocks'])
    assert newest['image'] == 'https://img.alicdn.com/qwen/cover.png'

    # End-to-end through core.remote_items: SKIP_EXTRACTION_KEY & web_body_source='article'.
    items, statuses = core.remote_items(
        [('tools', cfg)], NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'cache1',
        http_get=lambda u, _: raw_json,
    )
    assert len(items) == 5
    assert statuses[0]['status'] == 'ok' and statuses[0]['count'] == 5
    for it in items:
        assert it['web_body_source'] == 'article'
        assert it[SKIP_EXTRACTION_KEY] is True
        assert it['body'] == blocks_text(it['blocks'])
        assert it['lang'] == 'zh'

    # End-to-end through core.collect: zero article page extraction fetches (0 MAX_FETCH_PER_RUN used).
    fake_channels = {
        'schema': 'rebang.channels/1',
        'channels': [{'slug': 'tools', 'name': '工具与项目', 'order': 1, 'sources': [cfg]}],
        'excluded_sources': [],
        'highlights': {'source_id': 'hot-daily', 'name': '今日重点'},
    }
    monkeypatch.setattr(core, 'load_channels', lambda: fake_channels)
    monkeypatch.setattr(core, 'telegram_sources', lambda: [])

    seen_urls: list[str] = []

    def fake_collect_get(url, now):
        seen_urls.append(url)
        if url == QWEN_API_URL:
            return raw_json
        raise AssertionError(f'qwen_api self-bodied item MUST skip extraction fetch: {url}')

    env = core.collect(
        NOW, fetch=True, db=tmp_path / 'no.db', cache=tmp_path / 'cache2',
        http_get=fake_collect_get, inbox_loader=lambda _: [], translator=None,
    )
    assert seen_urls == [QWEN_API_URL]
    assert validate_items_envelope(env) == []
    assert len(env['items']) == 5
    # Verify non-code Chinese article passes site_item / public_item immediately.
    no_code_item = next(i for i in env['items'] if i['id'] == 'qwen-blog:https://qwen.ai/blog?id=qwen-post-18')
    assert no_code_item['web_body_source'] == 'article'
    assert SKIP_EXTRACTION_KEY not in no_code_item
    assert site_item(no_code_item) is not None
    assert public_item(no_code_item) is not None


# ---------------------------------------------------------------------------
# 3. Legacy qwen-blog RSS ID/URL deduplication parity regression
# ---------------------------------------------------------------------------

def test_legacy_rss_and_new_json_qwen_svg_produce_identical_id_and_url_without_duplication(tmp_path):
    legacy_rss = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel><title>Qwen</title>'
        '<item><title>Qwen-SVG：以纯代码表示统一生成视觉、语言与音频</title>'
        '<link>https://qwen.ai/blog?id=qwen-svg</link>'
        '<guid>https://qwen.ai/blog?id=qwen-svg</guid>'
        '<pubDate>Wed, 09 Dec 2026 16:00:00 GMT</pubDate>'
        '<description>通义千问发布 Qwen-SVG，以纯代码表示统一生成视觉、语言与音频。</description>'
        '</item></channel></rss>'
    ).encode('utf-8')
    legacy_cfg = {
        'id': 'qwen-blog', 'name': '通义千问 Qwen', 'type': 'feed', 'adapter': 'rss_atom',
        'url': 'https://qwen.ai/research/rss?language=zh-CN', 'stability': 'mid',
        'source_group': 'official-blog', 'lang_hint': 'zh', 'article_hosts': ['qwen.ai'],
        'adapter_config': {'summary_only': True},
    }
    new_json = json.dumps({
        'success': True,
        'data': {
            'articles': [_article(
                'qwen-svg',
                'Qwen-SVG：以纯代码表示统一生成视觉、语言与音频',
                '2026-12-10T00:00:00+08:00',
                content=_zh_body_html('Qwen-SVG', with_code=False),
                introduction='通义千问发布 Qwen-SVG，以纯代码表示统一生成视觉、语言与音频。',
            )],
        },
    }, ensure_ascii=False).encode('utf-8')
    new_cfg = _qwen_source_cfg()

    rss_items, _ = core.remote_items(
        [('tools', legacy_cfg)], NOW - timedelta(hours=1), NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'rss_cache',
        http_get=lambda u, _: legacy_rss,
    )
    json_items, _ = core.remote_items(
        [('tools', new_cfg)], NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'json_cache',
        http_get=lambda u, _: new_json,
    )
    assert len(rss_items) == 1 and len(json_items) == 1
    assert rss_items[0]['id'] == json_items[0]['id'] == 'qwen-blog:https://qwen.ai/blog?id=qwen-svg'
    assert rss_items[0]['url'] == json_items[0]['url'] == 'https://qwen.ai/blog?id=qwen-svg'
    assert rss_items[0]['published_at'] == json_items[0]['published_at'] == '2026-12-10T00:00:00+08:00'

    # Merging old RSS snapshot and new JSON snapshot must dedupe to 1 single item (no duplicate listing).
    rss_clean = {k: v for k, v in rss_items[0].items() if not k.startswith('_')}
    json_clean = {k: v for k, v in json_items[0].items() if not k.startswith('_')}
    report = {'files': []}
    merged = builder.merge_items(
        [
            ('old.json', {'producer': 'ingest', 'items': [rss_clean]}),
            ('new.json', {'producer': 'ingest', 'items': [json_clean]}),
        ],
        report,
    )
    assert len(merged) == 1
    assert merged[0]['id'] == 'qwen-blog:https://qwen.ai/blog?id=qwen-svg'
    assert merged[0]['web_body_source'] == 'article'


# ---------------------------------------------------------------------------
# 4. Security red-team: slugs, external URLs, hosts, language, byte caps, errors
# ---------------------------------------------------------------------------

def test_redteam_illegal_slugs_rejected_and_valid_slugs_accepted():
    valid_slugs = ['qwen-svg', 'qwen-image-2.1', 'qwen3.8-omni-flash', 'Qwen_2026.01']
    for slug in valid_slugs:
        assert build_qwen_article_url(slug, allowed_hosts=['qwen.ai']) == f'https://qwen.ai/blog?id={slug}'

    illegal_slugs = [
        '../etc/passwd',
        'foo/../bar',
        'foo..bar',
        'qwen?evil=1',
        'qwen#fragment',
        'javascript:alert(1)',
        'user@evil.example.test',
        'slash/path',
        'back\\slash',
        'has space',
        '.leading-dot',
        '-leading-dash',
        '',
        None,
        12345,
        'a' * 122,  # exceeds 121-char cap (^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$)
        '中文路径',
    ]
    for bad in illegal_slugs:
        assert build_qwen_article_url(bad, allowed_hosts=['qwen.ai']) is None

    # Even a valid slug is rejected if qwen.ai is not in article_hosts.
    assert build_qwen_article_url('qwen-svg', allowed_hosts=['other.example.test']) is None


def test_redteam_ignores_external_urls_and_en_us_entries_in_payload():
    payload = json.dumps({
        'success': True,
        'data': {
            'articles': [
                # Valid zh-CN article carrying malicious external url/link/git_url + malicious cover/script/img
                _article(
                    'safe-zh-post',
                    '安全中文文章',
                    '2026-12-19T10:00:00+08:00',
                    content=_zh_body_html(
                        '安全中文文章',
                        with_code=False,
                        extra_html='<script>alert(1)</script><p><img src="javascript:alert(1)" /></p>',
                    ),
                    cover_small='javascript:alert(1)',
                    extra_fields={'url': 'https://evil.example.test/from-extra'},
                    article_extra_top={
                        'url': 'https://evil.example.test/phish',
                        'link': 'https://evil.example.test/redirect',
                    },
                ),
                # en-US duplicate with same or different slug MUST be dropped
                _article('safe-zh-post', 'English Duplicate', '2026-12-19T12:00:00+08:00', language='en-US'),
                _article('en-only-post', 'English Only Post', '2026-12-19T12:00:00+08:00', language='en-US'),
                # Illegal slugs inside payload MUST be dropped without failing valid items
                _article('../escape', 'Traversal', '2026-12-19T11:00:00+08:00'),
                _article('bad?x=1', 'Query Injection', '2026-12-19T11:00:00+08:00'),
                _article('javascript:alert(1)', 'XSS Slug', '2026-12-19T11:00:00+08:00'),
                _article('bad@host', 'At Sign', '2026-12-19T11:00:00+08:00'),
                _article('x' * 130, 'Oversize Slug', '2026-12-19T11:00:00+08:00'),
                # Private IP cover image should be dropped (image=None) while keeping article
                _article(
                    'private-cover',
                    '私网封面降级测试',
                    '2026-12-18T10:00:00+08:00',
                    content=_zh_body_html('私网封面降级测试', with_code=False),
                    cover_small='https://127.0.0.1/secret.png',
                ),
            ],
        },
    }, ensure_ascii=False).encode('utf-8')

    entries = parse_qwen_articles(payload, allowed_hosts=['qwen.ai'], max_items_per_run=5)
    assert [e['url'] for e in entries] == [
        'https://qwen.ai/blog?id=safe-zh-post',
        'https://qwen.ai/blog?id=private-cover',
    ]
    serialized = json.dumps(entries, ensure_ascii=False)
    assert 'evil.example.test' not in serialized
    assert 'code.alibaba-inc.com' not in serialized
    assert 'javascript:' not in serialized
    assert 'alert(1)' not in serialized
    assert entries[0]['image'] is None
    assert entries[1]['image'] is None


def test_redteam_allowed_hosts_and_language_runtime_guards():
    with pytest.raises(http.FetchFailure) as caught:
        validate_qwen_api_url('https://evil.example.test/api/v2/article/retrieval?language=zh-CN')
    assert caught.value.code == 'host_not_allowed'

    with pytest.raises(http.FetchFailure) as caught_ip:
        validate_qwen_api_url('https://127.0.0.1/api/v2/article/retrieval?language=zh-CN')
    assert caught_ip.value.code == 'unsafe_url'

    with pytest.raises(ValueError, match='language=zh-CN'):
        validate_qwen_api_url('https://qwen.ai/api/v2/article/retrieval?type=qwen_ai&language=en-US')

    bad_source = {
        'id': 'qwen-bad', 'name': 'Bad', 'type': 'feed', 'adapter': 'qwen_api',
        'url': 'https://evil.example.test/api/v2/article/retrieval?language=zh-CN',
        'article_hosts': ['qwen.ai'],
    }
    with pytest.raises(http.FetchFailure) as caught2:
        collect_qwen_api(bad_source, fetch_fn=lambda *a, **kw: b'{}', now=NOW)
    assert caught2.value.code == 'host_not_allowed'

    bad_hosts_source = {
        'id': 'qwen-bad-hosts', 'name': 'Bad', 'type': 'feed', 'adapter': 'qwen_api',
        'url': QWEN_API_URL,
        'article_hosts': ['other.example.test'],
    }
    with pytest.raises(http.FetchFailure) as caught3:
        collect_qwen_api(bad_hosts_source, fetch_fn=lambda *a, **kw: b'{}', now=NOW)
    assert caught3.value.code == 'host_not_allowed'


def test_redteam_byte_cap_accepts_over_5mb_real_size_and_rejects_over_10mb_dos(tmp_path):
    cfg = _qwen_source_cfg()

    # 1) ~5.3 MB valid payload (exceeds legacy 5 MB DEFAULT_MAX_PAGE_BYTES, simulates real 5.18 MB Qwen API).
    padding = ' ' * (5_300_000)
    big_ok_payload = (
        json.dumps({
            'success': True,
            'data': {
                'articles': [_article(
                    'qwen-real-size',
                    '通义千问大包体积测试',
                    '2026-12-19T12:00:00+08:00',
                    content=_zh_body_html('通义千问大包体积测试', with_code=False),
                )],
            },
        }, ensure_ascii=False)
        + padding
    ).encode('utf-8')
    assert len(big_ok_payload) > http.DEFAULT_MAX_PAGE_BYTES
    assert len(big_ok_payload) < QWEN_API_MAX_BYTES

    items, statuses = core.remote_items(
        [('tools', cfg)], NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'ok_cache',
        http_get=lambda u, _: big_ok_payload,
    )
    assert statuses[0]['status'] == 'ok'
    assert len(items) == 1
    assert items[0]['url'] == 'https://qwen.ai/blog?id=qwen-real-size'

    # 2) > 10 MB payload rejected directly in parser AND degrades cleanly to error='response_too_large' in core.
    oversize_payload = b' ' * (QWEN_API_MAX_BYTES + 1)
    with pytest.raises(http.FetchFailure) as caught:
        parse_qwen_articles(oversize_payload, allowed_hosts=['qwen.ai'])
    assert caught.value.code == 'response_too_large'

    items_over, statuses_over = core.remote_items(
        [('tools', cfg)], NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'over_cache',
        http_get=lambda u, _: oversize_payload,
    )
    assert items_over == []
    assert statuses_over[0]['status'] == 'error'
    assert statuses_over[0]['error'] == 'response_too_large'


def test_redteam_malformed_json_empty_list_and_gated_html_degrade_safely(tmp_path):
    cfg = _qwen_source_cfg()

    # Empty article list -> empty, no crash.
    empty_payload = json.dumps({'success': True, 'data': {'articles': []}}).encode('utf-8')
    items, statuses = core.remote_items(
        [('tools', cfg)], NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'empty_cache',
        http_get=lambda u, _: empty_payload,
    )
    assert items == []
    assert statuses[0]['status'] == 'empty'

    # Malformed JSON / wrong shape / success=false -> error='invalid_content', no crash.
    for idx, bad_raw in enumerate([
        b'{not-valid-json',
        b'\xff\xfeinvalid-utf8',
        b'[]',
        json.dumps({'success': False, 'data': {'articles': []}}).encode('utf-8'),
        json.dumps({'success': True, 'data': {'articles': 'not-a-list'}}).encode('utf-8'),
    ]):
        bad_items, bad_statuses = core.remote_items(
            [('tools', cfg)], NOW, NOW - timedelta(days=14),
            fetch=True, cache=tmp_path / f'bad_cache_{idx}',
            http_get=lambda u, _, raw=bad_raw: raw,
        )
        assert bad_items == []
        assert bad_statuses[0]['status'] == 'error'
        assert bad_statuses[0]['error'] == 'invalid_content'

    # Short stub / login-gated / paywalled HTML entries are skipped cleanly.
    gated_payload = json.dumps({
        'success': True,
        'data': {
            'articles': [
                _article('too-short', '过短文章', '2026-12-19T12:00:00+08:00', content='<div class="post-content"><p>太短了。</p></div>'),
                _article(
                    'login-gated', '登录墙测试', '2026-12-19T11:00:00+08:00',
                    content='<div class="post-content"><p>请先登录后查看全文，开通会员解锁全部内容。' + '说明文本。' * 120 + '</p></div>',
                ),
                _article('good-after-bad', '正常回退文章', '2026-12-18T10:00:00+08:00', content=_zh_body_html('正常回退文章', with_code=False)),
            ],
        },
    }, ensure_ascii=False).encode('utf-8')
    entries = parse_qwen_articles(gated_payload, allowed_hosts=['qwen.ai'], max_items_per_run=5)
    assert [e['url'] for e in entries] == ['https://qwen.ai/blog?id=good-after-bad']
