"""公开网页正文抽取（readability 风格）。只抓公开页，不登录、不读 cookie。

成功则把 body / blocks 写回条目（图片按原文顺序留在 blocks 里）；失败或正文没有明显长于现有摘要，
就保持原来的摘要，不编内容。结果按 URL 缓存，刷新时只抓尚未缓存的新条目，并限制单轮抓取次数。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString

from rebang.bloggers.common import blocks_text, html_blocks
from rebang.cache import save_cache
from rebang.ingest import geekpark

# 需要登录或明显不是公开文章页的站点：不抓，沿用已有摘要。
SKIP_HOSTS = frozenset({
    't.me', 'www.t.me', 'telegram.me', 'www.telegram.me', 'telegram.org', 'www.telegram.org',
    'x.com', 'www.x.com', 'twitter.com', 'www.twitter.com', 'mobile.twitter.com',
    'weibo.com', 'www.weibo.com', 'm.weibo.cn',
    'mp.weixin.qq.com',
    'accounts.google.com', 'login.microsoftonline.com',
    'github.com', 'www.github.com',  # Trending 链到仓库页，不是文章
    'instagram.com', 'www.instagram.com',
    'facebook.com', 'www.facebook.com', 'm.facebook.com',
})
SKIP_PATH_RE = re.compile(r'(^|/)(login|signin|sign-in|signup|account|auth)(/|$)', re.I)
NAVY = re.compile(r'\b(nav|menu|footer|header|sidebar|comment|share|promo|advert|cookie|subscribe|breadcrumb|related|recommend|popup|modal|social)\b', re.I)
CANDIDATE_SEL = (
    'article', '[role="main"]', 'main', '.post-content', '.article-body', '.article-content',
    '.entry-content', '.story-body', '.StoryBodyCompanionColumn', '#content', '.content__article-body',
    '.l-container', '[itemprop="articleBody"]', '.post__content', '.c-entry-content',
)
UNLINK = re.compile(r'https?://\S+')
WS = re.compile(r'\s+')

# 现有正文已经够长就不再联网；抽出的文字至少要比摘要多这么多才替换。
HAVE_BODY_CHARS = 800
MIN_BODY_CHARS = 400
MIN_GAIN_CHARS = 200
MAX_FETCH_PER_RUN = 40
FAIL_TTL_HOURS = 24


# Telegram 的「即时预览」文章页：频道消息本身只有标题和链接，正文在这里。
TELEGRAPH_HOSTS = frozenset({'telegra.ph', 'graph.org'})


def is_telegraph_url(url):
    parts = urlsplit(url or '')
    return parts.scheme == 'https' and parts.netloc.lower() in TELEGRAPH_HOSTS and len(parts.path or '') > 1


def url_key(url):
    return hashlib.sha256(url.encode('utf-8')).hexdigest()[:32]


def is_public_article_url(url):
    parts = urlsplit(url or '')
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        return False
    host = parts.netloc.lower().split(':')[0]
    if host in SKIP_HOSTS or host.endswith('.onion'):
        return False
    if SKIP_PATH_RE.search(parts.path or ''):
        return False
    return True


def should_extract(item, url=None):
    """只处理公开文章页。已有长正文或公众号/博客 blocks 的不再抓。url：实际要抓的页（TG 条目给 Telegraph 链接）。"""
    if not is_public_article_url(url or item.get('url')):
        return False
    if item.get('kind') == 'post' and item.get('blocks'):
        return False
    if item.get('source_id') == 'github-trending':
        return False
    body = (item.get('body') or '').strip()
    if len(body) >= HAVE_BODY_CHARS:
        return False
    return True


def _drop_noise(soup):
    for tag in soup.find_all(['script', 'style', 'noscript', 'iframe', 'svg', 'form', 'button',
                              'input', 'textarea', 'select', 'nav', 'footer', 'aside', 'header']):
        tag.decompose()
    for c in soup.find_all(string=lambda n: isinstance(n, Comment)):
        c.extract()
    for tag in list(soup.find_all(True)):
        if getattr(tag, 'decomposed', False) or tag.attrs is None:
            continue
        classes = ' '.join(tag.get('class') or [])
        tid = tag.get('id') or ''
        role = tag.get('role') or ''
        if NAVY.search(f'{classes} {tid} {role}') and tag.name not in ('html', 'body'):
            tag.decompose()


def _text_len(node):
    return len(WS.sub(' ', node.get_text(' ', strip=True))) if node else 0


def _link_density(node):
    text = _text_len(node)
    if not text:
        return 1.0
    return sum(_text_len(a) for a in node.find_all('a')) / text


def _score(node):
    text = node.get_text(' ', strip=True)
    if len(text) < 80:
        return 0
    score = len(text) + text.count(',') * 10 + text.count('，') * 10 + len(node.find_all('p')) * 30
    score -= _link_density(node) * 400
    name = ' '.join((node.get('class') or []) + [node.get('id') or '', node.name or ''])
    if re.search(r'article|entry|post|story|content|body', name, re.I):
        score += 80
    if NAVY.search(name):
        score -= 200
    return score


def _best_root(soup):
    for sel in CANDIDATE_SEL:
        for node in soup.select(sel):
            if _text_len(node) >= 200 and _link_density(node) < 0.5:
                return node
    body = soup.body or soup
    best, best_score = None, 0
    for node in body.find_all(['div', 'section', 'article']):
        s = _score(node)
        if s > best_score:
            best, best_score = node, s
    return best or body


def _looks_like_gate(soup, text):
    title = (soup.title.get_text(' ', strip=True) if soup.title else '')[:200]
    head = f'{title}\n{text[:400]}'
    return bool(re.search(
        r'(sign[\s-]?in|log[\s-]?in|subscribe to (continue|read)|create an account|'
        r'paywall|登录|注册后|订阅后阅读|开通会员)',
        head, re.I))


def extract_html(html, url=''):
    """HTML → {body, blocks} 或 None。"""
    if not html or not str(html).strip():
        return None
    soup = BeautifulSoup(html, 'lxml')
    for tag in soup.find_all(['script', 'style', 'noscript']):
        tag.decompose()
    telegraph = is_telegraph_url(url)
    root = (soup.select_one('article.tl_article_content, article#_tl_editor') if telegraph else None) or _best_root(soup)
    if root is None:
        return None
    work = BeautifulSoup(str(root), 'lxml')
    _drop_noise(work)
    if telegraph:   # 标题、署名（频道名）详情页已单独显示，不在正文里重复
        for tag in work.find_all(['h1', 'address']):
            tag.decompose()
    target = work.body or work
    blocks = html_blocks(str(target), base_url=url)
    # 去掉极小的追踪图后若几乎没字，失败
    body = blocks_text(blocks).strip()
    if len(body) < MIN_BODY_CHARS:
        return None
    if _looks_like_gate(soup, body):
        return None
    # 封面图：正文里第一张图
    return {'body': body, 'blocks': blocks}


class ExtractCache:
    def __init__(self, path):
        self.path = Path(path)
        self.entries = {}
        if self.path.exists():
            try:
                self.entries = json.loads(self.path.read_text(encoding='utf-8')).get('entries', {})
            except (ValueError, OSError):
                self.entries = {}

    def get(self, url):
        return self.entries.get(url_key(url))

    def put(self, url, payload):
        self.entries[url_key(url)] = payload

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + '.tmp')
        tmp.write_text(json.dumps({'schema': 'rebang.extract-cache/1', 'entries': self.entries},
                                  ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, self.path)


def _fresh_fail(entry, now):
    if not entry or entry.get('ok'):
        return False
    raw = entry.get('fetched_at')
    if not raw:
        return True
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (now - when).total_seconds() < FAIL_TTL_HOURS * 3600


def _apply_hit(item, hit, now):
    if not hit or not hit.get('ok'):
        return False
    if item.get('source_id') == geekpark.SOURCE_ID:
        if hit.get('url') != item.get('url') or not geekpark.valid_fulltext(hit, now):
            return False
        body = hit['body']
        item.pop('summary_only', None)
        item['author'] = hit['author']
        item[geekpark.EVIDENCE_FIELD] = hit[geekpark.EVIDENCE_FIELD]
    else:
        body = (hit.get('body') or '').strip()
        summary = (item.get('summary') or '').strip()
        if len(body) < MIN_BODY_CHARS or len(body) < len(summary) + MIN_GAIN_CHARS:
            return False
    item['body'] = body
    if hit.get('blocks'):
        item['blocks'] = hit['blocks']
        if not item.get('image') and not item.get('image_local'):   # TG 已缓存的本地预览图优先
            img = next((b for b in hit['blocks'] if b.get('type') == 'img' and b.get('src')), None)
            if img:
                image = {'url': img['src']}
                for dim in ('width', 'height'):
                    if isinstance(img.get(dim), int) and img[dim] > 0:
                        image[dim] = img[dim]
                item['image'] = image
    return True


def apply_extraction(items, cache_dir, *, fetch=False, http_get=None, geekpark_http_get=None,
                     now=None, limit=MAX_FETCH_PER_RUN):
    """给需要全文的条目补 body/blocks。返回统计。"""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cache = ExtractCache(Path(cache_dir) / 'pages.json')
    report = {'considered': 0, 'from_cache': 0, 'fetched': 0, 'applied': 0, 'failed': 0, 'skipped': 0}
    iso = now.isoformat()
    existing, geekpark_items = [], []
    for item in items:
        (geekpark_items if item.get('source_id') == geekpark.SOURCE_ID else existing).append(item)
    # GeekPark must not move existing sources down or consume their fetch slots.
    fetched = {False: 0, True: 0}
    for item in chain(existing, geekpark_items):
        # extract_url 只给抽取用（TG 消息里的 Telegraph 链接），不写进成品；条目链接仍是原消息
        url = item.pop('extract_url', None) or item.get('url')
        is_geekpark = item.get('source_id') == geekpark.SOURCE_ID
        if not should_extract(item, url) or (is_geekpark and geekpark.article_url(url) != url):
            continue
        report['considered'] += 1
        key = f'geekpark-verified/3:{url}' if is_geekpark else url
        hit = cache.get(key)
        if _apply_hit(item, hit, now):
            report['from_cache'] += 1
            report['applied'] += 1
            continue
        if hit and (_fresh_fail(hit, now) or (hit.get('ok') and not is_geekpark)):
            if not hit.get('ok'):
                report['failed'] += 1
            continue
        get = (geekpark_http_get or http_get) if is_geekpark else http_get
        budget = geekpark.MAX_ARTICLES_PER_RUN if is_geekpark else limit
        if not fetch or get is None or fetched[is_geekpark] >= budget:
            report['skipped'] += 1
            continue
        try:
            raw = get(url, now)
            html = raw.decode('utf-8', 'replace') if isinstance(raw, (bytes, bytearray)) else str(raw or '')
            got = geekpark.extract_article(html, url, now) if is_geekpark else extract_html(html, url)
        except Exception as ex:
            got, err = None, type(ex).__name__ + (f': {ex}' if str(ex) else '')
            if len(err) > 200:
                err = err[:200]
        else:
            err = 'too_short' if not got else None
        fetched[is_geekpark] += 1
        report['fetched'] += 1
        if got:
            cache.put(key, {'url': url, 'ok': True, **got, 'fetched_at': iso})
            if _apply_hit(item, cache.get(key), now):
                report['applied'] += 1
            else:
                report['failed'] += 1
        else:
            cache.put(key, {'url': url, 'ok': False, 'error': err or 'extract_failed', 'fetched_at': iso})
            report['failed'] += 1
    save_cache(cache.save)
    return report
