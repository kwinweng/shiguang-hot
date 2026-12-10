"""Synthetic versions of the CNA and ChattyMoney templates from audit item 168."""

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import site_item
from rebang.extract import apply_extraction, extract_html
from rebang.ingest.core import apply_translation
from tests.rebang_site_testdata import NOW, news


CNA_URL = 'https://www.channelnewsasia.com/business/synthetic-report'
CHATTY_URL = 'https://chattymoney.com/synthetic-report/'
CNA_LEAD = (
    'The transit authority released its annual report after a public hearing on Monday. '
    'The document compares the expected cost of two routes and identifies which studies remain incomplete. '
    'Council members requested that the estimates include both construction and long-term maintenance. '
    'Staff will return next month with a schedule, a map, and independent engineering estimates.'
)
CNA_TAIL = 'The filing discloses that revenue may decline if the review takes longer than expected.'
CNA_AD = '<section class="block-ad-entity"><div class="block-title">Advertisement</div></section>'
CNA_GAMES = '<div class="in-article-games trimmed-content"><p>Play the daily puzzle</p><img src="/game.png"></div>'
CNA_RECOMMEND = '<div class="referenced-card"><p>Read another story</p><img src="/card.jpg"></div>'
CNA_NOISE = (
    'Advertisement', 'Play the daily puzzle', 'Read another story', 'Sign up for newsletters',
    'Download our app', 'Join our channel', 'Week in Review', 'Also worth reading', 'Open FAST',
    'Back to FAST', 'Add this source on Google', 'Read the full story',
)
CNA_HTML = f"""
<article class="node node--article-content">
  {CNA_AD}
  <figure class="detail-hero-media"><img src="/hero.jpg"><figcaption>Opening photograph. (Photo: Wire service)</figcaption></figure>
  <section class="block-mc-fast-button">Open FAST</section>
  <div class="google-preferred__button-wrapper">Add this source on Google</div>
  <section class="block-field-blocknodearticlefield-content">
    <div class="content-wrapper"><div class="text"><div class="text-long">
      <p>{CNA_LEAD}</p>{CNA_GAMES}
      <h2>Risks and disclosures</h2>
      <blockquote><p>The advertisement is cited as evidence in the filing.</p></blockquote>
    </div></div></div>
    <div class="content-wrapper">{CNA_RECOMMEND}</div>
    <div class="content-wrapper">
      <figure><img src="/report.jpg"><figcaption>A map of the two routes. (Photo: News desk)</figcaption></figure>
    </div>
    <div class="content-wrapper"><div class="text-long"><p>{CNA_TAIL}</p></div></div>
  </section>
  <section class="block-field-blocknodearticlefield-source"><div class="source__block">Source: Wire service</div></section>
  <section class="block-field-blocktaxonomy-termcategoryfield-newsletter"><h2>Week in Review</h2></section>
  <section class="block--type-subscription-cta-block"><h2>Sign up for newsletters</h2><img src="/subscribe.png"></section>
  <section class="block--type-subscription-cta-block"><h2>Download our app</h2><img src="/app.png"></section>
  <section class="block--type-subscription-cta-block"><p>Join our channel</p><img src="/channel.png"></section>
  <section class="cia-widget-block-grid"><h2 class="cia-widget-block-grid">Also worth reading</h2></section>
  <div class="article__read-full-story-wrapper">Read the full story</div>
  <div class="fast-button__wrapper">Back to FAST</div>
</article>
"""

CHATTY_TITLE = '三种储蓄账户怎么选'
CHATTY_LEAD = '先弄清每种账户的持有人与受益人，再比较存入资金后能否随时取出。'
CHATTY_DISCLOSURE = '本文供学习交流，不构成投资或税务建议。'
CHATTY_RELATED = """
<!-- cm-related:start -->
<h2 class="wp-block-heading">相关文章</h2>
<ul class="wp-block-list cm-related"><li>推荐阅读另一篇文章</li></ul>
<!-- cm-related:end -->
"""
CHATTY_HTML = f"""
<main class="cm-single">
  <h1 class="wp-block-post-title">{CHATTY_TITLE}</h1>
  <div class="cm-meta"><span class="cm-mini"></span><span>林编辑</span></div>
  <div class="entry-content wp-block-post-content">
    <p>{CHATTY_LEAD * 12}</p>
    <h2 class="wp-block-heading">费用与资格</h2>
    <figure><img src="/fees.jpg"><figcaption>按账户类型整理的费用示意图。</figcaption></figure>
    <blockquote class="cm-aside"><p>请先核对当年的官方文件。</p></blockquote>
    <p>原文引用的资料清单如下。</p><ul><li>官方账户说明</li></ul>
    {CHATTY_RELATED}
  </div>
  <div class="cm-authorbox"><div class="cm-avatar"><img src="/avatar.jpg"></div>
    <div><b>林编辑</b><p>欢迎购买作者新书。</p></div></div>
  <p class="cm-disclaimer">{CHATTY_DISCLOSURE}</p>
</main>
"""


def test_cna_translation_input_excludes_article_chrome(tmp_path):
    item = news('cna-world', 'current', 1, url=CNA_URL, title='A report on transit routes',
                summary='An initial report.', body='An initial report.', lang='en')
    stats = apply_extraction([item], tmp_path, fetch=True, http_get=lambda *_: CNA_HTML, now=NOW)
    assert stats['applied'] == 1
    requests = {}

    def translator(texts, lang, kinds):
        assert lang == 'en'
        for kind, text in zip(kinds, texts):
            requests.setdefault(kind, []).append(text)
        return ['合成译文用于核对送译字段。' for _ in texts]

    apply_translation([item], (translator, 'test'))
    assert requests['web:body'] == [item['body']]
    assert CNA_TAIL in requests['web:block']
    assert not any(noise in text for texts in requests.values() for text in texts for noise in CNA_NOISE)


def test_cna_keeps_editorial_blocks_and_images_in_order():
    result = extract_html(CNA_HTML, CNA_URL)
    assert result['blocks'] == [
        {'type': 'img', 'src': 'https://www.channelnewsasia.com/hero.jpg'},
        {'type': 'p', 'text': 'Opening photograph. (Photo: Wire service)'},
        {'type': 'p', 'text': CNA_LEAD},
        {'type': 'h', 'level': 2, 'text': 'Risks and disclosures'},
        {'type': 'quote', 'text': 'The advertisement is cited as evidence in the filing.'},
        {'type': 'img', 'src': 'https://www.channelnewsasia.com/report.jpg'},
        {'type': 'p', 'text': 'A map of the two routes. (Photo: News desk)'},
        {'type': 'p', 'text': CNA_TAIL},
        {'type': 'p', 'text': 'Source: Wire service'},
    ]
    assert result['body'] == blocks_text(result['blocks'])


@pytest.mark.parametrize(('html', 'url', 'marker'), [
    (CNA_HTML, 'https://www.channelnewsasia.com.example.test/report', 'Play the daily puzzle'),
    (CNA_HTML.replace('node node--article-content', 'generic-story'), CNA_URL, 'Download our app'),
    (CHATTY_HTML, 'https://other.example.test/report', '欢迎购买作者新书。'),
])
def test_other_hosts_and_unrecognized_templates_use_generic_extraction(html, url, marker):
    assert marker in extract_html(html, url)['body']


def test_cna_noise_cannot_make_a_short_article_eligible():
    html = CNA_HTML.replace(CNA_LEAD, 'Short preview.').replace(CNA_TAIL, '')
    assert extract_html(html, CNA_URL) is None


def test_chattymoney_native_projection_keeps_article_and_disclosures(tmp_path):
    item = news('chattymoney', 'finance', 1, url=CHATTY_URL, title=CHATTY_TITLE, body='合成摘要。')
    options = dict(now=NOW, require_full_sources={'chattymoney'})
    assert apply_extraction([item], tmp_path, fetch=True, http_get=lambda *_: CHATTY_HTML, **options)['applied'] == 1

    def translator(*_):
        pytest.fail('Native Chinese copy must not be submitted for translation')

    apply_translation([item], (translator, 'test'))
    public = site_item(item)
    assert public['title'] == CHATTY_TITLE
    assert public['body'] == blocks_text(public['blocks'])
    assert public['blocks'] == [
        {'type': 'p', 'text': '林编辑'},
        {'type': 'p', 'text': CHATTY_LEAD * 12},
        {'type': 'h', 'level': 2, 'text': '费用与资格'},
        {'type': 'img', 'src': 'https://chattymoney.com/fees.jpg'},
        {'type': 'p', 'text': '按账户类型整理的费用示意图。'},
        {'type': 'quote', 'text': '请先核对当年的官方文件。'},
        {'type': 'p', 'text': '原文引用的资料清单如下。'},
        {'type': 'ul', 'items': ['官方账户说明']},
        {'type': 'p', 'text': CHATTY_DISCLOSURE},
    ]


def test_chattymoney_keeps_editorial_heading_and_paid_preview_gate():
    heading = '<h2 class="wp-block-heading">相关文章</h2><p>这是报道引用的材料。</p>'
    html = CHATTY_HTML.replace(CHATTY_RELATED, heading + CHATTY_RELATED)
    assert extract_html(html, CHATTY_URL)['body'].count('相关文章') == 1
    gated = html.replace('</main>', '<div class="paywall">仅限付费会员</div></main>')
    assert extract_html(gated, CHATTY_URL) is None
