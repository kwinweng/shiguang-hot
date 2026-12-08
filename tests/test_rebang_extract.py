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
