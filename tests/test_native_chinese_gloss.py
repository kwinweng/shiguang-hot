"""Chinese-native sources may keep bracketed term glosses; Liberty Street loses its citation footer.

All article text here is synthetic and only mirrors the structure of the public pages.
"""
import pytest

from rebang.chinese_news import native_body, requires_chinese_release, site_item, strip_liberty_citation, web_language
from rebang.extract import extract_html
from tests.rebang_site_testdata import news

LEAD = '这是一段中文导语，介绍家庭现金和公司股票的安排。'
RSU = '奖金和股票（限制性股票单位，restricted stock units）归属（vest）时的价值，在税法里叫“补充工资”（supplemental wages）。'
FUNDS = '钱市基金（money market fund）和钱市账户（money market account）不是一回事。 前者是基金，后者是存款。'
CITATION = ('Jane Doe and John Roe, “Do Synthetic Markets Grow?,” Federal Reserve Bank of New York '
            'Liberty Street Economics, November 24, 2026, https://doi.org/10.59576/lse.20261124\nBibTeX: View |')


def article(*blocks, source='chattymoney', lang='zh'):
    blocks = [{'type': 'p', 'text': b} if isinstance(b, str) else b for b in (LEAD, *blocks)]
    body = '\n\n'.join(t for b in blocks for t in (b.get('items') or [b.get('text')]) if t)
    item = news(source, 'finance', 1, lang=lang, title='现金和股票怎么安排', summary='中文摘要。',
                body=body, blocks=blocks, web_body_source='article')
    item['lang'] = web_language(item)   # what each collection run does
    return item


@pytest.mark.parametrize('text', [RSU, FUNDS])
def test_term_gloss_inside_chinese_sentence_is_released_verbatim(text):
    item = article(text)
    assert item['lang'] == 'zh'
    assert site_item(item)['blocks'][1]['text'] == text
    plain = {**item, 'blocks': None}
    assert native_body(plain) is True


def test_gloss_rule_is_limited_to_chinese_native_sources():
    for source in ('pekingnology', 'bbc-world', 'liberty-street-economics', 'net-interest'):
        item = article(RSU, source=source)
        assert item['lang'] == 'mul', source
        assert site_item(item) is None, source


def test_stale_mul_label_keeps_standalone_term_blocked_until_next_collection():
    # Second reason the cash article stayed blocked: the stored label selects the stricter gate.
    item = article(FUNDS, {'type': 'p', 'text': 'I bond'})
    assert site_item(item) is not None
    stale = {**item, 'lang': 'mul'}
    assert requires_chinese_release(stale) is True
    assert site_item(stale) is None


BLOCKED = {
    'unpaired sentence': 'The Federal Reserve held rates steady again today.',
    'unpaired quote in chinese': '他在信里写道：“We would rather wait for a better price.”',
    # A lead-in and a translation have the same shape, so quotes are never paired by position.
    'lead-in, not a translation': '他的原话是这样的。 “Price tells you very little today.”（2008年股东信）',
    'fake pair': '今天的天气很不错。 “The committee raised rates by fifty points.”（2001年股东信）',
    'translated quote': '长期来看会上涨。 “The long run trend goes up.”（2025年股东大会）',
    'one han char in english': 'Yields rose sharply 涨 after the committee spoke to reporters.',
    'one han char before gloss': '涨（rates rose sharply）。',
    'gloss sentence diluted by neighbours': '今天大家都在讨论家庭现金应该怎么安排。涨（rates rose sharply）。明天继续讨论这个问题。',
    'four word gloss': '我们今天讨论一种常见的基金产品（very large money funds）和它的风险。',
    'long gloss': '我们今天讨论一种常见的基金产品（a fund that invests in short term government debt）和它的风险。',
    'headline gloss': '我们今天讨论央行刚刚公布的利率决定（Fed Cuts Rates）和它的影响。',
    'upper gloss': '我们今天讨论央行刚刚公布的利率决定（YIELDS ROSE SHARPLY）和它的影响。',
    'punctuated gloss': '我们今天讨论央行刚刚公布的利率决定（rates went down!）和它的影响。',
    'gloss not attached to chinese': '我们今天讨论央行的决定。（rates went down）大家怎么看这件事情呢。',
    'unbracketed term': '我们今天讨论一种常见的产品 money market fund 和它的风险。',
    'unclosed bracket': '我们今天讨论一种常见的产品（money market fund 和它的风险。',
    'gloss as label': '钱市基金产品介绍（money market fund）',
    'gloss alone': '（money market fund）',
    'sentence split over glosses': '美国央行昨天（rates were cut）突然宣布（after weak jobs）一项决定（and markets cheered），所有人都感到非常意外和不安。',
    'english beside gloss': '钱市基金（money market fund）是常见的产品，but you should read the terms first。',
    'english line under gloss': FUNDS + '\nRead the full guide here',
    'russian block': 'Доходность выросла сегодня',
    'russian gloss': '我们今天讨论央行刚刚公布的利率决定（ставки резко выросли）和它的影响。',
    'japanese sentence': '我们今天讨论利率。きょうはとてもいいてんきです。',
    'french gloss': '我们今天讨论央行刚刚公布的利率决定（les taux ont fortement baissé）和它的影响。',
}


@pytest.mark.parametrize('text', BLOCKED.values(), ids=BLOCKED.keys())
@pytest.mark.parametrize('kind', ['p', 'quote', 'h', 'pre', 'ul', 'alt'])
def test_everything_else_stays_blocked(text, kind):
    block = ({'type': 'ul', 'items': ['第一条是中文。', text]} if kind == 'ul'
             else {'type': 'img', 'src': 'https://example.invalid/a.png', 'alt': text} if kind == 'alt'
             else {'type': kind, 'text': text, **({'level': 2} if kind == 'h' else {})})
    item = article(RSU, block)
    assert item['lang'] == 'mul'
    assert site_item(item) is None
    if kind == 'p':
        assert native_body({**item, 'blocks': None}) is False


DECISION = '我们今天讨论央行刚刚公布的利率决定（{}）和它的影响。'
UNLISTED_GLOSSES = {
    # PR #174 review R1: three lowercase words are not evidence of a term.
    'sentence': DECISION.format('you should sell'),
    'imperative': DECISION.format('please read more'),
    'headline in lowercase': DECISION.format('rates rose sharply'),
    'sentence over two glosses': '美国央行昨天（the fed has）突然宣布一项令人非常意外的决定（cut interest rates），所有人都感到非常意外和不安。',
    'german': DECISION.format('die zinsen steigen'),
    # Only the exact listed term may fill the bracket.
    'unlisted term': DECISION.format('adjusted gross income'),
    'words before term': DECISION.format('buy money market fund'),
    'words after term': DECISION.format('money market fund yields rose'),
    'sentence after term': DECISION.format('money market fund, you should sell'),
    'listed term beside sentence': '钱市基金（money market fund）是一种常见的产品（you should sell），大家可以先了解一下再决定。',
}


@pytest.mark.parametrize('text', UNLISTED_GLOSSES.values(), ids=UNLISTED_GLOSSES.keys())
@pytest.mark.parametrize('kind', ['p', 'h', 'quote', 'pre', 'ul', 'ol', 'plain'])
def test_only_listed_terms_count_as_glosses(text, kind):
    # No other blocked or glossed text in the article: the sample alone must keep it off the site.
    block = {'type': kind, 'items': ['第一条是中文。', text]} if kind in ('ul', 'ol') else {'type': kind, 'text': text}
    if kind == 'h':
        block['level'] = 2
    item = article(block if kind != 'plain' else text)
    if kind == 'plain':
        item = {**item, 'lang': 'zh', 'blocks': None, 'body': f'{LEAD}\n{text}\n这是中文结语。'}
        item['lang'] = web_language(item)
    assert native_body(item) is False
    assert item['lang'] == 'mul'
    assert site_item(item) is None


def test_adjacent_english_and_chinese_blocks_are_not_treated_as_a_pair():
    for pair in (('Price is what you pay today.', '价格是你今天付出的。'), ('今天的天气很不错。', 'Markets fell again today.')):
        assert site_item(article(*pair)) is None


def test_table_cells_stay_blocked():
    cells = ['产品', '说明', '钱市基金', 'Money fund yields rose']
    html = '<article>' + f'<p>{LEAD * 20}</p><table><tr>' + ''.join(f'<td>{c}</td>' for c in cells) + '</tr></table></article>'
    blocks = extract_html(html, 'https://chattymoney.com/synthetic/')['blocks']
    assert any(b.get('text') == cells[-1] for b in blocks)
    assert site_item(article(*blocks)) is None


def liberty(translated_body):
    return news('liberty-street-economics', 'finance', 2, lang='en', title='Do Synthetic Markets Grow?',
                summary='A synthetic summary of bond markets.', body='A synthetic article about bond markets. ' * 20,
                blocks=[{'type': 'p', 'text': 'A synthetic article about bond markets. ' * 20}],
                web_body_source='article', translated=True,
                translation={'title': '合成市场在增长吗？', 'summary': '关于债券市场的合成摘要。', 'engine': 'synthetic',
                             'summary_source': 'A synthetic summary of bond markets.', 'body': translated_body})


def test_liberty_citation_is_removed_from_existing_translation():
    item = liberty(f'债券市场在过去三十年里稳步增长。\n\n如何引用本文：\n\n{CITATION}\n\n免责声明\n观点仅代表作者。')
    before = item['translation']['body']
    assert site_item(item)['body'] == '债券市场在过去三十年里稳步增长。\n\n免责声明\n观点仅代表作者。'
    assert item['translation']['body'] == before   # projection only, the collected data is untouched


@pytest.mark.parametrize('tail', [
    'The views in this post are those of the authors alone.',
    f'如何引用本文：\n\nThe authors thank many people for help.\n{CITATION}',
    '如何引用本文：\n\nThe authors thank many people for help.\nBibTeX: View |',
    CITATION,
    f'如何引用本文：\n\n{CITATION}\n\nMarkets fell again after the committee spoke.',
])
def test_liberty_cleanup_does_not_hide_other_english(tail):
    assert site_item(liberty(f'债券市场在过去三十年里稳步增长。\n\n{tail}')) is None


def test_liberty_citation_is_removed_when_a_page_is_extracted():
    footer = CITATION.replace('\n', '<br>')
    html = ('<article>' + '<p>A synthetic article about bond markets and bank lending.</p>' * 12
            + f'<p>How to cite this post:<br><br>{footer}</p><p>Disclaimer: synthetic views.</p></article>')
    got = extract_html(html, 'https://libertystreeteconomics.newyorkfed.org/2026/11/synthetic/')
    assert 'BibTeX' not in got['body'] and 'How to cite' not in got['body']
    assert got['blocks'][-1]['text'] == 'Disclaimer: synthetic views.'
    assert 'BibTeX' in extract_html(html, 'https://example.invalid/synthetic/')['body']


def test_liberty_citation_pattern_is_fast_on_malformed_input():
    import time
    start = time.perf_counter()
    for text in ('How to cite this post\n' * 5000 + 'BibTeX:', 'How to cite this post:' + '\n ' * 20000 + 'BibTeX:',
                 'How to cite this post:\n' + '“' * 20000 + 'BibTeX:'):
        assert strip_liberty_citation(text) == text
    assert time.perf_counter() - start < 2
