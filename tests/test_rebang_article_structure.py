import json
from copy import deepcopy
from urllib.parse import quote, urlsplit

import pytest

from rebang.chinese_news import public_item, site_item
from rebang.extract import ExtractCache, apply_extraction, extract_html
from rebang.ingest.core import apply_translation, collect, source_table
from rebang.push.load import load_published_items
from rebang.site.builder import build
from tests.rebang_site_testdata import NOW, envelope, news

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
    return item, translator


@pytest.mark.parametrize('variant', ['new-image', 'wrong-level', 'wrong-list', 'old-cache',
                                     'changed-text', 'blocks-only', 'no-layout', 'no-layout-summary'])
def test_web_article_layout_requires_current_source(variant, tmp_path, translated_article):
    item, translator = translated_article
    if variant == 'new-image':
        item['blocks'][2]['src'] = 'https://www.bbc.com/new.png'
        assert site_item(item)['blocks'] == []
        apply_translation([item], (translator, 'test'), tmp_path)
    if variant == 'wrong-level':
        item['translation']['blocks'][1]['level'] = 2
    if variant == 'wrong-list':
        item['translation']['blocks'][3]['items'].append('额外的错配条目。')
    if variant == 'old-cache':
        path = tmp_path / 'translations.json'
        store = json.loads(path.read_text())
        next(iter(store.values())).pop('blocks_source')
        path.write_text(json.dumps(store))
        apply_translation([item], (lambda texts, *_: [None] * len(texts), 'test'), tmp_path)
        assert 'blocks' not in item['translation']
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
    elif variant == 'new-image':
        expected = [
            {'type': 'p', 'text': '正文开头说明了合成事实。'},
            {'type': 'h', 'level': 3, 'text': '调查结果'},
            {'type': 'img', 'src': item['blocks'][2]['src']},
            {'type': 'ol', 'items': ['第一项事实来自公开报告。']},
        ]
        assert site['blocks'] == push['translation']['blocks'] == expected
        assert 'blocks_source' not in str(site) + str(push)
    else:
        assert site['blocks'] == []
        assert 'blocks' not in push['translation']
        assert site['body'] == push['translation']['body'] == item['translation']['body']


@pytest.mark.parametrize('cached_blocks', [None, [{'type': 'p', 'text': '旧版缓存正文。'}]])
def test_body_only_extraction_cache_clears_stale_blocks(tmp_path, cached_blocks):
    url = 'https://www.bbc.com/news/synthetic'
    item = news('bbc-world', 'current', 1, url=url, title='中文标题', summary='中文预览。',
                blocks=[{'type': 'p', 'text': '旧版正文。'}], web_body_source='article')
    cache = ExtractCache(tmp_path / 'pages.json')
    body = '这是另行验证过的新版本正文。' * 50
    cache.put(url, {'ok': True, 'body': body, 'paid_checked': True, 'blocks': cached_blocks})
    cache.save()
    assert apply_extraction([item], tmp_path, now=NOW)['applied'] == 1
    assert 'blocks' not in item
    assert item['web_body_source'] == 'article'
    assert site_item(item)['body'] == public_item(item)['body'] == body


@pytest.mark.parametrize('source_id, classification', [
    ('bbc-world', 'summary'),
    ('liberty-street-economics', 'unverified_article'),
])
@pytest.mark.parametrize('cached_blocks', [None, [{'type': 'p', 'text': 'An unrelated article.'}]])
def test_collected_old_preview_cache_cannot_publish(tmp_path, source_id, classification, cached_blocks):
    feed = source_table()[source_id][1]['url']
    url = 'https://example.test/synthetic-preview'
    rss = f"""<rss><channel><item><guid>old-preview</guid>
    <title>English preview title</title><description>Brief preview.</description>
    <link>{url}</link><pubDate>Sun, 15 Nov 2026 08:00:00 GMT</pubDate>
    </item></channel></rss>"""
    cache_dir = tmp_path / 'cache'
    cache = ExtractCache(cache_dir / 'extract/pages.json')
    cache.put(url, {'ok': True, 'body': LEAD.strip(), 'paid_checked': True, 'blocks': cached_blocks})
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
    assert item['web_body_source'] == classification
    if classification == 'summary':
        assert item['translation']['body'] == translator([LEAD.strip()])[0]
    assert site_item(item) is public_item(item) is None
    inbox, out = tmp_path / 'in', tmp_path / 'site'
    inbox.mkdir()
    (inbox / 'ingest.json').write_text(json.dumps(result))
    build(out, inbox, now=NOW, web_dir=None, hot_archive_dir=tmp_path / 'hot')
    assert item['id'] not in json.loads((out / 'data/id-index.json').read_text())
    search = json.loads((out / 'data/search-index.json').read_text())
    assert item['id'] not in {entry['id'] for entry in search['entries']}
    assert item['id'] not in {row['id'] for row in load_published_items(out, now=NOW, archive_dir=tmp_path / 'archive')}


def test_public_json_and_detail_dom_keep_source_order(tmp_path, translated_article):
    playwright = pytest.importorskip('playwright.sync_api')
    item, _ = translated_article
    inbox, out = tmp_path / 'in', tmp_path / 'site'
    inbox.mkdir()
    (inbox / 'fixture.json').write_text(json.dumps(envelope([item])))
    build(out, inbox, now=NOW, hot_archive_dir=tmp_path / 'hot')
    index = json.loads((out / 'data/id-index.json').read_text())
    page_data = json.loads((out / 'data' / index[item['id']]).read_text())
    public = next(row for row in page_data['items'] if row['id'] == item['id'])
    assert [b['type'] for b in public['blocks']] == ['p', 'h', 'img', 'ol']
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
            blocks = page.locator('#articleBody [data-blocks]')
            blocks.wait_for()
            assert blocks.locator(':scope > *').evaluate_all('(nodes) => nodes.map(n => n.tagName)') == [
                'P', 'H3', 'FIGURE', 'OL',
            ]
            assert blocks.get_by_role('heading', level=3).inner_text() == '调查结果'
            assert blocks.locator('figure img').get_attribute('src') == 'https://www.bbc.com/chart.png'
            assert blocks.locator('ol li').all_text_contents() == ['第一项事实来自公开报告。']
            page.screenshot(path=str(tmp_path / f'article-{width}.png'))
            page.close()
        browser.close()
