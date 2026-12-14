"""rebang.extract: public page extraction, cache, fallback. No network."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from rebang.extract import apply_extraction, extract_html, is_public_article_url, should_extract

ARTICLE = """
<!doctype html><html><head><title>A long piece</title></head>
<body>
<nav>Home Login Subscribe</nav>
<article>
  <h1>Headline about the event</h1>
  <p>The first paragraph explains what happened in considerable detail so the extractor has enough text to work with, including several commas, and a proper story.</p>
  <p>The second paragraph continues the account with more facts, names, and a clear narrative that is much longer than a typical RSS teaser summary would be.</p>
  <p>A third paragraph wraps up the piece and mentions further context that readers would expect in a full article body rather than a one-line blurb.</p>
  <figure><img src="https://img.example/pic.jpg" alt="scene" width="800" height="500"></figure>
</article>
<footer>Copyright</footer>
</body></html>
"""

PAYWALL = """<!doctype html><html><head><title>Subscribe to continue</title></head>
<body><p>Please sign in or subscribe to continue reading this article on our site today.</p></body></html>"""


class ExtractTests(unittest.TestCase):
    def test_skips_login_and_private_hosts(self):
        self.assertFalse(is_public_article_url('https://t.me/foo/1'))
        self.assertFalse(is_public_article_url('https://x.com/a/status/1'))
        self.assertFalse(is_public_article_url('https://mp.weixin.qq.com/s/abc'))
        self.assertFalse(is_public_article_url('https://www.theguardian.com/account/login'))
        self.assertTrue(is_public_article_url('https://www.theguardian.com/world/2026/nov/15/story'))

    def test_extracts_article_and_image_in_order(self):
        got = extract_html(ARTICLE, 'https://www.example.com/story')
        self.assertIsNotNone(got)
        self.assertIn('first paragraph explains', got['body'])
        self.assertGreater(len(got['body']), 400)
        imgs = [b for b in got['blocks'] if b['type'] == 'img']
        self.assertEqual(imgs[0]['src'], 'https://img.example/pic.jpg')

    def test_paywall_page_returns_none(self):
        self.assertIsNone(extract_html(PAYWALL, 'https://www.example.com/pay'))

    def test_apply_uses_cache_and_falls_back_when_short(self):
        now = datetime(2026, 11, 16, 1, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as d:
            item = {'id': 'bbc-world:1', 'kind': 'news', 'source_id': 'bbc-world',
                    'title': 'Headline about the event', 'summary': 'Short teaser.',
                    'url': 'https://www.example.com/story', 'body': 'Short teaser.', 'lang': 'en'}

            def http_get(url, _now):
                return ARTICLE.encode('utf-8')

            report = apply_extraction([item], d, fetch=True, http_get=http_get, now=now)
            self.assertEqual(report['fetched'], 1)
            self.assertEqual(report['applied'], 1)
            self.assertIn('first paragraph explains', item['body'])
            self.assertEqual(item['image']['url'], 'https://img.example/pic.jpg')

            def no(url, _now):
                raise AssertionError('should not fetch')

            item2 = {'id': 'bbc-world:1', 'kind': 'news', 'source_id': 'bbc-world',
                     'title': 'Headline about the event', 'summary': 'Short teaser.',
                     'url': 'https://www.example.com/story', 'body': 'Short teaser.', 'lang': 'en'}
            report2 = apply_extraction([item2], d, fetch=True, http_get=no, now=now)
            self.assertEqual(report2['from_cache'], 1)
            self.assertIn('first paragraph explains', item2['body'])

    def test_existing_long_body_is_left_alone(self):
        item = {'id': 'tnews365:1', 'kind': 'news', 'url': 'https://www.example.com/story',
                'body': 'x' * 900, 'summary': 's', 'source_id': 'tnews365'}
        self.assertFalse(should_extract(item))


if __name__ == '__main__':
    unittest.main()


def test_extract_nested_nav_does_not_crash():
    """分解祖先节点后，后代再调用 tag.get 不能 AttributeError（BBC 页就会撞上）。"""
    from rebang.extract import extract_html
    html = """<html><head><title>Story</title></head><body>
    <article><div class="story-body">
      <p>""" + ("This is a sufficiently long paragraph about the news. " * 20) + """</p>
      <nav class="share"><div class="share-tools"><span>Share</span></div></nav>
      <p>""" + ("Another long paragraph continues the article so we keep enough text. " * 20) + """</p>
    </div></article></body></html>"""
    got = extract_html(html, 'https://www.bbc.co.uk/news/articles/example')
    assert got and len(got['body']) >= 400


TELEGRAPH = """<!doctype html><html><head><title>宏福苑大火一周年 - 纽约时报双语版 – Telegraph</title></head><body>
<div class="tl_page"><main class="tl_article"><header class="tl_article_header" dir="auto">
<h1>宏福苑大火一周年 - 纽约时报双语版</h1><address><a rel="author">纽约时报双语版</a><time>November 27, 2026</time></address>
</header><article id="_tl_editor" class="tl_article_content"><h1>宏福苑大火一周年 - 纽约时报双语版<br></h1>
<address>纽约时报双语版<br></address>
<figure><img src="https://static01.nyt.com/images/fire.jpg"><figcaption>周四，人们在香港献花。</figcaption></figure>
<p>A year ago Thursday, a blaze tore through a sprawling high-rise apartment complex in Hong Kong, spreading from one tower to the next, killing 168 people.</p>
<p>一年前的周四，一场大火席卷香港一座占地广阔的高层公寓楼群，火势从一栋楼蔓延到另一栋楼，造成168人遇难。对于留下的家属来说，如何哀悼逝者已成为一个政治敏感问题。</p>
<p>In the days leading up to the anniversary, Beijing warned against efforts to exploit the disaster, and the city government said it would not hold a memorial.</p>
<p>在周年纪念日前夕，北京警告不要利用这场灾难“以灾乱港”，港府表示不会举办悼念活动。</p>
</article></main></div></body></html>"""
TELEGRAPH_URL = 'https://telegra.ph/hongfuyuan-11-27'


class TelegraphTests(unittest.TestCase):
    def test_telegraph_article_only_without_repeated_title_or_byline(self):
        got = extract_html(TELEGRAPH, TELEGRAPH_URL)
        self.assertIsNotNone(got)
        self.assertTrue(got['body'].startswith('周四，人们在香港献花') or 'A year ago Thursday' in got['body'])
        self.assertNotIn('宏福苑大火一周年 - 纽约时报双语版', got['body'])
        self.assertNotIn('纽约时报双语版', got['body'])
        self.assertIn('以灾乱港', got['body'])
        self.assertEqual([b['src'] for b in got['blocks'] if b['type'] == 'img'], ['https://static01.nyt.com/images/fire.jpg'])

    def test_telegraph_url_recognised_only_for_article_pages(self):
        from rebang.extract import is_telegraph_url
        self.assertTrue(is_telegraph_url(TELEGRAPH_URL))
        self.assertTrue(is_telegraph_url('https://graph.org/abc-11-27'))
        self.assertFalse(is_telegraph_url('https://telegra.ph/'))
        self.assertFalse(is_telegraph_url('http://telegra.ph/abc'))
        self.assertFalse(is_telegraph_url('https://telegra.ph.evil.com/abc'))
        self.assertFalse(is_telegraph_url('https://t.me/shuangyunews_rss/1'))

    def test_tg_item_fetches_its_telegraph_page_and_keeps_tme_link(self):
        seen = []

        def http_get(url, now):
            seen.append(url)
            return TELEGRAPH.encode('utf-8')

        item = {'id': 'shuangyunews_rss:9', 'kind': 'news', 'source_id': 'shuangyunews_rss',
                'title': '纽约时报双语版', 'summary': '宏福苑大火一周年', 'url': 'https://t.me/shuangyunews_rss/9',
                'body': '纽约时报双语版\n宏福苑大火一周年\nTelegraph | 原文链接 | 频道大全', 'lang': 'zh',
                'extract_url': TELEGRAPH_URL, 'image_local': {'path': '/x.webp'}}
        plain = {'id': 'other:1', 'kind': 'news', 'source_id': 'other', 'title': 't', 'summary': 's',
                 'url': 'https://t.me/other/1', 'body': 's', 'lang': 'zh'}
        with tempfile.TemporaryDirectory() as d:
            report = apply_extraction([item, plain], d, fetch=True, http_get=http_get,
                                      now=datetime(2026, 11, 28, tzinfo=timezone.utc))
        self.assertEqual(seen, [TELEGRAPH_URL])          # 没有 Telegraph 链接的 TG 条目照旧不抓
        self.assertEqual(report['applied'], 1)
        self.assertIn('以灾乱港', item['body'])
        self.assertEqual(item['url'], 'https://t.me/shuangyunews_rss/9')
        self.assertNotIn('extract_url', item)            # 不写进成品
        self.assertNotIn('image', item)                   # 已有本地预览图，不换成外站图
        self.assertNotIn('blocks', plain)


def test_paywall_beyond_first_400_chars_is_an_unpublishable_preview():
    # Mirror real Substack truncated previews (2.6k-4.5k chars) where paywall cues appear well past 400 chars.
    text = 'The preview reports in considerable detail on recent changes in market liquidity. ' * 40
    assert len(text) > 3000
    banner = '<div class="subscribe"><p>Subscribe to continue reading the rest of this article.</p></div>'
    substack_box = (
        '<div class="paywall" data-testid="paywall">'
        '<h2 class="paywall-title">This post is for paid subscribers</h2>'
        '<p>Already a paid subscriber? Sign in</p></div>'
    )
    for marker in (
        banner,
        substack_box,
        '<p>This post is for paid subscribers</p>',
        '<p>Already a paid subscriber? Sign in</p>',
        '<p>其余内容仅供付费订阅者阅读。</p>',
    ):
        html = f'<html><body><article><p>{text}</p>{marker}</article></body></html>'
        assert extract_html(html, 'https://example.invalid/preview') is None
    # Substack post JSON audience=only_paid is rejected even without visible banner text.
    audience_paid = (
        '<html><head><script>window._preloads = JSON.parse("{\\"post\\":{\\"audience\\":\\"only_paid\\"}}");</script></head>'
        f'<body><article><p>{text}</p></article></body></html>'
    )
    assert extract_html(audience_paid, 'https://example.invalid/paid-json') is None
    # Free Substack post (audience=everyone) must pass even if comments are paid-only or footer mentions subscribe.
    audience_free = (
        '<html><head><script>window._preloads = JSON.parse('
        '"{\\"post\\":{\\"audience\\":\\"everyone\\",\\"write_comment_permissions\\":\\"only_paid\\"}}");</script></head>'
        f'<body><article><p>{text}</p></article><footer>Subscribe to read our newsletter</footer></body></html>'
    )
    assert extract_html(audience_free, 'https://example.invalid/free-json')
    free = f'<article><p>{text}</p></article><footer>Subscribe to read our newsletter</footer>'
    assert extract_html(free, 'https://example.invalid/free')
    sibling = f'<main><article><p>{text}</p></article>{banner}</main>'
    assert extract_html(sibling, 'https://example.invalid/preview') is None
    sibling_dom = f'<main><article><p>{text}</p></article><div class="paywall"><p>Members only</p></div></main>'
    assert extract_html(sibling_dom, 'https://example.invalid/preview-dom') is None
    expanded = '<p>Subscribe to get access to the rest of this post</p>'
    assert extract_html(f'<article><p>{text}</p>{expanded}</article>', 'https://example.invalid/preview') is None
    quote = '<blockquote>Subscribe to read the rest of this post</blockquote>'
    assert extract_html(f'<article><p>{text}</p>{quote}</article>', 'https://example.invalid/free')
    assert extract_html(f'<article><p>{text} The button says Subscribe to read.</p></article>', TELEGRAPH_URL)


def test_old_success_cache_cannot_reintroduce_explicit_paid_preview(tmp_path):
    from rebang.chinese_news import public_item, site_item
    from rebang.extract import ExtractCache
    from tests.rebang_site_testdata import NOW, news

    item = news('chattymoney', 'finance', 1, title='合成财经条目', summary='简短摘要。', body='简短摘要。', lang='zh')
    cache = ExtractCache(tmp_path / 'pages.json')
    cache.put(item['url'], {'ok': True, 'body': '合成中文文章。' * 120 + 'Subscribe to continue reading.'})
    cache.save()
    apply_extraction([item], tmp_path, now=NOW, fetch=False)
    assert item['web_body_source'] == 'paid_preview'
    assert public_item(item) is None
    assert site_item(item) is None
    assert cache.get(item['url'])['ok']  # Fixture object is not mutated; persisted copy is invalidated below.
    assert ExtractCache(tmp_path / 'pages.json').get(item['url'])['error'] == 'paid_preview'


def test_finance_long_native_rss_needs_verified_article_before_release(tmp_path):
    from rebang.chinese_news import public_item, site_item
    from tests.rebang_site_testdata import NOW, news

    body = '该合成预览解释市场的流动性变化。' * 80
    item = news('chattymoney', 'finance', 1, title='合成财经稿', summary='合成摘要。', body=body, lang='zh')
    opts = dict(now=NOW, require_full_sources={'chattymoney'})
    offline = dict(item)
    apply_extraction([offline], tmp_path, **opts)
    assert offline['web_body_source'] == 'unverified_article'
    assert public_item(offline) is None
    assert site_item(offline) is None
    paid = dict(item)
    page = f'<article><p>{body}</p></article><div>Subscribe to continue reading.</div>'
    report = apply_extraction([paid], tmp_path, fetch=True, http_get=lambda *_: page, **opts)
    assert report['fetched'] == 1
    assert paid['web_body_source'] == 'paid_preview'
    assert public_item(paid) is None
    assert site_item(paid) is None
    full = dict(item, url='https://example.invalid/full')
    apply_extraction([full], tmp_path, fetch=True, http_get=lambda *_: f'<article><p>{body}</p></article>', **opts)
    assert full['web_body_source'] == 'article'
    assert public_item(full) is not None
    assert site_item(full) is not None
    cached = dict(item, url=full['url'])
    apply_extraction([cached], tmp_path, **opts)
    assert cached['web_body_source'] == 'article'
    assert public_item(cached) is not None
    assert site_item(cached) is not None


def test_explicit_paywall_survives_native_preview_and_offline_cache(tmp_path):
    from rebang.chinese_news import public_item, site_item
    from tests.rebang_site_testdata import NOW, news

    marker = '其余内容仅供付费订阅者阅读。'
    body = '该合成预览解释市场的流动性变化。' * 40
    native = news('chattymoney', 'finance', 1, title='合成付费财经稿', summary='合成预告。',
                  body='合成文章开头。', lang='zh')
    page = f'<article><p>{body}</p><p>{marker}</p></article>'
    first = dict(native)
    apply_extraction([first], tmp_path, now=NOW, fetch=True, http_get=lambda *_: page)
    assert first['web_body_source'] == 'paid_preview'
    assert public_item(first) is None
    assert site_item(first) is None
    cached = dict(native)
    apply_extraction([cached], tmp_path, now=NOW, fetch=False)
    assert public_item(cached) is None
    assert site_item(cached) is None
    late = NOW + timedelta(days=2)
    long_summary = dict(native, summary=body[:500], body=body[:500])
    ambiguous = '<article><p>' + body[:520] + '</p></article>'
    apply_extraction([long_summary], tmp_path, now=late, fetch=True, http_get=lambda *_: ambiguous)
    assert public_item(long_summary) is None
    assert site_item(long_summary) is None
    later_cached = dict(native)
    apply_extraction([later_cached], tmp_path, now=late, fetch=False)
    assert public_item(later_cached) is None
    assert site_item(later_cached) is None
    long_rss = dict(native, url='https://example.invalid/rss-only', body=body * 2 + marker)
    apply_extraction([long_rss], tmp_path, now=NOW, fetch=False)
    assert public_item(long_rss) is None
    assert site_item(long_rss) is None


def test_http_request_uses_standard_desktop_user_agent(monkeypatch):
    import subprocess
    from shiguang.ingest import http

    seen = {}

    def fake_run(cmd, capture_output=True, pass_fds=()):
        seen['cmd'] = cmd
        fd = pass_fds[0]
        import os
        os.write(fd, b'HTTP/1.1 200 OK\r\nContent-Type: application/rss+xml\r\n\r\n')
        return subprocess.CompletedProcess(cmd, 0, stdout=b'<rss/>', stderr=b'')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    resp = http.request('https://chattymoney.com/feed/')
    assert resp.status == 200
    ua_index = seen['cmd'].index('-A') + 1
    assert seen['cmd'][ua_index] == http.UA
    assert 'Chrome/' in http.UA and 'AppleWebKit/' in http.UA


def test_strip_trailing_bibtex_nested_braces_and_multi_block_while_preserving_tech_code():
    lead = 'Synthetic Federal Reserve research examining corporate bond spreads and bank credit supply. ' * 8
    bibtex_nested = (
        '@article{BoyarchenkoElias2026,\n'
        '  author = {Boyarchenko, Nina and M{\\"u}ller, Hans},\n'
        '  title = {{Corporate} {Bond} {Issuance} and {U.S.} {Bank} {Credit}},\n'
        '  journal = {Liberty Street Economics},\n'
        '  publisher = {Federal Reserve Bank of New York},\n'
        '  year = {2026},\n'
        '  month = {November},\n'
        '  note = {See \\{Section 2\\} for details},\n'
        '  url = {https://libertystreeteconomics.newyorkfed.org/2026/11/synthetic-bond/}\n'
        '}'
    )
    # 1) Single <pre> BibTeX with nested braces + "How to cite this post:" + Fed disclaimer.
    html_pre = (
        f'<html><body><article><p>{lead}</p>'
        '<h3>How to cite this post:</h3>'
        '<p>Nina Boyarchenko and Hans Muller, "Corporate Bond Issuance," Liberty Street Economics, November 2026.</p>'
        '<p>BibTeX:</p>'
        f'<pre>{bibtex_nested}</pre>'
        '<p>Copy BibTeX</p>'
        '<p>Disclaimer: The views expressed in this post are those of the authors and do not necessarily reflect the position of the Federal Reserve Bank of New York.</p>'
        '</article></body></html>'
    )
    got_pre = extract_html(html_pre, 'https://libertystreeteconomics.newyorkfed.org/2026/11/synthetic-bond/')
    assert got_pre is not None
    assert 'BoyarchenkoElias2026' not in got_pre['body']
    assert '@article' not in got_pre['body']
    assert 'BibTeX:' not in got_pre['body']
    assert 'Copy BibTeX' not in got_pre['body']
    assert 'corporate bond spreads' in got_pre['body']
    assert 'Disclaimer:' in got_pre['body']
    assert all('@article' not in (b.get('text') or '') for b in got_pre['blocks'])

    # 2) Multi-<p> split BibTeX at the very end + orphaned "How to cite this post:" heading.
    split_ps = ''.join(f'<p>{line}</p>' for line in bibtex_nested.splitlines())
    html_split = (
        f'<html><body><article><p>{lead}</p><hr>'
        '<h3>How to cite this post:</h3>'
        f'{split_ps}</article></body></html>'
    )
    got_split = extract_html(html_split, 'https://libertystreeteconomics.newyorkfed.org/2026/11/synthetic-split/')
    assert got_split is not None
    assert '@article' not in got_split['body']
    assert 'How to cite this post' not in got_split['body']
    assert 'corporate bond spreads' in got_split['body']
    assert got_split['blocks'][-1]['type'] != 'hr'

    # 3) Normal technical blog code blocks (Python @dataclass, CSS @media, JS) MUST NOT be stripped.
    tech_body = 'Synthetic engineering post explaining how Python dataclasses and CSS media queries interact in UI builders. ' * 6
    py_code = '@dataclass\nclass Config:\n    host: str = "localhost"\n    port: int = 8080'
    css_code = '@media (max-width: 768px) {\n  .card { padding: 12px; }\n}'
    html_tech = (
        f'<html><body><article><p>{tech_body}</p>'
        f'<pre>{py_code}</pre><pre>{css_code}</pre></article></body></html>'
    )
    got_tech = extract_html(html_tech, 'https://github.blog/engineering/synthetic-code/')
    assert got_tech is not None
    assert '@dataclass' in got_tech['body']
    assert '@media (max-width: 768px)' in got_tech['body']

    # 4) BibTeX tutorial example in the MIDDLE of a tech blog (substantial non-disclaimer prose follows) MUST remain.
    tutorial_after = 'After saving that snippet to references.bib, run pdflatex followed by bibtex to compile your bibliography cleanly across chapters. ' * 10
    html_mid = (
        f'<html><body><article><p>{tech_body}</p>'
        f'<pre>{bibtex_nested}</pre>'
        f'<p>{tutorial_after}</p></article></body></html>'
    )
    got_mid = extract_html(html_mid, 'https://example.invalid/latex-tutorial/')
    assert got_mid is not None
    assert '@article{BoyarchenkoElias2026,' in got_mid['body']
    assert 'pdflatex followed by bibtex' in got_mid['body']

    # 5) Unclosed/malformed @article block at the tail MUST NOT swallow valid prose or crash.
    html_broken = (
        f'<html><body><article><p>{lead}</p>'
        '<pre>@article{BrokenKey,\n  author = {Unclosed Author,\n  title = {Missing brace</pre>'
        '</article></body></html>'
    )
    got_broken = extract_html(html_broken, 'https://example.invalid/broken-bibtex/')
    assert got_broken is not None
    assert 'corporate bond spreads' in got_broken['body']
    assert '@article{BrokenKey' in got_broken['body']


def test_cached_extract_hit_strips_stale_bibtex_tail(tmp_path):
    from rebang.extract import ExtractCache
    from tests.rebang_site_testdata import NOW, news

    lead = 'Synthetic Federal Reserve research examining corporate bond spreads and liquidity. ' * 10
    bibtex = (
        '@article{BoyarchenkoElias2026,\n'
        '  author = {Boyarchenko, Nina},\n'
        '  title = {{Corporate} Bond Market},\n'
        '  journal = {Liberty Street Economics},\n'
        '  year = {2026}\n'
        '}'
    )
    item = news('liberty-street-economics', 'finance', 9, title='Synthetic Bond Study',
                summary='Short teaser.', body='Short teaser.', lang='en')
    cache = ExtractCache(tmp_path / 'pages.json')
    cache.put(item['url'], {
        'url': item['url'],
        'ok': True,
        'paid_checked': True,
        'body': f'{lead}\n\nHow to cite this post:\n\n{bibtex}',
        'blocks': [
            {'type': 'p', 'text': lead},
            {'type': 'h', 'level': 3, 'text': 'How to cite this post:'},
            {'type': 'pre', 'text': bibtex},
        ],
    })
    cache.save()
    report = apply_extraction([item], tmp_path, fetch=False, now=NOW, require_full_sources={'liberty-street-economics'})
    assert report['from_cache'] == 1
    assert '@article' not in item['body']
    assert 'How to cite this post' not in item['body']
    assert 'corporate bond spreads' in item['body']
    assert len(item['blocks']) == 1


def test_bibtex_value_validator_linear_time_on_malformed_hash_concatenation():
    import time
    from rebang.extract import _is_valid_bibtex_value, strip_trailing_bibtex

    # Valid BibTeX values including '#' string concatenation, nested braces, escapes, numbers, macros.
    assert _is_valid_bibtex_value('{Boyarchenko, Nina and M{\\"u}ller, Hans}') is True
    assert _is_valid_bibtex_value('{See \\{Section 2\\} for details}') is True
    assert _is_valid_bibtex_value('2026') is True
    assert _is_valid_bibtex_value('nov # " 2026"') is True
    assert _is_valid_bibtex_value('{Part 1} # { and } # {Part 2}') is True

    # Malformed values (unclosed, dangling '#', adjacent braces without '#', non-ASCII macro).
    assert _is_valid_bibtex_value('') is False
    assert _is_valid_bibtex_value('{a} {b}') is False
    assert _is_valid_bibtex_value('{unclosed') is False
    assert _is_valid_bibtex_value('"unclosed') is False
    assert _is_valid_bibtex_value('{a} # ') is False

    # Red-team ReDoS guard: 25+ '#' concatenated malformed segments must finish well under 10ms.
    malformed_val = ' # '.join('{a}' for _ in range(30)) + ' !'
    lead = 'Synthetic Federal Reserve research examining corporate bond spreads and liquidity. ' * 6
    malformed_entry = (
        f'{lead}\n\n@article{{StressKey2026,\n'
        f'  author = {malformed_val},\n'
        f'  title = {{Synthetic Title}},\n'
        f'  year = {{2026}}\n'
        f'}}'
    )
    t0 = time.perf_counter()
    assert _is_valid_bibtex_value(malformed_val) is False
    cleaned = strip_trailing_bibtex(malformed_entry)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 10.0, f'BibTeX validation took {elapsed_ms:.2f}ms (expected <10ms)'
    # Malformed entry is rejected cleanly and does not swallow article prose.
    assert cleaned == malformed_entry

    # Valid '#' concatenation in a trailing BibTeX block is still stripped cleanly.
    valid_concat_entry = (
        f'{lead}\n\nHow to cite this post:\n\n@article{{ConcatKey2026,\n'
        '  author = {Smith, Jane} # { and } # {Doe, John},\n'
        '  title = {Macro Liquidity Notes},\n'
        '  month = nov # " 2026",\n'
        '  year = 2026\n'
        '}'
    )
    stripped = strip_trailing_bibtex(valid_concat_entry)
    assert '@article' not in stripped
    assert 'How to cite this post' not in stripped
    assert 'corporate bond spreads' in stripped


IEEE_URL = 'https://spectrum.ieee.org/synthetic-grid-story'
IEEE_P1 = (
    'Engineers deployed a modular solar microgrid across twelve rural clinics last quarter, '
    'replacing diesel generators that frequently failed during seasonal supply shortages.'
)
IEEE_P2 = (
    'Field telemetry showed voltage stability stayed within two percent during peak evening demand, '
    'while battery inverters shifted surplus midday generation to cold-storage units automatically.'
)
IEEE_P3 = (
    'Local technicians trained under the seed program now operate and repair the distribution feeders '
    'without waiting for imported spare boards or remote contractors.'
)

IEEE_HEADER_ARTICLE = """
<article class="clearfix image-article sm-mb-1 quality-HD post-999001">
  <div class="row px10"><div class="rm-col-center col"><div class="widget__body clearfix">
    <div class="all-related-sections"><a href="/topic/energy">Energy</a> News</div>
    <h1 class="widget__headline h1">Modular Microgrids Keep Rural Clinics Running</h1>
    <div class="widget__subheadline"><p>Seed grants helped local engineers replace unreliable diesel generators</p></div>
    <div class="social-author clearfix"><a href="/u/alex">Alex Rivera</a></div>
    <div class="social-date">12 Dec 2026</div>
    <div class="time-to-read">6 min read</div>
    <div class="like-button"></div>
    <div class="snark-line"><div class="minibios-group"><p>Alex Rivera is a contributing editor covering power systems, microgrids, and rural engineering programs.</p></div></div>
    <div class="widget__media"><img src="https://spectrum.ieee.org/media-library/hero.jpg" alt="Technicians beside solar panels"></div>
    <div class="photo-caption"><p>Engineers inspect inverter cabinets outside the clinic courtyard after connecting the solar array to the local feeder line during commissioning tests.</p></div>
    <div class="photo-credit">Grid Labs</div>
  </div></div></div>
</article>
"""

IEEE_BODY_INNER = f"""
<div class="body-description">
  <p>{IEEE_P1}</p>
  <div class="rblad-ieee_in_content"><span>Sponsored slot</span></div>
  <h2>Grid Stability in Practice</h2>
  <p>{IEEE_P2}</p>
  <p class="shortcode-media shortcode-media-rebelmouse-image">
    <img class="rm-shortcode rm-lazyloadable-image"
         data-runner-src="https://spectrum.ieee.org/media-library/inverter-rack.jpg?width=980"
         src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 1200 800'%3E%3C/svg%3E"
         width="1200" height="800" alt="Inverter rack diagram">
    <span class="media-caption">Battery inverter cabinets installed at the pilot clinic.</span>
  </p>
  <p class="ieee-inbody-related">RELATED: Earlier Pilot Tests in Mountain Villages</p>
  <p>{IEEE_P3}</p>
  <div class="around-the-web">
    <div class="from-your-site__headline">From Your Site Articles</div>
    <div class="around-the-web__headline">Related Articles Around the Web</div>
    <a href="/other">Another Story</a>
  </div>
</div>
"""

IEEE_SPLIT_HTML = f"""<!doctype html><html><head><title>Modular Microgrids - IEEE Spectrum</title></head><body>
{IEEE_HEADER_ARTICLE}
<article class="clearfix image-article sm-mb-1 quality-HD post-999001">
  <div class="row px10"><div class="rm-col-center col"><div class="widget__body clearfix">
    <div class="body js-expandable">{IEEE_BODY_INNER}</div>
    <div class="tags"><a href="/tag/microgrid">microgrid</a> <a href="/tag/energy">energy</a></div>
  </div></div></div>
</article>
<article class="clearfix image-article post-999001">
  <div class="widget__body"><p>Alex Rivera is a contributing editor covering power systems.</p></div>
</article>
<article class="clearfix image-article post-888002">
  <div class="widget__body"><h3>Unrelated Teaser</h3><p>3 min read</p></div>
</article>
</body></html>"""

IEEE_COMBINED_HTML = f"""<!doctype html><html><head><title>Modular Microgrids - IEEE Spectrum</title></head><body>
<article class="clearfix image-article sm-mb-1 quality-HD post-999001">
  <div class="row px10"><div class="rm-col-center col"><div class="widget__body clearfix">
    <h1 class="widget__headline h1">Modular Microgrids Keep Rural Clinics Running</h1>
    <div class="widget__subheadline"><p>Seed grants helped local engineers replace unreliable diesel generators</p></div>
    <div class="time-to-read">7 min read</div>
    <div class="photo-caption"><p>Hero photo caption that belongs to the page header.</p></div>
    <div class="photo-credit">Grid Labs</div>
    <div class="body js-expandable">{IEEE_BODY_INNER}</div>
    <div class="tags"><a href="/tag/microgrid">microgrid</a></div>
  </div></div></div>
</article>
</body></html>"""


def test_ieee_spectrum_split_and_combined_articles_extract_clean_body_and_lazy_images():
    for label, html in (('split', IEEE_SPLIT_HTML), ('combined', IEEE_COMBINED_HTML)):
        got = extract_html(html, IEEE_URL)
        assert got is not None, label
        assert got['blocks'] == [
            {'type': 'p', 'text': IEEE_P1},
            {'type': 'h', 'level': 2, 'text': 'Grid Stability in Practice'},
            {'type': 'p', 'text': IEEE_P2},
            {'type': 'img', 'src': 'https://spectrum.ieee.org/media-library/inverter-rack.jpg?width=980',
             'alt': 'Inverter rack diagram'},
            {'type': 'p', 'text': 'Battery inverter cabinets installed at the pilot clinic.'},
            {'type': 'p', 'text': IEEE_P3},
        ], label
        for noise in (
            '6 min read', '7 min read', 'Alex Rivera is a contributing editor',
            'Seed grants helped local engineers', 'Grid Labs', 'Sponsored slot',
            'RELATED:', 'From Your Site Articles', 'Around the Web', 'Unrelated Teaser',
        ):
            assert noise not in got['body'], (label, noise)


def test_ieee_spectrum_header_only_and_generic_pseudo_body_are_rejected(tmp_path):
    from tests.rebang_site_testdata import NOW, news

    # 1) IEEE Spectrum RebelMouse shell with only article[0] (header + read time + author bio + hero caption >500 chars).
    ieee_shell = f'<!doctype html><html><head><title>Header Only - IEEE Spectrum</title></head><body>{IEEE_HEADER_ARTICLE}</body></html>'
    assert extract_html(ieee_shell, IEEE_URL) is None
    item = news('ieee-spectrum', 'tech-ai', 1, url=IEEE_URL, title='Modular Microgrids', summary='Short teaser.', body='Short teaser.', lang='en')
    apply_extraction([item], tmp_path / 'shell', fetch=True, http_get=lambda *_: ieee_shell, now=NOW,
                     require_full_sources={'ieee-spectrum'})
    assert item['web_body_source'] == 'unverified_article'

    # 2) Generic host with semantic/class chrome only (headline + subtitle + read-time + author bio + figcaption >500 chars).
    class_pseudo = """<!doctype html><html><head><title>Chrome Only</title></head><body><article>
      <h1>Headline That Sounds Like An Article</h1>
      <p class="subtitle">A subtitle explaining the announcement in one brief sentence.</p>
      <span class="read-time">6 min read</span>
      <div class="author-bio"><p>Sam Taylor writes about energy policy, manufacturing supply chains, and electrical engineering standards.</p></div>
      <figure><img src="https://example.invalid/hero.jpg"><figcaption>Delegates stand beside the prototype turbine during the opening reception in Geneva while engineers explain the demonstration schedule to visitors.</figcaption></figure>
      <span class="photo-credit">Archive Photo</span>
    </article></body></html>"""
    assert extract_html(class_pseudo, 'https://example.invalid/chrome-only') is None

    # 3) Generic host with bare tags (no CSS classes at all) mirroring header + read-time + author-bio + hero-caption pseudo-body.
    bare_pseudo = """<!doctype html><html><head><title>Bare Chrome Only</title></head><body><article>
      <h1>Headline Without Any Body Paragraphs</h1>
      <p>Apps address issues in agriculture and rural power distribution.</p>
      <p>6 min read</p>
      <p>Jordan Lee is a contributing editor covering consumer tech, cybersecurity, and power grids.</p>
      <img src="https://example.invalid/hero.jpg" alt="ceremony">
      <p>From left: committee chair, project lead, lead engineer, and program director holding award plaques at the closing ceremony announcing the finalists for the annual challenge.</p>
      <p>Studio Photo</p>
    </article></body></html>"""
    assert extract_html(bare_pseudo, 'https://example.invalid/bare-pseudo') is None


def test_ieee_spectrum_paywall_and_login_pages_preserve_strict_gate(tmp_path):
    from tests.rebang_site_testdata import NOW, news

    # 1) Header-only shell + sibling paywall box -> must classify as paid_preview (not too_short).
    header_paywall = (
        f'<!doctype html><html><head><title>Members Story - IEEE Spectrum</title></head><body>'
        f'{IEEE_HEADER_ARTICLE}'
        '<div class="paywall"><p>Subscribe to continue reading the rest of this article.</p></div>'
        '</body></html>'
    )
    item1 = news('ieee-spectrum', 'tech-ai', 2, url='https://spectrum.ieee.org/members-only-1',
                 title='Members Story', summary='Brief.', body='Brief.', lang='en')
    apply_extraction([item1], tmp_path / 'p1', fetch=True, http_get=lambda *_: header_paywall, now=NOW,
                     require_full_sources={'ieee-spectrum'})
    assert item1['web_body_source'] == 'paid_preview'

    # 2) Truncated .body-description + sibling paywall outside <article> -> paid_preview.
    body_paywall = IEEE_SPLIT_HTML.replace(
        '</body>',
        '<div class="member-gate"><p>This article is only for paid subscribers. Already a paid subscriber?</p></div></body>',
    )
    item2 = news('ieee-spectrum', 'tech-ai', 3, url='https://spectrum.ieee.org/members-only-2',
                 title='Members Story 2', summary='Brief.', body='Brief.', lang='en')
    apply_extraction([item2], tmp_path / 'p2', fetch=True, http_get=lambda *_: body_paywall, now=NOW,
                     require_full_sources={'ieee-spectrum'})
    assert item2['web_body_source'] == 'paid_preview'

    # 3) Login wall page -> rejected and kept unverified.
    login_page = '<!doctype html><html><head><title>Sign in - IEEE Spectrum</title></head><body><article><div class="body-description"><p>Please sign in or create an account to read this IEEE Spectrum article. ' + ('Details follow. ' * 30) + '</p></div></article></body></html>'
    assert extract_html(login_page, 'https://spectrum.ieee.org/login-gated') is None


def test_stale_cached_pseudo_body_is_blocked_offline_and_healed_on_fetch(tmp_path):
    from rebang.extract import ExtractCache
    from tests.rebang_site_testdata import NOW, news

    stale_blocks = [
        {'type': 'h', 'level': 1, 'text': 'Modular Microgrids Keep Rural Clinics Running'},
        {'type': 'p', 'text': 'Seed grants helped local engineers replace unreliable diesel generators'},
        {'type': 'p', 'text': '6 min read'},
        {'type': 'p', 'text': 'Alex Rivera is a contributing editor covering power systems and microgrids.'},
        {'type': 'img', 'src': 'https://spectrum.ieee.org/media-library/hero.jpg'},
        {'type': 'p', 'text': 'Engineers inspect inverter cabinets outside the clinic courtyard after connecting the solar array to the local feeder line.'},
        {'type': 'p', 'text': 'Grid Labs'},
    ]
    stale_body = '\n\n'.join(b['text'] for b in stale_blocks if 'text' in b)
    cache = ExtractCache(tmp_path / 'pages.json')
    cache.put(IEEE_URL, {'url': IEEE_URL, 'ok': True, 'paid_checked': True, 'body': stale_body, 'blocks': stale_blocks})
    cache.save()

    # Offline pass must NOT publish stale pseudo-body cache.
    offline = news('ieee-spectrum', 'tech-ai', 4, url=IEEE_URL, title='Modular Microgrids', summary='Short.', body='Short.', lang='en')
    apply_extraction([offline], tmp_path, fetch=False, now=NOW, require_full_sources={'ieee-spectrum'})
    assert offline['web_body_source'] == 'unverified_article'
    assert '6 min read' not in offline['body']

    # Online pass invalidates stale pseudo-body and fetches full article.
    online = news('ieee-spectrum', 'tech-ai', 4, url=IEEE_URL, title='Modular Microgrids', summary='Short.', body='Short.', lang='en')
    rep = apply_extraction([online], tmp_path, fetch=True, http_get=lambda *_: IEEE_SPLIT_HTML, now=NOW,
                           require_full_sources={'ieee-spectrum'})
    assert rep['fetched'] == 1 and rep['applied'] == 1
    assert online['web_body_source'] == 'article'
    assert IEEE_P1 in online['body'] and IEEE_P3 in online['body']
    assert '6 min read' not in online['body']


def test_multi_article_and_sidebar_landmarks_pick_main_story_not_teaser():
    real_p1 = 'Researchers measured thermal runaway thresholds across forty lithium-iron-phosphate cells under controlled mechanical compression tests in the laboratory. '
    real_p2 = 'The measurements showed ceramic separators delayed electrolyte venting by nearly nine minutes compared with uncoated baseline assemblies. '
    real_p3 = 'Safety engineers said the findings can guide pack spacing rules for commercial grid storage installations without increasing module weight.'
    html = f"""<!doctype html><html><head><title>Battery Safety Study</title></head><body>
      <div class="site-shell has-sidebar">
        <aside>
          <article class="promo-card"><p>{'Editor pick newsletter digest highlighting weekly laboratory highlights and upcoming webinars. ' * 8}</p></article>
        </aside>
        <article class="teaser-card">
          <h2>Brief Teaser Card</h2>
          <p>{'A short preview card placed above the story with just enough words to cross two hundred characters in total length. ' * 2}</p>
        </article>
        <article class="story-main">
          <h1>Battery Safety Study</h1>
          <p>{real_p1}</p>
          <p>{real_p2}</p>
          <article class="related-card"><p>Related Story: Another Battery Headline</p></article>
          <p>{real_p3}</p>
        </article>
      </div>
    </body></html>"""
    got = extract_html(html, 'https://news.example.invalid/battery-study')
    assert got is not None
    assert 'ceramic separators delayed electrolyte venting' in got['body']
    assert 'Editor pick newsletter digest' not in got['body']
    assert 'Brief Teaser Card' not in got['body']
    assert 'Related Story:' not in got['body']


def test_ieee_spectrum_lazy_image_rejects_unsafe_schemes_and_trackers():
    html = f"""<!doctype html><html><head><title>Image Safety - IEEE Spectrum</title></head><body>
    <article class="image-article"><div class="body-description">
      <p>{IEEE_P1}</p>
      <p>{IEEE_P2}</p>
      <img data-runner-src="javascript:alert(1)" src="data:image/svg+xml,%3Csvg/%3E" width="800" height="600">
      <img data-runner-src="https://spectrum.ieee.org/pixel.gif" src="data:image/svg+xml,%3Csvg/%3E" width="1" height="1">
      <img data-runner-src="/media-library/relative-diagram.png" src="data:image/svg+xml,%3Csvg/%3E" width="900" height="500" alt="Relative diagram">
      <p>{IEEE_P3}</p>
    </div></article></body></html>"""
    got = extract_html(html, IEEE_URL)
    assert got is not None
    imgs = [b for b in got['blocks'] if b['type'] == 'img']
    assert imgs == [{'type': 'img', 'src': 'https://spectrum.ieee.org/media-library/relative-diagram.png', 'alt': 'Relative diagram'}]


def test_existing_news_sources_and_real_read_time_articles_have_zero_regression():
    prose_a = 'Scientists analyzed twelve years of satellite observations to quantify how coastal vegetation buffers storm surges along low-lying deltas. '
    prose_b = 'Independent hydrodynamic models reproduced the measured wave attenuation across every tidal basin included in the multi-agency dataset. '
    prose_c = 'Planners plan to integrate the open-access coastal elevation maps into municipal flood-insurance updates later this year.'
    sources = (
        ('https://news.mit.edu/2026/synthetic-ai-study', 'MIT News'),
        ('https://science.nasa.gov/earth/earth-observatory/synthetic-delta', 'NASA Earth'),
        ('https://blog.google/technology/ai/synthetic-update/', 'Google Blog'),
        ('https://openai.com/index/synthetic-research/', 'OpenAI Blog'),
        ('https://www.bbc.com/news/articles/synthetic123', 'BBC World'),
    )
    for url, label in sources:
        html = f"""<!doctype html><html><head><title>{label}</title></head><body>
        <div class="layout has-sidebar">
          <article>
            <h1>{label} Synthetic Report</h1>
            <p>5 min read</p>
            <figure><img src="https://img.example.invalid/fig.jpg" alt="chart"><figcaption>Coastal survey map.</figcaption></figure>
            <p>{prose_a}</p>
            <p>{prose_b}</p>
            <p>{prose_c}</p>
          </article>
        </div></body></html>"""
        got = extract_html(html, url)
        assert got is not None, label
        assert [b['type'] for b in got['blocks']] == ['h', 'p', 'img', 'p', 'p', 'p', 'p'], label
        assert prose_a.strip() in got['body'] and prose_c in got['body'], label
