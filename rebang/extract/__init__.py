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
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString

from rebang.bloggers.common import blocks_text, html_blocks
from rebang.cache import save_cache
from rebang.chinese_news import is_web_news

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


def should_extract(item, url=None, *, verify_page=False):
    """只处理公开文章页。已有长正文或公众号/博客 blocks 的不再抓。url：实际要抓的页（TG 条目给 Telegraph 链接）。"""
    if not is_public_article_url(url or item.get('url')):
        return False
    if item.get('kind') == 'post' and item.get('blocks'):
        return False
    if item.get('source_id') == 'github-trending':
        return False
    body = (item.get('body') or '').strip()
    if not verify_page and len(body) >= HAVE_BODY_CHARS:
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


# Explicit continuation/access language, not generic newsletter signup text.
_PAID_CONTINUATION = re.compile(
    r'\bsubscribe to (?:continue reading\b|unlock\b|read(?:[.!]|$| (?:the (?:full|rest)|more)\b)|'
    r'get access to (?:the (?:full|rest)|this (?:post|article))\b)|'
    r'(?:keep|continue) reading (?:with|by) (?:a |your )?subscription|'
    r'(?:this|the full|the rest of this) (?:post|article|content) is (?:only )?for (?:paid|premium) (?:members|subscribers)|'
    r'\balready a (?:paid|premium) subscriber\s*\?|'
    r'(?:仅供|仅限)(?:付费|已付费)(?:会员|订阅者)|付费(?:订阅|后)(?:即可|以)?(?:继续)?阅读|订阅后(?:继续)?阅读',
    re.I,
)
_PAYWALL_DOM_SEL = '.paywall, .paywall-title, .paywall-jump, [data-testid="paywall"], [data-component-name="Paywall"]'
_SUBSTACK_POST_AUDIENCE = re.compile(
    r'\\?"post\\?"\s*:\s*\{[^{}]{0,500}?\\?"audience\\?"\s*:\s*\\?"([^"\\]+)\\?"'
)
_AUDIENCE_ONLY_PAID = re.compile(r'\\?"audience\\?"\s*:\s*\\?"(?:only_paid|founding)\\?"')


def _looks_like_gate(soup, text):
    title = (soup.title.get_text(' ', strip=True) if soup.title else '')[:200]
    head = f'{title}\n{text[:400]}'
    return bool(re.search(
        r'(sign[\s-]?in|log[\s-]?in|subscribe to (continue|read)|create an account|'
        r'paywall|登录|注册后|订阅后阅读|开通会员)',
        head, re.I))


class _PaidPreview(Exception):
    pass


def _has_paid_cue(text):
    return bool(_PAID_CONTINUATION.search(WS.sub(' ', text or '')))


def _has_paid_audience(soup):
    for tag in soup.find_all('script'):
        text = tag.string or tag.get_text() or ''
        if 'audience' not in text:
            continue
        post_match = _SUBSTACK_POST_AUDIENCE.search(text)
        if post_match:
            if post_match.group(1) in ('only_paid', 'founding'):
                return True
            continue
        if _AUDIENCE_ONLY_PAID.search(text):
            return True
    return False


def extract_html(html, url=''):
    """HTML → {body, blocks} 或 None。"""
    try:
        return _extract_html(html, url)
    except _PaidPreview:
        return None


def _extract_html(html, url):
    if not html or not str(html).strip():
        return None
    soup = BeautifulSoup(html, 'lxml')
    telegraph = is_telegraph_url(url)
    if not telegraph and _has_paid_audience(soup):
        raise _PaidPreview
    for tag in soup.find_all(['script', 'style', 'noscript']):
        tag.decompose()
    root = (soup.select_one('article.tl_article_content, article#_tl_editor') if telegraph else None) or _best_root(soup)
    if root is None:
        return None
    if not telegraph:
        # Publishers can render the paywall below <article>, not inside it.
        # Inspect the full article/main scope while excluding page chrome and quotations.
        scope = root.find_parent(['main', 'article']) or root.find_parent(attrs={'role': 'main'}) or soup.body or soup
        probe = BeautifulSoup(str(scope), 'lxml')
        for tag in probe.select('nav, footer, [role="navigation"], [role="contentinfo"], blockquote, q'):
            tag.decompose()
        if probe.select(_PAYWALL_DOM_SEL) or _has_paid_cue(probe.get_text(' ', strip=True)):
            raise _PaidPreview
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


def _apply_hit(item, hit):
    if not hit or not hit.get('ok'):
        return False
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


def apply_extraction(items, cache_dir, *, fetch=False, http_get=None, now=None, limit=MAX_FETCH_PER_RUN,
                     require_full_sources=()):
    """给需要全文的条目补 body/blocks。返回统计。"""
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cache = ExtractCache(Path(cache_dir) / 'pages.json')
    report = {'considered': 0, 'from_cache': 0, 'fetched': 0, 'applied': 0, 'failed': 0, 'skipped': 0}
    iso = now.isoformat()
    for item in items:
        # extract_url 只给抽取用（TG 消息里的 Telegraph 链接），不写进成品；条目链接仍是原消息
        url = item.pop('extract_url', None) or item.get('url')
        web = is_web_news(item)
        verify_page = web and item.get('source_id') in require_full_sources
        if verify_page:
            item['web_body_source'] = 'unverified_article'
        if web and any(_has_paid_cue(item.get(field)) for field in ('title', 'summary', 'body')):
            item['web_body_source'] = 'paid_preview'
            continue
        hit = cache.get(url) if url else None
        if web and hit and hit.get('ok') and not hit.get('paid_checked') and _has_paid_cue(hit.get('body')):
            hit = {'url': url, 'ok': False, 'error': 'paid_preview', 'fetched_at': iso}
            cache.put(url, hit)
        known_paid = bool(hit and hit.get('error') == 'paid_preview')
        if web and known_paid:
            item['web_body_source'] = 'paid_preview'
        if not should_extract(item, url, verify_page=verify_page):
            continue
        report['considered'] += 1
        if hit and ((hit.get('ok') and (not verify_page or hit.get('paid_checked'))) or _fresh_fail(hit, now)):
            if _apply_hit(item, hit):
                if verify_page:
                    item['web_body_source'] = 'article'
                report['from_cache'] += 1
                report['applied'] += 1
            elif not hit.get('ok'):
                report['failed'] += 1
            continue
        if not fetch or http_get is None or report['fetched'] >= limit:
            report['skipped'] += 1
            continue
        try:
            raw = http_get(url, now)
            html = raw.decode('utf-8', 'replace') if isinstance(raw, (bytes, bytearray)) else str(raw or '')
            got = _extract_html(html, url)
        except _PaidPreview:
            got, err = None, 'paid_preview'
        except Exception as ex:
            got, err = None, type(ex).__name__ + (f': {ex}' if str(ex) else '')
            if len(err) > 200:
                err = err[:200]
        else:
            err = 'too_short' if not got else None
        report['fetched'] += 1
        if got:
            result = {'url': url, 'ok': True, 'body': got['body'], 'blocks': got['blocks'], 'fetched_at': iso,
                      'paid_checked': web and not is_telegraph_url(url)}
            if (not verify_page or result['paid_checked']) and _apply_hit(item, result):
                if verify_page:
                    item['web_body_source'] = 'article'
                elif web and known_paid:
                    item.pop('web_body_source', None)
                report['applied'] += 1
            else:
                if known_paid:
                    result = {'url': url, 'ok': False, 'error': 'paid_preview', 'fetched_at': iso}
                report['failed'] += 1
            cache.put(url, result)
        else:
            if web and (known_paid or err == 'paid_preview'):
                item['web_body_source'] = err = 'paid_preview'
            cache.put(url, {'url': url, 'ok': False, 'error': err or 'extract_failed', 'fetched_at': iso})
            report['failed'] += 1
    save_cache(cache.save)
    return report
