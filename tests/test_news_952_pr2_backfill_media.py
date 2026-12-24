"""Offline regression & boundary tests for PR-2 (item:952):

1. Low-frequency RSS initial backfill with ``since`` + ``initial_backfill_limit`` (rebang/ingest/core.py)
2. ``cookbook_registry`` display/health alignment beyond 14-day window (rebang/site/health.py)
3. Zero-reference orphan media pruning in ``site/media`` (shiguang/site/pages.py)
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from rebang.chinese_news import article_blocks_binding
from rebang.contract import ITEMS_SCHEMA, load_channels, validate_items_envelope
from rebang.ingest import core
from rebang.site import builder as site_builder
from rebang.site.health import build_health
from shiguang.site import pages
from shiguang.site.build import publish_assets, verify_public

BEIJING = ZoneInfo('Asia/Shanghai')
NEWS_SYNC_SCRIPT = Path(__file__).resolve().parents[1] / 'deploy/news-sync.sh'


def _make_rss(title: str, items: list[dict]) -> bytes:
    parts = []
    for it in items:
        pub = f'<pubDate>{it["pubDate"]}</pubDate>' if it.get('pubDate') else ''
        encoded = f'<content:encoded><![CDATA[{it["content"]}]]></content:encoded>' if it.get('content') else ''
        desc = f'<description><![CDATA[{it.get("desc", "")}]]></description>'
        parts.append(
            f'<item><title>{it["title"]}</title><link>{it["url"]}</link>'
            f'<guid>{it["guid"]}</guid>{pub}{desc}{encoded}</item>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">'
        f'<channel><title>{title}</title>' + ''.join(parts) + '</channel></rss>'
    ).encode('utf-8')


def _rfc2822(dt: datetime) -> str:
    return dt.astimezone(BEIJING).strftime('%a, %d %b %Y %H:%M:%S +0800')


def _long_en_html(label: str) -> str:
    return (
        f'<h2>{label}</h2>'
        '<p>' + (f'{label}: deterministic engineering evaluation of protocol specifications, '
                 'sandboxed execution boundaries, and reproducible performance telemetry. ' * 5) + '</p>'
        '<p>' + ('Careful caching and bounded backfill keep low-frequency technical publications '
                 'visible without importing stale multi-year archives. ' * 5) + '</p>'
    )


def _channels_by_id() -> dict[str, tuple[str, dict]]:
    cfg = load_channels()
    return {s['id']: (c['slug'], s) for c in cfg['channels'] for s in c['sources']}


# ===========================================================================
# 1. Low-frequency RSS initial backfill (since + initial_backfill_limit)
# ===========================================================================


def test_rss_initial_backfill_rescues_low_frequency_production_sources_and_blocks_ancient_flood(tmp_path):
    """Production configs for mcp-blog, hamel-dev, and collabfund backfill up to 2 recent posts (< since),
    top up partial post-since feeds, skip backfill once since-posts satisfy the limit, and reject ancient posts.
    """
    now = datetime(2026, 12, 24, 10, 0, 0, tzinfo=BEIJING)
    # floor = 2026-12-10T10:00:00+08:00; production since = '2026-12-19', initial_backfill_limit = 2, max_items_per_run = 2
    by_id = _channels_by_id()

    # mcp-blog: 0 posts >= since, 3 posts within 14-day window (< since), 1 ancient post (2025)
    mcp_rss = _make_rss('MCP Blog', [
        {'guid': 'mcp-1', 'title': 'MCP Spec Update Dec 17', 'url': 'https://blog.modelcontextprotocol.io/dec-17',
         'pubDate': _rfc2822(datetime(2026, 12, 17, 12, 0, tzinfo=BEIJING)), 'content': _long_en_html('MCP Dec 17')},
        {'guid': 'mcp-2', 'title': 'MCP Transport Dec 13', 'url': 'https://blog.modelcontextprotocol.io/dec-13',
         'pubDate': _rfc2822(datetime(2026, 12, 13, 12, 0, tzinfo=BEIJING)), 'content': _long_en_html('MCP Dec 13')},
        {'guid': 'mcp-3', 'title': 'MCP Tooling Dec 11', 'url': 'https://blog.modelcontextprotocol.io/dec-11',
         'pubDate': _rfc2822(datetime(2026, 12, 11, 12, 0, tzinfo=BEIJING)), 'content': _long_en_html('MCP Dec 11')},
        {'guid': 'mcp-old', 'title': 'MCP Ancient 2025', 'url': 'https://blog.modelcontextprotocol.io/old-2025',
         'pubDate': _rfc2822(datetime(2025, 6, 1, 12, 0, tzinfo=BEIJING)), 'content': _long_en_html('MCP 2025')},
    ])

    # hamel-dev: 1 post >= since + 2 posts within 14-day window -> keeps 1 new + backfills 1 newest (< since)
    hamel_rss = _make_rss('Hamel Husain', [
        {'guid': 'hamel-new', 'title': 'Hamel Eval Note Dec 22', 'url': 'https://hamel.dev/eval-dec-22',
         'pubDate': _rfc2822(datetime(2026, 12, 22, 9, 0, tzinfo=BEIJING)), 'content': _long_en_html('Hamel Dec 22')},
        {'guid': 'hamel-bf1', 'title': 'Hamel Prompt Guide Dec 16', 'url': 'https://hamel.dev/prompt-dec-16',
         'pubDate': _rfc2822(datetime(2026, 12, 16, 9, 0, tzinfo=BEIJING)), 'content': _long_en_html('Hamel Dec 16')},
        {'guid': 'hamel-bf2', 'title': 'Hamel Trace Guide Dec 12', 'url': 'https://hamel.dev/trace-dec-12',
         'pubDate': _rfc2822(datetime(2026, 12, 12, 9, 0, tzinfo=BEIJING)), 'content': _long_en_html('Hamel Dec 12')},
    ])

    # collabfund: ONLY ancient posts older than 14-day floor -> must NOT flood old history (0 items)
    collab_rss = _make_rss('Collaborative Fund', [
        {'guid': 'cf-old-1', 'title': 'Old Essay Nov 2026', 'url': 'https://collabfund.com/blog/nov-2026',
         'pubDate': _rfc2822(datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)), 'content': _long_en_html('CF Nov')},
        {'guid': 'cf-old-2', 'title': 'Old Essay 2024', 'url': 'https://collabfund.com/blog/old-2024',
         'pubDate': _rfc2822(datetime(2024, 3, 10, 10, 0, tzinfo=BEIJING)), 'content': _long_en_html('CF 2024')},
    ])

    # propublica: 3 posts >= since -> satisfies limit=2, zero backfill from < since
    propub_rss = _make_rss('ProPublica', [
        {'guid': 'pp-1', 'title': 'ProPublica Dec 23', 'url': 'https://www.propublica.org/article/dec-23',
         'pubDate': _rfc2822(datetime(2026, 12, 23, 12, 0, tzinfo=BEIJING)), 'content': _long_en_html('PP 23')},
        {'guid': 'pp-2', 'title': 'ProPublica Dec 21', 'url': 'https://www.propublica.org/article/dec-21',
         'pubDate': _rfc2822(datetime(2026, 12, 21, 12, 0, tzinfo=BEIJING)), 'content': _long_en_html('PP 21')},
        {'guid': 'pp-3', 'title': 'ProPublica Dec 19', 'url': 'https://www.propublica.org/article/dec-19',
         'pubDate': _rfc2822(datetime(2026, 12, 19, 12, 0, tzinfo=BEIJING)), 'content': _long_en_html('PP 19')},
        {'guid': 'pp-pre', 'title': 'ProPublica Dec 18', 'url': 'https://www.propublica.org/article/dec-18',
         'pubDate': _rfc2822(datetime(2026, 12, 18, 12, 0, tzinfo=BEIJING)), 'content': _long_en_html('PP 18')},
    ])

    payloads = {
        by_id['mcp-blog'][1]['url']: mcp_rss,
        by_id['hamel-dev'][1]['url']: hamel_rss,
        by_id['collabfund'][1]['url']: collab_rss,
        by_id['propublica'][1]['url']: propub_rss,
    }

    subset_cfg = {
        'schema': 'rebang.channels/1',
        'channels': [
            {'slug': 'current', 'name': '时事', 'order': 1, 'sources': [by_id['propublica'][1]]},
            {'slug': 'finance', 'name': '财经', 'order': 2, 'sources': [by_id['collabfund'][1]]},
            {'slug': 'tech-ai', 'name': '科技与 AI', 'order': 3, 'sources': [by_id['hamel-dev'][1]]},
            {'slug': 'tools', 'name': '工具与项目', 'order': 4, 'sources': [by_id['mcp-blog'][1]]},
        ],
        'excluded_sources': [],
        'highlights': {'source_id': 'hot-daily', 'name': '今日重点', 'rule': 'test'},
    }

    def fake_http(url, _now):
        if url in payloads:
            return payloads[url]
        raise AssertionError(f'unexpected HTTP fetch: {url}')

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(core, 'load_channels', lambda: subset_cfg)
        mp.setattr(core, 'telegram_sources', lambda: [])
        env = core.collect(
            now, fetch=True, db=tmp_path / 'missing.db', cache=tmp_path / 'cache',
            days=14, http_get=fake_http, inbox_loader=lambda _: [], translator=None,
        )

    assert validate_items_envelope(env) == []
    by_src = {}
    for item in env['items']:
        by_src.setdefault(item['source_id'], []).append(item['id'])
    status_by_src = {s['id']: s for s in env['sources']}

    assert by_src['mcp-blog'] == ['mcp-blog:mcp-1', 'mcp-blog:mcp-2']
    assert status_by_src['mcp-blog']['status'] == 'ok'
    assert status_by_src['mcp-blog']['run_count'] == 2

    assert by_src['hamel-dev'] == ['hamel-dev:hamel-new', 'hamel-dev:hamel-bf1']
    assert status_by_src['hamel-dev']['status'] == 'ok'
    assert status_by_src['hamel-dev']['run_count'] == 2

    assert 'collabfund' not in by_src
    assert status_by_src['collabfund']['status'] == 'empty'
    assert status_by_src['collabfund']['run_count'] == 0

    assert by_src['propublica'] == ['propublica:pp-1', 'propublica:pp-2']
    assert status_by_src['propublica']['status'] == 'ok'


def test_parse_feed_backfill_boundaries_and_since_only_semantics():
    """Verify exact window boundaries, no-backfill when initial_backfill_limit is unset/0,
    and max_items_per_run precedence over initial_backfill_limit.
    """
    since = '2026-12-19'
    since_dt = datetime(2026, 12, 19, 0, 0, 0, tzinfo=BEIJING)
    window_edge = since_dt - timedelta(days=core.RSS_BACKFILL_WINDOW_DAYS)  # 2026-12-05T00:00:00+08:00

    xml = _make_rss('Boundary Feed', [
        {'guid': 'after-since', 'title': 'After Since', 'url': 'https://example.test/after',
         'pubDate': _rfc2822(since_dt)},
        {'guid': 'just-before-since', 'title': 'Just Before Since', 'url': 'https://example.test/before',
         'pubDate': _rfc2822(since_dt - timedelta(seconds=1))},
        {'guid': 'on-edge', 'title': 'On Window Edge', 'url': 'https://example.test/edge',
         'pubDate': _rfc2822(window_edge)},
        {'guid': 'past-edge', 'title': 'Past Window Edge', 'url': 'https://example.test/past',
         'pubDate': _rfc2822(window_edge - timedelta(seconds=1))},
    ])

    # 1) since WITHOUT initial_backfill_limit (or limit=0): strictly drops ts < since.
    for limit in (None, 0):
        got = core.parse_feed(xml, 'https://example.test/rss.xml', since=since, initial_backfill_limit=limit)
        assert [e['id'] for e in got] == ['after-since']

    # 2) initial_backfill_limit=5 without backfill_floor: includes exact edge, excludes past-edge.
    got_window = core.parse_feed(xml, 'https://example.test/rss.xml', since=since, initial_backfill_limit=5)
    assert [e['id'] for e in got_window] == ['after-since', 'just-before-since', 'on-edge']

    # 3) Explicit tighter backfill_floor (e.g. now - 14d = Dec 10): excludes on-edge (Dec 5).
    tight_floor = datetime(2026, 12, 10, 0, 0, 0, tzinfo=BEIJING)
    got_tight = core.parse_feed(
        xml, 'https://example.test/rss.xml',
        since=since, initial_backfill_limit=5, backfill_floor=tight_floor,
    )
    assert [e['id'] for e in got_tight] == ['after-since', 'just-before-since']

    # 4) max_items_per_run < initial_backfill_limit: prioritizes >= since and respects max_items_per_run.
    got_capped = core.parse_feed(
        xml, 'https://example.test/rss.xml',
        since=since, initial_backfill_limit=3, max_items_per_run=1,
    )
    assert [e['id'] for e in got_capped] == ['after-since']

    # 5) Legacy RSS (no since): returns all 4 entries untouched.
    got_legacy = core.parse_feed(xml, 'https://example.test/rss.xml')
    assert [e['id'] for e in got_legacy] == ['after-since', 'just-before-since', 'on-edge', 'past-edge']


# ===========================================================================
# 2. cookbook_registry display/health alignment beyond 14-day DISPLAY_WINDOW
# ===========================================================================


def _translated_cookbook_item(source_id: str, source_name: str, idx: int, published_at: str) -> dict:
    src_text = (
        f'Cookbook guide {idx} walks through deterministic agent tool orchestration, '
        'structured schema validation, sandboxed execution, and automated offline evaluation.'
    ) * 4
    zh_text = (
        f'面向生产环境智能体工作流的实战手册第 {idx} 篇，完整介绍确定性工具编排、'
        '结构化契约校验、只读沙箱执行以及离线回归评测基线的落地方法。'
    ) * 3
    src_blocks = [{'type': 'p', 'text': src_text}]
    tr_blocks = [{'type': 'p', 'text': zh_text}]
    item = {
        'id': f'{source_id}:cb-{idx}',
        'kind': 'news',
        'channel': 'tools',
        'source_id': source_id,
        'source_name': source_name,
        'title': f'Cookbook Guide {idx}',
        'summary': f'Detailed cookbook walkthrough {idx} for production agent workflows.',
        'body': src_text,
        'url': f'https://platform.claude.com/cookbook/guide-{idx}' if source_id == 'claude-cookbooks'
               else f'https://developers.openai.com/cookbook/guide-{idx}',
        'image': None,
        'published_at': published_at,
        'fetched_at': '2026-12-24T10:00:00+08:00',
        'lang': 'en',
        'translated': True,
        'web_body_source': 'article',
        'blocks': src_blocks,
        'translation': {
            'title': f'实战手册第 {idx} 篇',
            'summary': f'面向生产环境智能体工作流的实战手册第 {idx} 篇摘要。',
            'summary_source': f'Detailed cookbook walkthrough {idx} for production agent workflows.',
            'body': zh_text,
            'blocks': tr_blocks,
            'label': '机器翻译',
            'engine': 'deepseek-flash',
        },
    }
    item['translation']['blocks_source'] = article_blocks_binding(item, tr_blocks)
    return item


def test_cookbook_registry_beyond_14d_stays_ok_in_health_and_visible_in_site_build(tmp_path, monkeypatch):
    """claude-cookbooks & openai-cookbook items older than 14 days remain status='ok' with full count
    in health.json and stay published in site-v11, while non-cookbook sources still obey 14d DISPLAY_WINDOW.
    """
    now = datetime(2026, 12, 24, 10, 0, 0, tzinfo=BEIJING)
    old_45d = (now - timedelta(days=45)).isoformat()
    old_20d = (now - timedelta(days=20)).isoformat()
    future_2h = (now + timedelta(hours=2)).isoformat()

    cb_items = [
        _translated_cookbook_item('claude-cookbooks', 'Claude Cookbooks', i, old_45d)
        for i in range(1, 6)
    ]
    regular_old_item = {
        'id': 'apple-newsroom:old-1',
        'kind': 'news',
        'channel': 'digital',
        'source_id': 'apple-newsroom',
        'source_name': 'Apple Newsroom',
        'title': 'Old Apple Post',
        'summary': 'Older than 14 days.',
        'body': 'Older than 14 days.',
        'url': 'https://www.apple.com/newsroom/old-1',
        'image': None,
        'published_at': old_20d,
        'fetched_at': now.isoformat(),
        'lang': 'zh',
        'translated': False,
    }
    envelope = {
        'schema': ITEMS_SCHEMA,
        'producer': 'ingest',
        'generated_at': now.isoformat(),
        'sources': [
            {'id': 'claude-cookbooks', 'status': 'ok', 'count': 5, 'run_count': 5, 'fetched_at': now.isoformat()},
            {'id': 'openai-cookbook', 'status': 'ok', 'count': 0, 'run_count': 0, 'fetched_at': now.isoformat()},
            {'id': 'apple-newsroom', 'status': 'ok', 'count': 1, 'run_count': 1, 'fetched_at': now.isoformat()},
        ],
        'items': [*cb_items, regular_old_item],
    }

    assert validate_items_envelope(envelope) == []

    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(envelope, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setattr(site_builder, '_run_archive', lambda items, out, report, **kw: report.update(archive='skip'))

    out_dir = tmp_path / 'site-v11'
    site_builder.build(out_dir, in_dir, now=now, web_dir=None, hot_archive_dir=None, brief_archive_dir=None)

    health = json.loads((out_dir / 'data/health.json').read_text(encoding='utf-8'))
    rows = {r['id']: r for r in health['sources'] if 'accounts' not in r}

    # claude-cookbooks: 5 items at 45 days old -> status='ok', count=5, run_count=5 (no false empty!).
    assert rows['claude-cookbooks']['status'] == 'ok'
    assert rows['claude-cookbooks']['count'] == 5
    assert rows['claude-cookbooks']['run_count'] == 5

    # openai-cookbook: genuinely 0 items -> still honestly reports empty/0.
    assert rows['openai-cookbook']['status'] == 'empty'
    assert rows['openai-cookbook']['count'] == 0

    # Non-cookbook regular news source at 20 days old -> still obeys 14d DISPLAY_WINDOW and reports empty/0.
    assert rows['apple-newsroom']['status'] == 'empty'
    assert rows['apple-newsroom']['count'] == 0

    # Site output includes all 5 claude-cookbooks entries in g-cookbook and id-index.
    g_cookbook = json.loads((out_dir / 'data/channel/tools/g-cookbook/page-1.json').read_text(encoding='utf-8'))
    assert len(g_cookbook['items']) == 5
    assert {it['id'] for it in g_cookbook['items']} == {it['id'] for it in cb_items}
    id_index = json.loads((out_dir / 'data/id-index.json').read_text(encoding='utf-8'))
    for it in cb_items:
        assert it['id'] in id_index

    # Edge cases on build_health directly: future published_at not counted; stale/error still surface.
    stale_time = (now - timedelta(hours=60)).isoformat()
    direct = build_health([
        ('ingest.json', {
            'sources': [
                {'id': 'claude-cookbooks', 'status': 'ok', 'count': 1, 'run_count': 1, 'fetched_at': now.isoformat()},
                {'id': 'openai-cookbook', 'status': 'ok', 'count': 1, 'run_count': 1, 'fetched_at': stale_time},
            ],
        }),
    ], [
        _translated_cookbook_item('claude-cookbooks', 'Claude Cookbooks', 99, future_2h),
        _translated_cookbook_item('openai-cookbook', 'OpenAI Cookbook', 1, old_45d),
    ], now)
    direct_rows = {r['id']: r for r in direct['sources'] if 'accounts' not in r}
    assert direct_rows['claude-cookbooks']['status'] == 'empty'
    assert direct_rows['claude-cookbooks']['count'] == 0
    assert direct_rows['openai-cookbook']['status'] == 'stale'


# ===========================================================================
# 3. site/media zero-reference orphan pruning + deploy/news-sync.sh compliance
# ===========================================================================


def test_site_media_prunes_only_zero_reference_orphans_and_passes_news_sync(tmp_path):
    """write_pages() removes out/media files that are absent from ROOT/media AND unreferenced across all
    site HTML/JSON, while preserving ROOT/media files, archive-referenced images, and JSON-referenced images,
    and passing verify_public() + deploy/news-sync.sh --dry-run.
    """
    now = datetime.now(BEIJING).replace(microsecond=0)
    today = now.date().isoformat()
    old_day = (now - timedelta(days=20)).date().isoformat()

    root = tmp_path / 'repo'
    out = tmp_path / 'site'
    out.mkdir(parents=True)
    ch = 'CE_Observe'

    # 1) File present in ROOT/media (active within 14d), even if not referenced by any row -> MUST KEEP.
    (root / 'media' / ch).mkdir(parents=True)
    (root / 'media' / ch / 'active_in_root.webp').write_bytes(b'active-in-root')

    # 2) Pre-existing files in reused out/media (all ABSENT from ROOT/media):
    media_out = out / 'media' / ch
    media_out.mkdir(parents=True)
    (media_out / 'archive_ref.webp').write_bytes(b'referenced-in-archive')
    (media_out / 'json_ref.webp').write_bytes(b'referenced-in-json')
    (media_out / 'encoded ref.webp').write_bytes(b'referenced-url-encoded')
    (media_out / 'orphan_expired.webp').write_bytes(b'zero-ref-orphan')
    (media_out / 'orphan_prefix.webp').write_bytes(b'prefix-collision-orphan')
    (media_out / 'orphan_prefix_2.webp').write_bytes(b'referenced-longer-name')
    (media_out / 'stale_subdir').mkdir()
    (media_out / 'stale_subdir' / 'deep_orphan.jpg').write_bytes(b'deep-orphan')

    # Extra JSON referencing json_ref.webp (escaped slashes), encoded ref.webp (%20), and orphan_prefix_2.webp
    (out / 'extra-ref.json').write_text(json.dumps({
        'escaped': 'media\\/CE_Observe\\/json_ref.webp',
        'encoded': 'media/CE_Observe/encoded%20ref.webp',
        'longer': 'media/CE_Observe/orphan_prefix_2.webp?v=1',
    }).replace('\\\\/', '\\/'), encoding='utf-8')

    rows = [
        {
            'ch': ch, 'id': 101, 'title': 'Archive story with image', 'body': 'Old archive body',
            'images': [f'media/{ch}/archive_ref.webp'],
            'ts': f'{old_day}T12:00:00+08:00', 'day': old_day, 'cat': '科技',
        },
        {
            'ch': ch, 'id': 102, 'title': 'Today live story', 'body': 'Today live body',
            'images': [],
            'ts': now.isoformat(), 'day': today, 'cat': '科技',
        },
    ]

    with patch.object(pages, 'ROOT', root), \
         patch.object(pages, 'load_issues', return_value=[]), \
         patch.object(pages, 'private_mode', return_value=False):
        cfg = pages.write_pages(rows, [], now, out, publish_assets(out, True))

    # Kept: ROOT/media file, archive-referenced image, JSON-referenced images (escaped/encoded/longer-name).
    assert (media_out / 'active_in_root.webp').is_file()
    assert (media_out / 'archive_ref.webp').is_file()
    assert (media_out / 'json_ref.webp').is_file()
    assert (media_out / 'encoded ref.webp').is_file()
    assert (media_out / 'orphan_prefix_2.webp').is_file()

    # Pruned: zero-reference orphans + prefix-collision orphan + empty stale subdir.
    assert not (media_out / 'orphan_expired.webp').exists()
    assert not (media_out / 'orphan_prefix.webp').exists()
    assert not (media_out / 'stale_subdir').exists()

    # Archive HTML & JSON still reference archive_ref.webp intact.
    assert f'media/{ch}/archive_ref.webp' in (out / f'archive/{old_day}.html').read_text(encoding='utf-8')
    assert f'media/{ch}/archive_ref.webp' in (out / f'archive/data/{old_day}.json').read_text(encoding='utf-8')

    # Public privacy check passes.
    verify_public(out, cfg)

    # Full deploy/news-sync.sh --dry-run validation passes against a baseline target!
    # Pad static assets in both target & candidate to satisfy deploy/news-sync.sh's >=100 file count guard.
    for idx in range(100):
        (out / f'pad-{idx}.css').write_text('/* pad */', encoding='utf-8')
    target = tmp_path / 'live-target'
    target.mkdir()
    for p in out.rglob('*'):
        rel = p.relative_to(out)
        dest = target / rel
        if p.is_dir():
            dest.mkdir(parents=True, exist_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(p.read_bytes())
    # Pretend the previous live target still had the orphan before cleanup.
    (target / 'media' / ch / 'orphan_expired.webp').write_bytes(b'zero-ref-orphan')

    work_dir = tmp_path / 'sync-work'
    work_dir.mkdir()
    sync_env = {'PATH': os.environ['PATH'], 'HOME': str(tmp_path), 'TMPDIR': str(work_dir)}
    res = subprocess.run(
        ['bash', str(NEWS_SYNC_SCRIPT), '--source', str(out), '--target', str(target),
         '--dry-run', '--work-dir', str(work_dir)],
        capture_output=True, text=True, timeout=30, env=sync_env,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert 'validation=passed' in res.stdout
    assert f'DELETE media/{ch}/orphan_expired.webp' in res.stdout
    assert f'DELETE media/{ch}/archive_ref.webp' not in res.stdout


def test_prune_unreferenced_media_fails_closed_on_read_error(tmp_path):
    """If any HTML/JSON file in site/ fails to read, _prune_unreferenced_media aborts and deletes nothing."""
    root = tmp_path / 'repo'
    out = tmp_path / 'site'
    orphan = out / 'media' / 'CE_Observe' / 'orphan.webp'
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b'orphan')
    (out / 'index.html').write_text('<html></html>', encoding='utf-8')

    orig_read_text = Path.read_text

    def broken_read_text(self, *args, **kwargs):
        if self.name == 'index.html':
            raise OSError('simulated read error')
        return orig_read_text(self, *args, **kwargs)

    with patch.object(pages, 'ROOT', root), patch.object(Path, 'read_text', broken_read_text):
        pages._prune_unreferenced_media(out)

    assert orphan.is_file()
