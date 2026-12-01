"""Public GeekPark RSS discovery and article-page verification."""
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from rebang.bloggers.common import MAX_BLOCKS, blocks_text, html_blocks
from shiguang.ingest import http

SOURCE_ID = 'geekpark'
HOST = 'www.geekpark.net'
FEED_URL = f'https://{HOST}/rss'
MAX_ARTICLES_PER_RUN = 6
_BRIEF = r'(?:极客早知道|(?:极客(?:公园)?)?早报)'
_ROUNDUP = re.compile(rf'^(?:【\s*{_BRIEF}\s*】|{_BRIEF}(?:\s*[:：|｜丨·・—–-]|$))|[|｜丨·・—–]\s*{_BRIEF}$')
_ARTICLE = re.compile(r'/news/([0-9]+)/?\Z')
_GATE = re.compile(r'(?:登录|注册|订阅|付费|开通会员)(?:后|即可)?(?:继续)?(?:阅读|查看)(?:剩余)?(?:全文|文章)|'
                   r'(?:subscribe|sign in|log in) to (?:continue|read)', re.I)


def article_url(value):
    try:
        parts = urlsplit(value or '')
    except ValueError:
        return ''
    match = _ARTICLE.fullmatch(parts.path)
    if parts.scheme not in ('https', 'http') or parts.netloc.lower() not in (HOST, 'geekpark.net') or not match:
        return ''
    return f'https://{HOST}/news/{match[1]}'


def is_roundup(title):
    return bool(_ROUNDUP.search(title))


def public_get(url, now):
    if not url or (url != FEED_URL and article_url(url) != url):
        raise http.FetchFailure('invalid_url')
    # No redirect (including to a login page). The RSS article URLs are normalized before this call.
    response = http.request(url, follow_redirects=False)
    http.check(response, now)
    return response.body


def extract_article(html, url):
    soup = BeautifulSoup(html, 'lxml')
    canonical = soup.select_one('head link[rel="canonical"][href]')
    roots = soup.select('.article-content')
    if not canonical or article_url(urljoin(url, canonical['href'])) != url or len(roots) != 1:
        return None
    root = roots[0]
    if any('hidden' in node.attrs or node.get('aria-hidden') == 'true' for node in (root, *root.parents)):
        return None
    if (soup.select_one('[itemprop="isAccessibleForFree"][content="false" i], form input[type="password"]')
            or _GATE.search(soup.get_text(' ', strip=True))):
        return None
    byline = soup.select('a.author[data-track-category="article.author"]')
    author = '、'.join(dict.fromkeys(a.get_text(' ', strip=True) for a in byline if a.get_text(strip=True)))
    if not author:
        return None
    # Only count visible editorial text. If the shared block converter drops any
    # of it (e.g. mixed nested markup), do not describe the result as the full text.
    for tag in root.select('script, style, noscript, template, svg, iframe, [hidden], [aria-hidden="true"]'):
        tag.decompose()
    blocks = html_blocks(str(root), base_url=url, limit=MAX_BLOCKS + 1)
    represented = ''.join(''.join(block.get('items', ())) if block['type'] in ('ol', 'ul')
                          else block.get('text', '') for block in blocks)
    if len(blocks) > MAX_BLOCKS or re.sub(r'\s+', '', root.get_text()) != re.sub(r'\s+', '', represented):
        return None
    blocks = [b for b in blocks if b['type'] != 'img' or min(b.get('width', 99), b.get('height', 99)) > 2]
    body = blocks_text(blocks).strip()
    return {'body': body, 'blocks': blocks, 'author': author} if body else None
