"""公开网页正文抽取（readability 风格）。只抓公开页，不登录、不读 cookie。

成功则把 body / blocks 写回条目（图片按原文顺序留在 blocks 里）；失败或正文没有明显长于现有摘要，
就保持原来的摘要，不编内容。结果按 URL 缓存，刷新时只抓尚未缓存的新条目，并限制单轮抓取次数。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment

from rebang.bloggers.common import blocks_text, html_blocks, unwrap_image_url
from rebang.cache import save_cache
from rebang.chinese_news import is_web_news, strip_liberty_citation
from rebang.contract.finance_table import SOURCE as FINANCE_TABLE_SOURCE, without_invalid_table_metadata
from rebang.contract.schema import _is_url
from rebang.extract.cleaners import (
    ANDROID_AUTHORITY_HOSTS as _ANDROID_AUTHORITY_HOSTS,
    BBC_HOSTS as _BBC_HOSTS,
    DW_HOSTS as _DW_HOSTS,
    NOISE_DATA_COMPONENTS as _NOISE_DATA_COMPONENTS,
    NOISE_DATA_TESTIDS as _NOISE_DATA_TESTIDS,
    NPR_HOSTS as _NPR_HOSTS,
    OPENAI_DEV_HOSTS as _OPENAI_DEV_HOSTS,
    drop_site_noise as _drop_site_noise,
)
from rebang.extract.finance_table import parse_finance_table
from shiguang.ingest.web import strip_wordpress_rss_footer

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
MIN_PROSE_CHARS = 250
MIN_GAIN_CHARS = 200
CJK_THRESHOLD_CHARS = 80
CJK_MIN_BODY_CHARS = 180
CJK_MIN_PROSE_CHARS = 120
CJK_MIN_GAIN_CHARS = 100
MAX_FETCH_PER_RUN = 40
FAIL_TTL_HOURS = 24
TRANSIENT_FAIL_TTL_HOURS = 2
TRANSIENT_RETRY_BACKOFF_SECONDS = 0.5
DW_EXTRACT_VERSION = 2
NPR_EXTRACT_VERSION = 2
BBC_ZH_EXTRACT_VERSION = 2
ANDROID_AUTHORITY_EXTRACT_VERSION = 2
OPENAI_DEV_EXTRACT_VERSION = 2

_BBC_TINY_THUMB_RE = re.compile(
    r'^/(?:ace/(?:standard|branded_news|ws)|news(?:/branded_news)?)/240/',
    re.I,
)

_CJK_RE = re.compile(r'[\u3400-\u9fff]')
_TRANSIENT_ERROR_CODES = frozenset({'network', 'timeout'})
_TRANSIENT_ERROR_STRINGS = frozenset({
    'network', 'timeout', 'FetchFailure: network', 'FetchFailure: timeout',
})
_TRANSIENT_ERROR_PREFIXES = ('TimeoutError', 'ConnectionError', 'URLError')


def _is_cjk_body(text):
    return isinstance(text, str) and len(_CJK_RE.findall(text)) >= CJK_THRESHOLD_CHARS


def _body_thresholds(text):
    if _is_cjk_body(text):
        return CJK_MIN_BODY_CHARS, CJK_MIN_PROSE_CHARS, CJK_MIN_GAIN_CHARS
    return MIN_BODY_CHARS, MIN_PROSE_CHARS, MIN_GAIN_CHARS


def _is_transient_extract_error(ex):
    code = getattr(ex, 'code', None)
    if isinstance(code, str):
        return code in _TRANSIENT_ERROR_CODES
    return isinstance(ex, (TimeoutError, ConnectionError))


def _is_transient_cached_error(entry):
    if not isinstance(entry, dict):
        return False
    if entry.get('transient') is True:
        return True
    err = str(entry.get('error') or '').strip()
    return err in _TRANSIENT_ERROR_STRINGS or err.startswith(_TRANSIENT_ERROR_PREFIXES)


def _host_extract_version(url):
    parts = urlsplit(url or '')
    host = (parts.hostname or '').lower()
    path = (parts.path or '').lower()
    if host in _DW_HOSTS:
        return DW_EXTRACT_VERSION
    if host in _NPR_HOSTS:
        return NPR_EXTRACT_VERSION
    if host in _BBC_HOSTS and '/zhongwen/' in path:
        return BBC_ZH_EXTRACT_VERSION
    if host in _ANDROID_AUTHORITY_HOSTS:
        return ANDROID_AUTHORITY_EXTRACT_VERSION
    if host in _OPENAI_DEV_HOSTS:
        return OPENAI_DEV_EXTRACT_VERSION
    return 0


def _needs_host_refresh(url, hit):
    req_ver = _host_extract_version(url)
    if not req_ver or not isinstance(hit, dict) or not hit.get('ok'):
        return False
    try:
        cached_ver = int(hit.get('extract_version') or 0)
    except (TypeError, ValueError):
        cached_ver = 0
    return cached_ver < req_ver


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
        if not (is_web_news(item) and not item.get('blocks') and item.get('web_body_source') != 'summary_only'):
            return False
    return True


def _is_non_content_image_url(url):
    """Return True for author Gravatar avatars and site favicons that never belong in article prose or covers."""
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    host = (parts.hostname or '').lower()
    path = (parts.path or '').lower()
    if (host == 'gravatar.com' or host.endswith('.gravatar.com')) and path.startswith('/avatar/'):
        return True
    if path.endswith('.ico'):
        return True
    return False


def _is_bbc_tiny_thumb_url(url):
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    host = (parts.hostname or '').lower()
    return host in ('ichef.bbci.co.uk', 'ichef.bbc.co.uk') and bool(_BBC_TINY_THUMB_RE.match(parts.path or ''))


def _is_bbc_highres_url(url):
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    host = (parts.hostname or '').lower()
    return host in ('ichef.bbci.co.uk', 'ichef.bbc.co.uk') and not _BBC_TINY_THUMB_RE.match(parts.path or '')


def _is_cover_candidate_block(block):
    if not isinstance(block, dict) or block.get('type') != 'img':
        return False
    src = block.get('src') or ''
    if not _is_url(src, allow_empty=False) or _is_non_content_image_url(src):
        return False
    try:
        if urlsplit(src).path.lower().endswith('.svg'):
            return False
    except ValueError:
        return False
    return True


def _leading_block_image(blocks, predicate):
    """Find the first matching img block before any substantive prose block (allowing leading title heading)."""
    for block in blocks or ():
        if not isinstance(block, dict):
            continue
        btype = block.get('type')
        if btype == 'img':
            if predicate(block):
                return block
            continue
        if btype == 'h':
            continue
        if btype in ('p', 'quote', 'ul', 'ol', 'pre'):
            text = block.get('text') or ' '.join(block.get('items') or ())
            if len(text.strip()) >= 20:
                break
    return None


def _drop_noise(soup, *, finance_tables=False):
    for tag in soup.find_all(['script', 'style', 'noscript', 'iframe', 'svg', 'form', 'button',
                              'input', 'textarea', 'select', 'nav', 'footer', 'aside', 'header']):
        tag.decompose()
    for c in soup.find_all(string=lambda n: isinstance(n, Comment)):
        c.extract()
    for tag in list(soup.find_all(True)):
        if getattr(tag, 'decomposed', False) or tag.attrs is None:
            continue
        if finance_tables and (tag.name in ('table', 'figcaption') or tag.find_parent('table')):
            continue
        if tag.name in ('html', 'body'):
            continue
        md_export = tag.get('data-markdown-export')
        if isinstance(md_export, str) and md_export.strip().lower() == 'ignore':
            tag.decompose()
            continue
        if tag.name == 'img':
            raw_src = (tag.get('src') or tag.get('data-src') or '').strip()
            if _is_non_content_image_url(raw_src):
                parent = tag.parent
                tag.decompose()
                if parent is not None and parent.name == 'picture' and not parent.find('img'):
                    parent.decompose()
                continue
        # W3-4: exact-equality match only on data-component / data-testid (never substring regex
        # like NAVY, which could drop legitimate prose containers such as text-block / image-block).
        data_component = tag.get('data-component')
        if isinstance(data_component, str) and data_component.strip().lower() in _NOISE_DATA_COMPONENTS:
            tag.decompose()
            continue
        data_testid = tag.get('data-testid')
        if isinstance(data_testid, str) and data_testid.strip().lower() in _NOISE_DATA_TESTIDS:
            tag.decompose()
            continue
        classes = ' '.join(tag.get('class') or [])
        tid = tag.get('id') or ''
        role = tag.get('role') or ''
        if NAVY.search(f'{classes} {tid} {role}'):
            tag.decompose()


# Site-specific widget cleaning for CNA and other item:840 W3b news publishers lives in
# rebang/extract/cleaners.py (HTML DOM layer only; never rewrites cached blocks).


def _drop_chattymoney_widgets(main):
    for related in main.select(':scope > .entry-content.wp-block-post-content > h2.wp-block-heading + ul.cm-related'):
        heading = related.find_previous_sibling()
        marker = next((node for node in heading.previous_siblings if str(node).strip()), None)
        if isinstance(marker, Comment) and marker.strip() == 'cm-related:start':
            heading.decompose()
            related.decompose()
    for title in main.select(':scope > h1.wp-block-post-title'):
        title.decompose()
    # Drop the promotional profile only when the same author has a byline.
    byline = main.select_one(':scope > .cm-meta > span:not(.cm-mini)')
    profile = main.select_one(':scope > .cm-authorbox')
    name = profile.select_one(':scope > div > b') if profile else None
    if byline and name and byline.get_text(strip=True) == name.get_text(strip=True):
        profile.decompose()


# IEEE Spectrum (RebelMouse) splits many posts across multiple <article> blocks where
# article[0] only contains the headline/subheadline/read-time/author-bio/hero-caption chrome
# and article[1] carries the actual story inside .body-description.
_IEEE_SPECTRUM_HOSTS = frozenset({'spectrum.ieee.org', 'www.spectrum.ieee.org'})
_IEEE_SPECTRUM_WIDGETS = (
    '.around-the-web',
    '.ieee-inbody-related',
    '.post-pager',
    '.js-listicle-pager',
    '.all-related-sections',
    '.widget__headline',
    '.widget__subheadline',
    '.social-author',
    '.social-date',
    '.time-to-read',
    '.like-button',
    '.snark-line',
    '.minibios-group',
    '.photo-caption',
    '.photo-credit',
    '.tags',
    '.widget__shares',
    '.share-panel',
    '[class*="rblad-"]',
)
_META_CHROME_RE = re.compile(
    r'\b(?:subheadline|subtitle|standfirst|dek|byline|author[-_]?bio|minibios?|'
    r'snark[-_]?line|time[-_]?to[-_]?read|read(?:ing)?[-_]?time|'
    r'photo[-_]?caption|image[-_]?caption|media[-_]?caption|'
    r'photo[-_]?credit|image[-_]?credit|media[-_]?photo[-_]?credit)\b',
    re.I,
)
_READ_TIME_RE = re.compile(r'^(?:\d+\s*(?:min(?:ute)?s?\s*read|分钟阅读))$', re.I)


def _prepare_ieee_spectrum(work, url=''):
    for widget in work.select(', '.join(_IEEE_SPECTRUM_WIDGETS)):
        if not getattr(widget, 'decomposed', False):
            widget.decompose()
    for img in work.find_all('img'):
        if getattr(img, 'decomposed', False):
            continue
        runner_src = (img.get('data-runner-src') or '').strip()
        resolved = urljoin(url, runner_src) if runner_src else ''
        if urlsplit(resolved).scheme in ('http', 'https'):
            data_src = (img.get('data-src') or '').strip()
            src = (img.get('src') or '').strip()
            if urlsplit(data_src).scheme not in ('http', 'https') and urlsplit(src).scheme not in ('http', 'https'):
                img['data-src'] = resolved


def _drop_publisher_widgets(work, url, *, title=''):
    if _drop_site_noise(work, url, title=title):
        return
    host = (urlsplit(url).hostname or '').lower()
    if host in ('chattymoney.com', 'www.chattymoney.com'):
        main = work.select_one('body > main.cm-single:has(> .entry-content.wp-block-post-content)')
        if main:
            _drop_chattymoney_widgets(main)
    elif host in _IEEE_SPECTRUM_HOSTS:
        _prepare_ieee_spectrum(work, url)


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


def _in_chrome_landmark(node):
    return any(anc.name in ('nav', 'footer', 'aside', 'header') for anc in node.parents)


def _ieee_spectrum_root(soup):
    candidates = [
        node for node in soup.select('article .body-description, .body-description')
        if _text_len(node) >= 200 and _link_density(node) < 0.5 and not _in_chrome_landmark(node)
    ]
    if candidates:
        return max(candidates, key=_score)
    # RebelMouse article shell with no usable .body-description (e.g. header/bio/caption only).
    if soup.select_one('article.image-article, .widget__headline, .widget__body, .body-description'):
        return None
    return _best_root(soup)


def _android_authority_root(soup):
    candidates = [
        node for node in soup.select('[data-content-wrapper="true"]')
        if _text_len(node) >= 200 and _link_density(node) < 0.5 and not _in_chrome_landmark(node)
    ]
    if candidates:
        return max(candidates, key=_score)
    return _best_root(soup)


def _best_root(soup):
    for sel in CANDIDATE_SEL:
        candidates = [
            node for node in soup.select(sel)
            if _text_len(node) >= 200 and _link_density(node) < 0.5 and not _in_chrome_landmark(node)
        ]
        if candidates:
            return max(candidates, key=_score)
    body = soup.body or soup
    best, best_score = None, 0
    for node in body.find_all(['div', 'section', 'article']):
        if _in_chrome_landmark(node):
            continue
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

_BIBTEX_TYPES = frozenset({
    'article', 'book', 'booklet', 'conference', 'inbook', 'incollection',
    'inproceedings', 'manual', 'mastersthesis', 'misc', 'phdthesis',
    'proceedings', 'techreport', 'unpublished', 'online',
})
_BIBTEX_FIELDS = frozenset({
    'author', 'title', 'journal', 'journaltitle', 'year', 'month', 'date',
    'publisher', 'url', 'urldate', 'volume', 'number', 'pages', 'doi',
    'booktitle', 'institution', 'organization', 'school', 'howpublished',
    'note', 'editor', 'series', 'edition', 'address', 'issn', 'isbn', 'type',
})
_BIBTEX_START = re.compile(r'(?:^|\n)[ \t]*@([A-Za-z]+)\s*\{')
_BIBTEX_KEY_RE = re.compile(r'\s*([^,\s{}]+)\s*,')
_BIBTEX_FIELD_RE = re.compile(r'\s*([A-Za-z][A-Za-z0-9_-]*)\s*=\s*(\S[\s\S]*)\Z')
_BIBTEX_CITE_HEADING = re.compile(
    r'^(?:how to cite(?: this (?:post|article|paper))?|cite this (?:post|article|paper)|'
    r'bibtex(?:\s+citation)?|citation)\s*:?\s*$',
    re.I,
)
_BIBTEX_COPY_TAIL = re.compile(r'^(?:copy(?:\s+(?:bibtex|citation))?|download\s+bibtex)\s*$', re.I)
_TRAILING_DISCLAIMER = re.compile(
    r'\b(?:disclaimer|views expressed|do not necessarily reflect|federal reserve|related reading)\b',
    re.I,
)


def _is_valid_bibtex_value(val):
    """Linear-time O(n) BibTeX field value validator (atoms joined by '#'), preventing regex backtracking."""
    n = len(val)
    i = 0
    while True:
        while i < n and val[i].isspace():
            i += 1
        if i >= n:
            return False
        ch = val[i]
        if ch == '{':
            depth = 1
            i += 1
            escaped = False
            while i < n and depth > 0:
                c = val[i]
                if escaped:
                    escaped = False
                elif c == '\\':
                    escaped = True
                elif c == '{':
                    depth += 1
                elif c == '}':
                    depth -= 1
                i += 1
            if depth != 0 or escaped:
                return False
        elif ch == '"':
            i += 1
            escaped = False
            closed = False
            while i < n:
                c = val[i]
                if escaped:
                    escaped = False
                elif c == '\\':
                    escaped = True
                elif c == '"':
                    closed = True
                    i += 1
                    break
                i += 1
            if not closed:
                return False
        elif ch.isascii() and ch.isdigit():
            while i < n and val[i].isascii() and val[i].isdigit():
                i += 1
        elif ch.isascii() and ch.isalpha():
            i += 1
            while i < n and val[i].isascii() and (val[i].isalnum() or val[i] in '_-'):
                i += 1
        else:
            return False
        while i < n and val[i].isspace():
            i += 1
        if i == n:
            return True
        if val[i] != '#':
            return False
        i += 1


def _split_bibtex_fields(body):
    parts, start, depth, in_quote, escaped = [], 0, 0, False, False
    for i, ch in enumerate(body):
        if escaped:
            escaped = False
            continue
        if ch == '\\':
            escaped = True
            continue
        if depth == 0 and ch == '"':
            in_quote = not in_quote
            continue
        if not in_quote:
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth < 0:
                    return None
            elif ch == ',' and depth == 0:
                parts.append(body[start:i])
                start = i + 1
    if depth != 0 or in_quote:
        return None
    parts.append(body[start:])
    return parts


def _parse_bibtex_entry(text, brace_pos):
    """Return exclusive end index of a balanced, valid BibTeX entry starting at brace_pos, else None."""
    depth, in_quote, escaped, end = 0, False, False, None
    for i in range(brace_pos, len(text)):
        ch = text[i]
        if escaped:
            escaped = False
            continue
        if ch == '\\':
            escaped = True
            continue
        if depth == 1 and ch == '"':
            in_quote = not in_quote
            continue
        if not in_quote:
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
    if end is None:
        return None
    inner = text[brace_pos + 1:end - 1]
    key_match = _BIBTEX_KEY_RE.match(inner)
    if not key_match:
        return None
    segments = _split_bibtex_fields(inner[key_match.end():])
    if segments is None:
        return None
    fields = set()
    for seg in segments:
        if not seg.strip():
            continue
        fm = _BIBTEX_FIELD_RE.match(seg)
        if not fm:
            return None
        name, val = fm.group(1).lower(), fm.group(2).strip()
        if not _is_valid_bibtex_value(val):
            return None
        fields.add(name)
    return end if len(fields & _BIBTEX_FIELDS) >= 2 else None


def _strip_trivial_copy_lines(text):
    lines = [line for line in (text or '').splitlines() if line.strip() and not _BIBTEX_COPY_TAIL.match(line.strip())]
    return '\n'.join(lines).strip()


def _is_tail_bibtex(trailing_text, *, preceded_by_cite_heading=False):
    tail = _strip_trivial_copy_lines(trailing_text)
    if not tail:
        return True
    if len(tail) <= 1000 and (preceded_by_cite_heading or _TRAILING_DISCLAIMER.search(tail)):
        return True
    return False


def _strip_preceding_cite_line(prefix):
    lines = prefix.rstrip().splitlines()
    while lines and _BIBTEX_CITE_HEADING.match(lines[-1].strip()):
        lines.pop()
    return '\n'.join(lines).rstrip()


def strip_trailing_bibtex(text):
    """Strip a trailing academic BibTeX citation block (with nested braces) while preserving normal code."""
    if not isinstance(text, str) or '@' not in text:
        return text
    matches = list(_BIBTEX_START.finditer(text))
    for match in reversed(matches):
        if match.group(1).lower() not in _BIBTEX_TYPES:
            continue
        brace_pos = match.end() - 1
        end = _parse_bibtex_entry(text, brace_pos)
        if end is None:
            continue
        entry_start = match.start() + (1 if text[match.start():match.start() + 1] == '\n' else 0)
        prefix = text[:entry_start]
        suffix = text[end:]
        prev_lines = [line.strip() for line in prefix.splitlines() if line.strip()]
        preceded = any(_BIBTEX_CITE_HEADING.match(line) for line in prev_lines[-2:])
        if not _is_tail_bibtex(suffix, preceded_by_cite_heading=preceded):
            continue
        cleaned_prefix = _strip_preceding_cite_line(prefix)
        cleaned_suffix = _strip_trivial_copy_lines(suffix)
        if cleaned_prefix and cleaned_suffix:
            return f'{cleaned_prefix}\n\n{cleaned_suffix}'
        return cleaned_prefix or cleaned_suffix
    return text


def _clean_extracted_blocks(blocks):
    """Remove trailing WordPress RSS footers and academic BibTeX citation blocks. Returns (blocks, changed)."""
    if not blocks:
        return blocks, False
    out = [dict(b) for b in blocks]
    changed = False

    # 1) Strip trailing WordPress RSS boilerplate from the final paragraph block if present.
    for idx in range(len(out) - 1, -1, -1):
        if out[idx].get('type') == 'hr':
            continue
        if out[idx].get('type') == 'p' and isinstance(out[idx].get('text'), str):
            cleaned = strip_wordpress_rss_footer(out[idx]['text'])
            if cleaned != out[idx]['text']:
                changed = True
                if cleaned:
                    out[idx]['text'] = cleaned
                else:
                    out.pop(idx)
        break

    # 2) Strip trailing academic BibTeX block(s) — single block or split across consecutive text blocks.
    text_types = ('p', 'pre', 'quote')
    for start in range(len(out) - 1, -1, -1):
        block = out[start]
        if 'table' in block or block.get('type') not in text_types:
            continue
        raw_text = block.get('text') or ''
        if '@' not in raw_text:
            continue
        found = None
        for match in reversed(list(_BIBTEX_START.finditer(raw_text))):
            if match.group(1).lower() not in _BIBTEX_TYPES:
                continue
            entry_start = match.start() + (1 if raw_text[match.start():match.start() + 1] == '\n' else 0)
            brace_pos = match.end() - 1
            end = _parse_bibtex_entry(raw_text, brace_pos)
            if end is not None:
                found = (start, start, entry_start, end, raw_text[:entry_start], raw_text[end:])
                break
            # Check if the BibTeX entry spans consecutive text blocks (e.g., line-per-<p>).
            joined = raw_text
            for stop in range(start + 1, min(len(out), start + 25)):
                if 'table' in out[stop] or out[stop].get('type') not in text_types:
                    break
                part = out[stop].get('text') or ''
                joined = joined + '\n' + part
                end = _parse_bibtex_entry(joined, brace_pos)
                if end is not None:
                    found = (start, stop, entry_start, end, raw_text[:entry_start], joined[end:])
                    break
            if found is not None:
                break
        if found is None:
            continue
        b_start, b_stop, _e_start, _e_end, prefix_in_block, suffix_in_block = found
        trailing_blocks_text = blocks_text(out[b_stop + 1:])
        trailing_combined = '\n'.join(part for part in (suffix_in_block.strip(), trailing_blocks_text.strip()) if part)
        prev_in_block = [line.strip() for line in prefix_in_block.splitlines() if line.strip()]
        preceded = bool(prev_in_block and _BIBTEX_CITE_HEADING.match(prev_in_block[-1]))
        if not preceded and not prev_in_block:
            for prev_idx in range(b_start - 1, max(-1, b_start - 3), -1):
                prev_b = out[prev_idx]
                if prev_b.get('type') in ('p', 'h') and _BIBTEX_CITE_HEADING.match((prev_b.get('text') or '').strip()):
                    preceded = True
                    break
        if not _is_tail_bibtex(trailing_combined, preceded_by_cite_heading=preceded):
            continue
        # Apply removal: keep non-empty prefix/suffix around the BibTeX span.
        replacement = []
        cleaned_prefix = _strip_preceding_cite_line(prefix_in_block)
        if cleaned_prefix:
            replacement.append({**out[b_start], 'text': cleaned_prefix})
        cleaned_suffix = _strip_trivial_copy_lines(suffix_in_block)
        if cleaned_suffix:
            replacement.append({**out[b_stop], 'text': cleaned_suffix})
        head = out[:b_start]
        tail = out[b_stop + 1:]
        # Remove immediately orphaned bare citation heading (e.g., "How to cite this post:" or "BibTeX:").
        if not cleaned_prefix:
            while head and head[-1].get('type') in ('p', 'h') and _BIBTEX_CITE_HEADING.match((head[-1].get('text') or '').strip()):
                head.pop()
        # Remove trivial "Copy BibTeX" button block immediately after the BibTeX entry.
        while tail and tail[0].get('type') == 'p' and _BIBTEX_COPY_TAIL.match((tail[0].get('text') or '').strip()):
            tail.pop(0)
        # Drop trailing horizontal rules left stranded at the very end.
        merged = head + replacement + tail
        while merged and merged[-1].get('type') == 'hr':
            merged.pop()
        out = merged
        changed = True
        break

    return out, changed


def clean_extracted_text(text):
    """Strip trailing WordPress RSS boilerplate and academic BibTeX citation blocks from plain text."""
    if not isinstance(text, str) or not text:
        return '' if text is None else text
    cleaned = strip_wordpress_rss_footer(text)
    cleaned = strip_trailing_bibtex(cleaned)
    return cleaned.strip()


_GATE_TITLE_RE = re.compile(
    r'^\s*(?:\bsign[\s-]?in\b|\blog[\s-]?in\b)(?:\s*[-|–—:]|\s*$)|'
    r'^\s*(?:用户|账号)?登录(?:\s*[-|–—:]|\s*$)',
    re.I,
)
_GATE_PHRASE_RE = re.compile(
    r'(?:'
    r'\b(?:sign[\s-]?in|log[\s-]?in)(?:\s+or\s+(?:register|sign[\s-]?up|create\s+an?\s+(?:free\s+)?account)|\s+to\s+your\s+account)?\s+to\s+(?:continue|read|view|access|unlock)\b|'
    r'\bcreate\s+an?\s+(?:free\s+)?account[^\n.!?]{0,30}\bto\s+(?:continue|read|view|access|unlock)\b|'
    r'\bsubscribe\s+to\s+(?:continue|read|unlock)\b|'
    r'\bpaywall\b|'
    r'(?:请)?(?:先)?登录(?:账号|账户)?(?:后|再|以)?(?:即可|可|方可|才能)?(?:查看|阅读|浏览|解锁)(?:全文|更多|完整|剩余|本[文篇]|此[文篇])|'
    r'登录(?:后|以|再)(?:即可|可|方可|才能)?(?:阅读|查看|继续|解锁)|'
    r'登录(?:即可|才能|方可|以).{0,4}继续|'
    r'(?:请)?(?:先)?注册(?:后|再|以)?(?:即可|可|方可|才能)?(?:阅读|查看|浏览|继续|解锁)|'
    r'订阅后(?:即可|可|继续)?阅读|'
    r'开通会员'
    r')',
    re.I,
)


def _looks_like_gate(soup, text):
    title = (soup.title.get_text(' ', strip=True) if soup.title else '')[:200]
    if _GATE_TITLE_RE.search(title):
        return True
    head = f'{title}\n{text[:400]}'
    return bool(_GATE_PHRASE_RE.search(head))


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


def _is_meta_chrome_tag(tag):
    if tag.name in ('h1', 'figcaption'):
        return True
    attrs = ' '.join((tag.get('class') or []) + [tag.get('id') or ''])
    return bool(attrs and _META_CHROME_RE.search(attrs))


def _prose_text_len(node):
    parts = []

    def walk(el):
        for child in el.children:
            if isinstance(child, Comment):
                continue
            name = getattr(child, 'name', None)
            if name is None:
                text = WS.sub(' ', str(child)).strip()
                if text and not _READ_TIME_RE.match(text):
                    parts.append(text)
            elif not _is_meta_chrome_tag(child):
                walk(child)

    walk(node)
    return len(' '.join(parts))


def _looks_like_read_time_pseudo_blocks(blocks, *, min_prose=MIN_PROSE_CHARS):
    """Detect header/read-time/bio/hero-caption-only blocks even without DOM class cues."""
    if not blocks or not any(b.get('type') == 'p' and _READ_TIME_RE.match((b.get('text') or '').strip()) for b in blocks):
        return False
    prose_chars = 0
    hero_img_seen = False
    hero_caption_skipped = False
    for b in blocks:
        btype = b.get('type')
        if btype == 'img':
            hero_img_seen = True
            continue
        if btype == 'h':
            continue
        if btype in ('ul', 'ol'):
            prose_chars += sum(len(t) for t in b.get('items') or [])
            continue
        text = (b.get('text') or '').strip()
        if not text or _READ_TIME_RE.match(text):
            continue
        if hero_img_seen and not hero_caption_skipped:
            hero_caption_skipped = True
            continue
        prose_chars += len(text)
    return prose_chars < min_prose


def _looks_like_pseudo_body(target, blocks, *, min_prose=MIN_PROSE_CHARS):
    """Reject header/read-time/author-bio/hero-caption shells that lack real article prose."""
    if _prose_text_len(target) < min_prose:
        return True
    return _looks_like_read_time_pseudo_blocks(blocks, min_prose=min_prose)


def _extract_html(html, url, *, finance_tables=True):
    if not html or not str(html).strip():
        return None
    soup = BeautifulSoup(html, 'lxml')
    telegraph = is_telegraph_url(url)
    host = (urlsplit(url or '').hostname or '').lower()
    ieee_spectrum = host in _IEEE_SPECTRUM_HOSTS
    android_authority = host in _ANDROID_AUTHORITY_HOSTS
    if not telegraph and _has_paid_audience(soup):
        raise _PaidPreview
    for tag in soup.find_all(['script', 'style', 'noscript']):
        tag.decompose()
    if telegraph:
        root = soup.select_one('article.tl_article_content, article#_tl_editor') or _best_root(soup)
    elif ieee_spectrum:
        root = _ieee_spectrum_root(soup)
    elif android_authority:
        root = _android_authority_root(soup)
    else:
        root = _best_root(soup)
    if not telegraph:
        # Publishers can render the paywall below <article>, not inside it.
        # Inspect the full article/main scope while excluding page chrome and quotations.
        if root is None:
            scope = soup.body or soup
        elif ieee_spectrum or android_authority:
            scope = root.find_parent('main') or root.find_parent(attrs={'role': 'main'}) or soup.body or soup
        else:
            scope = root.find_parent(['main', 'article']) or root.find_parent(attrs={'role': 'main'}) or soup.body or soup
        probe = BeautifulSoup(str(scope), 'lxml')
        for tag in probe.select('nav, footer, [role="navigation"], [role="contentinfo"], blockquote, q'):
            tag.decompose()
        if probe.select(_PAYWALL_DOM_SEL) or _has_paid_cue(probe.get_text(' ', strip=True)):
            raise _PaidPreview
    if root is None:
        return None
    page_title = soup.title.get_text(' ', strip=True) if soup.title else ''
    work = BeautifulSoup(str(root), 'lxml')
    _drop_publisher_widgets(work, url or '', title=page_title)
    use_tables = finance_tables and host in ('chattymoney.com', 'www.chattymoney.com')
    _drop_noise(work, finance_tables=use_tables)
    if telegraph:   # 标题、署名（频道名）详情页已单独显示，不在正文里重复
        for tag in work.find_all(['h1', 'address']):
            tag.decompose()
    target = work.body or work
    blocks = html_blocks(str(target), base_url=url, parse_table=parse_finance_table if use_tables else None)
    blocks, _ = _clean_extracted_blocks(blocks)
    if host == 'libertystreeteconomics.newyorkfed.org':
        # 只清新抓的页面；已缓存的正文不动，否则译文缓存键会变、整篇要重新付费翻译（旧译文由 site_item 清）。
        blocks = [{**b, 'text': strip_liberty_citation(b['text'])} if b['type'] == 'p' else b for b in blocks]
        blocks = [b for b in blocks if b['type'] != 'p' or b['text']]
    # 去掉极小的追踪图后若几乎没字，失败
    body = blocks_text(blocks).strip()
    min_body, min_prose, _ = _body_thresholds(body)
    if len(body) < min_body:
        return None
    if _looks_like_pseudo_body(target, blocks, min_prose=min_prose):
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
    ttl_hours = TRANSIENT_FAIL_TTL_HOURS if _is_transient_cached_error(entry) else FAIL_TTL_HOURS
    return (now - when).total_seconds() < ttl_hours * 3600


def _apply_hit(item, hit):
    if not hit or not hit.get('ok'):
        return False
    blocks = without_invalid_table_metadata(hit.get('blocks'))
    if blocks:
        sanitized = []
        dropped_bad_img = False
        for b in blocks:
            if isinstance(b, dict) and b.get('type') == 'img':
                raw_src = b.get('src', '')
                unwrapped = unwrap_image_url(raw_src) if isinstance(raw_src, str) else ''
                if not _is_url(unwrapped, allow_empty=False):
                    dropped_bad_img = True
                    continue
                sanitized.append({**b, 'src': unwrapped} if unwrapped != raw_src else b)
            else:
                sanitized.append(b)
        blocks = sanitized
        cleaned_blocks, changed = _clean_extracted_blocks(blocks)
        if changed or dropped_bad_img:
            blocks = cleaned_blocks
            body = blocks_text(blocks).strip()
        else:
            body = (hit.get('body') or '').strip()
    else:
        body = clean_extracted_text((hit.get('body') or '').strip())
    min_body, min_prose, min_gain = _body_thresholds(body)
    if blocks and _looks_like_read_time_pseudo_blocks(blocks, min_prose=min_prose):
        return False
    summary = (item.get('summary') or '').strip()
    if len(body) < min_body or len(body) < len(summary) + min_gain:
        return False
    item['body'] = body
    if blocks:
        item['blocks'] = blocks
        existing_image = item.get('image')
        if isinstance(existing_image, dict) and isinstance(existing_image.get('url'), str):
            unwrapped_img = unwrap_image_url(existing_image['url'])
            if unwrapped_img != existing_image['url'] and _is_url(unwrapped_img, allow_empty=False):
                existing_image = {**existing_image, 'url': unwrapped_img}
                item['image'] = existing_image
            if _is_non_content_image_url(existing_image['url']):
                item['image'] = None
                existing_image = None
            elif _is_bbc_tiny_thumb_url(existing_image['url']):
                lead_bbc = _leading_block_image(blocks, lambda b: _is_bbc_highres_url(b.get('src')))
                if lead_bbc:
                    upgraded = {'url': lead_bbc['src']}
                    for dim in ('width', 'height'):
                        if isinstance(lead_bbc.get(dim), int) and lead_bbc[dim] > 0:
                            upgraded[dim] = lead_bbc[dim]
                    item['image'] = upgraded
                    existing_image = upgraded
        if not item.get('image') and not item.get('image_local'):   # TG 已缓存的本地预览图优先
            img = next((b for b in blocks if _is_cover_candidate_block(b)), None)
            if img:
                image = {'url': img['src']}
                for dim in ('width', 'height'):
                    if isinstance(img.get(dim), int) and img[dim] > 0:
                        image[dim] = img[dim]
                item['image'] = image
    return True


def apply_extraction(items, cache_dir, *, fetch=False, http_get=None, now=None, limit=MAX_FETCH_PER_RUN,
                     require_full_sources=(), sleep=time.sleep):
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
        if hit and hit.get('ok'):
            _, hit_min_prose, _ = _body_thresholds(hit.get('body') or '')
            if _looks_like_read_time_pseudo_blocks(hit.get('blocks'), min_prose=hit_min_prose):
                hit = None
        if web and hit and hit.get('ok') and not hit.get('paid_checked') and _has_paid_cue(hit.get('body')):
            hit = {'url': url, 'ok': False, 'error': 'paid_preview', 'fetched_at': iso}
            cache.put(url, hit)
        known_paid = bool(hit and hit.get('error') == 'paid_preview')
        if web and known_paid:
            item['web_body_source'] = 'paid_preview'
        if not should_extract(item, url, verify_page=verify_page):
            continue
        report['considered'] += 1
        needs_refresh = _needs_host_refresh(url, hit)
        can_refresh = needs_refresh and fetch and http_get is not None and report['fetched'] < limit
        if hit and not can_refresh and ((hit.get('ok') and (not verify_page or hit.get('paid_checked'))) or _fresh_fail(hit, now)):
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
        is_transient = False
        try:
            try:
                raw = http_get(url, now)
            except Exception as ex:
                if _is_transient_extract_error(ex):
                    sleep(TRANSIENT_RETRY_BACKOFF_SECONDS)
                    raw = http_get(url, now)
                else:
                    raise
            html = raw.decode('utf-8', 'replace') if isinstance(raw, (bytes, bytearray)) else str(raw or '')
            got = _extract_html(html, url, finance_tables=verify_page and item.get('source_id') == FINANCE_TABLE_SOURCE)
        except _PaidPreview:
            got, err = None, 'paid_preview'
        except Exception as ex:
            is_transient = _is_transient_extract_error(ex)
            got, err = None, type(ex).__name__ + (f': {ex}' if str(ex) else '')
            if len(err) > 200:
                err = err[:200]
        else:
            err = 'too_short' if not got else None
        report['fetched'] += 1
        if got:
            result = {'url': url, 'ok': True, 'body': got['body'], 'blocks': got['blocks'], 'fetched_at': iso,
                      'paid_checked': web and not is_telegraph_url(url)}
            req_ver = _host_extract_version(url)
            if req_ver:
                result['extract_version'] = req_ver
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
            if can_refresh and is_transient and hit and hit.get('ok') and (not verify_page or hit.get('paid_checked')):
                # Preserve existing verified cache on transient refresh hiccup rather than downgrading it.
                if _apply_hit(item, hit):
                    if verify_page:
                        item['web_body_source'] = 'article'
                    report['from_cache'] += 1
                    report['applied'] += 1
                    continue
            fail_entry = {'url': url, 'ok': False, 'error': err or 'extract_failed', 'fetched_at': iso}
            if is_transient and err != 'paid_preview':
                fail_entry['transient'] = True
            cache.put(url, fail_entry)
            report['failed'] += 1
    save_cache(cache.save)
    return report
