"""item:847 PR-847-A2 regression & red-team tests (pure offline, synthetic fixtures only).

Covers:
- B4: first_seen backfill_admitted=True protection (anthropic-official sitemap + kimi-blog html_list
  shared path) so Run-1 backfilled items whose real article date is earlier than `since` survive Run 2
  (bounded only by the 14-day floor), while legacy/non-backfill records remain filtered by `since`.
- B6: shiguang.ingest.web.parse include_raw_html (200KB UTF-8 hard cap, default-off 0 change),
  rss_atom provides_blocks=True (36k fulltext -> blocks -> apply_self_bodied_blocks with 0 article
  fetches; >200KB/too-short/login-gate fallback without false article; paywall -> paid_preview),
  rss_atom max_items_per_run & since enforcement, and schema.py validation mutex/allowlist.
"""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import public_item, site_item
from rebang.contract import schema
from rebang.contract.schema import validate_items_envelope
from rebang.ingest import core
from rebang.ingest.adapters.first_seen import FirstSeenStore, apply_discovery_baseline
from rebang.ingest.adapters.html_list_sitemap import collect_sitemap
from shiguang.ingest import web

BEIJING = ZoneInfo('Asia/Shanghai')


def _article_html(title: str, body_prose: str, *, meta_pub: str | None = None) -> bytes:
    meta = f'<meta property="article:published_time" content="{meta_pub}">' if meta_pub else ''
    paragraphs = ''.join(f'<p>{body_prose} Paragraph {i}.</p>' for i in range(1, 8))
    return (
        f'<!doctype html><html><head><title>{title}</title>{meta}</head>'
        f'<body><article><h1>{title}</h1>{paragraphs}</article></body></html>'
    ).encode('utf-8')


def _make_channels(sources: list[dict]) -> dict:
    return {
        'schema': 'rebang.channels/1',
        'channels': [{'slug': 'tools', 'name': '工具与项目', 'order': 1, 'sources': sources}],
        'excluded_sources': [],
        'highlights': {'source_id': 'hot-daily', 'name': '今日重点'},
    }


def _patch_channels(tmp_path, monkeypatch, sources: list[dict]) -> None:
    cfg = _make_channels(sources)
    monkeypatch.setattr(schema, 'HERE', tmp_path)
    schema._load.cache_clear()
    (tmp_path / 'channels.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setattr(core, 'telegram_sources', lambda: [])


# ===========================================================================
# B4: first_seen backfill_admitted=True protection (sitemap + html_list)
# ===========================================================================

def test_b4_anthropic_sitemap_backfill_survives_second_run_when_article_date_before_since(tmp_path, monkeypatch):
    """Root cause of anthropic-official clearing to 0 on Run 2: backfill_admitted skips since, obeys 14-day floor."""
    sources = [{
        'id': 'anthropic-sim',
        'name': 'Anthropic Sim',
        'type': 'page',
        'adapter': 'sitemap',
        'url': 'https://www.anthropic.com/sitemap.xml',
        'source_group': 'official-blog',
        'article_hosts': ['anthropic.com'],
        'adapter_config': {
            'url_pattern': r'^https://(www\.)?anthropic\.com/news/[^/]+',
            'since': '2026-12-19',
            'initial_backfill_limit': 3,
            'max_items_per_run': 5,
            'require_full': True,
        },
    }]
    _patch_channels(tmp_path, monkeypatch, sources)
    try:
        sitemap_xml = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            b'<url><loc>https://www.anthropic.com/news/post-1</loc><lastmod>2026-12-19</lastmod></url>'
            b'<url><loc>https://www.anthropic.com/news/post-2</loc><lastmod>2026-12-18</lastmod></url>'
            b'<url><loc>https://www.anthropic.com/news/post-3-very-old</loc><lastmod>2026-12-17</lastmod></url>'
            b'<url><loc>https://www.anthropic.com/news/post-4-baseline</loc><lastmod>2026-12-16</lastmod></url>'
            b'<url><loc>https://www.anthropic.com/news/post-5-baseline</loc><lastmod>2026-12-15</lastmod></url>'
            b'</urlset>'
        )
        pages = {
            'https://www.anthropic.com/sitemap.xml': sitemap_xml,
            # Real article dates earlier than since='2026-12-19', but inside 14-day floor [Dec 5..Dec 19]:
            'https://www.anthropic.com/news/post-1': _article_html(
                'Anthropic Research Post One',
                'This synthetic research article describes safety evaluations in production systems.',
                meta_pub='2026-12-15T10:00:00+08:00',
            ),
            'https://www.anthropic.com/news/post-2': _article_html(
                'Anthropic Research Post Two',
                'This synthetic engineering article documents inference throughput optimizations.',
                meta_pub='2026-12-14T10:00:00+08:00',
            ),
            # Real article date OLDER than 14-day floor -> must still be dropped by floor on Run 2!
            'https://www.anthropic.com/news/post-3-very-old': _article_html(
                'Anthropic Old Archive Post',
                'This synthetic archival post predates the fourteen day publication floor window.',
                meta_pub='2026-11-20T10:00:00+08:00',
            ),
        }

        def fake_http_get(url, _now):
            if url not in pages:
                raise AssertionError(f'unexpected fetch for baseline_only URL: {url}')
            return pages[url]

        cache_dir = tmp_path / 'cache'
        t1 = datetime(2026, 12, 19, 20, 0, 0, tzinfo=BEIJING)
        t2 = datetime(2026, 12, 19, 21, 0, 0, tzinfo=BEIJING)

        # Run 1: initial_backfill_limit=3 admits post-1/2/3 with backfill_admitted=True; post-4/5 become baseline_only.
        env1 = core.collect(t1, fetch=True, cache=cache_dir, days=14, http_get=fake_http_get, translator=None)
        assert validate_items_envelope(env1) == []
        ids1 = {i['url'] for i in env1['items']}
        assert ids1 == {
            'https://www.anthropic.com/news/post-1',
            'https://www.anthropic.com/news/post-2',
            'https://www.anthropic.com/news/post-3-very-old',
        }
        fs = FirstSeenStore(cache_dir / 'first_seen.json')
        assert fs.get_entry('anthropic-sim', 'https://www.anthropic.com/news/post-1')['backfill_admitted'] is True
        assert fs.get_entry('anthropic-sim', 'https://www.anthropic.com/news/post-1')['article_published_at'] == '2026-12-15T10:00:00+08:00'
        assert fs.get_entry('anthropic-sim', 'https://www.anthropic.com/news/post-4-baseline')['baseline_only'] is True

        # Run 2: post-1 & post-2 MUST survive despite real date < since='2026-12-19'; post-3 dropped by 14-day floor;
        # baseline_only post-4/5 MUST stay suppressed!
        env2 = core.collect(t2, fetch=True, cache=cache_dir, days=14, http_get=fake_http_get, translator=None)
        assert validate_items_envelope(env2) == []
        ids2 = {i['url'] for i in env2['items']}
        assert ids2 == {
            'https://www.anthropic.com/news/post-1',
            'https://www.anthropic.com/news/post-2',
        }
    finally:
        schema._load.cache_clear()


def test_b4_html_list_shared_path_backfill_survives_second_run_before_since(tmp_path, monkeypatch):
    sources = [{
        'id': 'kimi-sim',
        'name': 'Kimi Sim',
        'type': 'page',
        'adapter': 'html_list',
        'url': 'https://www.kimi.com/blog/',
        'source_group': 'official-blog',
        'article_hosts': ['kimi.com'],
        'adapter_config': {
            'url_pattern': r'^https://(www\.)?kimi\.com/blog/[^/?#]+',
            'since': '2026-12-19',
            'initial_backfill_limit': 2,
            'max_items_per_run': 5,
            'require_full': True,
        },
    }]
    _patch_channels(tmp_path, monkeypatch, sources)
    try:
        index_html = (
            b'<html><body>'
            b'<a href="/blog/kimi-k2"><h2>Kimi K2</h2></a>'
            b'<a href="/blog/kimi-vl"><h2>Kimi VL</h2></a>'
            b'<a href="/blog/old-post"><h2>Old Post</h2></a>'
            b'</body></html>'
        )
        pages = {
            'https://www.kimi.com/blog/': index_html,
            'https://www.kimi.com/blog/kimi-k2': _article_html(
                'Kimi K2',
                'Synthetic Kimi K2 engineering writeup covering agentic benchmarks and training details.',
                meta_pub='2026-12-12T09:00:00+08:00',
            ),
            'https://www.kimi.com/blog/kimi-vl': _article_html(
                'Kimi VL',
                'Synthetic Kimi VL technical post explaining vision language reasoning architecture.',
                meta_pub='2026-12-13T09:00:00+08:00',
            ),
        }

        def fake_http_get(url, _now):
            if url not in pages:
                raise AssertionError(f'unexpected fetch: {url}')
            return pages[url]

        cache_dir = tmp_path / 'cache'
        t1 = datetime(2026, 12, 19, 20, 0, 0, tzinfo=BEIJING)
        t2 = datetime(2026, 12, 19, 21, 0, 0, tzinfo=BEIJING)

        env1 = core.collect(t1, fetch=True, cache=cache_dir, days=14, http_get=fake_http_get, translator=None)
        assert {i['url'] for i in env1['items']} == {
            'https://www.kimi.com/blog/kimi-k2',
            'https://www.kimi.com/blog/kimi-vl',
        }
        env2 = core.collect(t2, fetch=True, cache=cache_dir, days=14, http_get=fake_http_get, translator=None)
        assert {i['url'] for i in env2['items']} == {
            'https://www.kimi.com/blog/kimi-k2',
            'https://www.kimi.com/blog/kimi-vl',
        }
    finally:
        schema._load.cache_clear()


def test_b4_legacy_and_non_backfill_records_still_filtered_by_since(tmp_path):
    """Backward compatibility: old first_seen records lacking backfill_admitted and later discoveries still obey since."""
    fs_path = tmp_path / 'first_seen.json'
    fs_path.write_text(json.dumps({
        'schema': 'rebang.first-seen/1',
        'sources': {
            'src-a': {
                'https://a.example.test/legacy-old': {
                    'first_seen': '2026-12-19T10:00:00+08:00',
                    'baseline_only': False,
                    'article_published_at': '2026-12-15T10:00:00+08:00',
                },
                'https://a.example.test/backfill-old': {
                    'first_seen': '2026-12-19T10:00:00+08:00',
                    'baseline_only': False,
                    'backfill_admitted': True,
                    'article_published_at': '2026-12-15T10:00:00+08:00',
                },
            },
        },
    }), encoding='utf-8')
    store = FirstSeenStore(fs_path)
    t = datetime(2026, 12, 19, 12, 0, 0, tzinfo=BEIJING)
    entries = [
        {'url': 'https://a.example.test/legacy-old', 'ts': None},
        {'url': 'https://a.example.test/backfill-old', 'ts': None},
        {'url': 'https://a.example.test/new-run2', 'ts': None},
    ]
    out = apply_discovery_baseline(
        entries,
        source_id='src-a',
        since='2026-12-19',
        initial_backfill_limit=5,
        first_seen_store=store,
        now=t,
    )
    assert [e['url'] for e in out] == [
        'https://a.example.test/backfill-old',
        'https://a.example.test/new-run2',
    ]
    # Later discovery (when has_history=True) must NOT be tagged backfill_admitted!
    assert not store.get_entry('src-a', 'https://a.example.test/new-run2').get('backfill_admitted')


def test_b4_new_child_sitemap_backfill_sets_backfill_admitted(tmp_path):
    store = FirstSeenStore(tmp_path / 'fs.json')
    t1 = datetime(2026, 12, 19, 10, 0, 0, tzinfo=BEIJING)
    t2 = datetime(2026, 12, 19, 11, 0, 0, tzinfo=BEIJING)
    # Seed source with prior history from child-1.
    store.record('sm-src', 'https://sm.example.test/news/seed', '2026-12-19T09:00:00+08:00')
    store.mark_sitemap_completed('sm-src', 'https://sm.example.test/sitemap-1.xml')

    index_xml = (
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b'<sitemap><loc>https://sm.example.test/sitemap-2.xml</loc><lastmod>2026-12-19</lastmod></sitemap>'
        b'</sitemapindex>'
    )
    child2_xml = (
        b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b'<url><loc>https://sm.example.test/news/c2-1</loc><lastmod>2026-12-19</lastmod></url>'
        b'<url><loc>https://sm.example.test/news/c2-2</loc><lastmod>2026-12-18</lastmod></url>'
        b'</urlset>'
    )
    docs = {
        'https://sm.example.test/sitemap.xml': index_xml,
        'https://sm.example.test/sitemap-2.xml': child2_xml,
    }
    source = {
        'id': 'sm-src',
        'url': 'https://sm.example.test/sitemap.xml',
        'article_hosts': ['sm.example.test'],
        'adapter_config': {'since': '2026-12-19', 'initial_backfill_limit': 1, 'max_items_per_run': 5},
    }
    admitted1 = collect_sitemap(source, fetch_fn=lambda u, **_: docs[u], now=t1, first_seen_store=store)
    assert [e['url'] for e in admitted1] == ['https://sm.example.test/news/c2-1']
    assert store.get_entry('sm-src', 'https://sm.example.test/news/c2-1').get('backfill_admitted') is True
    assert store.get_entry('sm-src', 'https://sm.example.test/news/c2-2').get('baseline_only') is True

    # Backfill real date earlier than since -> Run 2 still admits c2-1.
    store.set_article_meta('sm-src', 'https://sm.example.test/news/c2-1', published_at='2026-12-15T08:00:00+08:00')
    admitted2 = collect_sitemap(source, fetch_fn=lambda u, **_: docs[u], now=t2, first_seen_store=store)
    assert [e['url'] for e in admitted2] == ['https://sm.example.test/news/c2-1']


# ===========================================================================
# B6: shiguang/ingest/web.py 200KB raw HTML + rss_atom provides_blocks/limits/since
# ===========================================================================

def _rss_xml(items_xml: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        f'<channel><title>Synthetic Feed</title>{items_xml}</channel></rss>'
    ).encode('utf-8')


def _rss_item(guid: str, title: str, link: str, pub_date: str, *, desc: str = '', encoded: str = '') -> str:
    enc_tag = f'<content:encoded><![CDATA[{encoded}]]></content:encoded>' if encoded else ''
    return (
        f'<item><guid>{guid}</guid><title>{title}</title><link>{link}</link>'
        f'<pubDate>{pub_date}</pubDate><description><![CDATA[{desc}]]></description>{enc_tag}</item>'
    )


def test_b6_web_parse_include_raw_html_default_off_and_200kb_utf8_cap():
    long_36k_html = ''.join(
        f'<p>Synthetic section {i}: detailed engineering analysis of distributed evaluation pipelines and benchmarks.</p>'
        for i in range(360)
    )
    assert len(long_36k_html.encode('utf-8')) > 35_000
    assert len(long_36k_html.encode('utf-8')) < web.MAX_RAW_CONTENT_BYTES

    # Exact 200KB boundary: <= 200KB kept, 200KB + 1 byte omitted (including multi-byte UTF-8 check).
    exact_200k = '<p>' + ('a' * (web.MAX_RAW_CONTENT_BYTES - 7)) + '</p>'
    assert len(exact_200k.encode('utf-8')) == web.MAX_RAW_CONTENT_BYTES
    over_200k_ascii = '<p>' + ('a' * (web.MAX_RAW_CONTENT_BYTES - 6)) + '</p>'
    assert len(over_200k_ascii.encode('utf-8')) == web.MAX_RAW_CONTENT_BYTES + 1
    # Chinese UTF-8: 70,000 chars * 3 bytes = 210,000 bytes > 204,800 bytes even though char len < 204,800!
    over_200k_zh = '<p>' + ('中' * 70_000) + '</p>'
    assert len(over_200k_zh) < web.MAX_RAW_CONTENT_BYTES
    assert len(over_200k_zh.encode('utf-8')) > web.MAX_RAW_CONTENT_BYTES

    xml = _rss_xml(
        _rss_item('g-36k', '36k Post', 'https://blog.example.test/36k', 'Sat, 19 Dec 2026 10:00:00 +0800',
                  desc='Short teaser.', encoded=long_36k_html)
        + _rss_item('g-exact', 'Exact 200KB', 'https://blog.example.test/exact', 'Sat, 19 Dec 2026 09:00:00 +0800',
                    desc='Exact cap.', encoded=exact_200k)
        + _rss_item('g-over', 'Over 200KB', 'https://blog.example.test/over', 'Sat, 19 Dec 2026 08:00:00 +0800',
                    desc='Over cap.', encoded=over_200k_ascii)
        + _rss_item('g-over-zh', 'Over 200KB ZH', 'https://blog.example.test/over-zh', 'Sat, 19 Dec 2026 07:00:00 +0800',
                    desc='中文超限摘要。', encoded=over_200k_zh)
    )

    # Default include_raw_html=False -> zero behavior change, no raw_html key!
    default_rows = {r['id']: r for r in web.parse(xml)}
    for r in default_rows.values():
        assert 'raw_html' not in r
    assert default_rows['g-36k']['body'] == 'Short teaser.'

    # Opt-in include_raw_html=True -> 36k & exact 200KB preserved, >200KB omitted.
    raw_rows = {r['id']: r for r in web.parse(xml, include_raw_html=True)}
    assert raw_rows['g-36k']['raw_html'] == long_36k_html
    assert raw_rows['g-exact']['raw_html'] == exact_200k
    assert 'raw_html' not in raw_rows['g-over']
    assert 'raw_html' not in raw_rows['g-over-zh']


def test_b6_rss_atom_provides_blocks_36k_fulltext_skips_extraction_and_marks_article(tmp_path, monkeypatch):
    """36k RSS content:encoded + Atom content produce full blocks, web_body_source=='article', 0 article fetches."""
    long_36k_zh_html = (
        '<h2>系统架构设计</h2>'
        + ''.join(
            f'<p>第 {i} 节详细说明了美团分布式缓存架构在高峰流量下的分片调度、一致性哈希与故障自动隔离实践，'
            '结合压测指标验证了全链路延迟优化效果。</p>'
            for i in range(1, 220)
        )
        + '<pre>import os\n# Load shard configuration\nshards = int(os.getenv("SHARDS", "16"))\nprint(shards)</pre>'
        + '<p><img src="https://tech.example.test/diagram.png" alt="架构图"></p>'
    )
    assert len(long_36k_zh_html.encode('utf-8')) > 35_000

    rss_bytes = _rss_xml(
        _rss_item(
            'mt-1', '分布式缓存高可用架构实践', 'https://tech.example.test/posts/cache-arch',
            'Sat, 19 Dec 2026 12:00:00 +0800',
            desc='本文分享分布式缓存高可用架构实践。',
            encoded=long_36k_zh_html,
        )
    )
    atom_bytes = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        '<title>Atom Fulltext Blog</title>'
        '<entry>'
        '<id>atom-1</id>'
        '<title>Deep Evaluation Guide</title>'
        '<link rel="alternate" href="https://atom.example.test/evals"/>'
        '<published>2026-12-19T04:00:00Z</published>'
        '<summary>Short atom summary.</summary>'
        '<content type="html">&lt;h2&gt;Overview&lt;/h2&gt;'
        + ''.join(f'&lt;p&gt;Section {i}: comprehensive engineering notes on systematic LLM evaluation pipelines.&lt;/p&gt;' for i in range(1, 50))
        + '</content></entry></feed>'
    ).encode('utf-8')

    sources = [
        {
            'id': 'zh-full-rss',
            'name': '中文全文RSS',
            'type': 'feed',
            'adapter': 'rss_atom',
            'url': 'https://tech.example.test/rss.xml',
            'source_group': 'official-blog',
            'lang_hint': 'zh',
            'article_hosts': ['tech.example.test'],
            'adapter_config': {'provides_blocks': True, 'max_items_per_run': 5},
        },
        {
            'id': 'en-full-atom',
            'name': 'English Fulltext Atom',
            'type': 'feed',
            'adapter': 'rss_atom',
            'url': 'https://atom.example.test/atom.xml',
            'source_group': 'official-blog',
            'article_hosts': ['atom.example.test'],
            'adapter_config': {'provides_blocks': True, 'max_items_per_run': 5},
        },
    ]
    _patch_channels(tmp_path, monkeypatch, sources)
    try:
        fetched_urls = []

        def fake_http_get(url, _now):
            fetched_urls.append(url)
            if url == 'https://tech.example.test/rss.xml':
                return rss_bytes
            if url == 'https://atom.example.test/atom.xml':
                return atom_bytes
            raise AssertionError(f'provides_blocks=True MUST NOT fetch article page: {url}')

        cache_dir = tmp_path / 'cache'
        now = datetime(2026, 12, 19, 18, 0, 0, tzinfo=BEIJING)
        env = core.collect(now, fetch=True, cache=cache_dir, days=14, http_get=fake_http_get, translator=None)
        assert validate_items_envelope(env) == []
        # Strictly 0 article-page fetches (only the 2 feed URLs fetched) and 0 MAX_FETCH_PER_RUN consumption!
        assert fetched_urls == ['https://tech.example.test/rss.xml', 'https://atom.example.test/atom.xml']
        assert env['extraction']['fetched'] == 0
        assert env['extraction']['considered'] == 0

        by_src = {i['source_id']: i for i in env['items']}
        zh_item = by_src['zh-full-rss']
        assert zh_item['web_body_source'] == 'article'
        assert len(zh_item['blocks']) > 200
        assert len(zh_item['body']) > 10_000
        assert zh_item['body'] == blocks_text(zh_item['blocks'])
        assert zh_item['image'] == {'url': 'https://tech.example.test/diagram.png'}
        # Chinese zh_hint article with <pre> passes site_item & public_item directly (integrating A1)!
        assert site_item(zh_item) is not None
        assert public_item(zh_item) is not None

        en_item = by_src['en-full-atom']
        assert en_item['web_body_source'] == 'article'
        assert len(en_item['blocks']) >= 45
        assert len(en_item['body']) > 3_000

        # raw_html MUST NOT be persisted into ingest cache files.
        cached_zh = json.loads((cache_dir / 'zh-full-rss.json').read_text(encoding='utf-8'))
        assert all('raw_html' not in e for e in cached_zh['entries'])
    finally:
        schema._load.cache_clear()


def test_b6_rss_atom_provides_blocks_oversized_paywall_short_and_gate_behaviors(tmp_path, monkeypatch):
    over_200k_html = '<p>' + ('x' * (web.MAX_RAW_CONTENT_BYTES + 100)) + '</p>'
    paywall_html = (
        '<p>' + ('This is a free preview paragraph before the subscriber paywall appears. ' * 8) + '</p>'
        '<div class="paywall"><p>Subscribe to continue reading the rest of this article.</p></div>'
    )
    quoted_paywall_ok_html = (
        '<p>' + ('This free engineering critique examines how modern publishers design soft subscription walls. ' * 8) + '</p>'
        '<blockquote><p>Many news sites display "Subscribe to continue reading" at paragraph three.</p></blockquote>'
        '<p>' + ('Our benchmark measures latency, caching behavior, and RSS feed completeness across open blogs. ' * 6) + '</p>'
    )
    short_html = '<p>Short teaser under four hundred characters.</p>'
    tail_login_gate_html = (
        '<p>' + ('这是一段较长的免费试读导语内容，先介绍背景信息与核心观点，但正文尚未展开完整数据。' * 15) + '</p>'
        '<p>请先登录查看全文，解锁剩余章节与完整图表。</p>'
    )
    rss_bytes = _rss_xml(
        _rss_item('e-over', 'Oversized Entry', 'https://mix.example.test/over', 'Sat, 19 Dec 2026 12:00:00 +0800',
                  desc='', encoded=over_200k_html)
        + _rss_item('e-pay', 'Paywalled Entry', 'https://mix.example.test/pay', 'Sat, 19 Dec 2026 11:00:00 +0800',
                    desc='Preview.', encoded=paywall_html)
        + _rss_item('e-quote', 'Quoted Paywall Free Entry', 'https://mix.example.test/quote', 'Sat, 19 Dec 2026 10:00:00 +0800',
                    desc='Free critique.', encoded=quoted_paywall_ok_html)
        + _rss_item('e-short', 'Short Teaser Entry', 'https://mix.example.test/short', 'Sat, 19 Dec 2026 09:00:00 +0800',
                    desc='Short.', encoded=short_html)
        + _rss_item('e-gate', 'Tail Login Gate Entry', 'https://mix.example.test/gate', 'Sat, 19 Dec 2026 08:00:00 +0800',
                    desc='试读导语。', encoded=tail_login_gate_html)
    )

    sources = [{
        'id': 'mix-rss',
        'name': 'Mix RSS',
        'type': 'feed',
        'adapter': 'rss_atom',
        'url': 'https://mix.example.test/rss.xml',
        'source_group': 'official-blog',
        'article_hosts': ['mix.example.test'],
        'adapter_config': {'provides_blocks': True, 'max_items_per_run': 10},
    }]
    _patch_channels(tmp_path, monkeypatch, sources)
    try:
        fetched = []

        def fake_http_get(url, _now):
            fetched.append(url)
            if url == 'https://mix.example.test/rss.xml':
                return rss_bytes
            if url == 'https://mix.example.test/over':
                return _article_html('Oversized Entry', 'Recovered full article body via regular extraction fallback.')
            if url == 'https://mix.example.test/short':
                return b'<html><body><p>Still too short.</p></body></html>'
            if url == 'https://mix.example.test/gate':
                return b'<html><head><title>Login</title></head><body><p>Please sign in to continue reading.</p></body></html>'
            raise AssertionError(f'unexpected fetch: {url}')

        now = datetime(2026, 12, 19, 18, 0, 0, tzinfo=BEIJING)
        env = core.collect(now, fetch=True, cache=tmp_path / 'cache', days=14, http_get=fake_http_get, translator=None)
        assert validate_items_envelope(env) == []

        by_url = {i['url']: i for i in env['items']}
        # 1) Oversized >200KB fell back cleanly to regular extraction (and recovered full page).
        assert 'https://mix.example.test/over' in fetched
        assert by_url['https://mix.example.test/over']['web_body_source'] == 'article'
        assert 'Recovered full article body' in by_url['https://mix.example.test/over']['body']

        # 2) Paywall -> marked paid_preview, 0 article fetch, rejected by public_item/site_item!
        assert 'https://mix.example.test/pay' not in fetched
        assert by_url['https://mix.example.test/pay']['web_body_source'] == 'paid_preview'
        assert site_item(by_url['https://mix.example.test/pay']) is None
        assert public_item(by_url['https://mix.example.test/pay']) is None

        # 3) Free article quoting paywall text inside <blockquote> -> still admitted as article with 0 fetches!
        assert 'https://mix.example.test/quote' not in fetched
        assert by_url['https://mix.example.test/quote']['web_body_source'] == 'article'

        # 4) Short teaser & tail login gate fell back and NEVER falsely marked 'article'!
        assert 'https://mix.example.test/short' in fetched
        assert by_url['https://mix.example.test/short']['web_body_source'] != 'article'
        assert 'https://mix.example.test/gate' in fetched
        assert by_url['https://mix.example.test/gate']['web_body_source'] != 'article'
    finally:
        schema._load.cache_clear()


def test_b6_rss_atom_max_items_per_run_and_since_enforced_without_breaking_legacy_rss(tmp_path, monkeypatch):
    items_xml = (
        _rss_item('p-1', 'Post 1 (Dec 20)', 'https://cap.example.test/1', 'Sun, 20 Dec 2026 02:00:00 +0800', desc='Summary 1.')
        + _rss_item('p-2', 'Post 2 (Dec 19 18h)', 'https://cap.example.test/2', 'Sat, 19 Dec 2026 18:00:00 +0800', desc='Summary 2.')
        + _rss_item('p-3', 'Post 3 (Dec 19 00h)', 'https://cap.example.test/3', 'Sat, 19 Dec 2026 00:00:00 +0800', desc='Summary 3.')
        + _rss_item('p-4', 'Post 4 (Dec 19 01h)', 'https://cap.example.test/4', 'Sat, 19 Dec 2026 01:00:00 +0800', desc='Summary 4.')
        + _rss_item('p-5', 'Post 5 (Dec 18 23:59)', 'https://cap.example.test/5', 'Fri, 18 Dec 2026 23:59:59 +0800', desc='Summary 5.')
        + _rss_item('p-6', 'Post 6 (Dec 15)', 'https://cap.example.test/6', 'Tue, 15 Dec 2026 10:00:00 +0800', desc='Summary 6.')
    )
    rss_bytes = _rss_xml(items_xml)

    sources = [
        {
            'id': 'capped-rss',
            'name': 'Capped RSS',
            'type': 'feed',
            'adapter': 'rss_atom',
            'url': 'https://cap.example.test/rss.xml',
            'adapter_config': {'since': '2026-12-19', 'max_items_per_run': 3},
        },
        {
            'id': 'legacy-rss',
            'name': 'Legacy RSS',
            'type': 'feed',
            'url': 'https://legacy.example.test/rss.xml',
        },
    ]
    _patch_channels(tmp_path, monkeypatch, sources)
    try:
        def fake_http_get(url, _now):
            if url in ('https://cap.example.test/rss.xml', 'https://legacy.example.test/rss.xml'):
                return rss_bytes
            return b'<html><body><p>short</p></body></html>'

        now = datetime(2026, 12, 20, 3, 0, 0, tzinfo=BEIJING)
        env = core.collect(now, fetch=True, cache=tmp_path / 'cache', days=14, http_get=fake_http_get, translator=None)
        assert validate_items_envelope(env) == []

        capped_ids = [i['id'] for i in env['items'] if i['source_id'] == 'capped-rss']
        # Dec 18 23:59 and Dec 15 filtered by since='2026-12-19'; remaining 4 capped to newest 3!
        assert capped_ids == ['capped-rss:p-1', 'capped-rss:p-2', 'capped-rss:p-4']

        # Existing legacy RSS (no since / max_items_per_run) keeps all 6 entries within 14-day floor!
        legacy_ids = [i['id'] for i in env['items'] if i['source_id'] == 'legacy-rss']
        assert len(legacy_ids) == 6
    finally:
        schema._load.cache_clear()


def test_b6_schema_validation_provides_blocks_mutex_and_adapter_allowlist(tmp_path, monkeypatch):
    def load_with(source_cfg: dict):
        monkeypatch.setattr(schema, 'HERE', tmp_path)
        schema._load.cache_clear()
        (tmp_path / 'channels.json').write_text(json.dumps(_make_channels([source_cfg])), encoding='utf-8')
        return schema.load_channels()

    try:
        # Valid rss_atom with provides_blocks + max_items_per_run + since
        ok = load_with({
            'id': 'rss-full',
            'name': 'RSS Full',
            'type': 'feed',
            'adapter': 'rss_atom',
            'url': 'https://full.example.test/rss.xml',
            'adapter_config': {'provides_blocks': True, 'max_items_per_run': 3, 'since': '2026-12-19'},
        })
        assert ok['channels'][0]['sources'][0]['id'] == 'rss-full'

        # Conflict: summary_only + provides_blocks
        with pytest.raises(schema.ContractError, match='summary_only=true 与 provides_blocks=true 互斥'):
            load_with({
                'id': 'rss-mutex-1',
                'name': 'RSS Mutex 1',
                'type': 'feed',
                'adapter': 'rss_atom',
                'url': 'https://full.example.test/rss.xml',
                'adapter_config': {'provides_blocks': True, 'summary_only': True},
            })

        # Conflict: require_full + provides_blocks
        with pytest.raises(schema.ContractError, match='禁止同时配置 require_full'):
            load_with({
                'id': 'rss-mutex-2',
                'name': 'RSS Mutex 2',
                'type': 'feed',
                'adapter': 'rss_atom',
                'url': 'https://full.example.test/rss.xml',
                'adapter_config': {'provides_blocks': True, 'require_full': True},
            })

        # Disallowed adapter: sitemap cannot declare provides_blocks=true
        with pytest.raises(schema.ContractError, match='不支持 provides_blocks=true'):
            load_with({
                'id': 'sm-bad',
                'name': 'SM Bad',
                'type': 'page',
                'adapter': 'sitemap',
                'url': 'https://sm.example.test/sitemap.xml',
                'article_hosts': ['sm.example.test'],
                'adapter_config': {'provides_blocks': True},
            })
    finally:
        schema._load.cache_clear()
