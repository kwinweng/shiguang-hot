"""Offline synthetic regression & red-team suite for PR-869-A (dw-zh / bbc-zh / macrumors / fulltext gates).

Zero network access, zero tg.db, zero secrets. Covers:
1. channels.json contract updates: dw-zh & bbc-zh require_full=true; macrumors provides_blocks=true.
2. _clean_dw(): strict whitelist expansion of https://static.dw.com/image/<digits>_${formatId}.jpg -> _605.jpg
   (both dw-zh and dw-world) + DW Chinese leading/trailing boilerplate removal with anti-over-cleaning guards.
3. rebang.extract:
   - 1-shot transient retry (network/timeout) + 2h transient fail TTL (backward-compatible with legacy pages.json)
     while keeping 24h fail TTL and 0 retries for paid_preview / too_short / blocked.
   - Targeted dw.com extract_version cache refresh without touching or re-fetching any non-DW host.
   - CJK-aware length thresholds (>= 80 CJK chars: 180 / 120 / 100) rescuing 354-char bbc-zh video articles
     while keeping English 400 / 250 / 200 thresholds intact.
   - should_extract() never skipping web news lacking blocks (unless summary_only).
4. rebang.chinese_news.site_item():
   - Blocks non-summary_only web news with web_body_source='summary' in the not-strict branch.
   - Emits subscription_preview=True for blog preview-only posts while omitting it on full-text blogs.
   - Production-default boundary verification: 100% pass (zero false positives) across existing Chinese sources,
     github-trending, and all 7 blogger platforms.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import site_item
from rebang.contract import load_channels
from rebang.extract import (
    CJK_MIN_BODY_CHARS,
    DW_EXTRACT_VERSION,
    ExtractCache,
    FAIL_TTL_HOURS,
    HAVE_BODY_CHARS,
    MIN_BODY_CHARS,
    TRANSIENT_FAIL_TTL_HOURS,
    apply_extraction,
    extract_html,
    should_extract,
)
from rebang.ingest import core
from shiguang.ingest.http import FetchFailure
from tests.rebang_site_testdata import NOW, news


def post(n, **overrides):
    item = {
        'id': f'blog-demo:{n}',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-demo',
        'source_name': 'Demo',
        'title': f'合成帖子 {n}',
        'summary': '合成中文摘要。',
        'body': '合成中文正文。',
        'url': f'https://example.invalid/post/{n}',
        'image': None,
        'published_at': NOW.isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {'platform': 'blog', 'handle': 'demo', 'display_name': 'Demo'},
    }
    item.update(overrides)
    return item


BJT = ZoneInfo('Asia/Shanghai')

DW_ZH_PROSE_1 = (
    '（德国之声中文网）多家高校近期向校内师生开放了实名认证的国际学术资源访问通道，'
    '用于检索海外论文数据库、开源代码托管平台与技术标准文档，相关访问记录按校内合规要求留存，'
    '并要求科研院所同步配套内网审计与账号分级管理机制。'
)
DW_ZH_PROSE_2 = (
    '受访研究人员表示，稳定的文献检索环境对人工智能与基础科学研究至关重要，'
    '但也有学者指出白名单覆盖范围仍需根据学科需求持续动态更新，才能满足跨学科团队的日常协作，'
    '同时避免科研人员因网络不稳定而中断海外合作项目的代码同步与数据复现。'
)
DW_EN_PROSE_1 = (
    'European rail operators announced a coordinated freight timetable across alpine corridors on Friday, '
    'adding overnight intermodal capacity between northern ports and southern logistics hubs to ease highway congestion.'
)
DW_EN_PROSE_2 = (
    'Transport ministry officials said upgraded signaling systems and cross-border customs digitization '
    'should shorten transit times by more than four hours on key industrial supply routes across Germany, '
    'Switzerland, and northern Italy over the coming operating season.'
)


# ---------------------------------------------------------------------------
# 1. channels.json contract & MacRumors provides_blocks end-to-end
# ---------------------------------------------------------------------------

def test_channels_contract_dw_zh_bbc_zh_require_full_and_macrumors_provides_blocks():
    cfg = load_channels()
    by_id = {s['id']: s for c in cfg['channels'] for s in c['sources']}

    for sid in ('dw-zh', 'bbc-zh'):
        src = by_id[sid]
        assert src.get('enabled', True) is True
        assert src.get('lang_hint') == 'zh'
        opts = src.get('adapter_config') or {}
        assert opts.get('require_full') is True
        assert opts.get('provides_blocks') is not True

    mr = by_id['macrumors']
    assert mr.get('enabled', True) is True
    assert (mr.get('adapter_config') or {}).get('provides_blocks') is True


def test_macrumors_long_rss_produces_blocks_with_zero_page_fetches(tmp_path):
    long_p1 = 'Apple has released a comprehensive hardware and software update across its portable lineup today. ' * 6
    long_p2 = 'Benchmarks from early testing units show sustained efficiency gains across developer and media tasks. ' * 6
    assert len(long_p1) + len(long_p2) > HAVE_BODY_CHARS
    rss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0"><channel><title>MacRumors</title>'
        '<item><title>Apple Unveils Major Hardware Update</title>'
        '<link>https://www.macrumors.com/2026/12/20/apple-hardware-update/</link>'
        '<guid>mr-869-1</guid>'
        '<pubDate>Sun, 20 Dec 2026 08:00:00 +0000</pubDate>'
        f'<description><![CDATA[<p>{long_p1}</p>'
        '<p><img src="https://images.macrumors.com/article-new/2026/12/hero.jpg" alt="Hardware"/></p>'
        f'<p>{long_p2}</p>]]></description>'
        '</item></channel></rss>'
    ).encode('utf-8')

    _, cfg = core.source_table()['macrumors']
    fetches = []

    def fake_http(url, _now):
        fetches.append(url)
        if url == cfg['url']:
            return rss_xml
        raise AssertionError(f'should not fetch article page when provides_blocks succeeds: {url}')

    items, _ = core.remote_items(
        [('digital', cfg)],
        NOW,
        NOW - timedelta(days=7),
        fetch=True,
        cache=tmp_path / 'cache',
        http_get=fake_http,
    )
    assert len(items) == 1
    it = items[0]
    assert it['web_body_source'] == 'article'
    assert len(it.get('blocks') or []) >= 3
    assert [b['src'] for b in it['blocks'] if b['type'] == 'img'] == [
        'https://images.macrumors.com/article-new/2026/12/hero.jpg',
    ]
    assert fetches == [cfg['url']]


# ---------------------------------------------------------------------------
# 2. _clean_dw(): strict data-url whitelist expansion + Chinese boilerplate
# ---------------------------------------------------------------------------

def test_clean_dw_expands_whitelisted_data_url_images_and_strips_chinese_boilerplate():
    html = f"""<!doctype html><html><head><title>高校学术访问通道 - DW</title></head><body>
    <article>
      <p>https://p.dw.com/p/5QnFh</p>
      <p>将德国之声设置为Google的首选消息源</p>
      <picture>
        <source srcset="https://static.dw.com/image/79568114_605.jpg 940w" type="image/jpeg"/>
        <img src="https://static.dw.com/image/79568114_605.jpg" alt="首图"/>
      </picture>
      <p>{DW_ZH_PROSE_1}</p>
      <figure>
        <img alt="广州数据中心" data-aspect-ratio="16/9" data-format="MASTER_LANDSCAPE"
             data-id="77473765" data-url="https://static.dw.com/image/77473765_${{formatId}}.jpg"
             style="padding-bottom: 56.25%; height: 0; max-height: 0;"/>
      </figure>
      <p>{DW_ZH_PROSE_2}</p>
      <figure>
        <img src="" alt="杭州活动现场" data-id="79709489"
             data-url="https://static.dw.com/image/79709489_${{formatId}}.jpg"/>
      </figure>
      <p>DW中文有Instagram！欢迎搜寻dw.chinese，看更多深入浅出的图文与影音报道。</p>
      <p>© 2026年德国之声版权声明：本文所有内容受到著作权法保护，如无德国之声特别授权，不得擅自使用。</p>
    </article></body></html>"""

    got = extract_html(html, 'https://www.dw.com/zh/a-80256758')
    assert got is not None
    imgs = [b['src'] for b in got['blocks'] if b['type'] == 'img']
    assert imgs == [
        'https://static.dw.com/image/79568114_605.jpg',
        'https://static.dw.com/image/77473765_605.jpg',
        'https://static.dw.com/image/79709489_605.jpg',
    ]
    for noise in (
        'https://p.dw.com/p/5QnFh',
        '将德国之声设置为Google的首选消息源',
        'DW中文有Instagram',
        '德国之声版权声明',
    ):
        assert noise not in got['body']
    assert DW_ZH_PROSE_1 in got['body']
    assert DW_ZH_PROSE_2 in got['body']


def test_clean_dw_world_also_expands_data_url_images_without_overwriting_existing_src():
    html = f"""<!doctype html><html><head><title>Rail freight - DW</title></head><body>
    <article>
      <img src="https://static.dw.com/image/11111111_605.jpg"
           data-url="https://static.dw.com/image/22222222_${{formatId}}.jpg" alt="Existing hero"/>
      <p>{DW_EN_PROSE_1}</p>
      <img data-url="https://static.dw.com/image/33333333_${{formatId}}.jpg" alt="In-body photo"/>
      <p>{DW_EN_PROSE_2}</p>
    </article></body></html>"""

    got = extract_html(html, 'https://www.dw.com/en/rail-freight/a-80264884')
    assert got is not None
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [
        'https://static.dw.com/image/11111111_605.jpg',
        'https://static.dw.com/image/33333333_605.jpg',
    ]


def test_clean_dw_rejects_untrusted_data_url_and_preserves_mid_article_prose():
    html = f"""<!doctype html><html><head><title>安全校验 - DW</title></head><body>
    <article>
      <p>{DW_ZH_PROSE_1}</p>
      <img data-url="http://static.dw.com/image/12345_${{formatId}}.jpg" alt="http rejected"/>
      <img data-url="https://evil.dw.com/image/12345_${{formatId}}.jpg" alt="host rejected"/>
      <img data-url="https://static.dw.com/image/notdigits_${{formatId}}.jpg" alt="alpha rejected"/>
      <img data-url="https://static.dw.com/image/12345_${{formatId}}.jpg?x=1" alt="query rejected"/>
      <img data-url="https://static.dw.com/image/12345_${{formatId}}.png" alt="ext rejected"/>
      <img data-url="https://static.dw.com/image/77473765_${{formatId}}.jpg" alt="valid"/>
      <p>讨论媒体声明时，记者引用了“德国之声版权声明：仅限合规学术引用”并解释了该条款的背景。</p>
      <p>{DW_ZH_PROSE_2}</p>
    </article></body></html>"""

    got = extract_html(html, 'https://www.dw.com/zh/a-80267444')
    assert got is not None
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [
        'https://static.dw.com/image/77473765_605.jpg',
    ]
    assert '讨论媒体声明时' in got['body']
    assert DW_ZH_PROSE_2 in got['body']

    # Non-DW host must NOT expand DW data-url templates.
    other = extract_html(html, 'https://unrelated.example.invalid/zh/a-80267444')
    assert other is not None
    assert [b['src'] for b in other['blocks'] if b['type'] == 'img'] == []


# ---------------------------------------------------------------------------
# 3. rebang.extract: transient retry, 2h vs 24h fail TTL, DW version refresh,
#    CJK length thresholds, should_extract() guard
# ---------------------------------------------------------------------------

def test_apply_extraction_retries_once_on_transient_network_and_uses_2h_fail_ttl(tmp_path):
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    dw_html = f"""<!doctype html><html><head><title>DW</title></head><body><article>
      <p>{DW_ZH_PROSE_1}</p>
      <img data-url="https://static.dw.com/image/77473765_${{formatId}}.jpg" alt="配图"/>
      <p>{DW_ZH_PROSE_2}</p>
    </article></body></html>""".encode('utf-8')

    # 1) Fails once transiently, succeeds on retry (still counts as 1 fetch slot).
    attempts = []
    sleeps = []

    def flaky_http(url, _now):
        attempts.append(url)
        if len(attempts) == 1:
            raise FetchFailure('network')
        return dw_html

    item_ok = news('dw-zh', 'current', 1, url='https://www.dw.com/zh/a-80267444',
                   title='标题', summary='简短摘要。', body='简短摘要。', lang='zh')
    rep = apply_extraction(
        [item_ok], tmp_path, fetch=True, http_get=flaky_http, now=now,
        require_full_sources={'dw-zh'}, sleep=sleeps.append,
    )
    assert len(attempts) == 2
    assert len(sleeps) == 1
    assert rep['fetched'] == 1 and rep['applied'] == 1
    assert item_ok['web_body_source'] == 'article'
    assert item_ok['image']['url'] == 'https://static.dw.com/image/77473765_605.jpg'

    # 2) Persistent transient timeout fails -> cached for 2h (NOT 24h); after 2h+1m retries and succeeds.
    assert TRANSIENT_FAIL_TTL_HOURS == 2
    assert FAIL_TTL_HOURS == 24
    fail_url = 'https://www.dw.com/zh/a-80254975'
    calls = []

    def always_timeout(url, _now):
        calls.append(url)
        raise FetchFailure('timeout')

    item_fail = news('dw-zh', 'current', 2, url=fail_url,
                     title='标题二', summary='简短摘要二。', body='简短摘要二。', lang='zh')
    rep_fail = apply_extraction(
        [item_fail], tmp_path, fetch=True, http_get=always_timeout, now=now,
        require_full_sources={'dw-zh'}, sleep=lambda _: None,
    )
    assert len(calls) == 2  # initial + 1 retry
    assert rep_fail['failed'] == 1
    assert item_fail['web_body_source'] == 'unverified_article'
    cached_fail = ExtractCache(tmp_path / 'pages.json').get(fail_url)
    assert cached_fail['ok'] is False and cached_fail['transient'] is True

    # At +1h (within 2h): still cached, 0 fetches.
    item_1h = dict(item_fail)
    apply_extraction(
        [item_1h], tmp_path, fetch=True,
        http_get=lambda *_: (_ for _ in ()).throw(AssertionError('must stay cached at +1h')),
        now=now + timedelta(hours=1), require_full_sources={'dw-zh'}, sleep=lambda _: None,
    )
    assert item_1h['web_body_source'] == 'unverified_article'

    # At +2h1m: expired! Re-fetches and succeeds.
    item_2h = dict(item_fail)
    rep_2h = apply_extraction(
        [item_2h], tmp_path, fetch=True, http_get=lambda *_: dw_html,
        now=now + timedelta(hours=2, minutes=1), require_full_sources={'dw-zh'}, sleep=lambda _: None,
    )
    assert rep_2h['fetched'] == 1 and rep_2h['applied'] == 1
    assert item_2h['web_body_source'] == 'article'

    # 3) Legacy pages.json entry without 'transient' flag but error='FetchFailure: network' also expires after 2h.
    legacy_url = 'https://www.dw.com/zh/a-80256758'
    cache = ExtractCache(tmp_path / 'pages.json')
    cache.put(legacy_url, {
        'url': legacy_url,
        'ok': False,
        'error': 'FetchFailure: network',
        'fetched_at': (now - timedelta(hours=3)).isoformat(),
    })
    cache.save()
    item_legacy = news('dw-zh', 'current', 3, url=legacy_url,
                       title='旧缓存', summary='摘要。', body='摘要。', lang='zh')
    rep_legacy = apply_extraction(
        [item_legacy], tmp_path, fetch=True, http_get=lambda *_: dw_html,
        now=now, require_full_sources={'dw-zh'}, sleep=lambda _: None,
    )
    assert rep_legacy['fetched'] == 1 and rep_legacy['applied'] == 1

    # 4) Non-transient error (blocked / too_short / paid_preview): NO retry and stays cached at +3h (24h TTL).
    blocked_url = 'https://www.dw.com/zh/a-blocked'
    blocked_calls = []

    def raise_blocked(url, _now):
        blocked_calls.append(url)
        raise FetchFailure('blocked')

    item_blk = news('dw-zh', 'current', 4, url=blocked_url,
                    title='拦截', summary='摘要。', body='摘要。', lang='zh')
    apply_extraction([item_blk], tmp_path, fetch=True, http_get=raise_blocked, now=now, sleep=lambda _: None)
    assert len(blocked_calls) == 1  # zero retry on 403/blocked
    apply_extraction(
        [dict(item_blk)], tmp_path, fetch=True,
        http_get=lambda *_: (_ for _ in ()).throw(AssertionError('non-transient error must remain cached at +3h')),
        now=now + timedelta(hours=3), sleep=lambda _: None,
    )


def test_targeted_dw_cache_version_refresh_never_invalidates_other_hosts(tmp_path):
    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    dw_url = 'https://www.dw.com/zh/a-80267537'
    bbc_url = 'https://www.bbc.co.uk/news/articles/legacy-keep-1'
    bbc_body = DW_EN_PROSE_1 + '\n\n' + DW_EN_PROSE_2 + ' ' + DW_EN_PROSE_1
    bbc_blocks = [{'type': 'p', 'text': DW_EN_PROSE_1}, {'type': 'p', 'text': DW_EN_PROSE_2 + ' ' + DW_EN_PROSE_1}]
    bbc_sha_before = hashlib.sha256(bbc_body.encode('utf-8')).hexdigest()

    cache = ExtractCache(tmp_path / 'pages.json')
    cache.put(dw_url, {
        'url': dw_url, 'ok': True, 'paid_checked': True,
        'body': 'https://p.dw.com/p/5QnFh\n\n' + DW_ZH_PROSE_1 + '\n\n' + DW_ZH_PROSE_2,
        'blocks': [
            {'type': 'p', 'text': 'https://p.dw.com/p/5QnFh'},
            {'type': 'p', 'text': DW_ZH_PROSE_1},
            {'type': 'p', 'text': DW_ZH_PROSE_2},
        ],
        'fetched_at': now.isoformat(),
    })
    cache.put(bbc_url, {
        'url': bbc_url, 'ok': True, 'paid_checked': True,
        'body': bbc_body, 'blocks': bbc_blocks, 'fetched_at': now.isoformat(),
    })
    cache.save()

    dw_fresh_html = f"""<!doctype html><html><head><title>DW Fresh</title></head><body><article>
      <p>https://p.dw.com/p/5QnFh</p>
      <p>{DW_ZH_PROSE_1}</p>
      <img data-url="https://static.dw.com/image/67540494_${{formatId}}.jpg" alt="新配图"/>
      <p>{DW_ZH_PROSE_2}</p>
    </article></body></html>""".encode('utf-8')

    fetched_urls = []

    def fake_http(url, _now):
        fetched_urls.append(url)
        if url == dw_url:
            return dw_fresh_html
        raise AssertionError(f'non-DW host must NOT be re-fetched: {url}')

    dw_item = news('dw-zh', 'current', 10, url=dw_url, title='高校', summary='摘要。', body='摘要。', lang='zh')
    bbc_item = news('bbc-world', 'current', 11, url=bbc_url, title='Rail', summary='Short.', body='Short.', lang='en')
    rep = apply_extraction(
        [dw_item, bbc_item], tmp_path, fetch=True, http_get=fake_http, now=now,
        require_full_sources={'dw-zh'}, sleep=lambda _: None,
    )
    assert fetched_urls == [dw_url]
    assert rep['fetched'] == 1 and rep['from_cache'] == 1 and rep['applied'] == 2
    assert 'https://p.dw.com/p/5QnFh' not in dw_item['body']
    assert dw_item['image']['url'] == 'https://static.dw.com/image/67540494_605.jpg'
    assert hashlib.sha256(bbc_item['body'].encode('utf-8')).hexdigest() == bbc_sha_before
    assert ExtractCache(tmp_path / 'pages.json').get(dw_url)['extract_version'] == DW_EXTRACT_VERSION

    # Next run: DW is now at DW_EXTRACT_VERSION -> served from cache with 0 fetches.
    dw_item2 = news('dw-zh', 'current', 10, url=dw_url, title='高校', summary='摘要。', body='摘要。', lang='zh')
    rep2 = apply_extraction(
        [dw_item2], tmp_path, fetch=True,
        http_get=lambda *_: (_ for _ in ()).throw(AssertionError('DW v2 cache must not re-fetch')),
        now=now, require_full_sources={'dw-zh'},
    )
    assert rep2['fetched'] == 0 and rep2['from_cache'] == 1 and rep2['applied'] == 1


def test_cjk_length_thresholds_rescue_bbc_zh_354_char_video_story(tmp_path):
    # Mirror real bbc-zh video article (354 chars total, 124-char summary, > 80 CJK chars).
    bbc_zh_video_html = """<!doctype html><html><head><title>殺馬特為何重新流行 - BBC</title></head><body>
    <main>
      <h1>從農民工到零零後派對：「殺馬特」為何在中國重新流行？</h1>
      <p>戴上顏色鮮豔、造型誇張的假髮，年輕人們湧入城市的俱樂部，跟隨世紀初的歌曲唱跳。一種誕生於二十年前、名為「殺馬特」的文化正在中國重新流行。</p>
      <p>這是中國南方工廠青年在城市邊緣創造出的流行文化，在製造業迅速擴張的年代，離鄉打工的年輕人透過這種誇張裝扮尋找歸屬感。如今的新一代重新拾起這套風格，在線下派對與短片平台中表達自我認同。</p>
    </main></body></html>"""

    got = extract_html(bbc_zh_video_html, 'https://www.bbc.com/zhongwen/articles/cqkgrrd7lv1po/trad')
    assert got is not None
    assert CJK_MIN_BODY_CHARS <= len(got['body']) < MIN_BODY_CHARS

    item = news(
        'bbc-zh', 'current', 1,
        url='https://www.bbc.com/zhongwen/articles/cqkgrrd7lv1po/trad',
        title='從農民工到零零後派對：「殺馬特」為何在中國重新流行？',
        summary='一種誕生於二十年前、名為「殺馬特」的文化正在重新流行。這是中國南方工廠青年在城市邊緣創造出的流行文化，今天的年輕人又重新豎起頭髮表達自我。',
        body='短摘要。',
        lang='zh',
    )
    rep = apply_extraction(
        [item], tmp_path, fetch=True, http_get=lambda *_: bbc_zh_video_html.encode('utf-8'),
        now=NOW, require_full_sources={'bbc-zh'},
    )
    assert rep['applied'] == 1
    assert item['web_body_source'] == 'article'
    assert len(item['blocks']) >= 2

    # English article under MIN_BODY_CHARS (400) is STILL rejected!
    short_en_html = (
        '<html><body><article>'
        '<p>This English video caption is around three hundred characters long and intentionally stays below '
        'the four hundred character threshold for Latin prose so we prove English extraction gates did not relax '
        'when Chinese CJK density thresholds were introduced for short video stories.</p>'
        '</article></body></html>'
    )
    assert extract_html(short_en_html, 'https://www.bbc.co.uk/news/articles/short-en') is None

    # Very short Chinese teaser (< 180 chars) is STILL rejected!
    tiny_zh_html = '<html><body><article><p>' + ('这是不足一百八十字的中文短预告段落。' * 5) + '</p></article></body></html>'
    assert extract_html(tiny_zh_html, 'https://www.dw.com/zh/a-short') is None


def test_should_extract_allows_web_news_without_blocks_even_when_long_rss_body():
    long_rss = 'Long RSS description text that exceeds eight hundred characters easily. ' * 20
    assert len(long_rss) > HAVE_BODY_CHARS

    # Web news without blocks and not summary_only -> MUST extract.
    assert should_extract({
        'kind': 'news', 'source_id': 'macrumors',
        'url': 'https://www.macrumors.com/2026/12/20/story/',
        'body': long_rss,
    }) is True

    # Web news WITH blocks -> skip.
    assert should_extract({
        'kind': 'news', 'source_id': 'macrumors',
        'url': 'https://www.macrumors.com/2026/12/20/story/',
        'body': long_rss,
        'blocks': [{'type': 'p', 'text': long_rss}],
    }) is False

    # Web news explicitly marked summary_only -> skip.
    assert should_extract({
        'kind': 'news', 'source_id': 'bbc-world',
        'url': 'https://www.bbc.co.uk/news/articles/1',
        'body': long_rss,
        'web_body_source': 'summary_only',
    }) is False

    # Non-web-news (Telegram / blogger post) with long body -> still skipped.
    assert should_extract({
        'kind': 'news', 'source_id': 'tnews365',
        'url': 'https://www.example.com/story',
        'body': long_rss,
    }) is False


# ---------------------------------------------------------------------------
# 4. site_item(): block summary-only Chinese web news + blog subscription_preview
#    + zero false positives on production-default synthetic samples
# ---------------------------------------------------------------------------

def test_site_item_blocks_native_chinese_web_news_summary_and_passes_all_valid_sources():
    # 1) dw-zh / bbc-zh failed extraction -> web_body_source='summary' MUST be blocked even in not-strict branch!
    for sid in ('dw-zh', 'bbc-zh', 'sspai'):
        stub = news(
            sid, 'current' if sid != 'sspai' else 'digital', 1,
            title='德国之声中文合成标题',
            summary='仅剩七十字的摘要预览，没有抽取到正文内容。',
            body='仅剩七十字的摘要预览，没有抽取到正文内容。',
            lang='zh',
            web_body_source='summary',
        )
        assert site_item(stub) is None, f'{sid} summary stub must be blocked'

    # 2) Valid extracted/self-bodied Chinese sources (all production lang_hint=zh sources + chattymoney) MUST pass!
    zh_blocks = [{'type': 'p', 'text': DW_ZH_PROSE_1}, {'type': 'p', 'text': DW_ZH_PROSE_2}]
    zh_body = blocks_text(zh_blocks)
    for sid, ch in (
        ('dw-zh', 'current'),
        ('bbc-zh', 'current'),
        ('wallstreetcn', 'finance'),
        ('meituan-tech', 'tech-ai'),
        ('ifanr', 'digital'),
        ('sspai', 'digital'),
        ('openai-dev-blog', 'tools'),
        ('qwen-blog', 'tools'),
        ('zhipu-research', 'tools'),
        ('chattymoney', 'finance'),
    ):
        ok_item = news(
            sid, ch, 2,
            title='合成中文长文标题',
            summary='合成中文摘要预览。',
            body=zh_body,
            blocks=zh_blocks,
            lang='zh',
            web_body_source='article',
        )
        out = site_item(ok_item)
        assert out is not None, f'valid Chinese article from {sid} must pass'
        assert len(out['blocks']) == 2

    # 3) github-trending (no web_body_source) — both native Chinese & translated — MUST pass!
    gh_zh = news(
        'github-trending', 'tools', 3,
        url='https://github.com/org/demo-zh',
        title='org/demo-zh',
        summary='一个开源中文工具框架。',
        body='一个开源中文工具框架。\n编程语言：Python · 今日新增 320 星',
        lang='zh',
    )
    assert site_item(gh_zh) is not None

    gh_en = news(
        'github-trending', 'tools', 4,
        url='https://github.com/org/demo-en',
        title='org/demo-en',
        summary='An open framework for local workflows.',
        body='An open framework for local workflows.\nPython · 500 stars today',
        lang='en',
        translated=True,
        translation={
            'title': 'org/demo-en',
            'summary': '一个用于本地工作流的开源框架。',
            'summary_source': 'An open framework for local workflows.',
            'body': '一个用于本地工作流的开源框架。\n编程语言：Python · 今日新增 500 星',
            'engine': 'deepseek',
            'label': '机器翻译',
        },
    )
    assert site_item(gh_en) is not None


def test_site_item_emits_subscription_preview_only_for_preview_blogs_not_fulltext_blogs():
    # 1) Configured preview_policy blog (native Chinese & translated English) -> subscription_preview=True
    tooday = post(
        101, id='blog-toodaylab:101', source_id='blog-toodaylab',
        url='https://www.toodaylab.com/posts/101',
        title='理想生活实验室合成标题', summary='原生中文两百字预览摘要。', body='', blocks=[], lang='zh',
    )
    tooday['blogger'] = {'platform': 'blog', 'handle': 'toodaylab', 'display_name': '理想生活实验室'}
    out_tooday = site_item(tooday)
    assert out_tooday is not None and out_tooday.get('subscription_preview') is True

    # 2) Unconfigured English preview-only blog (e.g. simonw / reorx) -> body='' & blocks=[] -> subscription_preview=True
    simon = post(
        102, id='blog-simonw:102', source_id='blog-simonw',
        url='https://simonwillison.net/2026/Dec/20/demo/',
        title='Datasette Advent Calendar', summary='Notes on Datasette releases.',
        body='Long untranslated English blog body.', blocks=[{'type': 'p', 'text': 'Long untranslated English blog body.'}],
        lang='en', translated=True,
        translation={'title': 'Datasette 降临节日历', 'summary': '关于 Datasette 发布的笔记。', 'engine': 'deepseek', 'label': '机器翻译'},
    )
    simon['blogger'] = {'platform': 'blog', 'handle': 'simonw', 'display_name': 'Simon Willison'}
    out_simon = site_item(simon)
    assert out_simon is not None
    assert out_simon['body'] == '' and out_simon['blocks'] == []
    assert out_simon.get('subscription_preview') is True

    # 3) Full-text Chinese blogs (ruanyifeng / tualatrix) MUST NOT get subscription_preview!
    for handle, name in (('ruanyifeng', '阮一峰'), ('tualatrix', '图拉鼎')):
        full_blog = post(
            103, id=f'blog-{handle}:103', source_id=f'blog-{handle}',
            url=f'https://example.invalid/{handle}/103',
            title='技术周刊合成标题', summary='合成摘要。',
            body=DW_ZH_PROSE_1 + '\n\n' + DW_ZH_PROSE_2,
            blocks=[{'type': 'p', 'text': DW_ZH_PROSE_1}, {'type': 'p', 'text': DW_ZH_PROSE_2}],
            lang='zh',
        )
        full_blog['blogger'] = {'platform': 'blog', 'handle': handle, 'display_name': name}
        out_full = site_item(full_blog)
        assert out_full is not None
        assert 'subscription_preview' not in out_full

    # 4) All other 6 blogger platforms MUST pass untouched and NOT receive blog subscription_preview.
    for plat, handle in (
        ('telegram', 'tnews365'),
        ('x', 'karpathy'),
        ('jike', '7B1385A9-FCC9-4446-B8CE-472EAF6817B2'),
        ('weibo', '1560906700'),
        ('wechat', 'MacTalk'),
        ('youtube', 'UCg0m_Ah8P_MQbnn77-vYnYw'),
    ):
        p_item = post(
            200, id=f'{plat}-{handle}:200', source_id=f'{plat}-{handle}',
            url=f'https://example.invalid/{plat}/200',
            title='平台合成标题', summary='平台合成中文正文。', body='平台合成中文正文。', lang='zh',
        )
        p_item['blogger'] = {'platform': plat, 'handle': handle, 'display_name': handle}
        out_p = site_item(p_item)
        assert out_p is not None
        assert 'subscription_preview' not in out_p
