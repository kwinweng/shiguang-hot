"""Comprehensive offline unit + red-team regression suite for PR 841-B.

100% offline (zero external network access, zero real tg.db, zero secrets).
Covers:
1. Claude R2 N1: per-child failed_sitemaps persistence, T1->T2 recovery suppression,
   T4 brand-new child sitemap admission (capped by initial_backfill_limit),
   T5 healthy sibling admission during brother failure, and sitemap history cap.
2. Claude R2 N2: per-hop redirect deadline clamping in shiguang.ingest.http.request_restricted
   and BudgetExhausted threading through rebang.ingest.core.remote_items.
3. Claude R2 N3: FirstSeenStore preserves existing file on non-FileNotFoundError OSError.
4. Schema & 12-source channels.json configuration: tools migration, source_group,
   summary_only mutual exclusions, raw.githubusercontent.com registry_url lock,
   and path-scoped article_hosts sharing.
5. D1: lang_hint=='zh' native Chinese technical blog passthrough vs strict untranslated-English
   blocking vs zero relaxation of 3-word English gate on regular news.
6. D4/B7: summary_only whitelist projection (qwen-blog skips extraction, publishes summary + URL)
   vs non-whitelisted summary / spoofed summary_only 100% blocked.
7. B2: builder.merge_items transition-window migration rewrite (tech-ai -> tools, zero drops),
   meta.json coverage for new page discovery sources, and daily brief balanced regression.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from rebang.bloggers.common import blocks_text
from rebang.brief import generate as brief_gen
from rebang.chinese_news import (
    native_body,
    native_summary,
    native_title,
    needs_translation,
    orig_text_payload,
    public_item,
    requires_chinese_release,
    site_item,
    web_language,
    zh_hint_sources,
)
from rebang.contract import (
    load_channels,
    require_full_source_ids,
    schema,
    source_adapter,
    source_channel,
    summary_only_source_ids,
    validate_items_envelope,
    zh_hint_source_ids,
)
from rebang.ingest import core
from rebang.ingest.adapters import (
    BudgetExhausted,
    FirstSeenStore,
    collect_cookbook_registry,
    collect_sitemap,
)
from rebang.ingest.adapters.first_seen import MAX_COMPLETED_SITEMAPS_PER_SOURCE
from rebang.site import builder
from shiguang.ingest import http

BEIJING = ZoneInfo('Asia/Shanghai')
NOW = datetime(2026, 12, 19, 18, 0, 0, tzinfo=BEIJING)


def _urlset(*rows: tuple[str, str]) -> bytes:
    body = ''.join(f'<url><loc>{u}</loc><lastmod>{lm}</lastmod></url>' for u, lm in rows)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>'
    ).encode('utf-8')


def _sitemapindex(*rows: tuple[str, str]) -> bytes:
    body = ''.join(f'<sitemap><loc>{u}</loc><lastmod>{lm}</lastmod></sitemap>' for u, lm in rows)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</sitemapindex>'
    ).encode('utf-8')


def _news_item(source_id: str, channel: str, nid: str, *, title: str, summary: str,
               body: str = '', blocks=None, lang: str = 'zh', web_body_source: str = 'article',
               url: str | None = None, translated: bool = False, translation=None,
               hours_ago: float = 1.0) -> dict:
    item = {
        'id': f'{source_id}:{nid}',
        'kind': 'news',
        'channel': channel,
        'source_id': source_id,
        'source_name': source_id,
        'title': title,
        'summary': summary,
        'url': f'https://example.test/{source_id}/{nid}' if url is None else url,
        'image': None,
        'published_at': (NOW - timedelta(hours=hours_ago)).isoformat(timespec='seconds'),
        'fetched_at': NOW.isoformat(timespec='seconds'),
        'lang': lang,
        'translated': translated,
        'web_body_source': web_body_source,
    }
    if blocks is not None:
        item['blocks'] = blocks
        item['body'] = body or blocks_text(blocks)
    elif body:
        item['body'] = body
    if translation is not None:
        item['translation'] = translation
    return item


# ---------------------------------------------------------------------------
# 1. N1: Per-child failed_sitemaps, T1->T2 recovery, T4 new child, T5 healthy sibling
# ---------------------------------------------------------------------------

def test_n1_t1_t2_failed_child_recovery_suppresses_only_failed_child_and_clears_state(tmp_path):
    source = {
        'id': 'n1-lab', 'name': 'N1 Lab', 'type': 'page',
        'url': 'https://lab.example.test/sitemap.xml',
        'article_hosts': ['lab.example.test'], 'adapter': 'sitemap',
        'adapter_config': {'url_pattern': r'/news/', 'initial_backfill_limit': 5, 'max_items_per_run': 10},
    }
    idx = _sitemapindex(
        ('https://lab.example.test/sm-a.xml', '2026-12-19'),
        ('https://lab.example.test/sm-b.xml', '2026-12-18'),
    )
    sm_a = _urlset(('https://lab.example.test/news/a-1', '2026-12-19'))
    sm_b_hist = _urlset(
        ('https://lab.example.test/news/b-old-1', '2026-10-01'),
        ('https://lab.example.test/news/b-old-2', '2026-09-01'),
    )
    sm_b_new = _urlset(
        ('https://lab.example.test/news/b-fresh', '2026-12-19'),
        ('https://lab.example.test/news/b-old-1', '2026-10-01'),
        ('https://lab.example.test/news/b-old-2', '2026-09-01'),
    )
    store_path = tmp_path / 'first_seen.json'
    t1 = NOW
    t2 = t1 + timedelta(hours=1)
    t3 = t1 + timedelta(hours=2)

    # T1: A succeeds, B fails -> A admitted, B persisted in failed_sitemaps.
    s1 = FirstSeenStore(store_path)
    out1 = collect_sitemap(
        source,
        fetch_fn=lambda u, **kw: idx if u.endswith('/sitemap.xml') else (
            sm_a if u.endswith('/sm-a.xml') else (_ for _ in ()).throw(http.FetchFailure('http_5xx'))
        ),
        now=t1,
        first_seen_store=s1,
    )
    s1.save()
    assert [e['url'] for e in out1] == ['https://lab.example.test/news/a-1']
    assert 'https://lab.example.test/sm-b.xml' in s1.failed_sitemaps('n1-lab')

    # T2: B recovers -> B's historical URLs recorded as baseline_only (not admitted), B cleared from failed_sitemaps.
    s2 = FirstSeenStore(store_path)
    out2 = collect_sitemap(
        source,
        fetch_fn=lambda u, **kw: idx if u.endswith('/sitemap.xml') else (sm_a if u.endswith('/sm-a.xml') else sm_b_hist),
        now=t2,
        first_seen_store=s2,
    )
    s2.save()
    assert [e['url'] for e in out2] == ['https://lab.example.test/news/a-1']
    assert s2.get_entry('n1-lab', 'https://lab.example.test/news/b-old-1')['baseline_only'] is True
    assert s2.get_entry('n1-lab', 'https://lab.example.test/news/b-old-2')['baseline_only'] is True
    assert s2.failed_sitemaps('n1-lab') == set()

    # T3: B publishes genuinely new article -> admitted while history stays suppressed.
    s3 = FirstSeenStore(store_path)
    out3 = collect_sitemap(
        source,
        fetch_fn=lambda u, **kw: idx if u.endswith('/sitemap.xml') else (sm_a if u.endswith('/sm-a.xml') else sm_b_new),
        now=t3,
        first_seen_store=s3,
    )
    s3.save()
    urls3 = {e['url'] for e in out3}
    assert 'https://lab.example.test/news/b-fresh' in urls3
    assert 'https://lab.example.test/news/b-old-1' not in urls3


def test_n1_t4_brand_new_child_sitemap_admits_up_to_initial_backfill_limit(tmp_path):
    source = {
        'id': 'n1-t4', 'name': 'N1 T4', 'type': 'page',
        'url': 'https://lab.example.test/sitemap.xml',
        'article_hosts': ['lab.example.test'], 'adapter': 'sitemap',
        'adapter_config': {'url_pattern': r'/news/', 'initial_backfill_limit': 3, 'max_items_per_run': 10},
    }
    idx_t1 = _sitemapindex(('https://lab.example.test/sm-2026-12.xml', '2026-12-19'))
    sm_dec = _urlset(('https://lab.example.test/news/dec-1', '2026-12-19'))

    idx_t4 = _sitemapindex(
        ('https://lab.example.test/sm-2027-01.xml', '2027-01-05'),
        ('https://lab.example.test/sm-2026-12.xml', '2026-12-19'),
    )
    # New monthly shard with 5 unseen URLs: only top 3 by lastmod desc should be admitted, bottom 2 baseline_only.
    sm_jan = _urlset(
        ('https://lab.example.test/news/jan-1', '2027-01-01'),
        ('https://lab.example.test/news/jan-5', '2027-01-05'),
        ('https://lab.example.test/news/jan-2', '2027-01-02'),
        ('https://lab.example.test/news/jan-4', '2027-01-04'),
        ('https://lab.example.test/news/jan-3', '2027-01-03'),
    )
    store_path = tmp_path / 'first_seen.json'
    s1 = FirstSeenStore(store_path)
    out1 = collect_sitemap(
        source,
        fetch_fn=lambda u, **kw: idx_t1 if u.endswith('/sitemap.xml') else sm_dec,
        now=NOW,
        first_seen_store=s1,
    )
    s1.save()
    assert [e['url'] for e in out1] == ['https://lab.example.test/news/dec-1']

    s4 = FirstSeenStore(store_path)
    out4 = collect_sitemap(
        source,
        fetch_fn=lambda u, **kw: idx_t4 if u.endswith('/sitemap.xml') else (
            sm_jan if u.endswith('/sm-2027-01.xml') else sm_dec
        ),
        now=NOW + timedelta(days=15),
        first_seen_store=s4,
    )
    s4.save()
    urls4 = {e['url'] for e in out4}
    assert {'https://lab.example.test/news/jan-5', 'https://lab.example.test/news/jan-4',
            'https://lab.example.test/news/jan-3'}.issubset(urls4)
    assert 'https://lab.example.test/news/jan-2' not in urls4
    assert 'https://lab.example.test/news/jan-1' not in urls4
    assert s4.get_entry('n1-t4', 'https://lab.example.test/news/jan-2')['baseline_only'] is True
    assert s4.get_entry('n1-t4', 'https://lab.example.test/news/jan-1')['baseline_only'] is True


def test_n1_t5_healthy_sibling_admits_new_article_when_other_child_fails(tmp_path):
    source = {
        'id': 'n1-t5', 'name': 'N1 T5', 'type': 'page',
        'url': 'https://lab.example.test/sitemap.xml',
        'article_hosts': ['lab.example.test'], 'adapter': 'sitemap',
        'adapter_config': {'url_pattern': r'/news/', 'initial_backfill_limit': 5, 'max_items_per_run': 10},
    }
    idx = _sitemapindex(
        ('https://lab.example.test/sm-a.xml', '2026-12-19'),
        ('https://lab.example.test/sm-b.xml', '2026-12-18'),
    )
    sm_a_t1 = _urlset(('https://lab.example.test/news/a-1', '2026-12-18'))
    sm_a_t5 = _urlset(
        ('https://lab.example.test/news/a-new2', '2026-12-19'),
        ('https://lab.example.test/news/a-1', '2026-12-18'),
    )
    sm_b = _urlset(('https://lab.example.test/news/b-1', '2026-12-18'))

    store_path = tmp_path / 'first_seen.json'
    s1 = FirstSeenStore(store_path)
    collect_sitemap(
        source,
        fetch_fn=lambda u, **kw: idx if u.endswith('/sitemap.xml') else (sm_a_t1 if u.endswith('/sm-a.xml') else sm_b),
        now=NOW,
        first_seen_store=s1,
    )
    s1.save()

    # T5: sibling B fails, healthy sibling A publishes a-new2 -> a-new2 MUST be admitted!
    s5 = FirstSeenStore(store_path)
    out5 = collect_sitemap(
        source,
        fetch_fn=lambda u, **kw: idx if u.endswith('/sitemap.xml') else (
            sm_a_t5 if u.endswith('/sm-a.xml') else (_ for _ in ()).throw(http.FetchFailure('timeout'))
        ),
        now=NOW + timedelta(hours=1),
        first_seen_store=s5,
    )
    s5.save()
    assert 'https://lab.example.test/news/a-new2' in {e['url'] for e in out5}
    assert s5.get_entry('n1-t5', 'https://lab.example.test/news/a-new2')['baseline_only'] is False
    assert 'https://lab.example.test/sm-b.xml' in s5.failed_sitemaps('n1-t5')

    # T6: B recovers -> a-new2 remains admitted, B cleared from failed_sitemaps.
    s6 = FirstSeenStore(store_path)
    out6 = collect_sitemap(
        source,
        fetch_fn=lambda u, **kw: idx if u.endswith('/sitemap.xml') else (sm_a_t5 if u.endswith('/sm-a.xml') else sm_b),
        now=NOW + timedelta(hours=2),
        first_seen_store=s6,
    )
    s6.save()
    assert 'https://lab.example.test/news/a-new2' in {e['url'] for e in out6}
    assert s6.failed_sitemaps('n1-t5') == set()


def test_n1_n3_completed_sitemaps_bounded_and_oserror_does_not_overwrite_store(tmp_path, monkeypatch):
    store_path = tmp_path / 'first_seen.json'
    s = FirstSeenStore(store_path)
    for i in range(MAX_COMPLETED_SITEMAPS_PER_SOURCE + 40):
        s.mark_sitemap_completed('many-sm', f'https://lab.example.test/sm-{i}.xml')
    s.save()
    reloaded = FirstSeenStore(store_path)
    assert len(reloaded.completed_sitemaps('many-sm')) == MAX_COMPLETED_SITEMAPS_PER_SOURCE
    assert f'https://lab.example.test/sm-{MAX_COMPLETED_SITEMAPS_PER_SOURCE + 39}.xml' in reloaded.completed_sitemaps('many-sm')

    # N3: Permission/OSError on read MUST NOT create .corrupt or overwrite existing file on save().
    original_bytes = store_path.read_bytes()
    real_read_bytes = Path.read_bytes

    def fail_read(self):
        if self == store_path:
            raise PermissionError('simulated EACCES')
        return real_read_bytes(self)

    monkeypatch.setattr(Path, 'read_bytes', fail_read)
    locked = FirstSeenStore(store_path)
    assert not (tmp_path / 'first_seen.json.corrupt').exists()
    locked.record('many-sm', 'https://lab.example.test/news/new-1', NOW.isoformat(timespec='seconds'))
    with pytest.raises(OSError, match='refusing to overwrite'):
        locked.save()
    monkeypatch.undo()
    assert store_path.read_bytes() == original_bytes


# ---------------------------------------------------------------------------
# 2. N2: Per-hop redirect deadline clamping in request_restricted & core.py
# ---------------------------------------------------------------------------

def test_n2_request_restricted_clamps_each_redirect_hop_and_raises_budget_exhausted(monkeypatch):
    clock = [100.0]
    seen_max_times: list[str] = []

    def fake_run(cmd, **kwargs):
        mt = cmd[cmd.index('--max-time') + 1]
        seen_max_times.append(mt)
        fd = int(cmd[cmd.index('-D') + 1].rsplit('/', 1)[1])
        if cmd[-1].endswith('/hop0'):
            clock[0] += 12.0  # remaining becomes 18.0
            os.write(fd, b'HTTP/2 302\r\nLocation: /hop1\r\n\r\n')
            return subprocess.CompletedProcess(cmd, 0, b'', b'')
        if cmd[-1].endswith('/hop1'):
            clock[0] += 13.5  # remaining becomes 4.5
            os.write(fd, b'HTTP/2 302\r\nLocation: /hop2\r\n\r\n')
            return subprocess.CompletedProcess(cmd, 0, b'', b'')
        if cmd[-1].endswith('/hop2'):
            clock[0] += 5.0  # remaining becomes -0.5 -> next hop MUST abort before curl!
            os.write(fd, b'HTTP/2 302\r\nLocation: /hop3\r\n\r\n')
            return subprocess.CompletedProcess(cmd, 0, b'', b'')
        raise AssertionError('must not reach hop3 after deadline expired')

    monkeypatch.setattr(http.subprocess, 'run', fake_run)
    with pytest.raises(BudgetExhausted):
        http.request_restricted(
            'https://allowed.example.test/hop0',
            allowed_hosts=['allowed.example.test'],
            timeout=25,
            deadline=130.0,
            monotonic=lambda: clock[0],
        )
    # Hop 0: min(25, 30) = 25; Hop 1: min(25, 18) = 18; Hop 2: min(25, 4.5) = 4.5; Hop 3 aborted!
    assert seen_max_times == ['25', '18', '4.5']

    # Curl timeout exit code 28 at/past deadline also maps to BudgetExhausted.
    clock2 = [50.0]

    def fake_timeout(cmd, **kwargs):
        clock2[0] = 65.0
        return subprocess.CompletedProcess(cmd, 28, b'', b'')

    monkeypatch.setattr(http.subprocess, 'run', fake_timeout)
    with pytest.raises(BudgetExhausted):
        http.request_restricted(
            'https://allowed.example.test/slow',
            allowed_hosts=['allowed.example.test'],
            timeout=25,
            deadline=60.0,
            monotonic=lambda: clock2[0],
        )


def test_n2_remote_items_passes_deadline_to_default_restricted_fetcher(tmp_path, monkeypatch):
    seen_deadlines: list[float | None] = []
    clock = [1000.0]

    def fake_restricted(url, headers=None, **kwargs):
        seen_deadlines.append(kwargs.get('deadline'))
        raise BudgetExhausted()

    monkeypatch.setattr(http, 'request_restricted', fake_restricted)
    sources = [
        ('tools', {
            'id': 'sm-budget', 'name': 'SM Budget', 'type': 'page',
            'url': 'https://sm.example.test/sitemap.xml',
            'article_hosts': ['sm.example.test'], 'adapter': 'sitemap',
            'adapter_config': {'url_pattern': r'/news/'},
        }),
    ]
    _, statuses = core.remote_items(
        sources, NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'cache',
        http_get=core.default_http_get,
        new_adapter_budget_seconds=45.0,
        monotonic=lambda: clock[0],
    )
    assert seen_deadlines == [1045.0]
    assert statuses[0]['budget_skipped'] is True


# ---------------------------------------------------------------------------
# 3. Schema & 12-source channels.json contract verification
# ---------------------------------------------------------------------------

def test_channels_json_has_12_llm_sources_and_migrated_google_openai():
    cfg = load_channels()
    by_slug = {c['slug']: c['sources'] for c in cfg['channels']}
    tech_ids = {s['id'] for s in by_slug['tech-ai']}
    tools_by_id = {s['id']: s for s in by_slug['tools']}

    assert 'google-blog' not in tech_ids
    assert 'openai-blog' not in tech_ids
    assert tools_by_id['google-blog']['url'] == 'https://blog.google/innovation-and-ai/technology/ai/rss/'
    assert tools_by_id['openai-blog']['url'] == 'https://openai.com/news/rss.xml'

    expected_official = {
        'google-blog', 'openai-blog', 'claude-dev', 'anthropic-official', 'anthropic-engineering',
        'openai-dev-blog', 'google-deepmind', 'google-developers', 'kimi-blog', 'qwen-blog', 'zhipu-research',
    }
    expected_cookbook = {'claude-cookbooks', 'openai-cookbook'}
    expected_oss = {'github-trending', 'selfhst', 'itsfoss', 'mcp-blog', 'duckdb-blog'}

    assert {sid for sid, s in tools_by_id.items() if s.get('source_group') == 'official-blog'} == expected_official
    assert {sid for sid, s in tools_by_id.items() if s.get('source_group') == 'cookbook'} == expected_cookbook
    assert {sid for sid, s in tools_by_id.items() if s.get('source_group') == 'oss-tools'} == expected_oss

    assert zh_hint_source_ids() == frozenset({
        'openai-dev-blog', 'qwen-blog', 'zhipu-research',
        'meituan-tech', 'wallstreetcn', 'sspai', 'ifanr', 'bbc-zh', 'dw-zh',
        'twreporter', 'stats-gov-cn',
    })
    assert summary_only_source_ids() == frozenset()
    assert 'qwen-blog' not in require_full_source_ids()
    assert source_adapter(tools_by_id['qwen-blog']) == 'qwen_api'
    assert tools_by_id['qwen-blog']['adapter_config'].get('provides_blocks') is True
    assert tools_by_id['qwen-blog']['adapter_config'].get('max_items_per_run') == 5
    assert 'summary_only' not in tools_by_id['qwen-blog']['adapter_config']
    assert source_adapter(tools_by_id['anthropic-official']) == 'sitemap'
    assert source_adapter(tools_by_id['claude-cookbooks']) == 'cookbook_registry'
    assert source_adapter(tools_by_id['openai-cookbook']) == 'cookbook_registry'
    assert source_channel('google-blog') == 'tools'
    assert source_channel('openai-blog') == 'tools'


def test_schema_summary_only_exclusions_registry_host_lock_and_scoped_host_sharing(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, 'HERE', tmp_path)

    def load_sources(*sources):
        schema._load.cache_clear()
        cfg = {'channels': [{'slug': 'tools', 'name': '工具', 'order': 1, 'sources': list(sources)}], 'excluded_sources': []}
        (tmp_path / 'channels.json').write_text(json.dumps(cfg), encoding='utf-8')
        return schema.load_channels()

    try:
        # Valid: distinct path-scoped sources sharing developers.openai.com.
        load_sources(
            {
                'id': 'dev-blog', 'name': 'Dev Blog', 'type': 'page', 'adapter': 'html_list',
                'url': 'https://developers.openai.com/zh-Hans/blog',
                'article_hosts': ['developers.openai.com'],
                'adapter_config': {'url_pattern': r'^https://developers\.openai\.com/zh-Hans/blog/[^/?#]+'},
            },
            {
                'id': 'dev-cb', 'name': 'Dev CB', 'type': 'page', 'adapter': 'cookbook_registry',
                'url': 'https://developers.openai.com/cookbook',
                'article_hosts': ['developers.openai.com'],
                'adapter_config': {
                    'registry_url': 'https://raw.githubusercontent.com/openai/openai-cookbook/main/registry.yaml',
                    'render_url_template': 'https://developers.openai.com/cookbook/{path_no_ext}',
                },
            },
        )

        # Invalid: summary_only + require_full conflict.
        with pytest.raises(schema.ContractError, match='summary_only=true 与 require_full=true 互斥'):
            load_sources({
                'id': 'bad-so-rf', 'type': 'feed', 'url': 'https://qwen.ai/rss',
                'adapter_config': {'summary_only': True, 'require_full': True},
            })

        # Invalid: summary_only + provides_blocks conflict.
        with pytest.raises(schema.ContractError, match='summary_only=true 与 provides_blocks=true 互斥'):
            load_sources({
                'id': 'bad-so-pb', 'type': 'feed', 'url': 'https://qwen.ai/rss',
                'adapter_config': {'summary_only': True, 'provides_blocks': True},
            })

        # Invalid: cookbook_registry with non-raw.githubusercontent.com registry_url.
        with pytest.raises(schema.ContractError, match='raw.githubusercontent.com'):
            load_sources({
                'id': 'bad-reg-host', 'type': 'page', 'adapter': 'cookbook_registry',
                'url': 'https://platform.claude.com/cookbook/',
                'article_hosts': ['platform.claude.com'],
                'adapter_config': {
                    'registry_url': 'https://evil.example.test/registry.yaml',
                    'render_url_template': 'https://platform.claude.com/cookbook/{path_slug}',
                },
            })

        # Invalid: two scoped sources with identical url_pattern on same host.
        with pytest.raises(schema.ContractError, match='article_hosts.*重复'):
            load_sources(
                {
                    'id': 'dup-a', 'type': 'page', 'adapter': 'html_list',
                    'url': 'https://developers.openai.com/blog',
                    'article_hosts': ['developers.openai.com'],
                    'adapter_config': {'url_pattern': r'/blog/'},
                },
                {
                    'id': 'dup-b', 'type': 'page', 'adapter': 'html_list',
                    'url': 'https://developers.openai.com/blog',
                    'article_hosts': ['developers.openai.com'],
                    'adapter_config': {'url_pattern': r'/blog/'},
                },
            )

        # Runtime guard in cookbook_registry also rejects arbitrary hosts (not just api.github.com).
        with pytest.raises(http.FetchFailure) as caught:
            collect_cookbook_registry(
                {
                    'id': 'bad-rt', 'name': 'Bad', 'type': 'page', 'url': 'https://platform.claude.com/cookbook/',
                    'article_hosts': ['platform.claude.com'], 'adapter': 'cookbook_registry',
                    'adapter_config': {
                        'registry_url': 'https://attacker.example.test/registry.yaml',
                        'render_url_template': 'https://platform.claude.com/cookbook/{path_slug}',
                    },
                },
                fetch_fn=lambda *a, **kw: b'',
                now=NOW,
            )
        assert caught.value.code == 'host_not_allowed'
    finally:
        schema._load.cache_clear()


# ---------------------------------------------------------------------------
# 4. D1: Native zh technical blog whitelist vs regular news 3-word English gate
# ---------------------------------------------------------------------------

def test_d1_whitelisted_zh_hint_blog_passes_tech_terms_and_blocks_english_prose():
    assert 'openai-dev-blog' in zh_hint_sources()
    assert 'zhipu-research' in zh_hint_sources()
    assert 'bbc-world' not in zh_hint_sources()

    # Positive 1: Chinese developer blog with multi-word English product/tech terms + CLI + path.
    blocks = [
        {'type': 'p', 'text': '本文介绍如何使用 OpenAI Function Calling、Responses API 与 Agentic Coding 工作流构建编码助手。'},
        {'type': 'pre', 'text': 'uv run pytest -q tests/test_agent.py'},
        {'type': 'p', 'text': '配置文件路径为 ./config/agent.yaml，支持在本地运行与验证。'},
        {'type': 'img', 'src': 'https://developers.openai.com/img/arch.png', 'alt': 'Untranslated English diagram caption explaining the whole pipeline.'},
    ]
    zh_blog = _news_item(
        'openai-dev-blog', 'tools', 'dev-1',
        title='使用 OpenAI Function Calling 与 Responses API 打造工程智能体',
        summary='详解 OpenAI Function Calling、Codex CLI 与本地测试工作流。',
        blocks=blocks,
        lang='zh',
    )
    assert native_title(zh_blog) is True
    assert native_summary(zh_blog) is True
    assert native_body(zh_blog) is True
    assert needs_translation(zh_blog) is False
    assert web_language(zh_blog) == 'zh'
    assert requires_chinese_release(zh_blog) is False

    pub_site = site_item(zh_blog)
    pub_push = public_item(zh_blog)
    assert pub_site is not None and pub_push is not None
    assert pub_site['translated'] is False
    assert pub_site['chinese_release'] is True
    assert len(pub_site['blocks']) == 4
    # English prose image alt MUST still be stripped on public output.
    assert 'alt' not in pub_site['blocks'][3]
    assert 'alt' not in pub_push['blocks'][3]

    # Positive 2: Short English proper product title ("Qwen3-Coder: Agentic Coding") with genuine Chinese body.
    short_en_title_blog = _news_item(
        'zhipu-research', 'tools', 'zp-1',
        title='GLM-5: Agentic Coding',
        summary='智谱发布新一代开源代码模型，面向长上下文与工具调用优化。',
        blocks=[{'type': 'p', 'text': '我们在多语言代码基准上评测了 GLM-5 与 OpenAI Function Calling 兼容接口的表现。'}],
        lang='zh',
    )
    assert native_title(short_en_title_blog) is True
    assert needs_translation(short_en_title_blog) is False
    assert web_language(short_en_title_blog) == 'zh'
    assert site_item(short_en_title_blog)['title'] == 'GLM-5: Agentic Coding'

    # Negative 1 (Red-team): Whitelisted zh-hint blog containing untranslated English prose paragraph -> BLOCKED!
    mixed_en = _news_item(
        'openai-dev-blog', 'tools', 'dev-leak',
        title='发布公告：新增调试能力',
        summary='本次更新带来全新调试能力。',
        blocks=[
            {'type': 'p', 'text': '这是一段中文导语。'},
            {'type': 'p', 'text': 'This entire English paragraph was never translated and must never reach the public site.'},
        ],
        lang='zh',
    )
    assert native_body(mixed_en) is False
    assert needs_translation(mixed_en) is True
    assert web_language(mixed_en) == 'mul'
    assert requires_chinese_release(mixed_en) is True
    assert site_item(mixed_en) is None
    assert public_item(mixed_en) is None

    # Negative 2 (Red-team): Pure English article on whitelisted zh-hint source -> BLOCKED!
    pure_en = _news_item(
        'zhipu-research', 'tools', 'zp-en',
        title='Qwen3-Coder: Agentic Coding',
        summary='We are launching a new coding model for enterprise teams today.',
        blocks=[{'type': 'p', 'text': 'Today we introduce our latest model with improved reasoning accuracy.'}],
        lang='zh',
    )
    assert native_title(pure_en) is False
    assert native_summary(pure_en) is False
    assert native_body(pure_en) is False
    assert site_item(pure_en) is None
    assert public_item(pure_en) is None

    # Negative 3 (Red-team): Regular news source (NOT lang_hint=='zh') STILL enforces strict 3-word English gate!
    regular_news = _news_item(
        'openai-blog', 'tools', 'reg-3w',
        title='使用 OpenAI Function Calling 与 Responses API 打造工程智能体',
        summary='详解 OpenAI Function Calling 与本地工作流。',
        blocks=[{'type': 'p', 'text': '本文介绍 OpenAI Function Calling 接口的具体用法。'}],
        lang='zh',
    )
    assert native_title(regular_news) is False
    assert native_summary(regular_news) is False
    assert native_body(regular_news) is False
    assert needs_translation(regular_news) is True
    assert web_language(regular_news) == 'mul'


def test_d1_core_remote_items_marks_lang_hint_zh_even_with_english_product_title(tmp_path):
    body_html = (
        '<article><div class="post-content">'
        '<p>' + '我们开源了 Qwen3-Coder 模型，支持 Agentic Coding 与 OpenAI Function Calling，并在多文件仓库任务中持续优化。' * 12 + '</p>'
        '</div></article>'
    )
    payload = json.dumps({
        'success': True,
        'data': {
            'articles': [{
                'id': 'uuid-qwen3-coder',
                'type': 'qwen_ai',
                'title': 'Qwen3-Coder: Agentic Coding',
                'path': 'qwen3-coder',
                'language': 'zh-CN',
                'content': body_html,
                'extra': {
                    'date': '2026-12-19T16:00:00+08:00',
                    'introduction': '我们开源了 Qwen3-Coder 模型，支持 Agentic Coding 与 OpenAI Function Calling。',
                },
            }],
        },
    }, ensure_ascii=False).encode('utf-8')
    qwen_cfg = next(s for c in load_channels()['channels'] for s in c['sources'] if s['id'] == 'qwen-blog')
    items, _ = core.remote_items(
        [('tools', qwen_cfg)], NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'cache',
        http_get=lambda u, _: payload,
    )
    assert len(items) == 1
    assert items[0]['lang'] == 'zh'
    assert items[0]['web_body_source'] == 'article'
    assert items[0]['blocks']
    assert items[0]['id'] == 'qwen-blog:https://qwen.ai/blog?id=qwen3-coder'
    assert items[0]['url'] == 'https://qwen.ai/blog?id=qwen3-coder'


# ---------------------------------------------------------------------------
# 5. D4 / B7: summary_only whitelist projection vs non-whitelisted summary
# ---------------------------------------------------------------------------

def test_d4_qwen_summary_only_skips_extraction_and_publishes_while_non_whitelist_blocked(tmp_path, monkeypatch):
    from rebang import chinese_news as cn_mod

    qwen_rss = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel><title>Qwen</title>'
        '<item><title>Qwen3-Coder: Agentic Coding</title>'
        '<link>https://qwen.ai/blog?id=qwen3-coder</link><guid>q-1</guid>'
        '<pubDate>Sat, 19 Dec 2026 08:00:00 +0000</pubDate>'
        '<description>通义千问开源 Qwen3-Coder，面向 Agentic Coding 与多文件协作提供原生工具调用支持。</description>'
        '</item></channel></rss>'
    ).encode('utf-8')

    qwen_cfg = {
        'id': 'qwen-blog', 'name': '通义千问 Qwen', 'type': 'feed', 'adapter': 'rss_atom',
        'url': 'https://qwen.ai/research/rss?language=zh-CN', 'stability': 'mid',
        'source_group': 'official-blog', 'lang_hint': 'zh', 'article_hosts': ['qwen.ai'],
        'adapter_config': {'summary_only': True},
    }
    fake_channels = {
        'schema': 'rebang.channels/1',
        'channels': [{'slug': 'tools', 'name': '工具与项目', 'order': 1, 'sources': [qwen_cfg]}],
        'excluded_sources': [],
        'highlights': {'source_id': 'hot-daily', 'name': '今日重点'},
    }
    monkeypatch.setattr(core, 'load_channels', lambda: fake_channels)
    monkeypatch.setattr(cn_mod, 'summary_only_sources', lambda: frozenset({'qwen-blog'}))
    monkeypatch.setattr(core, 'telegram_sources', lambda: [])

    fetched_urls: list[str] = []

    def fake_get(url, now):
        fetched_urls.append(url)
        if url == qwen_cfg['url']:
            return qwen_rss
        raise AssertionError(f'summary_only source MUST skip article extraction: {url}')

    env = core.collect(
        NOW, fetch=True, db=tmp_path / 'no.db', cache=tmp_path / 'cache',
        http_get=fake_get, inbox_loader=lambda _: [], translator=None,
    )
    assert fetched_urls == [qwen_cfg['url']]
    assert validate_items_envelope(env) == []
    assert len(env['items']) == 1
    qitem = env['items'][0]
    assert qitem['web_body_source'] == 'summary_only'
    assert qitem['lang'] == 'zh'

    pub = site_item(qitem)
    push = public_item(qitem)
    assert pub is not None and push is not None
    assert pub['title'] == 'Qwen3-Coder: Agentic Coding'
    assert 'Agentic Coding' in pub['summary']
    assert pub['url'] == 'https://qwen.ai/blog?id=qwen3-coder'
    assert pub['chinese_release'] is True
    assert push.get('web_body_pending') is not True
    assert orig_text_payload(qitem, {**pub, 'translated': True}) is None

    # Red-team: qwen-blog without URL or without summary -> blocked!
    assert site_item({**qitem, 'url': ''}) is None
    assert public_item({**qitem, 'url': ''}) is None
    assert site_item({**qitem, 'summary': ''}) is None
    assert public_item({**qitem, 'summary': ''}) is None

    # Red-team: qwen-blog with untranslated English summary -> blocked!
    qwen_en = {
        **qitem,
        'title': 'New model announcement for global developers',
        'summary': 'We are releasing a brand new model with strong coding benchmarks today.',
        'body': 'We are releasing a brand new model with strong coding benchmarks today.',
    }
    assert site_item(qwen_en) is None
    assert public_item(qwen_en) is None

    # Red-team: Non-whitelisted source with web_body_source='summary' OR spoofed 'summary_only' -> 100% blocked!
    for spoof_source in ('summary', 'summary_only'):
        non_wl = _news_item(
            'openai-blog', 'tools', f'spoof-{spoof_source}',
            title='English headline',
            summary='English summary.',
            body='English summary.',
            lang='en',
            web_body_source=spoof_source,
            translated=True,
            translation={
                'title': '中文标题',
                'summary': '中文摘要内容。',
                'summary_source': 'English summary.',
                'engine': 'deepseek-flash',
                'label': '机器翻译',
            },
        )
        assert site_item(non_wl) is None
        assert public_item(non_wl) is None

    # Even with lang='zh', spoofed web_body_source='summary_only' on non-whitelisted source is blocked!
    zh_spoof = _news_item(
        'bbc-world', 'current', 'spoof-zh',
        title='中文伪造标题',
        summary='中文伪造摘要。',
        body='中文伪造摘要。',
        lang='zh',
        web_body_source='summary_only',
    )
    assert site_item(zh_spoof) is None
    assert public_item(zh_spoof) is None


# ---------------------------------------------------------------------------
# 6. B2: Channel migration compatibility, meta.json coverage & brief regression
# ---------------------------------------------------------------------------

def test_b2_builder_migrates_legacy_tech_ai_google_openai_without_dropping(tmp_path, monkeypatch):
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    out_dir = tmp_path / 'site'
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report, **kw: report.update(archive='skip'))

    # Simulate transition-window ingest snapshot where google-blog & openai-blog still carry channel='tech-ai'!
    legacy_items = [
        _news_item(
            'google-blog', 'tech-ai', 'old-1',
            title='谷歌发布新一代模型工具链',
            summary='谷歌官博介绍最新推理优化能力。',
            blocks=[{'type': 'p', 'text': '谷歌官博详细介绍推理加速与开发接口更新。'}],
            lang='zh',
        ),
        _news_item(
            'openai-blog', 'tech-ai', 'old-2',
            title='开放人工智能发布模型安全报告',
            summary='官博公布红队评测结果与防护策略。',
            blocks=[{'type': 'p', 'text': '报告涵盖多项合成安全评测与边界防护细节。'}],
            lang='zh',
        ),
        _news_item(
            'qwen-blog', 'tools', 'q-1',
            title='Qwen3-Coder：智能体编程发布',
            summary='通义千问开源面向 Agentic Coding 的代码大模型。',
            blocks=[{'type': 'p', 'text': '通义千问开源面向 Agentic Coding 的代码大模型，完整支持多文件协作与工具调用。'}],
            lang='zh',
        ),
        _news_item(
            'anthropic-official', 'tools', 'ant-1',
            title='研究团队发布模型评测框架',
            summary='新框架支持离线可重复基准测试。',
            blocks=[{'type': 'p', 'text': '本文介绍自动化评测流水线与回归门槛设计。'}],
            lang='zh',
        ),
    ]
    envelope = {
        'schema': 'rebang.items/1',
        'producer': 'ingest',
        'generated_at': NOW.isoformat(timespec='seconds'),
        'items': legacy_items,
        'sources': [
            {'id': 'google-blog', 'name': 'Google Blog', 'channel': 'tech-ai', 'status': 'error', 'count': 0},
        ],
    }
    (in_dir / 'ingest.json').write_text(json.dumps(envelope, ensure_ascii=False), encoding='utf-8')

    report = builder.build(out_dir, in_dir, now=NOW, hot_archive_dir=tmp_path / 'hot')
    # Zero dropped items!
    assert report['files'][0]['dropped'] == 0
    assert report['news'] == 4

    tools_page = json.loads((out_dir / 'data' / 'channel' / 'tools' / 'page-1.json').read_text(encoding='utf-8'))
    tools_ids = {i['id'] for i in tools_page['items']}
    assert tools_ids == {'google-blog:old-1', 'openai-blog:old-2', 'qwen-blog:q-1', 'anthropic-official:ant-1'}
    assert all(i['channel'] == 'tools' for i in tools_page['items'])

    meta = json.loads((out_dir / 'data' / 'meta.json').read_text(encoding='utf-8'))
    tools_meta = next(c for c in meta['channels'] if c['slug'] == 'tools')
    tech_meta = next(c for c in meta['channels'] if c['slug'] == 'tech-ai')
    assert '官博' in tools_meta['desc'] and 'Cookbook' in tools_meta['desc']
    # Unavailable status for google-blog also migrated from tech-ai -> tools!
    assert any(u['id'] == 'google-blog' for u in tools_meta['unavailable'])
    assert not any(u['id'] == 'google-blog' for u in tech_meta['unavailable'])
    # All new page discovery sources present in source_platforms.
    for sid in ('anthropic-official', 'openai-dev-blog', 'kimi-blog', 'zhipu-research',
                'claude-cookbooks', 'openai-cookbook'):
        assert tools_meta['source_platforms'][sid] == 'page'


def test_b2_daily_brief_balanced_with_15_tools_sources_and_migrated_google_openai(tmp_path):
    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    all_items = []
    # 18 tools sources (3 items each = 54 tools items, including legacy tech-ai channel on google-blog/openai-blog)
    tools_sources = [s['id'] for c in load_channels()['channels'] if c['slug'] == 'tools' for s in c['sources']]
    assert len(tools_sources) == 18
    for s_idx, sid in enumerate(tools_sources):
        ch = 'tech-ai' if sid in ('google-blog', 'openai-blog') else 'tools'
        wbs = 'article'
        for j in range(3):
            all_items.append(_news_item(
                sid, ch, f'b-{j}',
                title=f'工具与模型更新第 {s_idx}-{j} 期发布说明',
                summary=f'第 {s_idx}-{j} 条合成中文摘要，介绍模型能力提升与工程实践工具链改进。',
                body=f'第 {s_idx}-{j} 条合成中文正文，详述架构设计与离线评测指标。',
                blocks=None if wbs == 'summary_only' else [{'type': 'p', 'text': f'第 {s_idx}-{j} 条合成中文正文，详述架构设计与离线评测指标。'}],
                lang='zh',
                web_body_source=wbs,
                hours_ago=1 + j * 0.5,
            ))
    # Other 4 channels
    for slug, sid in (('tech-ai', 'mit-news-ai'), ('finance', 'chattymoney'),
                      ('digital', 'apple-newsroom'), ('current', 'cna-world')):
        for j in range(3):
            all_items.append(_news_item(
                sid, slug, f'o-{j}',
                title=f'{slug} 频道重点新闻第 {j} 条',
                summary=f'{slug} 频道第 {j} 条完整中文新闻摘要，覆盖核心行业动态与数据变化。',
                blocks=[{'type': 'p', 'text': f'{slug} 频道第 {j} 条完整中文正文，提供完整背景信息。'}],
                lang='zh',
                hours_ago=2 + j * 0.5,
            ))

    envelope = {
        'schema': 'rebang.items/1',
        'producer': 'ingest',
        'generated_at': NOW.isoformat(timespec='seconds'),
        'items': all_items,
    }
    (in_dir / 'ingest.json').write_text(json.dumps(envelope, ensure_ascii=False), encoding='utf-8')

    _, picked_channels, stats = brief_gen.select_candidates(in_dir, now=NOW)
    assert len(picked_channels) <= brief_gen.MAX_CHANNEL_CANDIDATES
    # First 5 slots cover all 5 channels in fixed CHANNEL_BUCKET_ORDER.
    assert [c['channel_slug'] for c in picked_channels[:5]] == list(brief_gen.CHANNEL_BUCKET_ORDER)
    # Every single source respects MAX_CHANNEL_PER_SOURCE == 2.
    per_source: dict[str, int] = {}
    for c in picked_channels:
        per_source[c['source_id']] = per_source.get(c['source_id'], 0) + 1
    assert max(per_source.values()) <= brief_gen.MAX_CHANNEL_PER_SOURCE
    # Migrated google-blog / openai-blog are accounted under tools, not tech-ai.
    for c in picked_channels:
        if c['source_id'] in ('google-blog', 'openai-blog'):
            assert c['channel_slug'] == 'tools'
    assert stats['channel_slug_counts']['tools'] >= 5


def test_restricted_fetcher_retries_once_on_transient_network_and_respects_budget(tmp_path, monkeypatch):
    """受限适配器（如 claude-cookbooks）遇瞬时 network/timeout 最多重试 1 次；非瞬时错误与预算不足绝不重试。"""
    sample_yaml = (
        "- title: Managed Agent Review\n"
        "  path: managed_agents/review.ipynb\n"
        "  date: 2026-12-20\n"
        "  description: Code review cookbook.\n"
    ).encode('utf-8')
    cookbook_source = ('tools', {
        'id': 'claude-cookbooks',
        'name': 'Claude Cookbooks',
        'type': 'page',
        'url': 'https://platform.claude.com/cookbook/',
        'article_hosts': ['platform.claude.com'],
        'adapter': 'cookbook_registry',
        'adapter_config': {
            'registry_url': 'https://raw.githubusercontent.com/anthropics/claude-cookbooks/main/registry.yaml',
            'render_url_template': 'https://platform.claude.com/cookbook/{path_slug}',
            'since': '2026-12-19',
            'initial_backfill_limit': 5,
            'max_items_per_run': 5,
        },
    })

    # 1) First attempt raises transient network, second succeeds -> status=ok, 1 sleep.
    attempts = []
    sleeps = []

    def flaky_network(url, headers=None, **kwargs):
        attempts.append(url)
        if len(attempts) == 1:
            raise http.FetchFailure('network')
        return http.Response(200, {}, sample_yaml)

    monkeypatch.setattr(http, 'request_restricted', flaky_network)
    items, statuses = core.remote_items(
        [cookbook_source], NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'cache1',
        http_get=core.default_http_get,
        sleep=sleeps.append,
    )
    assert len(attempts) == 2
    assert sleeps == [core.RETRY_BACKOFF_SECONDS]
    assert statuses[0]['status'] == 'ok'
    assert statuses[0]['count'] == 1
    assert len(items) == 1

    # 2) Non-transient errors (blocked / host_not_allowed / response_too_large) must NEVER retry.
    for code in ('blocked', 'host_not_allowed', 'response_too_large'):
        bad_calls = []
        bad_sleeps = []

        def non_transient(url, headers=None, _code=code, **kwargs):
            bad_calls.append(url)
            raise http.FetchFailure(_code)

        monkeypatch.setattr(http, 'request_restricted', non_transient)
        _, st = core.remote_items(
            [cookbook_source], NOW, NOW - timedelta(days=14),
            fetch=True, cache=tmp_path / f'cache-{code}',
            http_get=core.default_http_get,
            sleep=bad_sleeps.append,
        )
        assert len(bad_calls) == 1
        assert bad_sleeps == []
        assert st[0]['status'] == 'error'
        assert st[0]['error'] == code

    # 3) Remaining budget <= RETRY_BACKOFF_SECONDS must NOT sleep or retry past deadline.
    tight_calls = []
    tight_sleeps = []
    clock = [100.0]

    def fail_tight(url, headers=None, **kwargs):
        tight_calls.append(url)
        clock[0] = 100.8  # deadline=101.0 -> rem=0.2 <= 0.5
        raise http.FetchFailure('network')

    monkeypatch.setattr(http, 'request_restricted', fail_tight)
    _, st_tight = core.remote_items(
        [cookbook_source], NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'cache-tight',
        http_get=core.default_http_get,
        sleep=tight_sleeps.append,
        new_adapter_budget_seconds=1.0,
        monotonic=lambda: clock[0],
    )
    assert len(tight_calls) == 1
    assert tight_sleeps == []
    assert st_tight[0]['status'] == 'error'
    assert st_tight[0]['error'] == 'network'

    # 4) Clock already past deadline on network error maps cleanly to budget_skipped without retrying.
    over_calls = []
    over_sleeps = []
    clock2 = [200.0]

    def fail_over(url, headers=None, **kwargs):
        over_calls.append(url)
        clock2[0] = 205.0  # deadline=201.0 -> rem=-4.0
        raise http.FetchFailure('network')

    monkeypatch.setattr(http, 'request_restricted', fail_over)
    _, st_over = core.remote_items(
        [cookbook_source], NOW, NOW - timedelta(days=14),
        fetch=True, cache=tmp_path / 'cache-over',
        http_get=core.default_http_get,
        sleep=over_sleeps.append,
        new_adapter_budget_seconds=1.0,
        monotonic=lambda: clock2[0],
    )
    assert len(over_calls) == 1
    assert over_sleeps == []
    assert st_over[0]['budget_skipped'] is True

