"""Item 840 Wave 3b: HTML-DOM-only publisher noise cleaners + W3-4 anti-false-positive & cache immutability tests.

All fixtures are synthetic, desensitized HTML fragments. No network calls.
"""
from __future__ import annotations

import copy
import hashlib

from rebang.extract import (
    HAVE_BODY_CHARS,
    MAX_FETCH_PER_RUN,
    ExtractCache,
    _apply_hit,
    _clean_extracted_blocks,
    apply_extraction,
    extract_html,
)
from tests.rebang_site_testdata import NOW, news


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


# Reusable long synthetic paragraphs containing potentially confusing keywords
# ("related", "author", "world", "advertisement", "source", "comments", "press", etc.)
# to prove zero false-positive deletion on real news prose.
PROSE_ENVOY = (
    'Diplomats from twelve capitals met on Tuesday to review maritime corridors, '
    'noting that related supply chain pressures and world shipping insurance rates '
    'remain elevated according to an official trade source quoted by the author of the report.'
)
PROSE_MARKETS = (
    'Analysts said public comments submitted to the regulatory panel highlighted how '
    'digital advertisement spending, press briefings, and independent author assessments '
    'shaped institutional expectations across energy and semiconductor markets this quarter.'
)
PROSE_TECH = (
    'Engineers published open benchmarks showing that distributed inference clusters cut '
    'tail latency by thirty-four percent while preserving reproducible audit logs for '
    'safety teams reviewing related model evaluations and published press documentation.'
)


# ---------------------------------------------------------------------------
# 0. W3-4 Core Guard: Exact-equality data-component / data-testid matching
# ---------------------------------------------------------------------------

def test_drop_noise_exact_data_component_and_testid_never_drops_substring_matches():
    html = f"""<!doctype html><html><head><title>Grid Update</title></head><body>
    <article>
      <div data-component="byline-block"><p>By Alex Reporter</p></div>
      <div data-component="timestamp"><time>38 minutes ago</time></div>
      <div data-testid="share-tools"><span>Share this page</span></div>
      <div data-component="social-embed-consent"><p>Allow social media content?</p></div>
      <div data-component="text-block"><p>{PROSE_ENVOY}</p></div>
      <div data-component="subheadline-block"><h2>Regional trade outlook</h2></div>
      <div data-component="image-block">
        <figure>
          <img src="https://img.example.invalid/port.jpg" alt="Container terminal">
          <span data-component="media-credit">Wire Agency Credit</span>
          <figcaption>Containers stacked at the deep-water terminal.</figcaption>
        </figure>
      </div>
      <div data-component="related-text-block"><p>{PROSE_MARKETS}</p></div>
      <div data-testid="share-price-chart"><p>Share price volatility declined sharply after the quarterly guidance update was released to investors.</p></div>
      <div data-component="commentary-block"><p>{PROSE_TECH}</p></div>
      <div data-component="unordered-list-block"><ul><li>Port throughput rose six percent year on year.</li></ul></div>
      <div data-component="ordered-list-block"><ol><li>First phase inspection completed in March.</li></ol></div>
      <div data-component="quote-block"><blockquote><p>Stable logistics depend on transparent customs rules.</p></blockquote></div>
      <div data-component="topic-list"><h2>Related topics</h2><ul><li><a href="/t/1">Shipping</a></li></ul></div>
      <div data-component="links-block"><h2>More on this story</h2><ul><li><a href="/s/2">Other Story</a></li></ul></div>
      <div data-testid="tag-list"><a href="/tag/trade">Trade</a></div>
    </article></body></html>"""

    got = extract_html(html, 'https://generic-news.example.invalid/grid-update')
    assert got is not None
    body = got['body']

    # Exact-match non-prose components are 100% removed
    for noise in (
        'By Alex Reporter', '38 minutes ago', 'Share this page',
        'Allow social media content?', 'Wire Agency Credit',
        'Related topics', 'More on this story', 'Other Story',
    ):
        assert noise not in body, noise

    # All real content components + adversarial substring-trap data-component/data-testid are 100% kept
    assert PROSE_ENVOY in body
    assert 'Regional trade outlook' in body
    assert PROSE_MARKETS in body
    assert 'Share price volatility declined sharply' in body
    assert PROSE_TECH in body
    assert 'Port throughput rose six percent' in body
    assert 'First phase inspection completed' in body
    assert 'Stable logistics depend on transparent customs rules.' in body
    assert 'Containers stacked at the deep-water terminal.' in body
    imgs = [b for b in got['blocks'] if b['type'] == 'img']
    assert [i['src'] for i in imgs] == ['https://img.example.invalid/port.jpg']
    types = [b['type'] for b in got['blocks']]
    assert {'p', 'h', 'img', 'ul', 'ol', 'quote'}.issubset(set(types))


# ---------------------------------------------------------------------------
# 1. BBC World (bbc.co.uk / bbc.com)
# ---------------------------------------------------------------------------

def test_bbc_world_removes_byline_timestamp_related_and_keeps_prose_and_images():
    html = f"""<!doctype html><html><head><title>Maritime talks resume - BBC News</title></head><body>
    <article>
      <div data-component="byline-block"><p>By Jordan Ellis</p><p>Washington correspondent</p></div>
      <div class="ssrcss-byline"><p>By Jordan Ellis, BBC News</p></div>
      <div data-component="timestamp"><time datetime="2026-12-19T08:00:00Z">38 minutes ago</time></div>
      <p>Updated 15 minutes ago</p>
      <div data-component="image-block">
        <figure>
          <img src="https://ichef.bbci.co.uk/news/859/cpsprodpb/hero.jpg" alt="Harbor view">
          <span data-testid="media-credit">Getty Images</span>
          <figcaption>Vessels anchored outside the eastern channel.</figcaption>
        </figure>
      </div>
      <div data-component="text-block"><p>{PROSE_ENVOY}</p></div>
      <div data-component="text-block"><p>The session opened at <time datetime="14:00Z">14:00 GMT</time> with delegates discussing related topics from last winter.</p></div>
      <div data-component="subheadline-block"><h2>Economic stakes for coastal ports</h2></div>
      <div data-component="text-block"><p>{PROSE_MARKETS}</p></div>
      <div data-component="text-block"><p>{PROSE_TECH}</p></div>
      <div data-component="topic-list"><h2>Related topics</h2><ul><li><a href="/news/topics/1">Maritime trade</a></li></ul></div>
      <section class="more-stories">
        <h2>More on this story</h2>
        <ul><li><a href="/news/articles/other1">Earlier port dispute</a></li></ul>
      </section>
    </article></body></html>"""

    for url in (
        'https://www.bbc.co.uk/news/articles/synthetic123',
        'https://www.bbc.com/news/articles/synthetic123',
    ):
        got = extract_html(html, url)
        assert got is not None, url
        body = got['body']
        for noise in (
            'By Jordan Ellis', 'Washington correspondent', '38 minutes ago',
            'Updated 15 minutes ago', 'Getty Images', 'Related topics',
            'More on this story', 'Earlier port dispute',
        ):
            assert noise not in body, (url, noise)
        # Anti-false-positive preservation checks
        assert PROSE_ENVOY in body
        assert 'opened at 14:00 GMT with delegates discussing related topics' in body
        assert 'Economic stakes for coastal ports' in body
        assert PROSE_MARKETS in body
        assert PROSE_TECH in body
        assert 'Vessels anchored outside the eastern channel.' in body
        assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [
            'https://ichef.bbci.co.uk/news/859/cpsprodpb/hero.jpg',
        ]


# ---------------------------------------------------------------------------
# 2. CNA World (channelnewsasia.com)
# ---------------------------------------------------------------------------

def test_cna_world_removes_breadcrumb_dup_title_dup_lead_source_and_keeps_body():
    lead = (
        'Envoys from both capitals said technical working groups will convene next month '
        'to review tariff exemptions, customs verification, and maritime safety protocols across the strait.'
    )
    html = f"""<!doctype html><html><head><title>Envoys agree to resume maritime talks - CNA</title></head><body>
    <article class="node node--article-content">
      <section class="block-field-blocknodearticlefield-category"><a href="/world">World</a></section>
      <p>World</p>
      <h1 class="h1--page-title">Envoys agree to resume maritime talks</h1>
      <div class="content-detail__description"><p>{lead}</p></div>
      <figure class="detail-hero-media">
        <img src="https://www.channelnewsasia.com/media/hero.jpg" alt="Delegates arriving">
        <figcaption>Delegates arrive for opening talks.</figcaption>
      </figure>
      <section class="block-field-blocknodearticlefield-content">
        <div class="text-long">
          <p>{lead}</p>
          <p>{PROSE_ENVOY}</p>
          <h2>Regional shipping response</h2>
          <p>{PROSE_MARKETS}</p>
          <figure><img src="https://www.channelnewsasia.com/media/chart.jpg" alt="Route chart"></figure>
          <p>A ministry source told reporters that world freight operators welcomed the timetable without mentioning any advertisement campaign.</p>
        </div>
      </section>
      <section class="block-field-blocknodearticlefield-source"><div class="source__block">Source: Reuters/as</div></section>
      <section class="block--type-subscription-cta-block"><h2>Download our app</h2></section>
    </article></body></html>"""

    got = extract_html(html, 'https://www.channelnewsasia.com/world/synthetic-maritime-talks')
    assert got is not None
    body = got['body']

    # Noise removed
    assert 'Source: Reuters/as' not in body
    assert 'Download our app' not in body
    assert 'Envoys agree to resume maritime talks' not in body
    assert not any(b.get('text') == 'World' for b in got['blocks'])
    # Duplicate lead only appears ONCE (the body paragraph, not the standfirst)
    assert body.count(lead) == 1

    # Body, subheading, prose with sensitive words, hero + inline images 100% preserved
    assert PROSE_ENVOY in body
    assert PROSE_MARKETS in body
    assert 'Regional shipping response' in body
    assert 'A ministry source told reporters that world freight operators' in body
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [
        'https://www.channelnewsasia.com/media/hero.jpg',
        'https://www.channelnewsasia.com/media/chart.jpg',
    ]


# ---------------------------------------------------------------------------
# 3. OpenAI Blog (openai.com)
# ---------------------------------------------------------------------------

def test_openai_blog_removes_hero_meta_and_keep_reading_cards_while_preserving_rich_body():
    html = f"""<!doctype html><html><head><title>Human oversight of AI research | OpenAI</title></head><body>
    <main>
      <article>
        <div class="flex flex-col">
          <div class="flex gap-2">
            <time datetime="2026-12-18">December 18, 2026</time>
            <div><a href="/news/research/">Research</a><a href="/news/publication/">Publication</a><a href="/news/safety-alignment/">Safety &amp; Alignment</a></div>
          </div>
          <h1>Human oversight of AI research</h1>
          <div><span>Share</span><span>Listen to article</span></div>
        </div>
        <div class="prose">
          <p>{PROSE_TECH}</p>
          <h2>Structured review methodology</h2>
          <p>{PROSE_MARKETS}</p>
          <blockquote><p>Clear evaluation rubrics help reviewers keep reading complex traces without fatigue.</p></blockquote>
          <ul><li>Audit every high-stakes tool invocation before release.</li></ul>
          <pre><code>def score_trace(steps):\n    return sum(s.weight for s in steps)</code></pre>
          <figure><img src="https://cdn.openai.com/article/diagram.png" alt="Oversight flow"><figcaption>Oversight workflow diagram.</figcaption></figure>
          <p>{PROSE_ENVOY}</p>
          <section class="footnotes">
            <h2>Footnotes</h2>
            <ol><li>We define oversight coverage as the share of tool calls reviewed by domain specialists.</li></ol>
          </section>
        </div>
        <section class="mt-16">
          <div class="flex justify-between"><h2>Keep reading</h2><a href="/news/">View all</a></div>
          <div class="grid grid-cols-3">
            <a href="/index/rec-1/"><img src="https://cdn.openai.com/rec/card1-1080.jpg" width="1080" height="720"><h3>Dynamic Weird Machine Programming</h3></a>
            <a href="/index/rec-2/"><img src="https://cdn.openai.com/rec/card2-1080.jpg" width="1080" height="720"><h3>Reconstructing Molecular Structures</h3></a>
            <a href="/index/rec-3/"><img src="https://cdn.openai.com/rec/card3-1080.jpg" width="1080" height="720"><h3>Scaling Interpretability Benchmarks</h3></a>
          </div>
        </section>
      </article>
    </main></body></html>"""

    got = extract_html(html, 'https://openai.com/index/human-oversight-of-ai-research')
    assert got is not None
    body = got['body']

    # Header meta & trailing Keep reading + 3 recommendation cover images 100% removed
    for noise in (
        'December 18, 2026', 'ResearchPublication', 'Safety & Alignment',
        'Human oversight of AI research', 'Listen to article',
        'Keep reading', 'View all', 'Dynamic Weird Machine Programming',
        'Reconstructing Molecular Structures', 'Scaling Interpretability Benchmarks',
    ):
        assert noise not in body, noise

    imgs = [b['src'] for b in got['blocks'] if b['type'] == 'img']
    assert imgs == ['https://cdn.openai.com/article/diagram.png']

    # Rich body (paragraphs, H2, quote containing "keep reading", list, code, diagram, footnotes) 100% preserved
    assert PROSE_TECH in body
    assert 'Structured review methodology' in body
    assert 'help reviewers keep reading complex traces' in body
    assert 'Audit every high-stakes tool invocation' in body
    assert 'def score_trace(steps):' in body
    assert 'We define oversight coverage as the share of tool calls' in body


# ---------------------------------------------------------------------------
# 4. MIT News AI (news.mit.edu)
# ---------------------------------------------------------------------------

def test_mit_news_removes_download_image_related_and_press_inquiries_while_keeping_figures():
    html = f"""<!doctype html><html><head><title>Microbial synthesis model | MIT News</title></head><body>
    <article>
      <figure>
        <img src="https://news.mit.edu/sites/default/files/images/202612/lab-plate.jpg" alt="Lab plate">
        <a class="news-article--media--gallery--item--download" href="/download/1">↓ Download image</a>
        <figcaption>Researchers inspecting microbial assay plates in the lab.</figcaption>
      </figure>
      <p>{PROSE_TECH}</p>
      <h2>Experimental validation</h2>
      <p>{PROSE_MARKETS}</p>
      <p>Students can download the open dataset from the repository to reproduce related press benchmarks and verify every source measurement.</p>
      <p>{PROSE_ENVOY}</p>
      <section class="news-article--related">
        <h2>Related</h2>
        <ul><li><a href="/2026/other-ai">Another MIT AI Study</a></li></ul>
      </section>
      <section class="news-article--press-inquiries">
        <h2>Press Inquiries</h2>
        <p>MIT News Office</p>
        <p>Phone: 617-253-2709</p>
        <p>Email: newsoffice@mit.edu</p>
        <p>*Terms of use: MIT News content is licensed under CC BY-NC-ND.</p>
      </section>
    </article></body></html>"""

    got = extract_html(html, 'https://news.mit.edu/2026/microbial-synthesis-model-1219')
    assert got is not None
    body = got['body']

    for noise in (
        'Download image', 'Another MIT AI Study', 'Press Inquiries',
        '617-253-2709', 'newsoffice@mit.edu', 'Terms of use:',
    ):
        assert noise not in body, noise

    assert PROSE_TECH in body
    assert 'Experimental validation' in body
    assert 'Students can download the open dataset' in body
    assert PROSE_ENVOY in body
    assert 'Researchers inspecting microbial assay plates' in body
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [
        'https://news.mit.edu/sites/default/files/images/202612/lab-plate.jpg',
    ]


# ---------------------------------------------------------------------------
# 5. Apple Newsroom (apple.com/newsroom)
# ---------------------------------------------------------------------------

def test_apple_newsroom_removes_press_contacts_and_share_download_bar_while_keeping_launch_story():
    html = f"""<!doctype html><html><head><title>Apple introduces redesigned Health app - Apple</title></head><body>
    <article>
      <div class="nr-share"><a href="#share">Share article</a><a href="#copy">Copy link</a></div>
      <p>{PROSE_TECH}</p>
      <h2>Personalized health insights</h2>
      <figure><img src="https://www.apple.com/newsroom/images/2026/12/health-hero.jpg" alt="Health app screen"></figure>
      <p>{PROSE_MARKETS}</p>
      <p>The company said users can share summarized lab records with physicians and download encrypted health reports anywhere in the world.</p>
      <p>{PROSE_ENVOY}</p>
      <div class="download-assets"><a href="/newsroom/download-all.zip">Download all images</a></div>
      <section class="section-presscontacts">
        <h2>Press Contacts</h2>
        <p>Apple Media Helpline</p>
        <p><a href="mailto:media.help@apple.com">media.help@apple.com</a></p>
        <p>(408) 974-2042</p>
      </section>
    </article></body></html>"""

    got = extract_html(html, 'https://www.apple.com/newsroom/2026/12/redesigned-health-app/')
    assert got is not None
    body = got['body']

    for noise in (
        'Share article', 'Copy link', 'Download all images',
        'Press Contacts', 'Apple Media Helpline', 'media.help@apple.com', '(408) 974-2042',
    ):
        assert noise not in body, noise

    assert PROSE_TECH in body
    assert 'Personalized health insights' in body
    assert 'users can share summarized lab records' in body
    assert PROSE_ENVOY in body
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [
        'https://www.apple.com/newsroom/images/2026/12/health-hero.jpg',
    ]


# ---------------------------------------------------------------------------
# 6. Android Authority (androidauthority.com)
# ---------------------------------------------------------------------------

def test_android_authority_removes_affiliate_breadcrumbs_author_comments_and_keeps_review():
    html = f"""<!doctype html><html><head><title>Pixel battery endurance review - Android Authority</title></head><body>
    <article>
      <div class="breadcrumbs"><a href="/">Home</a> &gt; <a href="/reviews/">Reviews</a> &gt; <a href="/phones/">Phones</a></div>
      <div class="author-bar"><span>By Taylor Brooks</span><span>December 18, 2026</span></div>
      <p>Android Authority may earn an affiliate commission when you buy through links on our site at no extra cost to you.</p>
      <p>{PROSE_TECH}</p>
      <figure><img src="https://www.androidauthority.com/wp-content/uploads/2026/12/battery-test.jpg" alt="Battery chart"></figure>
      <h2>Thermal throttling under load</h2>
      <p>{PROSE_MARKETS}</p>
      <p>Industry watchers noted that affiliate commission policies and reader comments rarely alter how lab engineers calibrate battery drain benchmarks.</p>
      <p>{PROSE_ENVOY}</p>
      <section class="conversation-box">
        <h2>Conversation</h2>
        <p>Read what readers are saying or leave your own.</p>
        <a href="#comments">View comments</a>
      </section>
    </article></body></html>"""

    got = extract_html(html, 'https://www.androidauthority.com/pixel-battery-endurance-review-999999/')
    assert got is not None
    body = got['body']

    for noise in (
        'By Taylor Brooks', 'earn an affiliate commission', 'Home > Reviews',
        'Read what readers are saying', 'View comments',
    ):
        assert noise not in body, noise

    # Mid-article review prose mentioning "affiliate commission" & "reader comments" is preserved!
    assert PROSE_TECH in body
    assert 'Thermal throttling under load' in body
    assert 'affiliate commission policies and reader comments rarely alter' in body
    assert PROSE_ENVOY in body
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [
        'https://www.androidauthority.com/wp-content/uploads/2026/12/battery-test.jpg',
    ]


# ---------------------------------------------------------------------------
# 7. DW World (dw.com)
# ---------------------------------------------------------------------------

def test_dw_world_removes_ad_placeholders_and_german_notice_while_keeping_prose():
    html = f"""<!doctype html><html><head><title>European rail freight expansion - DW</title></head><body>
    <article>
      <p>{PROSE_ENVOY}</p>
      <div class="dw-ad-box">Advertisement</div>
      <p>广告</p>
      <figure><img src="https://static.dw.com/image/rail-freight.jpg" alt="Freight train"></figure>
      <p>{PROSE_MARKETS}</p>
      <p>German rail officials said public advertisement campaigns and regional source funding helped double overnight container traffic across alpine corridors.</p>
      <p>{PROSE_TECH}</p>
      <p><em>This article was originally written in German.</em></p>
    </article></body></html>"""

    got = extract_html(html, 'https://www.dw.com/en/european-rail-freight-expansion/a-80264884')
    assert got is not None
    body = got['body']

    assert not any(b.get('text') in ('Advertisement', '广告') for b in got['blocks'])
    assert 'This article was originally written in German' not in body

    assert PROSE_ENVOY in body
    assert PROSE_MARKETS in body
    assert 'German rail officials said public advertisement campaigns' in body
    assert PROSE_TECH in body
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [
        'https://static.dw.com/image/rail-freight.jpg',
    ]


# ---------------------------------------------------------------------------
# 8. NPR World (npr.org)
# ---------------------------------------------------------------------------

def test_npr_world_removes_slug_dup_title_meta_audio_share_and_keeps_story_and_photos():
    html = f"""<!doctype html><html><head><title>Coastal towns rebuild sea walls : NPR</title></head><body>
    <article>
      <div class="slug-wrap"><h3 class="slug"><a href="/sections/world/">World</a></h3></div>
      <div class="storytitle"><h1>Coastal towns rebuild sea walls</h1></div>
      <div class="story-meta"><div class="dateblock">December 18, 2026 · 6:00 AM ET</div><div class="byline">By Morgan Diaz</div></div>
      <div class="bucketwrap audio">
        <div class="audio-module">
          <div class="audio-module-tools"><span>Listen · 4:12</span><a href="/transcript">Transcript</a></div>
        </div>
      </div>
      <div class="share-tools"><a href="#share">Share</a></div>
      <div id="storytext" class="storytext">
        <div class="bucketwrap image">
          <img src="https://npr.brightspotcdn.com/dims4/seawall.jpg" alt="Coastal barrier">
          <div class="enlarge_measure">Enlarge this image</div>
          <div class="toggle-caption">toggle caption</div>
        </div>
        <p>{PROSE_ENVOY}</p>
        <h2>Funding municipal resilience</h2>
        <p>{PROSE_MARKETS}</p>
        <p>Local residents said community audio archives and shared flood maps helped world coastal planners evaluate each storm surge source.</p>
        <p>{PROSE_TECH}</p>
      </div>
    </article></body></html>"""

    got = extract_html(html, 'https://www.npr.org/2026/12/18/nx-s1-555555/coastal-towns-rebuild-sea-walls')
    assert got is not None
    body = got['body']

    for noise in (
        'Coastal towns rebuild sea walls', '6:00 AM ET', 'By Morgan Diaz',
        'Listen · 4:12', 'Transcript', 'Enlarge this image', 'toggle caption',
    ):
        assert noise not in body, noise
    assert not any(b.get('text') == 'World' for b in got['blocks'])

    assert PROSE_ENVOY in body
    assert 'Funding municipal resilience' in body
    assert 'community audio archives and shared flood maps' in body
    assert PROSE_TECH in body
    assert [b['src'] for b in got['blocks'] if b['type'] == 'img'] == [
        'https://npr.brightspotcdn.com/dims4/seawall.jpg',
    ]


# ---------------------------------------------------------------------------
# 9. Conversable Economist & Liberty Street Economics
# ---------------------------------------------------------------------------

def test_conversable_economist_and_liberty_street_remove_posted_by_avatar_and_comments_keep_charts():
    conversable_html = f"""<!doctype html><html><head><title>Productivity trends - Conversable Economist</title></head><body>
    <article>
      <p>{PROSE_MARKETS}</p>
      <blockquote><p>Long-run productivity gains reflect organizational learning as much as capital deepening.</p></blockquote>
      <ul><li>Manufacturing output per hour accelerated across three cohorts.</li></ul>
      <figure><img src="https://conversableeconomist.com/wp-content/uploads/2026/12/chart-prod.png" width="900" height="520" alt="Productivity chart"></figure>
      <p>The report posted by the census bureau explains why reader comments on labor surveys often overlook seasonal adjustments.</p>
      <p>{PROSE_ENVOY}</p>
      <div class="posted-by-card">
        <img src="https://secure.gravatar.com/avatar/123456?s=60" width="60" height="60" alt="author avatar">
        <p>Posted by conversableeconomist on December 18, 2026</p>
      </div>
      <div class="comments-wrap">
        <h3>Comments</h3>
        <p><a href="/feed/comments">Subscribe to comments (Atom)</a></p>
      </div>
    </article></body></html>"""

    got_ce = extract_html(conversable_html, 'https://conversableeconomist.com/2026/12/productivity-trends/')
    assert got_ce is not None
    assert 'Posted by conversableeconomist' not in got_ce['body']
    assert 'Subscribe to comments' not in got_ce['body']
    assert not any(b.get('text') == 'Comments' for b in got_ce['blocks'])
    assert [b['src'] for b in got_ce['blocks'] if b['type'] == 'img'] == [
        'https://conversableeconomist.com/wp-content/uploads/2026/12/chart-prod.png',
    ]
    assert PROSE_MARKETS in got_ce['body']
    assert 'organizational learning as much as capital deepening' in got_ce['body']
    assert 'Manufacturing output per hour accelerated' in got_ce['body']
    assert 'The report posted by the census bureau explains why reader comments' in got_ce['body']

    liberty_html = f"""<!doctype html><html><head><title>DSGE Forecast - Liberty Street Economics</title></head><body>
    <article>
      <p>{PROSE_MARKETS}</p>
      <figure><img src="https://libertystreeteconomics.newyorkfed.org/wp-content/uploads/2026/12/dsge-fan.png" width="920" height="540" alt="DSGE fan chart"></figure>
      <p>{PROSE_TECH}</p>
      <p>Disclaimer: The views expressed in this post are those of the authors and do not necessarily reflect the position of the Federal Reserve Bank of New York.</p>
      <div class="post-comments-tail">
        <h3>Comments</h3>
        <p><a href="/comments/feed/">Subscribe to the comments feed for this post</a></p>
      </div>
    </article></body></html>"""

    got_lse = extract_html(liberty_html, 'https://libertystreeteconomics.newyorkfed.org/2026/12/dsge-forecast/')
    assert got_lse is not None
    assert 'Subscribe to the comments feed' not in got_lse['body']
    assert not any(b.get('text') == 'Comments' for b in got_lse['blocks'])
    assert PROSE_MARKETS in got_lse['body']
    assert PROSE_TECH in got_lse['body']
    assert 'Disclaimer: The views expressed in this post' in got_lse['body']
    assert [b['src'] for b in got_lse['blocks'] if b['type'] == 'img'] == [
        'https://libertystreeteconomics.newyorkfed.org/wp-content/uploads/2026/12/dsge-fan.png',
    ]


# ---------------------------------------------------------------------------
# 10. Host isolation: Publisher rules must NOT leak to unrelated domains
# ---------------------------------------------------------------------------

def test_publisher_specific_cleaners_do_not_affect_unrelated_hosts():
    html = f"""<!doctype html><html><head><title>Independent essay</title></head><body>
    <article>
      <p>{PROSE_ENVOY}</p>
      <p>{PROSE_MARKETS}</p>
      <p>Advertisement</p>
      <p>This article was originally written in German.</p>
      <p>Posted by independent_author</p>
    </article></body></html>"""

    got = extract_html(html, 'https://unrelated-journal.example.invalid/essay')
    assert got is not None
    assert 'Advertisement' in got['body']
    assert 'This article was originally written in German.' in got['body']
    assert 'Posted by independent_author' in got['body']


# ---------------------------------------------------------------------------
# 11. W3-4 Iron Law: Zero mutation of cached historical pages & untouched thresholds
# ---------------------------------------------------------------------------

def test_cached_pages_have_zero_body_sha256_drift_and_thresholds_unchanged(tmp_path):
    assert HAVE_BODY_CHARS == 800
    assert MAX_FETCH_PER_RUN == 40

    legacy_cases = [
        (
            'bbc-world',
            'current',
            'https://www.bbc.co.uk/news/articles/cached-bbc-1',
            [
                {'type': 'p', 'text': 'By Legacy Author'},
                {'type': 'p', 'text': '38 minutes ago'},
                {'type': 'p', 'text': PROSE_ENVOY},
                {'type': 'p', 'text': PROSE_MARKETS},
                {'type': 'h', 'level': 2, 'text': 'Related topics'},
                {'type': 'ul', 'items': ['World Trade']},
            ],
        ),
        (
            'cna-world',
            'current',
            'https://www.channelnewsasia.com/world/cached-cna-1',
            [
                {'type': 'p', 'text': 'World'},
                {'type': 'p', 'text': PROSE_ENVOY},
                {'type': 'p', 'text': PROSE_MARKETS},
                {'type': 'p', 'text': 'Source: Reuters/as'},
            ],
        ),
        (
            'openai-blog',
            'tech-ai',
            'https://openai.com/index/cached-openai-1',
            [
                {'type': 'p', 'text': 'December 18, 2026'},
                {'type': 'p', 'text': PROSE_TECH},
                {'type': 'p', 'text': PROSE_MARKETS},
                {'type': 'h', 'level': 2, 'text': 'Keep reading'},
                {'type': 'p', 'text': 'View all'},
            ],
        ),
        (
            'dw-world',
            'current',
            'https://www.dw.com/en/cached-dw-1/a-12345',
            [
                {'type': 'p', 'text': PROSE_ENVOY},
                {'type': 'p', 'text': 'Advertisement'},
                {'type': 'p', 'text': PROSE_TECH},
                {'type': 'p', 'text': 'This article was originally written in German.'},
            ],
        ),
        (
            'conversable-economist',
            'finance',
            'https://conversableeconomist.com/2026/12/cached-ce-1/',
            [
                {'type': 'p', 'text': PROSE_MARKETS},
                {'type': 'p', 'text': PROSE_ENVOY},
                {'type': 'p', 'text': 'Posted by conversableeconomist'},
                {'type': 'p', 'text': 'Subscribe to comments'},
            ],
        ),
    ]

    cache = ExtractCache(tmp_path / 'pages.json')
    items = []
    expected = {}
    for idx, (source_id, channel, url, blocks) in enumerate(legacy_cases, start=1):
        body = '\n\n'.join(
            b['text'] if 'text' in b else '\n'.join(b.get('items') or [])
            for b in blocks
        )
        # Direct `_clean_extracted_blocks` check: must be a no-op on legacy cached noise
        cleaned_blocks, changed = _clean_extracted_blocks(copy.deepcopy(blocks))
        assert changed is False, source_id
        assert cleaned_blocks == blocks, source_id

        hit = {'url': url, 'ok': True, 'paid_checked': True, 'body': body, 'blocks': copy.deepcopy(blocks)}
        cache.put(url, hit)

        item_direct = news(source_id, channel, idx, url=url, title='Cached story', summary='Short.', body='Short.', lang='en')
        assert _apply_hit(item_direct, hit) is True
        assert _sha256(item_direct['body']) == _sha256(body)
        assert item_direct['blocks'] == blocks

        item = news(source_id, channel, idx, url=url, title='Cached story', summary='Short.', body='Short.', lang='en')
        items.append(item)
        expected[url] = (_sha256(body), copy.deepcopy(blocks))

    cache.save()
    report = apply_extraction(items, tmp_path, fetch=False, now=NOW)
    assert report['from_cache'] == len(legacy_cases)
    assert report['applied'] == len(legacy_cases)

    for item in items:
        exp_sha, exp_blocks = expected[item['url']]
        assert _sha256(item['body']) == exp_sha, item['source_id']
        assert item['blocks'] == exp_blocks, item['source_id']


# ---------------------------------------------------------------------------
# 12. Red-team edge cases (mid-article headings, flat cards, Chinese prose keywords, paywalls)
# ---------------------------------------------------------------------------

def test_redteam_mid_article_headings_and_chinese_sensitive_keywords_are_preserved():
    zh_prose = (
        '多位作者在最新世界经济评估中指出，相关产业链调整与广告投放迁移并非单一来源导致，'
        '企业公开评论与新闻媒体报道均印证了这一趋势将在未来两个季度持续显现。'
    ) * 3
    html = f"""<!doctype html><html><head><title>Mid-article section test | OpenAI</title></head><body>
    <article>
      <p>{PROSE_TECH}</p>
      <h2>Keep reading</h2>
      <p>{PROSE_MARKETS}</p>
      <h2>Related</h2>
      <p>{zh_prose}</p>
      <h2>Press Contacts</h2>
      <p>{PROSE_ENVOY}</p>
    </article></body></html>"""

    for url in (
        'https://openai.com/index/mid-section-test',
        'https://news.mit.edu/2026/mid-section-test',
        'https://www.apple.com/newsroom/2026/12/mid-section-test/',
        'https://www.bbc.co.uk/news/articles/mid-section-test',
    ):
        got = extract_html(html, url)
        assert got is not None, url
        assert PROSE_TECH in got['body'], url
        assert PROSE_MARKETS in got['body'], url
        assert zh_prose in got['body'], url
        assert PROSE_ENVOY in got['body'], url


def test_redteam_openai_flat_keep_reading_cards_with_long_link_teasers_and_h1_before_meta():
    long_card_teaser = (
        'Explore how automated theorem provers and symbolic verification agents collaborate '
        'across long-horizon engineering tasks with structured evaluation suites and telemetry.'
    )
    html = f"""<!doctype html><html><head><title>Verifier scaling</title></head><body>
    <article>
      <h1>Verifier scaling</h1>
      <p>December 18, 2026</p>
      <div><a href="/news/research/">Research</a><a href="/news/safety-alignment/">Safety &amp; Alignment</a></div>
      <p>{PROSE_TECH}</p>
      <p>{PROSE_MARKETS}</p>
      <h2>Keep reading</h2>
      <a href="/news/">View all</a>
      <div class="cards">
        <a href="/index/rec-a/"><img src="https://cdn.openai.com/rec/a.jpg" width="1080" height="720"><p>{long_card_teaser}</p></a>
        <a href="/index/rec-b/"><img src="https://cdn.openai.com/rec/b.jpg" width="1080" height="720"><p>{long_card_teaser}</p></a>
      </div>
    </article></body></html>"""

    got = extract_html(html, 'https://openai.com/index/verifier-scaling')
    assert got is not None
    assert 'Verifier scaling' not in got['body']
    assert 'December 18, 2026' not in got['body']
    assert 'Keep reading' not in got['body']
    assert 'View all' not in got['body']
    assert long_card_teaser not in got['body']
    assert [b for b in got['blocks'] if b['type'] == 'img'] == []
    assert PROSE_TECH in got['body'] and PROSE_MARKETS in got['body']


def test_redteam_bbc_without_data_component_case_insensitive_attrs_and_paywall_preserved():
    # 1) BBC page without data-component attributes + mixed-case/whitespace data-testid
    bbc_plain = f"""<!doctype html><html><head><title>Plain BBC Story - BBC News</title></head><body>
    <article>
      <div data-component=" BYLINE-BLOCK "><p>By Upper Case</p></div>
      <div class="byline"><p>By Sam Reid</p></div>
      <time>2 hours ago</time>
      <p>{PROSE_ENVOY}</p>
      <p>Briefings began at <time>09:30 GMT</time> with regional delegates reviewing shipping tariffs.</p>
      <p>{PROSE_MARKETS}</p>
      <h2>Related topics</h2>
      <ul><li><a href="/news/topics/x">Shipping</a></li></ul>
    </article></body></html>"""
    got = extract_html(bbc_plain, 'https://www.bbc.co.uk/news/articles/plain-bbc')
    assert got is not None
    assert 'By Upper Case' not in got['body']
    assert 'By Sam Reid' not in got['body']
    assert '2 hours ago' not in got['body']
    assert 'Related topics' not in got['body']
    assert 'Briefings began at 09:30 GMT' in got['body']
    assert PROSE_ENVOY in got['body']

    # 2) Paywall gate remains strictly enforced on cleaned publisher hosts
    paywalled = f"""<!doctype html><html><head><title>Paid Story</title></head><body>
    <article>
      <p>{PROSE_ENVOY}</p>
      <p>{PROSE_MARKETS}</p>
      <p>Subscribe to continue reading the rest of this article.</p>
    </article></body></html>"""
    for url in (
        'https://www.bbc.co.uk/news/articles/paywalled',
        'https://openai.com/index/paywalled',
        'https://www.androidauthority.com/paywalled-review/',
    ):
        assert extract_html(paywalled, url) is None, url


def test_redteam_non_newsroom_apple_and_dw_chinese_notice_and_gravatar_sibling():
    # Non-newsroom apple.com path must NOT trigger Apple Newsroom cleaner
    apple_other = f"""<!doctype html><html><head><title>Apple Product Page</title></head><body>
    <article>
      <p>{PROSE_TECH}</p>
      <p>{PROSE_MARKETS}</p>
      <p>Apple Media Helpline media.help@apple.com</p>
    </article></body></html>"""
    got_other = extract_html(apple_other, 'https://www.apple.com/iphone/overview/')
    assert got_other is not None
    assert 'media.help@apple.com' in got_other['body']

    # DW Chinese notice + Anzeige
    dw_zh = f"""<!doctype html><html><head><title>DW Story</title></head><body>
    <article>
      <p>{PROSE_ENVOY}</p>
      <div>Anzeige</div>
      <p>{PROSE_MARKETS}</p>
      <p>本文最初以德文撰写。</p>
    </article></body></html>"""
    got_dw = extract_html(dw_zh, 'https://www.dw.com/zh/story/a-999')
    assert got_dw is not None
    assert 'Anzeige' not in got_dw['body']
    assert '本文最初以德文撰写' not in got_dw['body']
    assert PROSE_ENVOY in got_dw['body']

    # Conversable Economist bare sibling <img> Gravatar next to <p>Posted by ...</p> (no wrapper class)
    ce_bare = f"""<!doctype html><html><head><title>Bare CE Post</title></head><body>
    <article>
      <p>{PROSE_MARKETS}</p>
      <img src="https://conversableeconomist.com/charts/gdp.png" width="880" height="500" alt="GDP chart">
      <p>{PROSE_ENVOY}</p>
      <img src="https://secure.gravatar.com/avatar/abcdef?s=60" width="60" height="60">
      <p>Posted by conversableeconomist</p>
    </article></body></html>"""
    got_ce = extract_html(ce_bare, 'https://conversableeconomist.com/2026/12/bare-ce/')
    assert got_ce is not None
    assert 'Posted by conversableeconomist' not in got_ce['body']
    assert [b['src'] for b in got_ce['blocks'] if b['type'] == 'img'] == [
        'https://conversableeconomist.com/charts/gdp.png',
    ]

