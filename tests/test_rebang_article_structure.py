import json
from copy import deepcopy
from urllib.parse import quote, urlsplit

import pytest

from rebang.chinese_news import public_item, site_item
from rebang.extract import ExtractCache, apply_extraction, extract_html
from rebang.ingest.core import apply_translation, collect, source_table
from rebang.site.builder import build
from tests.rebang_site_testdata import NOW, news

LEAD = 'The published report describes several synthetic facts about the subject. ' * 12
HTML = f'<article><p>{LEAD}</p><h3>Findings</h3><img src="/chart.png"><ol><li>First fact</li></ol></article>'


@pytest.fixture
def translated_article(tmp_path):
    url = 'https://www.bbc.com/news/synthetic'
    item = news('bbc-world', 'current', 1, url=url, title='English headline',
                summary='English summary', lang='en')
    item.update(extract_html(HTML, url), web_body_source='article')

    def translator(texts, lang, kinds):
        mapping = {'English headline': '合成报道标题', 'English summary': '合成报道摘要。',
                   item['body']: '全文翻译描述了数项可以核对的事实。',
                   LEAD.strip(): '正文开头说明了合成事实。', 'Findings': '调查结果',
                   'First fact': '第一项事实来自公开报告。'}
        return [mapping[t] for t in texts]

    assert apply_translation([item], (translator, 'test'), tmp_path) == 1
    # Seed legacy cached plain body alongside translated blocks so binding-mismatch tests verify plain fallback.
    plain_body = '全文翻译描述了数项可以核对的事实。'
    path = tmp_path / 'translations.json'
    store = json.loads(path.read_text())
    next(iter(store.values()))['body'] = plain_body
    path.write_text(json.dumps(store))
    item['translation']['body'] = plain_body
    return item, translator


@pytest.mark.parametrize('variant', ['new-image', 'wrong-level', 'wrong-list', 'old-cache',
                                     'changed-text', 'mismatched-source', 'blocks-only', 'no-layout', 'no-layout-summary'])
def test_web_article_layout_requires_current_source(variant, tmp_path, translated_article):
    item, translator = translated_article
    if variant == 'new-image':
        item['blocks'][2]['src'] = 'https://www.bbc.com/new.png'
        apply_translation([item], (lambda *_: pytest.fail('Same-text image changes must not queue translation'), 'test'), tmp_path)
    if variant == 'wrong-level':
        item['translation']['blocks'][1]['level'] = 2
    if variant == 'wrong-list':
        item['translation']['blocks'][3]['items'].append('额外的错配条目。')
    if variant == 'old-cache':
        path = tmp_path / 'translations.json'
        store = json.loads(path.read_text())
        next(iter(store.values())).pop('blocks_source')
        path.write_text(json.dumps(store))
        apply_translation([item], (lambda *_: pytest.fail('Old blocks must not queue translation'), 'test'), tmp_path)
        assert 'blocks_source' not in item['translation']
    if variant == 'mismatched-source':
        item['body'] = 'The cached text belongs to another version.'
    if variant == 'changed-text':
        item['translation']['blocks'][0]['text'] = '另一篇文章的译文。'
    if variant == 'blocks-only':
        item['translation'].pop('blocks_source', None)
        item['translation'].pop('body')
    if variant.startswith('no-layout'):
        item['blocks'] = []
    if variant == 'no-layout-summary':
        item['translation']['body'] = item['translation']['summary']

    original = deepcopy(item)
    site, push = site_item(item), public_item(item)
    assert item == original
    if variant in ('blocks-only', 'no-layout-summary'):
        assert site is push is None
    else:
        assert site['blocks'] == []
        assert 'blocks' not in push['translation']
        assert site['body'] == push['translation']['body'] == item['translation']['body']


@pytest.mark.parametrize("cached_blocks", [None, [{"type": "p", "text": "An unrelated article."}]])
def test_old_cache_does_not_consume_fetch_budget_across_two_rounds(tmp_path, cached_blocks):
    url = "https://example.test/old"
    cache = ExtractCache(tmp_path / "pages.json")
    cache.put(url, {"ok": True, "body": LEAD.strip(), "paid_checked": True, "blocks": cached_blocks})
    cache.save()
    fresh_urls = [f"https://example.test/new-{i}" for i in range(2)]
    fetched = []

    def http_get(request_url, now):
        fetched.append(request_url)
        assert request_url != url
        return HTML

    for i, fresh_url in enumerate(fresh_urls):
        old = news("liberty-street-economics", "finance", 1, url=url, summary="Brief preview.")
        fresh = news("liberty-street-economics", "finance", 2+i, url=fresh_url, summary="Brief preview.")
        result = apply_extraction([old, fresh], tmp_path, fetch=True, http_get=http_get, now=NOW,
                                  limit=1, require_full_sources={"liberty-street-economics"})
        assert result["from_cache"] == result["fetched"] == 1
        assert old["web_body_source"] == fresh["web_body_source"] == "article"
        assert fetched == fresh_urls[:i+1]


def test_collected_old_preview_cache_cannot_publish(tmp_path):
    source_id = 'bbc-world'
    feed = source_table()[source_id][1]['url']
    url = 'https://example.test/synthetic-preview'
    rss = f"""<rss><channel><item><guid>old-preview</guid>
    <title>English preview title</title><description>Brief preview.</description>
    <link>{url}</link><pubDate>Sun, 15 Nov 2026 08:00:00 GMT</pubDate>
    </item></channel></rss>"""
    cache_dir = tmp_path / 'cache'
    cache = ExtractCache(cache_dir / 'extract/pages.json')
    cache.put(url, {'ok': True, 'body': LEAD.strip(), 'paid_checked': True})
    cache.save()

    def http_get(request_url, now):
        if request_url == feed:
            return rss.encode()
        raise OSError('offline fixture')

    def translator(texts, *_):
        translations = {'English preview title': '译文预告标题', 'Brief preview.': '译文预告摘要。',
                        LEAD.strip(): '这份译文涉及多个合成事实，看起来像完整的文章正文。'}
        return [translations.get(text) for text in texts]

    result = collect(NOW, fetch=True, db=tmp_path / 'missing.db', cache=cache_dir,
                     http_get=http_get, inbox_loader=lambda: [], translator=(translator, 'test'))
    item = next(item for item in result['items'] if item['source_id'] == source_id)
    assert item['web_body_source'] == 'summary'
    assert item['translation']['body'] == translator([LEAD.strip()])[0]
    assert site_item(item) is public_item(item) is None
    inbox, out = tmp_path / 'in', tmp_path / 'site'
    inbox.mkdir()
    (inbox / 'ingest.json').write_text(json.dumps(result))
    build(out, inbox, now=NOW, web_dir=None, hot_archive_dir=tmp_path / 'hot')
    assert item['id'] not in json.loads((out / 'data/id-index.json').read_text())
    search = json.loads((out / 'data/search-index.json').read_text())
    assert item['id'] not in {entry['id'] for entry in search['entries']}


@pytest.mark.parametrize('case', ['matching', 'divergent-body', 'fallback-plain', 'stale-chinese-layout'])
def test_collected_article_public_json_and_detail(tmp_path, case):
    playwright = pytest.importorskip('playwright.sync_api')
    source_id = 'bbc-world'
    feed = source_table()[source_id][1]['url']
    url = 'https://example.test/synthetic-article'
    title, summary = ('中文报道标题', '中文报道摘要。') if case == 'stale-chinese-layout' else (
        'English headline', 'English summary')
    rss = f"""<rss><channel><item><guid>article-test</guid><title>{title}</title>
    <description>{summary}</description><link>{url}</link>
    <pubDate>Sun, 15 Nov 2026 08:00:00 GMT</pubDate></item></channel></rss>"""
    cache_dir = tmp_path / 'cache'
    if case == 'stale-chinese-layout':
        cache = ExtractCache(cache_dir / 'extract/pages.json')
        cache.put(url, {'ok': True, 'body': LEAD.strip(), 'paid_checked': True,
                        'blocks': [{'type': 'p', 'text': '这是另一版本缓存的中文报道正文。'}]})
        cache.save()

    def http_get(request_url, now):
        if request_url == feed:
            return rss.encode()
        if request_url == url and case != 'stale-chinese-layout':
            return HTML.encode()
        raise OSError('offline fixture')

    section = '正文开头说明了合成事实。'
    blocks_joined = '\n\n'.join((section, '调查结果', '1. 第一项事实来自公开报告。'))
    complete = blocks_joined
    if case in ('divergent-body', 'fallback-plain'):
        complete = '整篇意译版本说明了合成事实，并指出只有通过审核的申请才适用这项安排。'
    source_text = extract_html(HTML, url)['body']
    first_fact_zh = 'Untranslated English fact.' if case == 'fallback-plain' else '第一项事实来自公开报告。'
    values = {title: '合成报道标题', summary: '合成报道摘要。', source_text: complete,
              LEAD.strip(): section, 'Findings': '调查结果', 'First fact': first_fact_zh}

    def translator(texts, *_):
        return [None if case == 'stale-chinese-layout' else values.get(text) for text in texts]

    result = collect(NOW, fetch=True, db=tmp_path / 'missing.db', cache=cache_dir,
                     http_get=http_get, inbox_loader=lambda: [], translator=(translator, 'test'))
    item = next(item for item in result['items'] if item['source_id'] == source_id)
    inbox, out = tmp_path / 'in', tmp_path / 'site'
    inbox.mkdir()
    (inbox / 'ingest.json').write_text(json.dumps(result))
    build(out, inbox, now=NOW, hot_archive_dir=tmp_path / 'hot')
    index = json.loads((out / 'data/id-index.json').read_text())
    push = public_item(item)
    if case == 'stale-chinese-layout':
        assert item['web_body_source'] == 'article' and item['blocks']
        assert push is None
        assert item['id'] not in index
    else:
        page_data = json.loads((out / 'data' / index[item['id']]).read_text())
        public = next(row for row in page_data['items'] if row['id'] == item['id'])
        if case == 'fallback-plain':
            assert 'blocks_source' not in item['translation']
            expected_types, expected_body = [], complete
        else:
            assert item['translation']['blocks_source']
            expected_types, expected_body = ['p', 'h', 'img', 'ol'], blocks_joined
        assert [b['type'] for b in public['blocks']] == expected_types
        assert public['body'] == push['translation']['body'] == expected_body
        assert public['blocks'] == push['translation'].get('blocks', [])
        assert 'blocks_source' not in json.dumps(public)
        assert 'English headline' not in json.dumps(public)

    def serve(route):
        url = urlsplit(route.request.url)
        path = out / (url.path.lstrip('/') or 'index.html')
        if url.netloc == 'rebang.test' and path.is_file():
            route.fulfill(path=str(path))
        else:
            route.abort()

    with playwright.sync_playwright() as manager:
        browser = manager.chromium.launch()
        for width, height in ((390, 844), (1440, 900)):
            page = browser.new_page(viewport={'width': width, 'height': height})
            page.route('**/*', serve)
            page.goto('https://rebang.test/#/item/' + quote(item['id'], safe=':'))
            if case == 'stale-chinese-layout':
                page.get_by_text('这条已经不在最近一次发布的数据里了。').wait_for()
                assert page.locator('#articleView.on').count() == 0
                page.close()
                continue
            blocks = page.locator('#articleBody [data-blocks]')
            if case == 'fallback-plain':
                page.locator('#articleBody').get_by_text('只有通过审核的申请才适用这项安排。').wait_for()
                assert blocks.count() == 0
                page.close()
                continue
            blocks.wait_for()
            assert blocks.locator(':scope > *').evaluate_all('(nodes) => nodes.map(n => n.tagName)') == [
                'P', 'H3', 'FIGURE', 'OL',
            ]
            assert blocks.get_by_role('heading', level=3).inner_text() == '调查结果'
            assert blocks.locator('figure img').get_attribute('src') == 'https://example.test/chart.png'
            assert blocks.locator('ol li').all_text_contents() == ['第一项事实来自公开报告。']
            page.screenshot(path=str(tmp_path / f'article-{width}.png'))
            page.close()
        browser.close()
