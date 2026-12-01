import json
import mimetypes
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape

import pytest

from rebang.contract.schema import validate_items_envelope
from rebang.ingest.core import collect
from rebang.site.dedup import fold

NOW = datetime(2026, 12, 2, 1, tzinfo=timezone.utc)
RSS = 'https://www.geekpark.net/rss'
ARTICLE = 'https://www.geekpark.net/news/123'
IMAGE = 'https://imgslim.geekpark.net/synthetic.jpg'
TITLE = '新一代开发工具实测：提到极客早报也不是拼盘'
INTRO = '这只是订阅描述，不是官网正文。'
END = '这是合成稿件最后一段，必须完整保留。'
HTML = f'''<html><head><link rel="canonical" href="//www.geekpark.net/news/123"></head>
<body><main><a class="author" data-track-category="article.author">合成作者</a>
<div class="article-content"><p>这是官网正文的第一段。</p><p>Open source tools for everyone.</p>
<img src="{IMAGE}" data-w="800" data-ratio="0.625"><img src="https://example.org/pixel.gif" width="1" height="1">
<img src="https://example.org/pixel-2.gif" data-w="1" data-ratio="1">
<p>{END}</p></div><p>这段推荐内容不是正文。</p></main></body></html>'''


def entry(title, url):
    return f'''<item><title>{escape(title)}</title><link>{escape(url)}</link>
    <description><![CDATA[<p>{INTRO * 110}</p>]]></description>
    <pubDate>Wed, 02 Dec 2026 00:00:00 GMT</pubDate></item>'''


def run(tmp_path, page=HTML, *, fetch=True):
    seen, translated = [], []
    entries = entry(TITLE, ARTICLE.replace('https:', 'http:')) + entry(TITLE, ARTICLE + '?utm_source=rss')
    for num, title in enumerate(('【极客早知道】消息合集', '极客早报：多条消息', '各地市场动态｜早报',
                                '极客早知道·每日消息合集', '早报 — 消息拼盘'), 124):
        entries += entry(title, f'https://www.geekpark.net/news/{num}')
    entries += entry('站外网址不能进入采集', 'https://example.org/news/130')

    def get(url, _now):
        if url == RSS:
            seen.append(url)
            return f'<rss version="2.0"><channel>{entries}</channel></rss>'.encode()
        if url == ARTICLE or url.startswith('https://www.geekpark.net/news/') or url == 'https://example.org/news/130':
            seen.append(url)
            if page is None:
                raise OSError('unavailable')
            return page.encode()
        raise OSError('other public sources stubbed')

    envelope = collect(NOW, fetch=fetch, cache=tmp_path, http_get=get,
                       db=tmp_path / 'nonexistent.db', inbox_loader=lambda _source: [],
                       translator=(lambda texts: translated.extend(texts), 'offline'))
    return envelope, seen, translated


def test_public_article_keeps_full_body_byline_and_image_without_queueing(tmp_path):
    envelope, seen, translated = run(tmp_path)
    assert seen == [RSS, ARTICLE]
    assert not translated
    assert not validate_items_envelope(envelope)
    [item] = [i for i in envelope['items'] if i['source_id'] == 'geekpark']
    assert item['title'] == TITLE and item['lang'] == 'zh'
    assert item['author'] == '合成作者' and item['source_name'] == '极客公园'
    assert item['url'] == ARTICLE and item['body'].endswith(END)
    assert '推荐内容' not in item['body'] and INTRO not in item['body']
    assert item['image'] == {'url': IMAGE, 'width': 800, 'height': 500}
    assert [b['src'] for b in item['blocks'] if b['type'] == 'img'] == [IMAGE]
    equivalent = dict(item, id='another:1', source_id='another', url=ARTICLE.replace('https:', 'http:'))
    shown, folded = fold([item, equivalent])
    assert len(shown) == len(folded) == 1
    cached, seen, _ = run(tmp_path, fetch=False)
    assert not seen
    [item] = [i for i in cached['items'] if i['source_id'] == 'geekpark']
    assert item['author'] == '合成作者' and item['body'].endswith(END)


@pytest.mark.parametrize('page', [None, '<main><p>推荐稿件不是正文</p></main>',
    HTML.replace(END, '订阅后阅读剩余全文'),
    HTML.replace('/news/123', '/news/999'),
    HTML.replace('<p>这段推荐内容不是正文。</p>', '<p>登录后阅读剩余全文</p>'),
    HTML.replace('>合成作者</a>', '> </a>'),
    HTML.replace('<main>', '<main hidden>'),
    HTML.replace('<p>这段推荐内容不是正文。</p>', '<p>请登录后查看全文</p>'),
    HTML.replace(f'<p>{END}</p>', f'<blockquote><p>引用段。</p>{END}</blockquote>'),
    HTML.replace(f'<p>{END}</p>', '<p>合成段落。</p>' * 601 + f'<p>{END}</p>')])
def test_missing_unverified_or_gated_page_falls_back_to_marked_summary(tmp_path, page):
    envelope, seen, translated = run(tmp_path, page)
    assert seen == [RSS, ARTICLE]
    assert not translated
    [item] = [i for i in envelope['items'] if i['source_id'] == 'geekpark']
    assert item['summary_only'] is True and item['summary'].startswith(INTRO)
    assert len(item['summary']) < len(INTRO) * 110
    assert not (item.get('body') or item.get('blocks') or item.get('author'))
    assert item['url'] == ARTICLE and item['source_name'] == '极客公园'


def test_public_fetch_does_not_follow_redirects(monkeypatch):
    import os
    import subprocess
    from rebang.ingest.core import default_http_get
    from rebang.ingest.geekpark import public_get
    from shiguang.ingest import http

    calls = []

    def respond(args, *, capture_output, pass_fds):
        assert capture_output and '-q' in args
        calls.append('-L' in args)
        assert args[-1] == ARTICLE
        os.write(pass_fds[0], b'HTTP/1.1 302 Found\r\nLocation: https://example.org/login\r\n\r\n')
        return subprocess.CompletedProcess(args, 0, stdout=b'')

    monkeypatch.setattr(http.subprocess, 'run', respond)
    with pytest.raises(http.FetchFailure, match='http_status'):
        public_get(ARTICLE, NOW)
    with pytest.raises(http.FetchFailure, match='http_status'):
        default_http_get(ARTICLE, NOW)
    assert calls == [False, True]


def test_geekpark_does_not_use_existing_extraction_slots(tmp_path):
    from rebang.extract import apply_extraction

    old_url = 'https://other.example.org/news/123'
    items = [dict(kind='news', source_id='geekpark', url=ARTICLE, summary_only=True),
             dict(kind='news', source_id='another', url=old_url)]
    calls = []

    def get(url, now):
        calls.append(url)
        return HTML

    apply_extraction(items, tmp_path, fetch=True, http_get=get, now=NOW, limit=1)
    assert calls == [old_url, ARTICLE]


@pytest.mark.parametrize('full', [True, False])
def test_built_details_distinguish_full_body_from_summary(tmp_path, monkeypatch, full):
    from playwright.sync_api import sync_playwright
    from rebang.archive import build as build_archive
    from rebang.site import builder

    envelope, _, _ = run(tmp_path / 'cache', HTML if full else None)
    inputs = tmp_path / 'inputs'
    inputs.mkdir()
    (inputs / 'ingest.json').write_text(json.dumps(envelope), encoding='utf-8')
    monkeypatch.setattr(builder, '_run_archive', lambda items, out, report: build_archive(
        items, out, archive_dir=tmp_path / 'archive', generated_at=NOW))
    site = tmp_path / 'site'
    builder.build(site, inputs, now=NOW, hot_archive_dir=tmp_path / 'hot')

    def serve(route):
        url = urlsplit(route.request.url)
        path = site / (unquote(url.path).lstrip('/') or 'index.html')
        if url.netloc != 'rebang.test' or not path.is_file():
            return route.abort()
        route.fulfill(body=path.read_bytes(), content_type=mimetypes.guess_type(str(path))[0])

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={'width': 390, 'height': 844})
        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html#/item/geekpark:123')
        detail = page.locator('#articleView.on')
        detail.wait_for()
        assert '极客公园' in detail.inner_text()
        assert detail.get_by_role('link', name='打开原文').get_attribute('href') == ARTICLE
        if full:
            assert detail.get_by_text('合成作者', exact=False).count() == 1
            assert detail.get_by_text(END).is_visible()
            assert detail.get_by_text('Open source tools for everyone.').is_visible()
            assert not detail.get_by_text('仅摘要').count()
        else:
            assert detail.get_by_text('仅摘要').is_visible()
            assert INTRO in detail.inner_text() and END not in detail.inner_text()
        browser.close()
