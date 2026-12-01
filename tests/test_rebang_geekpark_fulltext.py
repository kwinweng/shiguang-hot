import json
import mimetypes
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape

from rebang.archive import build as build_archive
from rebang.contract.schema import validate_items_envelope
from rebang.ingest.core import collect
from rebang.site import builder
from rebang.site.dedup import fold

NOW = datetime(2026, 12, 2, 1, tzinfo=timezone.utc)
RSS = 'https://www.geekpark.net/rss'
ARTICLE = 'https://www.geekpark.net/news/123'
TITLE = '开发工具实测：提到极客早报也不是拼盘'
INTRO = '这只是合成订阅描述，不是可确认的全文。'
OLD_BODY = '这是不应带入发布的一份旧正文。'


def entry(title, url):
    return f'''<item><title>{escape(title)}</title><link>{escape(url)}</link>
    <description><![CDATA[<p>{INTRO * 100}</p><img src="http:broken">]]></description>
    <pubDate>Wed, 02 Dec 2026 00:00:00 GMT</pubDate></item>'''


def ingest(tmp_path):
    entries = entry(TITLE, ARTICLE.replace('https:', 'http:')) + entry(TITLE, ARTICLE + '?utm_source=rss')
    titles = ('【极客早知道】消息合集', '极客早报：多条消息', '各地市场动态｜早报',
              '极客早知道·每日消息合集', '早报 — 消息拼盘', '消息精选 - 早报', '快讯合集：多条消息',
              '消息精选【极客早知道】', '消息精选（快讯合集）', '消息精选 (极客早报)')
    for num, title in enumerate(titles, 124):
        entries += entry(title, f'https://www.geekpark.net/news/{num}')
    entries += entry('站外网址不能进入采集', 'https://example.org/news/130')
    entries += entry('An English title', 'https://www.geekpark.net/news/150')
    seen, translated = [], []

    def get(url, _now):
        if url == RSS:
            seen.append(url)
            return f'<rss version="2.0"><channel>{entries}</channel></rss>'.encode()
        if 'geekpark.net/' in url or url == 'https://example.org/news/130':
            seen.append(url)
        raise OSError('only the synthetic RSS exists')

    envelope = collect(NOW, fetch=True, cache=tmp_path, http_get=get,
                       db=tmp_path / 'nonexistent.db', inbox_loader=lambda _: [],
                       translator=(lambda texts: translated.extend(texts), 'offline'))
    return envelope, seen, translated


def test_only_rss_is_fetched_and_unverified_entries_are_summaries(tmp_path):
    envelope, seen, translated = ingest(tmp_path)
    assert seen == [RSS] and not translated
    assert not validate_items_envelope(envelope)
    [item] = [i for i in envelope['items'] if i['source_id'] == 'geekpark']
    assert item['title'] == TITLE and item['lang'] == 'zh'
    assert item['url'] == ARTICLE and item['source_name'] == '极客公园'
    assert item['summary_only'] is True and item['summary'].startswith(INTRO)
    assert len(item['summary']) <= 300
    assert not (item.get('body') or item.get('blocks') or item.get('image'))
    shown, folded = fold([item, dict(item, id='another:1', source_id='another', url=ARTICLE.replace('https:', 'http:'))])
    assert len(shown) == len(folded) == 1


def legacy_item():
    return {'id': 'geekpark:123', 'kind': 'news', 'channel': 'tech-ai', 'source_id': 'geekpark',
            'source_name': '极客公园', 'title': TITLE, 'summary': INTRO, 'url': ARTICLE,
            'published_at': NOW.isoformat(), 'lang': 'zh', 'body': OLD_BODY,
            'author': ['bad legacy author'], 'blocks': [{'type': 'p', 'text': None}],
            'image': {'url': 'http:broken'}, 'geekpark_fulltext': {'checked_at': NOW.isoformat()}}


def test_legacy_bad_fields_downgrade_before_contract_validation():
    original = legacy_item()
    report = {'files': []}
    [item] = builder.merge_items([('synthetic.json', {'items': [original]})], report)
    assert report['files'][0]['dropped'] == 0
    assert item['summary_only'] is True and item['url'] == ARTICLE and item['summary'] == INTRO
    assert item['image'] is None and not any(k in item for k in ('body', 'blocks', 'author', 'geekpark_fulltext'))
    assert original['body'] == OLD_BODY


def test_old_search_snapshot_opens_as_summary_with_original_link(tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright

    out, archive = tmp_path / 'site', tmp_path / 'archive'
    build_archive([legacy_item()], tmp_path / 'first', archive_dir=archive, generated_at=NOW)
    day_file = archive / '2026-12-02.json'
    day = json.loads(day_file.read_text())
    day['items'][0]['latest'] = legacy_item()  # Simulate a day file written by an older version.
    day_file.write_text(json.dumps(day))
    inputs = tmp_path / 'inputs'
    inputs.mkdir()
    (inputs / 'ingest.json').write_text(json.dumps({'schema': 'rebang.items/1', 'items': []}), encoding='utf-8')
    later = NOW + timedelta(days=16)
    monkeypatch.setattr(builder, '_run_archive', lambda items, site, report: build_archive(
        items, site, archive_dir=archive, generated_at=later))
    builder.build(out, inputs, now=later, hot_archive_dir=tmp_path / 'hot')
    search = json.loads((out / 'data/search-index.json').read_text())
    [entry] = [e for e in search['entries'] if e['id'] == 'geekpark:123']
    assert entry['url'] == ARTICLE and entry['summary_only'] is True
    assert OLD_BODY not in json.dumps(entry, ensure_ascii=False)

    def serve(route):
        url = urlsplit(route.request.url)
        path = out / (unquote(url.path).lstrip('/') or 'index.html')
        if url.netloc != 'rebang.test' or not path.is_file():
            return route.abort()
        route.fulfill(body=path.read_bytes(), content_type=mimetypes.guess_type(str(path))[0])

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.locator('#app:not([aria-busy])').wait_for()
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on [data-search-input]').fill('开发工具实测')
        page.locator('[data-search-hit="geekpark:123"]').click()
        detail = page.locator('#articleView.on')
        detail.wait_for()
        assert detail.get_by_text('仅摘要').is_visible()
        assert detail.get_by_role('link', name='打开原文').get_attribute('href') == ARTICLE
        assert INTRO in detail.inner_text() and OLD_BODY not in detail.inner_text()
        browser.close()
