"""item:953 回归单测（100% 离线合成数据）：
1. 12 个已拍板停用源契约核对（8 电报 + blog-tualatrix 仅停博客保留 X + 3 X 账号）与健康低频源保护；
2. 18 个实测验通新源（9 频道源 + 9 博主源含 Gamers Nexus 油管兜底）配置、安全 since 与限额核对；
3. shiguang.ingest.http.check() 对完整 <article> 页面内嵌账户密码弹窗不误报 blocked，真实登录墙仍拦截；
4. 博客/油管 since + max_items_per_run + free_only 过滤 + full_translate 全文翻译进精读与付费篇优雅降级。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from rebang.bloggers import run as runmod
from rebang.bloggers.feed import feed_posts
from rebang.bloggers.youtube import channel_posts
from rebang.chinese_news import orig_text_payload, site_item
from rebang.contract import load_bloggers, load_channels, validate_item, validate_items_envelope
from rebang.translate import Cache, Translator
from shiguang.ingest import http
from shiguang.site import history

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.fromisoformat('2026-12-24T12:00:00+08:00')

DISABLED_TG = {
    'FinanceNewsDaily', 'HuaErJie1', 'se7enw', 'scitech_fans',
    'myBigCharacterPoster', 'pelosi3', 'freechinese', 'AwesomeChatGPT',
}
DISABLED_X = {'0xlangeai', 'liyue_ai', 'AYi_AInotes'}


def _platform(pid):
    return next(p for p in load_bloggers()['platforms'] if p['id'] == pid)


def _account(pid, handle):
    return next(a for a in _platform(pid)['accounts'] if a['handle'] == handle)


def test_12_disabled_sources_and_protected_low_freq_sources():
    bloggers = load_bloggers()
    by_plat = {p['id']: {a['handle'] for a in p['accounts']} for p in bloggers['platforms']}
    sources_json = {s['id'] for s in json.loads((ROOT / 'sources.json').read_text(encoding='utf-8'))['sources']}

    # 8 个电报源已从 bloggers.json 与 sources.json 移出，且留在 history.RETIRED / ALLOWED 保护旧归档
    assert not (DISABLED_TG & by_plat['telegram'])
    assert not (DISABLED_TG & sources_json)
    assert DISABLED_TG <= set(history.RETIRED)
    assert DISABLED_TG <= history.ALLOWED

    # 3 个 X 账号已停用
    assert not (DISABLED_X & by_plat['x'])

    # blog-tualatrix 仅停博客，严守保留 X 账号
    assert 'tualatrix' not in by_plat['blog']
    assert 'tualatrix' in by_plat['x']

    # 健康低频源严禁误删
    ch_sources = {s['id']: s for c in load_channels()['channels'] for s in c['sources']}
    for keep_ch in ('hamel-dev', 'mcp-blog', 'collabfund', 'cloudflare-ai'):
        assert keep_ch in ch_sources and ch_sources[keep_ch].get('enabled', True) is True
    assert 'lilianweng' in by_plat['blog']
    assert 'karpathy' in by_plat['x'] and 'karpathy' in by_plat['blog']
    assert 'UCXUPKJO5MZQN11PqgIvyuvQ' in by_plat['youtube']


def test_18_verified_new_sources_contract_and_cost_caps():
    channels = load_channels()
    by_id = {s['id']: (c['slug'], s) for c in channels['channels'] for s in c['sources']}

    # 9 个频道源（Gamers Nexus RSS 全明文 http:// 改走油管 UChIs72whgZI9w6d6FhwGGHA）
    expected_channels = {
        'epoch-ai': ('tech-ai', False, None),
        'metr': ('tech-ai', True, None),
        'quanta-magazine': ('tech-ai', False, None),
        'twreporter': ('current', False, 'zh'),
        'bellingcat': ('current', True, None),
        'fed-feds-notes': ('finance', False, None),
        'aswath-damodaran': ('finance', True, None),
        'stats-gov-cn': ('finance', False, 'zh'),
        'duckdb-blog': ('tools', True, None),
    }
    for sid, (slug, provides_blocks, lang_hint) in expected_channels.items():
        assert sid in by_id, f'missing channel source {sid}'
        got_slug, src = by_id[sid]
        assert got_slug == slug
        assert src.get('enabled', True) is True
        assert src.get('lang_hint') == lang_hint
        cfg = src.get('adapter_config') or {}
        assert cfg.get('since') == '2026-12-20'
        assert cfg.get('initial_backfill_limit') == 2
        if provides_blocks:
            assert cfg.get('provides_blocks') is True
            assert 'require_full' not in cfg
        else:
            assert cfg.get('require_full') is True
        if lang_hint is None:
            assert cfg.get('max_items_per_run') == 2
        else:
            assert cfg.get('max_items_per_run') <= 5
    assert by_id['duckdb-blog'][1].get('source_group') == 'oss-tools'
    assert by_id['epoch-ai'][1]['url'] == 'https://epoch.ai/atom.xml'

    # 9 个博主新源（3 博客 + 4 油管含 Gamers Nexus + 2 公众号）
    cp = _account('blog', 'construction-physics')
    assert cp['full_translate'] is True and cp['free_only'] is True
    assert cp['since'] == '2026-12-20' and cp['max_items_per_run'] == 2
    assert 'preview_policy' not in cp

    ct = _account('blog', 'chinatalk')
    assert ct['full_translate'] is True
    assert ct['since'] == '2026-12-20' and ct['max_items_per_run'] == 2
    assert 'preview_policy' not in ct

    sp = _account('blog', 'spaces-ac')
    assert sp['preview_policy'] == 'native_chinese' and sp['max_items_per_run'] <= 5

    for cid in (
        'UC1LpsuAUaKoMzzJSEt5WImw',  # Asianometry
        'UCXl4i9dYBrFOabk0xGmbkRA',  # Dwarkesh Patel
        'UC3Sv1JuKpbOx3csUO8FAo5g',  # 张小珺商业访谈录
        'UChIs72whgZI9w6d6FhwGGHA',  # Gamers Nexus
    ):
        acc = _account('youtube', cid)
        assert acc['since'] == '2026-12-20' and acc['max_items_per_run'] == 2

    for handle in ('海外独角兽', '暗涌 Waves'):
        acc = _account('wechat', handle)
        assert acc['method'] == 'wechat2rss-public-feed' and acc['login'] is False
        assert acc['feed'].startswith('https://wechat2rss.bestblogs.dev/feed/')


def test_http_check_allows_public_article_with_modal_password_but_blocks_real_login_wall():
    now_utc = datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc)
    # 类似 Quanta Magazine：>32KB 完整 <article> 页面内嵌账户弹窗 type='password'
    article_body = (
        b"<!doctype html><html><head><title>The Year Mathematics Changed</title></head><body>"
        b"<article><p>" + (b"Public science article prose paragraph. " * 1000) + b"</p></article>"
        b"<div class='modal'><input type='password' name='login_password'></div></body></html>"
    )
    http.check(http.Response(200, {}, article_body), now_utc)

    # 真实登录墙（无 <article> 或短页 / 登录标题 / cf-chl- / g-recaptcha）仍严格拦截
    for blocked in (
        b"<!doctype html><html><head><title>Log in</title></head><body><article>" + b"x" * 40000 + b"</article></body></html>",
        b"<!doctype html><html><head><title>Portal</title></head><body><form><input type='password'></form></body></html>",
        b"<!doctype html><html><head><title>Short</title></head><body><article><input type='password'></article></body></html>",
        b"<!doctype html><html><body><article>" + b"x" * 40000 + b"</article><div class='cf-chl-widget'></div></body></html>",
        b"<!doctype html><html><body><article>" + b"x" * 40000 + b"</article><div class='g-recaptcha'></div></body></html>",
    ):
        with pytest.raises(http.FetchFailure) as exc:
            http.check(http.Response(200, {}, blocked), now_utc)
        assert exc.value.code == 'blocked'


def test_blog_since_cap_free_only_and_paid_graceful_degrade():
    rss = b'''<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
    <channel><title>Substack Demo</title>
      <item>
        <title>Paid Only Essay</title>
        <link>https://example.test/p/paid</link>
        <guid>paid-1</guid>
        <pubDate>Wed, 23 Dec 2026 10:00:00 GMT</pubDate>
        <description><![CDATA[Short teaser]]></description>
        <content:encoded><![CDATA[<p>Intro paragraph.</p><div class="paywall"><p>This post is for paid subscribers only.</p></div>]]></content:encoded>
      </item>
      <item>
        <title>Free Essay Newest</title>
        <link>https://example.test/p/free-1</link>
        <guid>free-1</guid>
        <pubDate>Tue, 22 Dec 2026 10:00:00 GMT</pubDate>
        <description><![CDATA[Free teaser 1]]></description>
        <content:encoded><![CDATA[<p>First full paragraph of free essay one with detailed engineering analysis.</p><p>Second paragraph with concrete measurements and conclusions.</p>]]></content:encoded>
      </item>
      <item>
        <title>Free Essay Second</title>
        <link>https://example.test/p/free-2</link>
        <guid>free-2</guid>
        <pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate>
        <description><![CDATA[Free teaser 2]]></description>
        <content:encoded><![CDATA[<p>Second free essay content paragraph.</p>]]></content:encoded>
      </item>
      <item>
        <title>Free Essay Third Over Cap</title>
        <link>https://example.test/p/free-3</link>
        <guid>free-3</guid>
        <pubDate>Sun, 20 Dec 2026 10:00:00 GMT</pubDate>
        <description><![CDATA[Free teaser 3]]></description>
        <content:encoded><![CDATA[<p>Third free essay over max_items_per_run=2.</p>]]></content:encoded>
      </item>
      <item>
        <title>Old Essay Before Since</title>
        <link>https://example.test/p/old</link>
        <guid>old-1</guid>
        <pubDate>Fri, 18 Dec 2026 10:00:00 GMT</pubDate>
        <description><![CDATA[Old teaser]]></description>
        <content:encoded><![CDATA[<p>Old essay before 2026-12-20.</p>]]></content:encoded>
      </item>
    </channel></rss>'''

    # 1) Construction Physics (free_only=True, since=2026-12-20, max_items_per_run=2): 跳过付费篇与旧篇，最多 2 篇免费全文
    cp_posts = feed_posts(rss, _platform('blog'), _account('blog', 'construction-physics'), NOW.isoformat(), limit=10)
    assert [p['title'] for p in cp_posts] == ['Free Essay Newest', 'Free Essay Second']
    assert all(validate_item(p) == [] for p in cp_posts)
    assert all(p.get('subscription_preview') is not True and len(p['body']) > 30 for p in cp_posts)

    # 2) ChinaTalk (full_translate=True, not free_only): 付费篇优雅降级为 subscription_preview，免费篇保留全文，受 cap=2 保护
    ct_posts = feed_posts(rss, _platform('blog'), _account('blog', 'chinatalk'), NOW.isoformat(), limit=10)
    assert [p['title'] for p in ct_posts] == ['Paid Only Essay', 'Free Essay Newest']
    assert ct_posts[0].get('subscription_preview') is True and ct_posts[0]['body'] == ''
    assert ct_posts[1].get('subscription_preview') is not True and 'detailed engineering analysis' in ct_posts[1]['body']


def test_youtube_since_and_max_items_per_run():
    xml = b'''<feed xmlns="http://www.w3.org/2005/Atom"
        xmlns:yt="http://www.youtube.com/xml/schemas/2015"
        xmlns:media="http://search.yahoo.com/mrss/">
      <entry><yt:videoId>vid00000001</yt:videoId><title>Video 1</title><published>2026-12-23T10:00:00Z</published><media:group><media:description>Desc 1</media:description></media:group></entry>
      <entry><yt:videoId>vid00000002</yt:videoId><title>Video 2</title><published>2026-12-21T10:00:00Z</published><media:group><media:description>Desc 2</media:description></media:group></entry>
      <entry><yt:videoId>vid00000003</yt:videoId><title>Video 3 Over Cap</title><published>2026-12-20T10:00:00Z</published><media:group><media:description>Desc 3</media:description></media:group></entry>
      <entry><yt:videoId>vid00000004</yt:videoId><title>Video 4 Old</title><published>2026-12-15T10:00:00Z</published><media:group><media:description>Desc 4</media:description></media:group></entry>
    </feed>'''
    posts, via = channel_posts(
        lambda _: xml, _platform('youtube'), _account('youtube', 'UC1LpsuAUaKoMzzJSEt5WImw'),
        NOW.isoformat(), limit=10, sleep=lambda _: None,
    )
    assert via == 'rss'
    assert [p['title'] for p in posts] == ['Video 1', 'Video 2']


def test_full_translate_blog_end_to_end_queues_body_and_publishes_full_chinese(tmp_path, monkeypatch):
    cp_acc = _account('blog', 'construction-physics')
    monkeypatch.setattr(runmod, 'load_bloggers', lambda: {
        'platforms': [{'id': 'blog', 'name': '博客', 'method': 'official-feed', 'login': False, 'accounts': [cp_acc]}],
    })
    rss = b'''<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
    <channel><title>Construction Physics</title>
      <item>
        <title>Why Construction Productivity Stagnates</title>
        <link>https://www.construction-physics.com/p/productivity</link>
        <guid>cp-1</guid>
        <pubDate>Wed, 23 Dec 2026 10:00:00 GMT</pubDate>
        <description><![CDATA[An empirical overview of construction productivity trends.]]></description>
        <content:encoded><![CDATA[<p>First paragraph analyzing construction productivity across decades with steel and concrete data.</p><p>Second paragraph comparing manufacturing learning curves against on-site building constraints.</p>]]></content:encoded>
      </item>
    </channel></rss>'''

    cache_path = tmp_path / 'cache.json'
    cache = Cache(cache_path)
    opts1 = runmod.Options(pause=0, translator=Translator(engine='cache', cache=cache))
    env1 = runmod.run(('blog',), http=lambda _: rss, now=NOW, opts=opts1, sleep=lambda _: None)
    assert validate_items_envelope(env1) == []
    item1 = env1['items'][0]
    # Run 1：title / summary / body 三项均已入 pending 队列，未译完前 site_item 严守拦截不泄英文也不误锁 preview_only
    assert len(cache.pending) >= 2
    assert site_item(item1) is None

    # 模拟异步翻译完成写入缓存
    cache2 = Cache(cache_path)
    cache2.put(item1['title'], 'en', '为何建筑业生产率长期停滞', 'test-mt')
    cache2.put(item1['summary'], 'en', '对建筑业生产率长期趋势的实证梳理。', 'test-mt')
    cache2.put(item1['body'], 'en', '第一段系统分析数十年间钢铁与混凝土数据背后的建筑业生产率变化。\n\n第二段对比制造业学习曲线与现场施工物理约束的本质差异。', 'test-mt')
    cache2.save()

    # Run 2：走 _backfill_cached_translation 零额外请求回填全文译文并发布进精读（非 subscription_preview）
    opts2 = runmod.Options(pause=0, translator=Translator(engine='cache', cache=Cache(cache_path)))
    env2 = runmod.run(('blog',), http=lambda _: rss, now=NOW, previous=env1, opts=opts2, sleep=lambda _: None)
    item2 = env2['items'][0]
    pub = site_item(item2)
    assert pub is not None
    assert pub['title'] == '为何建筑业生产率长期停滞'
    assert '建筑业生产率变化' in pub['body'] and '制造业学习曲线' in pub['body']
    assert pub.get('subscription_preview') is not True
    # 开放按需原文切换
    orig = orig_text_payload(item2, pub)
    assert orig is not None and orig['title'] == 'Why Construction Productivity Stagnates'
    assert 'First paragraph analyzing construction productivity' in orig['body']
