"""Offline synthetic regression & red-team suite for item:915 (reader extraction & display hygiene).

Zero network access, zero tg.db, zero secrets. Covers all 4 reported defect classes:
1. Duplicate consecutive images (OpenAI dev blog `data-markdown-export="ignore"` sprite,
   adjacent light/dark theme image pairs) & BBC 240px RSS thumbnail cover upgrade.
2. Android Authority author Gravatar hijacking cover/lead, `https://search.yahoo.com/mrss/`
   RSS media namespace, `[data-content-wrapper="true"]` root isolation (breadcrumb, dup <h1>,
   standfirst, Gravatar byline), Google Favorites icon banners, `#comments-section`, trailing
   tag bars, plus global Gravatar/favicon filtering.
3. BBC Simorgh mid-article & bottom `SkipLinkWrapper` promo widgets (`Skip 熱讀 and continue reading`
   + 4 promo cards/images, `Skip content and continue reading` + `PromoList` + `chevron-forward.svg`,
   `跳過更多短片並繼續`, `most-read`) and class-renamed fallback.
4. BBC 中文 pure-Chinese publication contract (`native_body=True`, `needs_translation=False`,
   `site_item()['translated'] is False`) once English skip-link boilerplate is stripped.
5. Targeted `extract_version` cache refresh for BBC 中文 (`/zhongwen/`), Android Authority, and
   `developers.openai.com` without re-fetching BBC World English or unrelated hosts.
"""
from __future__ import annotations

from datetime import timedelta

from rebang.bloggers.common import blocks_text, html_blocks
from rebang.chinese_news import native_body, native_summary, native_title, needs_translation, site_item
from rebang.extract import (
    ANDROID_AUTHORITY_EXTRACT_VERSION,
    BBC_ZH_EXTRACT_VERSION,
    OPENAI_DEV_EXTRACT_VERSION,
    ExtractCache,
    _apply_hit,
    apply_extraction,
    extract_html,
)
from rebang.ingest import core
from shiguang.ingest.http import FetchFailure
from tests.rebang_site_testdata import NOW, news

EN_PROSE_1 = (
    'Accessory makers have begun publishing early dimensional mockups for the upcoming flagship smartphone '
    'lineup, revealing reinforced corners, recessed camera rings, and updated side button cutouts ahead of '
    'next quarter production schedules.'
)
EN_PROSE_2 = (
    'Independent lab measurements show the matte paper-like display reduces specular glare under indoor office '
    'lighting while keeping standard refresh rates and color accuracy usable for everyday reading and messaging.'
)
EN_PROSE_3 = (
    'Industry analysts noted that readers comparing mobile deals, audio accessories, and Google favorites '
    'bookmarks still evaluate battery endurance and software update commitments before buying unlocked hardware.'
)

ZH_BBC_PROSE_1 = (
    '中美科技競爭持續升溫，美國國會表決通過新一輪先進晶片出口管制法案，將監管範圍由單一高階晶片延伸至半導體製造設備與境外雲端算力。'
    '多名受訪學者表示，短期內相關企業的供應鏈成本可能上升，但中長期亦會加速自主研發與替代方案推進。'
)
ZH_BBC_PROSE_2 = (
    '法案涵蓋《AI監管法案》與《晶片安全法案》等條文，涉及輝達（Nvidia）Blackwell 級別晶片以及荷蘭 ASML 等設備廠商。'
    '北京商務部門回應稱將密切評估具體細則並保留必要反制選項，避免在貿易休戰期屆滿前令經貿摩擦全面升級。'
)
ZH_BBC_PROSE_3 = (
    '分析人士同時指出，多數歐洲與亞洲盟友仍在權衡出口合規成本與本土產業利益，最終落實節奏仍有待華府與各國主管部門進一步磋商。'
)


# ---------------------------------------------------------------------------
# Class 1: Consecutive duplicate images & BBC 240px cover upgrade
# ---------------------------------------------------------------------------

def test_openai_dev_blog_strips_markdown_export_ignore_and_dedupes_consecutive_sprite():
    zh_p1 = (
        '随着越来越多团队把日常任务交给能主动协作的助手，今天与网站智能体对话的可能是用户本人，明天则可能是用户的 dot。'
        '在预约与比价场景中，两个智能体需要明确哪些状态应当跨会话保存、哪些实时信息需要重新查询。'
    )
    zh_p2 = (
        '通过 WebMCP 接口，网站可以把既有的客服与查询能力安全地暴露给兼容助手，并在真正扣费或提交订单前再次核实用户授权范围，'
        '从而避免重复预约或未经同意的支付操作。'
    )
    html = f"""<!doctype html><html><head><title>网站智能体如何与 dot 协作</title></head><body>
    <main>
      <article>
        <p>{zh_p1}</p>
        <div class="contents" data-markdown-export="illustration">
          <div class="not-prose mx-auto grid">
            <img alt="一个戴着贝雷帽的蓝色 dot 与一个戴着眼镜的黄色 dot 面对面。" class="blue" width="1671" height="941" src="/images/blog/webmcp-with-dots/dots.webp"/>
            <img alt="" class="yellow" data-markdown-export="ignore" width="1671" height="941" src="/images/blog/webmcp-with-dots/dots.webp"/>
          </div>
        </div>
        <p>{zh_p2}</p>
      </article>
    </main></body></html>"""

    got = extract_html(html, 'https://developers.openai.com/zh-Hans/blog/webmcp-with-dots')
    assert got is not None
    imgs = [b for b in got['blocks'] if b['type'] == 'img']
    assert imgs == [{
        'type': 'img',
        'src': 'https://developers.openai.com/images/blog/webmcp-with-dots/dots.webp',
        'alt': '一个戴着贝雷帽的蓝色 dot 与一个戴着眼镜的黄色 dot 面对面。',
    }]
    assert zh_p1 in got['body'] and zh_p2 in got['body']


def test_html_blocks_dedupes_consecutive_same_and_theme_pair_imgs_but_keeps_distinct_charts():
    html = """<div>
      <p>Intro paragraph.</p>
      <img src="https://developers.openai.com/images/dots.webp" alt="">
      <img src="https://developers.openai.com/images/dots.webp?v=2" alt="Blue and yellow dots">
      <p>Middle paragraph.</p>
      <img src="https://storage.googleapis.com/gdm/AAA/af-kinome__figure-03__light.svg" alt="Figure 3">
      <img src="https://storage.googleapis.com/gdm/BBB/af-kinome__figure-03__dark.svg" alt="">
      <p>Poster fallback pair.</p>
      <img src="https://deepmind.google/static/video_poster_fallback_light.57b61d57842a.jpg">
      <img src="https://deepmind.google/static/video_poster_fallback_dark.4d55bc99efa6.jpg">
      <p>Distinct consecutive charts must both stay.</p>
      <img src="https://cdn.example.test/charts/hero-chart-1.png" alt="Chart 1">
      <img src="https://cdn.example.test/charts/hero-chart-2.png" alt="Chart 2">
      <p>Non-consecutive same image later in article stays.</p>
      <img src="https://developers.openai.com/images/dots.webp" alt="Dots recap">
    </div>"""

    blocks = html_blocks(html)
    imgs = [b for b in blocks if b['type'] == 'img']
    assert [b['src'] for b in imgs] == [
        'https://developers.openai.com/images/dots.webp',
        'https://storage.googleapis.com/gdm/AAA/af-kinome__figure-03__light.svg',
        'https://deepmind.google/static/video_poster_fallback_light.57b61d57842a.jpg',
        'https://cdn.example.test/charts/hero-chart-1.png',
        'https://cdn.example.test/charts/hero-chart-2.png',
        'https://developers.openai.com/images/dots.webp',
    ]
    # Preserved descriptive alt from second duplicate when first lacked alt.
    assert imgs[0]['alt'] == 'Blue and yellow dots'


def test_apply_hit_upgrades_bbc_240px_rss_thumb_to_leading_hero_without_touching_other_covers():
    bbc_hero = 'https://ichef.bbci.co.uk/ace/ws/800/cpsprodpb/f177/live/ec1affd0-fd41-11f1-b462-6bbda1ac84cb.jpg.webp'
    bbc_thumb = 'https://ichef.bbci.co.uk/ace/ws/240/cpsprodpb/a59a/live/8aa1c3a0-fdd3-11f1-ba26-2d78d80197b2.jpg'
    bbc_blocks = [
        {'type': 'img', 'src': bbc_hero, 'alt': '黃仁勳'},
        {'type': 'p', 'text': ZH_BBC_PROSE_1},
        {'type': 'p', 'text': ZH_BBC_PROSE_2},
    ]
    bbc_item = news(
        'bbc-zh', 'current', 1, lang='zh',
        title='美國國會通過AI晶片出口管制法案', summary='短摘要。', body='短摘要。',
        url='https://www.bbc.com/zhongwen/articles/c5vgg3lnp8m2o/trad',
        image={'url': bbc_thumb},
    )
    assert _apply_hit(bbc_item, {'ok': True, 'body': blocks_text(bbc_blocks), 'blocks': bbc_blocks}) is True
    assert bbc_item['image'] == {'url': bbc_hero}

    # Control: non-BBC article with prose first and inline diagram later keeps its original RSS cover.
    mit_cover = 'https://news.mit.edu/sites/default/files/cover-2026.jpg'
    mit_inline = 'https://news.mit.edu/sites/default/files/diagram-2.png'
    mit_blocks = [
        {'type': 'p', 'text': EN_PROSE_1},
        {'type': 'p', 'text': EN_PROSE_2},
        {'type': 'img', 'src': mit_inline},
    ]
    mit_item = news(
        'mit-news-ai', 'tech-ai', 2, lang='en',
        title='MIT study', summary='Short.', body='Short.',
        url='https://news.mit.edu/2026/study-1',
        image={'url': mit_cover},
    )
    assert _apply_hit(mit_item, {'ok': True, 'body': blocks_text(mit_blocks), 'blocks': mit_blocks}) is True
    assert mit_item['image'] == {'url': mit_cover}


# ---------------------------------------------------------------------------
# Class 2: Android Authority Gravatar, HTTPS MRSS, chrome & global avatar guard
# ---------------------------------------------------------------------------

def test_parse_feed_supports_https_mrss_namespace_for_android_authority_and_atom(tmp_path):
    hero = 'https://www.androidauthority.com/wp-content/uploads/2025/01/TCL-60-XE-NXTPAPER-5G-hero.jpg'
    rss_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:media="https://search.yahoo.com/mrss/">'
        '<channel><title>Android Authority</title><item>'
        '<title>TCL 60 XE NXTPAPER 5G drops 28%</title>'
        '<link>https://www.androidauthority.com/tcl-60-xe-nxtpaper-5g-offer-3749333/</link>'
        '<guid>aa-3749333</guid>'
        '<pubDate>Tue, 22 Dec 2026 16:00:00 +0000</pubDate>'
        f'<media:content name="AndroidAuthority" url="{hero}" medium="image"/>'
        '<description>The paper-like matte phone is discounted 28%.</description>'
        '</item></channel></rss>'
    ).encode('utf-8')

    _, cfg = core.source_table()['android-authority']
    items, _ = core.remote_items(
        [('digital', cfg)],
        NOW,
        NOW - timedelta(days=7),
        fetch=True,
        cache=tmp_path / 'cache',
        http_get=lambda url, _now: rss_xml,
    )
    assert len(items) == 1
    assert items[0]['image'] == {'url': hero}

    # Atom feed with https://search.yahoo.com/mrss/ media:group/media:thumbnail also works.
    atom_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="https://search.yahoo.com/mrss/">'
        '<title>HTTPS MRSS Atom</title><entry>'
        '<id>tag:example.test,2026:1</id>'
        '<title>Atom Entry</title>'
        '<link href="https://example.test/atom-1"/>'
        '<published>2026-12-22T12:00:00Z</published>'
        '<media:group><media:description>Atom media summary.</media:description>'
        f'<media:thumbnail url="{hero}"/></media:group>'
        '</entry></feed>'
    ).encode('utf-8')
    parsed = core.parse_feed(atom_xml, 'https://example.test/feed.xml')
    assert len(parsed) == 1
    assert parsed[0]['image'] == hero
    assert parsed[0]['summary'] == 'Atom media summary.'


def test_android_authority_data_content_wrapper_strips_gravatar_chrome_favorites_tags_and_comments():
    hero = 'https://www.androidauthority.com/wp-content/uploads/2025/01/TCL-60-XE-NXTPAPER-5G-In-hand.jpg'
    gravatar = 'https://secure.gravatar.com/avatar/10cbf47b5cef8d4949e5bdb5bbe6c06cc7e213721d50f8dbbef1b9d4550c726d?s=96&d=mm&r=g'
    html = f"""<!doctype html><html><head>
      <title>TCL 60 XE NXTPAPER 5G drops 28% - Android Authority</title>
    </head><body>
    <main class="e_od e_o">
      <div class="e_5k e_d"><p>Affiliate links on Android Authority may earn us a commission. <a href="/external-links/">Learn more.</a></p></div>
      <div class="e_d">
        <div class="e_oi e_0c"><a class="e_pi e_qi" href="https://www.androidauthority.com/mobile/">Mobile</a></div>
        <div>
          <h1 class="e_vl">TCL 60 XE NXTPAPER 5G drops 28%</h1>
          <div class="e_ml e_wl">The paper-like matte phone is discounted 28% right now.</div>
        </div>
        <div class="e_sk e_4c">
          <div class="e_tk">
            <span aria-hidden="true"><picture><img alt="Ryan McNeal" sizes="1.5rem" src="{gravatar}"/></picture></span>
            <div>Ryan McNeal • Dec 22, 2026 — 4:42 PM ET •</div>
          </div>
        </div>
        <div class="e_Xh"><div data-ad-type="leaderboard_atf"></div></div>
        <div class="e_Zk e_6c">
          <div class="e_Yk" data-content-wrapper="true">
            <div class="e_f">
              <picture><img alt="TCL 60 XE NXTPAPER 5G" src="{hero}"/></picture>
              <div>Harley Maranan / Android Authority</div>
            </div>
            <div class="e_xl"><a href="https://google.com"><span class="e_Bl"><img src="/static/icons/google-favorites-g.png" width="24" height="24" alt=""/></span>Get more Android Authority in Google Add to favorites</a></div>
            <div class="e_e"><p>{EN_PROSE_1}</p></div>
            <div class="e_e"><p>{EN_PROSE_2}</p></div>
            <div class="e_e"><p>{EN_PROSE_3}</p></div>
            <div class="e_6k e_2c">
              <div class="e_oi"><a href="https://www.androidauthority.com/deals/">Deals</a></div>
              <div class="e_7k"><a href="https://www.androidauthority.com/tag/deals/">Deals</a><a href="https://www.androidauthority.com/tag/tcl/">TCL</a></div>
            </div>
            <div class="e_xl e_yl"><a href="https://google.com"><img src="/static/icons/google-favorites-g.png" width="24" height="24" alt=""/>Enjoyed this? Get more Android Authority in Google Add to favorites</a></div>
            <div class="e_Zc" id="comments-section">
              <section><h2>Conversation</h2><p>Read what readers said or add your take.</p><button>Open conversation</button></section>
            </div>
          </div>
          <aside class="e_Xk"><p>Readers' poll</p></aside>
        </div>
      </div>
    </main></body></html>"""

    got = extract_html(html, 'https://www.androidauthority.com/tcl-60-xe-nxtpaper-5g-offer-3749333/')
    assert got is not None
    body = got['body']
    imgs = [b['src'] for b in got['blocks'] if b['type'] == 'img']

    # Only the real hero photo remains; zero Gravatar, zero google-favorites icon.
    assert imgs == [hero]
    # Header chrome, breadcrumb, duplicate title/standfirst, byline, favorites, tags, and comments are gone.
    for leaked in (
        'Mobile', 'TCL 60 XE NXTPAPER 5G drops 28%', 'The paper-like matte phone is discounted',
        'Ryan McNeal', '4:42 PM ET', 'Affiliate links on Android Authority',
        'Get more Android Authority in Google', 'Add to favorites', 'Read what readers said',
        "Readers' poll",
    ):
        assert leaked not in body, leaked
    assert not any((b.get('text') or '').strip() in ('Deals', 'News', 'TCL') for b in got['blocks'])

    # All 3 substantive prose paragraphs (including one mentioning "mobile deals" & "Google favorites") stay intact.
    assert EN_PROSE_1 in body
    assert EN_PROSE_2 in body
    assert EN_PROSE_3 in body


def test_android_authority_fallback_without_content_wrapper_and_paywall_guard():
    hero = 'https://www.androidauthority.com/wp-content/uploads/2026/12/phone-hero.jpg'
    gravatar = 'https://secure.gravatar.com/avatar/abcdef1234567890?s=96&d=mm&r=g'
    fallback_html = f"""<!doctype html><html><head>
      <title>Fallback layout deal - Android Authority</title>
    </head><body>
    <main>
      <div><a href="/mobile/">Mobile</a></div>
      <div>
        <h1>Fallback layout deal</h1>
        <div>A short standfirst subtitle matching the RSS description.</div>
      </div>
      <div><img src="{gravatar}" alt="Author"/><span>Alex Writer • Dec 22, 2026 — 2:10 PM ET •</span></div>
      <figure><img src="{hero}" alt="Phone hero"/></figure>
      <p>{EN_PROSE_1}</p>
      <p>{EN_PROSE_2}</p>
      <p>{EN_PROSE_3}</p>
    </main></body></html>"""

    got = extract_html(fallback_html, 'https://www.androidauthority.com/fallback-layout-deal-123/')
    assert got is not None
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [hero]
    assert 'Mobile' not in got['body']
    assert 'Fallback layout deal' not in got['body']
    assert 'short standfirst subtitle' not in got['body']
    assert 'Alex Writer' not in got['body']
    assert EN_PROSE_1 in got['body'] and EN_PROSE_2 in got['body']

    # Paywall outside [data-content-wrapper="true"] inside <main> is still detected and rejected.
    paywalled_aa = f"""<!doctype html><html><head><title>Paid AA - Android Authority</title></head><body>
    <main>
      <div data-content-wrapper="true"><p>{EN_PROSE_1}</p><p>{EN_PROSE_2}</p></div>
      <div class="paywall"><p>Subscribe to continue reading this article.</p></div>
    </main></body></html>"""
    assert extract_html(paywalled_aa, 'https://www.androidauthority.com/paid-aa-1/') is None


def test_global_gravatar_and_favicon_never_leak_into_blocks_or_cover():
    hero = 'https://science.nasa.gov/wp-content/uploads/2026/12/earth-view.jpg'
    gravatar = 'https://secure.gravatar.com/avatar/a488ada52047068f06752b421e04ab555e?s=300&r=g'
    html = f"""<!doctype html><html><head><title>Earth Observation</title></head><body>
    <article>
      <picture><img src="{gravatar}" alt="NASA author"/></picture>
      <img src="https://science.nasa.gov/favicon.ico" alt=""/>
      <figure><img src="{hero}" alt="Satellite view"/></figure>
      <p>{EN_PROSE_1}</p>
      <p>{EN_PROSE_2}</p>
    </article></body></html>"""

    got = extract_html(html, 'https://science.nasa.gov/earth/story-1/')
    assert got is not None
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [hero]

    # Even if an old ingest item carries a Gravatar in item['image'], _apply_hit replaces it with the real hero photo.
    item = news(
        'android-authority', 'digital', 99, lang='en',
        title='Deal', summary='Short.', body='Short.',
        url='https://www.androidauthority.com/deal-99/',
        image={'url': gravatar},
    )
    assert _apply_hit(item, {'ok': True, 'body': got['body'], 'blocks': got['blocks']}) is True
    assert item['image'] == {'url': hero}


# ---------------------------------------------------------------------------
# Class 3 & Class 4: BBC Simorgh SkipLink / 熱讀 removal -> pure Chinese BBC 中文
# ---------------------------------------------------------------------------

def test_bbc_zh_strips_skip_most_read_and_article_links_and_publishes_native_chinese_untranslated():
    hero = 'https://ichef.bbci.co.uk/ace/ws/800/cpsprodpb/a59a/live/8aa1c3a0-fdd3-11f1-ba26-2d78d80197b2.jpg.webp'
    chart = 'https://ichef.bbci.co.uk/ace/ws/800/cpsprodpb/519b/live/1548cf60-fd45-11f1-b462-6bbda1ac84cb.png.webp'
    promo_img_1 = 'https://ichef.bbci.co.uk/ace/ws/660/cpsprodpb/38e8/live/56302dc0-fd13-11f1-857b-116d6e26972c.jpg.webp'
    promo_img_2 = 'https://ichef.bbci.co.uk/ace/ws/660/cpsprodpb/8404/live/a6e79f80-fd29-11f1-857b-116d6e26972c.jpg.webp'
    title = '美國國會通過「史上最強」AI晶片出口管制法案 對中國意味著甚麼？'

    html = f"""<!doctype html><html><head>
      <title>{title} - BBC News 中文</title>
    </head><body>
    <main role="main">
      <div><h1>{title}</h1></div>
      <figure><img src="{hero}" alt="黃仁勳"/><figcaption>圖像來源，Getty Images</figcaption></figure>
      <section role="region" data-testid="byline"><p>Author, 常思穎</p><p>Published 2026年12月22日</p></section>
      <div><p>{ZH_BBC_PROSE_1}</p></div>
      <section aria-label="更多相關內容" data-e2e="article-links-block" role="region">
        <div class="SkipLinkWrapper_wrapper__GLkI_">
          <a class="SkipLinkWrapper_skipLink__LN_Xw" href="#end-of-article-links-block">Skip content and continue reading</a>
          <div class="PromoList_promo__QD7G0">
            <ul>
              <li><a href="/zhongwen/a1">伊朗與烏克蘭 哪場戰爭對柴油價格影響最大？<img src="https://static.files.bbci.co.uk/ws/simorgh-assets/public/images/icons/chevron-forward.svg"/></a></li>
              <li><a href="/zhongwen/a2">中美能源大戰，如何影響你的帳單？<img src="https://static.files.bbci.co.uk/ws/simorgh-assets/public/images/icons/chevron-forward.svg"/></a></li>
            </ul>
          </div>
          <p class="SkipLinkWrapper_endText__qsDVN" id="end-of-article-links-block">End of content</p>
        </div>
      </section>
      <figure><img src="{chart}" alt="晶片出口趨勢圖"/></figure>
      <div><p>{ZH_BBC_PROSE_2}</p></div>
      <section aria-labelledby="recommendations-heading" class="css-1o3v5ug" data-e2e="recommendations-heading" role="region">
        <div class="SkipLinkWrapper_wrapper__GLkI_">
          <a class="SkipLinkWrapper_skipLink__LN_Xw" href="#end-of-recommendations">Skip 熱讀 and continue reading</a>
          <div><strong id="recommendations-heading">熱讀</strong></div>
          <ul role="list">
            <li><img src="{promo_img_1}" alt="客機"/><a href="/zhongwen/r1">不滿前座乘客調低椅背，男子機上打人致航班折返終被判監</a></li>
            <li><img src="{promo_img_2}" alt="谷歌"/><a href="/zhongwen/r2">中國為大學建立「官方翻牆」通道 允許訪問谷歌等網站</a></li>
          </ul>
          <p class="SkipLinkWrapper_endText__qsDVN" id="end-of-recommendations">End of 熱讀</p>
        </div>
      </section>
      <div><p>{ZH_BBC_PROSE_3}</p></div>
      <div class="SkipLinkWrapper_wrapper__GLkI_">
        <a href="#end-of-videos">跳過更多短片並繼續</a>
        <h2>更多短片</h2>
        <p id="end-of-videos">更多短片結束</p>
      </div>
      <section data-e2e="most-read" aria-labelledby="Most-Read" role="region">
        <h2 id="Most-Read">熱門內容</h2>
        <ol><li><a href="/zhongwen/m1">熱門文章一</a></li></ol>
      </section>
    </main></body></html>"""

    url = 'https://www.bbc.com/zhongwen/articles/c5vgg3lnp8m2o/trad'
    got = extract_html(html, url)
    assert got is not None
    body = got['body']
    imgs = [b['src'] for b in got['blocks'] if b['type'] == 'img']

    # Only the real article hero + data chart survive; 0 promo images, 0 chevron icons.
    assert imgs == [hero, chart]
    for leaked in (
        'Skip 熱讀', 'Skip content', 'continue reading', 'End of 熱讀', 'End of content',
        '熱讀', '官方翻牆', '前座乘客調低椅背', '柴油價格影響最大',
        '跳過更多短片', '更多短片', '熱門內容', '熱門文章一', title,
    ):
        assert leaked not in body, leaked

    # All 3 real Traditional Chinese paragraphs survive intact.
    assert ZH_BBC_PROSE_1 in body
    assert ZH_BBC_PROSE_2 in body
    assert ZH_BBC_PROSE_3 in body

    # Class 4 verification: pure BBC 中文 passes native gate with ZERO machine translation!
    item = news(
        'bbc-zh', 'current', 1, lang='zh',
        title=title,
        summary='美國國會通過新一輪晶片出口管制法案，進一步限制中國取得先進AI晶片。',
        url=url,
        body=got['body'],
        blocks=got['blocks'],
        image={'url': 'https://ichef.bbci.co.uk/ace/ws/240/cpsprodpb/a59a/live/8aa1c3a0-fdd3-11f1-ba26-2d78d80197b2.jpg'},
        web_body_source='article',
    )
    assert _apply_hit(item, {'ok': True, 'body': got['body'], 'blocks': got['blocks']}) is True
    assert item['image'] == {'url': hero}
    assert native_title(item) is True
    assert native_summary(item) is True
    assert native_body(item) is True
    assert needs_translation(item) is False

    out = site_item(item)
    assert out is not None
    assert out['translated'] is False
    assert out.get('translation') is None
    assert out['image'] == {'url': hero}


def test_bbc_renamed_skip_wrapper_fallback_and_anti_false_positive_prose_protection():
    html = f"""<!doctype html><html><head><title>BBC Story - BBC News 中文</title></head><body>
    <main>
      <p>{ZH_BBC_PROSE_1}</p>
      <section role="region" class="renamed-obfuscated-box">
        <div class="new-wrapper-hash">
          <a href="#end-of-popular">Skip Most read and continue reading</a>
          <strong>Most read</strong>
          <ul><li><a href="/news/other-1">Unrelated trending story</a></li></ul>
          <p id="end-of-popular">End of Most read</p>
        </div>
      </section>
      <section role="region" class="real-analysis-section">
        <p>部分媒體在評論「熱讀」榜單與社群演算法時指出，讀者往往會跳過推薦區塊而繼續閱讀深度報導。{ZH_BBC_PROSE_2}</p>
      </section>
      <p>{ZH_BBC_PROSE_3}</p>
    </main></body></html>"""

    got = extract_html(html, 'https://www.bbc.com/zhongwen/articles/renamed123/trad')
    assert got is not None
    assert 'Skip Most read' not in got['body']
    assert 'Unrelated trending story' not in got['body']
    assert 'End of Most read' not in got['body']
    # Real prose mentioning 「熱讀」 and 「跳過推薦區塊」 is 100% preserved!
    assert '部分媒體在評論「熱讀」榜單與社群演算法時指出' in got['body']
    assert ZH_BBC_PROSE_1 in got['body']
    assert ZH_BBC_PROSE_3 in got['body']


# ---------------------------------------------------------------------------
# Targeted cache refresh scoping (bbc-zh, android-authority, developers.openai.com)
# ---------------------------------------------------------------------------

def test_targeted_version_refresh_refreshes_only_affected_scopes_and_never_refetches_bbc_world(tmp_path):
    bbc_zh_url = 'https://www.bbc.com/zhongwen/articles/c5vgg3lnp8m2o/trad'
    bbc_world_url = 'https://www.bbc.co.uk/news/articles/ck5yy3p0py7qo'
    aa_url = 'https://www.androidauthority.com/tcl-60-xe-nxtpaper-5g-offer-3749333/'
    oai_dev_url = 'https://developers.openai.com/zh-Hans/blog/webmcp-with-dots'

    cache_path = tmp_path / 'pages.json'
    cache = ExtractCache(cache_path)
    for url, text in (
        (bbc_zh_url, ZH_BBC_PROSE_1 + '\n\nSkip 熱讀 and continue reading\n\n' + ZH_BBC_PROSE_2),
        (bbc_world_url, EN_PROSE_1 + '\n\n' + EN_PROSE_2 + '\n\n' + EN_PROSE_3),
        (aa_url, 'Mobile\n\n' + EN_PROSE_1 + '\n\n' + EN_PROSE_2),
        (oai_dev_url, ZH_BBC_PROSE_1 + '\n\n' + ZH_BBC_PROSE_2),
    ):
        blocks = [{'type': 'p', 'text': p} for p in text.split('\n\n')]
        cache.put(url, {
            'url': url, 'ok': True, 'paid_checked': True,
            'body': blocks_text(blocks), 'blocks': blocks, 'fetched_at': NOW.isoformat(),
        })
    cache.save()

    pages = {
        bbc_zh_url: f'<html><body><main><p>{ZH_BBC_PROSE_1}</p><p>{ZH_BBC_PROSE_2}</p><p>{ZH_BBC_PROSE_3}</p></main></body></html>'.encode(),
        aa_url: f'<html><body><main><div data-content-wrapper="true"><p>{EN_PROSE_1}</p><p>{EN_PROSE_2}</p><p>{EN_PROSE_3}</p></div></main></body></html>'.encode(),
        oai_dev_url: f'<html><body><main><article><p>{ZH_BBC_PROSE_1}</p><p>{ZH_BBC_PROSE_2}</p><p>{ZH_BBC_PROSE_3}</p></article></main></body></html>'.encode(),
    }

    # Transient failure on refresh preserves existing cache instead of downgrading.
    def flaky_http(url, _now):
        raise FetchFailure('timeout', 'timed out')

    flaky_item = news('bbc-zh', 'current', 1, lang='zh', title='法案', summary='短摘要。', body='短摘要。', url=bbc_zh_url)
    apply_extraction([flaky_item], tmp_path, fetch=True, http_get=flaky_http, now=NOW, sleep=lambda _: None)
    assert ExtractCache(cache_path).get(bbc_zh_url)['ok'] is True

    # Natural publish refreshes ONLY bbc-zh, android-authority, developers.openai.com; NEVER bbc-world!
    fetched = []

    def ok_http(url, _now):
        fetched.append(url)
        assert url != bbc_world_url, 'BBC World English must NOT be re-fetched'
        return pages[url]

    items = [
        news('bbc-zh', 'current', 1, lang='zh', title='法案', summary='短摘要。', body='短摘要。', url=bbc_zh_url),
        news('bbc-world', 'current', 2, lang='en', title='World', summary='Short.', body='Short.', url=bbc_world_url),
        news('android-authority', 'digital', 3, lang='en', title='TCL', summary='Short.', body='Short.', url=aa_url),
        news('openai-dev-blog', 'tools', 4, lang='zh', title='WebMCP', summary='短摘要。', body='短摘要。', url=oai_dev_url),
    ]
    rep = apply_extraction(items, tmp_path, fetch=True, http_get=ok_http, now=NOW, sleep=lambda _: None)
    assert fetched == [bbc_zh_url, aa_url, oai_dev_url]
    assert rep['fetched'] == 3
    assert rep['from_cache'] == 1
    assert rep['applied'] == 4

    updated = ExtractCache(cache_path)
    assert updated.get(bbc_zh_url)['extract_version'] == BBC_ZH_EXTRACT_VERSION
    assert updated.get(aa_url)['extract_version'] == ANDROID_AUTHORITY_EXTRACT_VERSION
    assert updated.get(oai_dev_url)['extract_version'] == OPENAI_DEV_EXTRACT_VERSION
    assert updated.get(bbc_world_url).get('extract_version') is None

    # Subsequent run serves all 4 from cache with 0 fetches.
    fetched.clear()
    rep2 = apply_extraction(
        [news('bbc-zh', 'current', 1, lang='zh', title='法案', summary='短摘要。', body='短摘要。', url=bbc_zh_url),
         news('android-authority', 'digital', 3, lang='en', title='TCL', summary='Short.', body='Short.', url=aa_url),
         news('openai-dev-blog', 'tools', 4, lang='zh', title='WebMCP', summary='短摘要。', body='短摘要。', url=oai_dev_url)],
        tmp_path, fetch=True, http_get=ok_http, now=NOW,
    )
    assert fetched == []
    assert rep2['from_cache'] == 3
