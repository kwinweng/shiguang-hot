"""Offline synthetic regression & red-team suite for item:911 (NPR broken images & Up First boilerplate).

Zero network access, zero tg.db, zero secrets. Covers:
1. unwrap_image_url(): strict allowlist unwrapping of geo-blocked npr.brightspotcdn.com/dims{3,4}/...?url=
   to direct HTTPS NPR origins (S3 / media.npr.org), HTTP->HTTPS upgrade, and red-team SSRF/XSS/host checks.
2. _clean_npr(): stripping .podcast-tools (podcast tile + 6-platform subscribe list), #headlineaudio,
   .bucketwrap.internallink (inline recirculation card + 100px thumbnail), .tags, leading Up First /
   NPR newsletter subscription intro paragraphs, and class-renamed fallback podcast platform lists,
   while strictly preserving normal news prose, audio bullets, photos, and mid-article platform lists.
3. rebang.extract: targeted NPR_EXTRACT_VERSION cache refresh without touching non-NPR hosts,
   transient refresh fallback preservation, and offline (fetch=False) image URL unwrapping without
   mutating cached body text or translation cache keys.
4. End-to-end RSS image unwrapping and Chinese translated publication boundary (site_item).
"""
from __future__ import annotations

from datetime import timedelta
from urllib.parse import quote

from rebang.bloggers.common import blocks_text, unwrap_image_url
from rebang.chinese_news import site_item
from rebang.extract import (
    ExtractCache,
    NPR_EXTRACT_VERSION,
    apply_extraction,
    extract_html,
)
from rebang.ingest import core
from shiguang.ingest.http import FetchFailure
from tests.rebang_site_testdata import NOW, news

PROSE_CONGRESS = (
    'The 119th Congress has wrapped up after a final weekend of Senate activity and a few last votes '
    'in the House yesterday, passing a bill that makes it harder to sell advanced computer chips to '
    'international customers while leaving several major budget priorities unresolved.'
)
PROSE_CHILDCARE = (
    'The administration wants to expand a federal childcare subsidy program that currently serves '
    'low-income working families so that married stay-at-home parents whose spouses work would also '
    'qualify, prompting policy researchers to warn about strained existing appropriations.'
)
PROSE_ENVOY = (
    'Regional ministers gathered in Geneva on Tuesday to review maritime insurance guarantees, '
    'customs inspection windows, and port congestion benchmarks across four major shipping corridors '
    'ahead of the winter timetable.'
)


def _brightspot_url(inner: str, *, dims: str = 'dims3', resize: str = '1800') -> str:
    return (
        f'https://npr.brightspotcdn.com/{dims}/default/strip/false/crop/4000x2250+0+0/'
        f'resize/{resize}/quality/85/format/webp/?url={quote(inner, safe="")}'
    )


# ---------------------------------------------------------------------------
# 1. unwrap_image_url(): NPR Brightspot unwrapping & red-team security
# ---------------------------------------------------------------------------

def test_unwrap_image_url_unwraps_allowlisted_npr_brightspot_origins_and_upgrades_http():
    s3_prod = 'https://npr-production-npr.s3.us-east-1.amazonaws.com/brightspot/2b/e3/capitol.jpg'
    s3_legacy_http = 'http://npr-brightspot.s3.amazonaws.com/e0/7a/hero.png'
    s3_legacy_https = 'https://npr-brightspot.s3.amazonaws.com/e0/7a/hero.png'
    media_npr = 'https://media.npr.org/assets/img/2026/12/22/photo.jpg?s=1200'

    assert unwrap_image_url(_brightspot_url(s3_prod, dims='dims3')) == s3_prod
    assert unwrap_image_url(_brightspot_url(s3_legacy_http, dims='dims3')) == s3_legacy_https
    assert unwrap_image_url(_brightspot_url(media_npr, dims='dims4')) == media_npr

    # Direct brightspot path without ?url= stays untouched (backward compatibility).
    direct = 'https://npr.brightspotcdn.com/dims4/seawall.jpg'
    assert unwrap_image_url(direct) == direct

    # Non-NPR hosts stay untouched.
    for other in (
        'https://ichef.bbci.co.uk/news/1024/cpsprodpb/sample.jpg',
        'https://static.dw.com/image/79568114_605.jpg',
        'https://dam.mediacorp.sg/image/upload/v1/sample.jpg',
    ):
        assert unwrap_image_url(other) == other


def test_unwrap_image_url_rejects_untrusted_or_malformed_brightspot_targets():
    bad_targets = [
        'https://evil.example/payload.jpg',
        'https://npr-brightspot.evil.amazonaws.com/x.jpg',
        'https://user:pass@npr-brightspot.s3.amazonaws.com/x.jpg',
        'https://npr-brightspot.s3.amazonaws.com:8443/x.jpg',
        'http://127.0.0.1/internal.jpg',
        'javascript:alert(1)',
        'https://media.npr.org/assets/icon.svg',
        'https://media.npr.org/favicon.ico',
    ]
    for target in bad_targets:
        wrapped = _brightspot_url(target)
        assert unwrap_image_url(wrapped) == wrapped

    # Non-dims path on npr.brightspotcdn.com is not unwrapped.
    non_dims = 'https://npr.brightspotcdn.com/static/proxy/?url=' + quote(
        'https://npr-production-npr.s3.us-east-1.amazonaws.com/brightspot/a.jpg', safe=''
    )
    assert unwrap_image_url(non_dims) == non_dims


# ---------------------------------------------------------------------------
# 2. _clean_npr(): Up First podcast/newsletter boilerplate & internallink cards
# ---------------------------------------------------------------------------

def test_npr_up_first_strips_podcast_tools_tile_platform_list_and_newsletter_intro():
    podcast_tile = _brightspot_url('http://npr-brightspot.s3.amazonaws.com/e0/7a/510318.png', resize='1100')
    capitol_s3 = 'https://npr-production-npr.s3.us-east-1.amazonaws.com/brightspot/2b/e3/capitol.jpg'
    capitol_cdn = _brightspot_url(capitol_s3)

    html = f"""<!doctype html><html><head>
      <title>119th Congress comes to a close. And, Trump aims to expand federal childcare program : NPR</title>
    </head><body>
    <article class="story">
      <div class="podcast-tools podcast-tools--510318">
        <div class="imagewrap has-source-dimensions">
          <picture>
            <source srcset="{podcast_tile}" type="image/webp"/>
            <img alt="Up First" class="img lazyOnLoad" src="{podcast_tile}"/>
          </picture>
        </div>
        <div class="podcast-tools__slugandmodal">
          <div class="podcast-tools__modal">
            <div class="podcast-tools__subscribe-links">
              <div class="sharepop">
                <ul>
                  <li><a href="https://app.npr.org/aggregation/510318">NPR App</a></li>
                  <li><a href="https://podcasts.apple.com/podcast/1222114325">Apple Podcasts</a></li>
                  <li><a href="https://open.spotify.com/show/2mTUnDkuKUkhiueKcVWoP0">Spotify</a></li>
                  <li><a href="https://music.amazon.com/podcasts/example">Amazon Music</a></li>
                  <li><a href="https://www.iheart.com/podcast/28457197">iHeart Radio</a></li>
                  <li><a href="https://feeds.npr.org/510318/podcast.xml">RSS link</a></li>
                </ul>
              </div>
            </div>
          </div>
        </div>
      </div>
      <div class="slug-wrap"><h3 class="slug">World</h3></div>
      <div class="storytitle"><h1>119th Congress comes to a close. And, Trump aims to expand federal childcare program</h1></div>
      <div id="story-meta" class="story-meta has-byline"><div class="dateblock">December 22, 2026</div></div>
      <div id="headlineaudio" class="storylocation">
        <article class="bucketwrap resaudio">
          <div class="audio-module"><h4>Christmas Storm, Subsidies For Stay-At-Home Parents</h4></div>
        </article>
      </div>
      <div id="storytext" class="storytext">
        <p><em>Good morning. You're reading the Up First newsletter. </em><a href="https://www.npr.org/newsletter/news">Subscribe</a><em> here to get it delivered to your inbox, and </em><a href="https://www.npr.org/podcasts/510318/up-first/">listen</a><em> to the Up First podcast for all the news you need to start your day.</em></p>
        <h3 class="edTag">Today's top stories</h3>
        <p>{PROSE_CONGRESS}</p>
        <div class="bucketwrap image large" id="resg-s1-160767">
          <div class="imagewrap">
            <picture>
              <source srcset="{capitol_cdn} 1800w" type="image/webp"/>
              <img alt="The U.S. Capitol" src="{capitol_cdn}"/>
            </picture>
          </div>
        </div>
        <p>{PROSE_CHILDCARE}</p>
        <ul class="edTag">
          <li>🎧 The program does not have nearly enough money to meet current demand, policy analysts tell NPR.</li>
        </ul>
      </div>
      <div class="tags"><ul><li><a href="/tags/1">Congress</a></li><li><a href="/tags/2">Childcare</a></li></ul></div>
    </article></body></html>"""

    got = extract_html(
        html,
        'https://www.npr.org/2026/12/22/g-s1-160794/up-first-newsletter-119th-congress-trump-subsidies',
    )
    assert got is not None
    body = got['body']
    blocks = got['blocks']

    for leaked in (
        'Apple Podcasts', 'Spotify', 'Amazon Music', 'iHeart Radio', 'RSS link', 'NPR App',
        'Up First newsletter', 'delivered to your inbox', 'listen to the Up First podcast',
    ):
        assert leaked not in body, leaked

    # Tags list and podcast tile removed; real Capitol photo unwrapped to HTTPS S3.
    assert [b['src'] for b in blocks if b['type'] == 'img'] == [capitol_s3]
    assert not any(b.get('type') == 'ul' and 'Congress' in (b.get('items') or []) for b in blocks)
    assert blocks[0] == {'type': 'h', 'level': 3, 'text': "Today's top stories"}
    assert PROSE_CONGRESS in body
    assert PROSE_CHILDCARE in body
    assert any(b.get('type') == 'ul' and '🎧' in (b.get('items') or [''])[0] for b in blocks)


def test_npr_strips_internallink_card_and_fallback_podcast_list_without_overcleaning_prose():
    lead_s3 = 'https://npr-production-npr.s3.us-east-1.amazonaws.com/brightspot/e5/1b/lead.jpg'
    promo_s3 = 'https://npr-production-npr.s3.us-east-1.amazonaws.com/brightspot/a3/d3/promo-12mb.jpg'

    html = f"""<!doctype html><html><head><title>Audio streaming survey : NPR</title></head><body>
    <article class="story">
      <div class="renamed-podcast-header">
        <ul>
          <li><a href="https://app.npr.org/">NPR App</a></li>
          <li><a href="https://podcasts.apple.com/">Apple Podcasts</a></li>
          <li><a href="https://open.spotify.com/">Spotify</a></li>
          <li><a href="https://music.amazon.com/">Amazon Music</a></li>
          <li><a href="https://www.iheart.com/">iHeart Radio</a></li>
          <li><a href="https://feeds.npr.org/rss">RSS link</a></li>
        </ul>
      </div>
      <div id="storytext" class="storytext">
        <p><em>Happy Saturday! You\u2019re reading the Consider This newsletter. Sign up here to get it delivered to your inbox.</em></p>
        <div class="bucketwrap image large">
          <img src="{_brightspot_url(lead_s3)}" alt="Hearing room"/>
        </div>
        <p>{PROSE_ENVOY}</p>
        <div class="bucketwrap internallink insettwocolumn inset2col">
          <div class="bucket img">
            <img src="{_brightspot_url(promo_s3, resize='100')}" alt="Related"/>
            <h3>Related story headline that should be removed</h3>
          </div>
        </div>
        <p>Media researchers noted that readers who subscribe to an inbox newsletter or listen on Apple Podcasts and Spotify spent more time following international coverage than casual social media visitors.</p>
        <ul>
          <li>Apple Podcasts</li>
          <li>Spotify</li>
          <li>Amazon Music</li>
          <li>iHeart Radio</li>
        </ul>
        <p>{PROSE_CONGRESS}</p>
      </div>
    </article></body></html>"""

    got = extract_html(html, 'https://www.npr.org/2026/12/22/g-s1-160899/audio-streaming-survey')
    assert got is not None
    blocks = got['blocks']
    body = got['body']

    # Leading podcast list, leading newsletter intro, and inline internallink card are gone.
    assert 'Consider This newsletter' not in body
    assert 'Related story headline that should be removed' not in body
    assert [b['src'] for b in blocks if b['type'] == 'img'] == [lead_s3]

    # Mid-article prose mentioning newsletters/podcasts and mid-article platform survey list stay intact!
    assert 'subscribe to an inbox newsletter or listen on Apple Podcasts' in body
    ul_blocks = [b for b in blocks if b['type'] == 'ul']
    assert len(ul_blocks) == 1
    assert ul_blocks[0]['items'] == ['Apple Podcasts', 'Spotify', 'Amazon Music', 'iHeart Radio']


# ---------------------------------------------------------------------------
# 3. Targeted NPR_EXTRACT_VERSION cache refresh & offline image unwrapping
# ---------------------------------------------------------------------------

def test_npr_extract_version_refreshes_only_npr_and_offline_hit_unwraps_images(tmp_path):
    npr_url = 'https://www.npr.org/2026/12/22/g-s1-160794/up-first-sample'
    bbc_url = 'https://www.bbc.com/news/articles/cy123456789o'

    capitol_s3 = 'https://npr-production-npr.s3.us-east-1.amazonaws.com/brightspot/2b/e3/capitol.jpg'
    capitol_cdn = _brightspot_url(capitol_s3)
    podcast_cdn = _brightspot_url('http://npr-brightspot.s3.amazonaws.com/e0/7a/510318.png', resize='1100')

    # Pre-seed legacy cache (no extract_version) with broken NPR blocks + clean BBC entry.
    cache_path = tmp_path / 'pages.json'
    cache = ExtractCache(cache_path)
    legacy_npr_blocks = [
        {'type': 'img', 'src': podcast_cdn},
        {'type': 'ul', 'items': ['NPR App', 'Apple Podcasts', 'Spotify', 'Amazon Music']},
        {'type': 'p', 'text': "Good morning. You're reading the Up First newsletter. Subscribe here to get it delivered to your inbox."},
        {'type': 'img', 'src': capitol_cdn},
        {'type': 'p', 'text': PROSE_CONGRESS},
        {'type': 'p', 'text': PROSE_CHILDCARE},
    ]
    legacy_npr_body = blocks_text(legacy_npr_blocks)
    cache.put(npr_url, {
        'url': npr_url, 'ok': True, 'body': legacy_npr_body,
        'blocks': legacy_npr_blocks, 'fetched_at': NOW.isoformat(), 'paid_checked': True,
    })
    bbc_blocks = [
        {'type': 'img', 'src': 'https://ichef.bbci.co.uk/news/1024/cpsprodpb/bbc.jpg'},
        {'type': 'p', 'text': PROSE_ENVOY},
        {'type': 'p', 'text': PROSE_CONGRESS},
    ]
    cache.put(bbc_url, {
        'url': bbc_url, 'ok': True, 'body': blocks_text(bbc_blocks),
        'blocks': bbc_blocks, 'fetched_at': NOW.isoformat(), 'paid_checked': True,
    })
    cache.save()

    # Step A: Offline run (fetch=False) unwraps cached brightspotcdn image URLs without mutating body text.
    offline_npr = news('npr-world', 'current', 1, lang='en', title='Congress wraps up', summary='Short summary.', url=npr_url, body='Short summary.')
    apply_extraction([offline_npr], tmp_path, fetch=False, now=NOW)
    assert offline_npr['body'] == legacy_npr_body
    offline_img_srcs = [b['src'] for b in offline_npr['blocks'] if b['type'] == 'img']
    assert all('npr.brightspotcdn.com' not in s for s in offline_img_srcs)
    assert offline_img_srcs[1] == capitol_s3

    # Step B: Transient network error during NPR refresh preserves existing verified cache (with unwrapped images).
    def flaky_http(url, _now):
        raise FetchFailure('timeout', 'read timed out')

    flaky_npr = news('npr-world', 'current', 2, lang='en', title='Congress wraps up', summary='Short summary.', url=npr_url, body='Short summary.')
    apply_extraction([flaky_npr], tmp_path, fetch=True, http_get=flaky_http, now=NOW, sleep=lambda _: None)
    assert flaky_npr['body'] == legacy_npr_body
    assert ExtractCache(cache_path).get(npr_url)['ok'] is True

    # Step C: Natural publish (fetch=True) refreshes ONLY NPR, never re-fetches BBC.
    fresh_npr_html = f"""<!doctype html><html><head><title>Congress wraps up : NPR</title></head><body>
    <article class="story">
      <div class="podcast-tools"><img src="{podcast_cdn}" alt="Up First"/>
        <div class="sharepop"><ul><li>NPR App</li><li>Apple Podcasts</li><li>Spotify</li><li>RSS link</li></ul></div>
      </div>
      <div id="storytext">
        <p><em>Good morning. You're reading the Up First newsletter. Subscribe here to get it delivered to your inbox, and listen to the Up First podcast for all the news you need to start your day.</em></p>
        <h3>Today's top stories</h3>
        <p>{PROSE_CONGRESS}</p>
        <div class="bucketwrap image"><img src="{capitol_cdn}" alt="Capitol"/></div>
        <p>{PROSE_CHILDCARE}</p>
      </div>
    </article></body></html>""".encode('utf-8')

    fetches = []

    def ok_http(url, _now):
        fetches.append(url)
        assert url == npr_url, f'unexpected non-NPR fetch: {url}'
        return fresh_npr_html

    npr_item = news('npr-world', 'current', 3, lang='en', title='Congress wraps up', summary='Short summary.', url=npr_url, body='Short summary.')
    bbc_item = news('bbc-world', 'current', 4, lang='en', title='Geneva talks', summary='Short summary.', url=bbc_url, body='Short summary.')
    rep = apply_extraction([npr_item, bbc_item], tmp_path, fetch=True, http_get=ok_http, now=NOW)
    assert fetches == [npr_url]
    assert rep['fetched'] == 1
    assert rep['from_cache'] == 1
    assert npr_item['image'] == {'url': capitol_s3}
    assert [b['src'] for b in npr_item['blocks'] if b['type'] == 'img'] == [capitol_s3]
    assert 'Apple Podcasts' not in npr_item['body']
    assert 'Up First newsletter' not in npr_item['body']
    assert ExtractCache(cache_path).get(npr_url)['extract_version'] == NPR_EXTRACT_VERSION

    # Step D: Subsequent run serves NPR directly from cache with 0 fetches.
    fetches.clear()
    npr_again = news('npr-world', 'current', 5, lang='en', title='Congress wraps up', summary='Short summary.', url=npr_url, body='Short summary.')
    rep2 = apply_extraction([npr_again], tmp_path, fetch=True, http_get=ok_http, now=NOW)
    assert fetches == []
    assert rep2['from_cache'] == 1
    assert npr_again['image'] == {'url': capitol_s3}


# ---------------------------------------------------------------------------
# 4. RSS image unwrapping & Chinese translated publication boundary (site_item)
# ---------------------------------------------------------------------------

def test_rss_feed_image_unwraps_brightspot_and_translated_site_item_is_clean(tmp_path):
    capitol_s3 = 'https://npr-production-npr.s3.us-east-1.amazonaws.com/brightspot/2b/e3/capitol.jpg'
    capitol_cdn = _brightspot_url(capitol_s3)
    rss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel><title>NPR World</title>'
        '<item><title>119th Congress wraps up session</title>'
        '<link>https://www.npr.org/2026/12/22/g-s1-160794/congress-wraps</link>'
        '<guid>npr-911-rss-1</guid>'
        '<pubDate>Tue, 22 Dec 2026 12:16:00 +0000</pubDate>'
        f'<media:content url="{capitol_cdn}" type="image/jpeg"/>'
        '<description>Congress concluded its final votes after a weekend session.</description>'
        '</item></channel></rss>'
    ).encode('utf-8')

    _, cfg = core.source_table()['npr-world']
    items, _ = core.remote_items(
        [('current', cfg)],
        NOW,
        NOW - timedelta(days=7),
        fetch=True,
        cache=tmp_path / 'cache',
        http_get=lambda url, _now: rss_xml,
    )
    assert len(items) == 1
    assert items[0]['image'] == {'url': capitol_s3}

    # Verify translated NPR item passes apply_translation() + site_item() with clean Chinese blocks & unwrapped HTTPS S3 URL.
    en_blocks = [
        {'type': 'h', 'level': 3, 'text': "Today's top stories"},
        {'type': 'p', 'text': PROSE_CONGRESS},
        {'type': 'img', 'src': capitol_s3, 'alt': 'The U.S. Capitol'},
        {'type': 'p', 'text': PROSE_CHILDCARE},
    ]
    item = news(
        'npr-world', 'current', 911, lang='en',
        title='119th Congress comes to a close',
        summary='Congress wrapped up after final votes.',
        url='https://www.npr.org/2026/12/22/g-s1-160794/congress-wraps',
        body=blocks_text(en_blocks),
        blocks=en_blocks,
        image={'url': capitol_s3},
        web_body_source='article',
    )
    zh_map = {
        '119th Congress comes to a close': '第 119 届国会闭幕；特朗普拟扩大联邦儿童看护计划',
        'Congress wrapped up after final votes.': '第119届国会正式闭幕，特朗普拟扩大联邦托儿补贴项目。',
        "Today's top stories": '今日头条新闻',
        PROSE_CONGRESS: '第119届国会在经历了参议院最后一轮周末议程以及众议院最后几次表决后正式闭幕，通过了一项收紧对国际客户出口芯片的法案。',
        PROSE_CHILDCARE: '特朗普政府希望扩大一项向低收入工薪家庭提供补贴的联邦托儿项目，将配偶有工作的已婚全职父母也纳入其中。',
    }
    core.apply_translation(
        [item],
        (lambda batch, _src: [zh_map.get(t, t) for t in batch], 'test'),
        tmp_path / 'tr_cache',
    )
    out = site_item(item)
    assert out is not None
    assert out['image'] == {'url': capitol_s3}
    assert [b['src'] for b in out['blocks'] if b['type'] == 'img'] == [capitol_s3]
    out_text = blocks_text(out['blocks'])
    assert 'Up First' not in out_text
    assert 'Apple Podcasts' not in out_text
    assert 'NPR 应用' not in out_text
    assert '今日头条新闻' in out_text
