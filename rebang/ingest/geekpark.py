"""Public GeekPark RSS discovery and article-page verification."""
import hashlib
import json
import re
from datetime import datetime, timedelta
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from rebang.bloggers.common import MAX_BLOCKS, blocks_text, html_blocks
from shiguang.ingest import http

SOURCE_ID = 'geekpark'
HOST = 'www.geekpark.net'
FEED_URL = f'https://{HOST}/rss'
MAX_ARTICLES_PER_RUN = 6
EVIDENCE_FIELD = 'geekpark_fulltext'
EVIDENCE_VERSION = 1
FULLTEXT_TTL = timedelta(hours=2)
MIN_CHARS, MIN_PARAGRAPHS = 400, 3
_RULE_LABELS = ('极客早知道', '极客公园早报', '极客早报', '早报', '快讯合集')
_LABEL = '(?:' + '|'.join(_RULE_LABELS) + ')'
_SEPARATOR = r'[:：|｜丨·・—–-]'
_ROUNDUP_RULES = tuple(map(re.compile, (
    rf'^(?:【\s*{_LABEL}\s*】|\[\s*{_LABEL}\s*\]|（\s*{_LABEL}\s*）)',
    rf'^{_LABEL}(?:\s*{_SEPARATOR}|$)',
    rf'{_SEPARATOR}\s*{_LABEL}$',
)))
_ARTICLE = re.compile(r'/news/([0-9]+)/?\Z')
_WALL = (r'[data-paywall], [data-login-wall], [data-subscription-wall], '
         r'.paywall, .login-wall, .subscription-wall, #paywall, #login-wall, #subscription-wall, '
         r'input[type="password" i], [itemprop~="isAccessibleForFree" i][content="false" i], '
         r'[itemprop~="isAccessibleForFree" i][value="false" i]')
_HIDDEN = re.compile(r'(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b', re.I)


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
    return any(rule.search(title.strip()) for rule in _ROUNDUP_RULES)


def public_get(url, now):
    if not url or (url != FEED_URL and article_url(url) != url):
        raise http.FetchFailure('invalid_url')
    # No redirect (including to a login page). The RSS article URLs are normalized before this call.
    response = http.request(url, follow_redirects=False)
    http.check(response, now)
    if response.status != 200:
        raise http.FetchFailure('no_article_body')
    return response.body


def _has_wall(soup):
    if soup.select_one(_WALL) or any(re.search(r'(?:^|/)(?:login|signin|sign-in|paywall|subscribe)(?:/|$)',
            urlsplit(form['action']).path, re.I) for form in soup.select('form[action]')):
        return True
    for script in soup.find_all('script', type='application/ld+json'):
        raw = script.get_text()
        try:
            pending = [json.loads(raw)]
        except (ValueError, RecursionError):
            # GeekPark also emits unrelated, sometimes malformed metadata.
            if re.search(r'isAccessibleForFree|paywall', raw, re.I):
                return True
            continue
        while pending:
            node = pending.pop()
            if isinstance(node, dict):
                flag = node.get('isAccessibleForFree')
                if flag is False or (isinstance(flag, str) and flag.strip().lower() == 'false'):
                    return True
                pending.extend(node.values())
            elif isinstance(node, list):
                pending.extend(node)
    return False


def _hidden(node):
    return ('hidden' in node.attrs or str(node.get('aria-hidden', '')).lower() == 'true'
            or bool(_HIDDEN.search(node.get('style', ''))))


def _compact(text):
    return re.sub(r'\s+', '', text)


def _metrics(url, body, blocks, author):
    chars = len(_compact(body))
    paragraphs = sum(b.get('type') == 'p' and len(_compact(b.get('text', ''))) >= 12 for b in blocks)
    # Tie evidence to the exact article, byline and represented text. Image expiry may remove image blocks.
    text_blocks = [b for b in blocks if b.get('type') != 'img']
    payload = json.dumps([url, body, text_blocks, author], ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return {'chars': chars, 'paragraphs': paragraphs, 'text_sha256': hashlib.sha256(payload.encode()).hexdigest()}


def extract_article(html, url, now):
    soup = BeautifulSoup(html, 'lxml')
    canonical = soup.select_one('head link[rel="canonical"][href]')
    roots = soup.select('.article-content')
    if not canonical or article_url(urljoin(url, canonical['href'])) != url or len(roots) != 1 or _has_wall(soup):
        return None
    root = roots[0]
    if any(_hidden(node) for node in (root, *root.parents)):
        return None
    byline = soup.select('a.author[data-track-category="article.author"]')
    author = '、'.join(dict.fromkeys(a.get_text(' ', strip=True) for a in byline if a.get_text(strip=True)
                                     and not any(_hidden(node) for node in (a, *a.parents))))
    if not author:
        return None
    for tag in root.find_all(True):
        if tag.name and (tag.name in ('script', 'style', 'noscript', 'template', 'svg', 'iframe') or _hidden(tag)):
            tag.decompose()
    source_paragraphs = sum(len(_compact(p.get_text())) >= 12 for p in root.find_all('p'))
    if source_paragraphs < MIN_PARAGRAPHS:
        return None
    blocks = html_blocks(str(root), base_url=url, limit=MAX_BLOCKS + 1)
    represented = ''.join(''.join(block.get('items', ())) if block['type'] in ('ol', 'ul')
                          else block.get('text', '') for block in blocks)
    if len(blocks) > MAX_BLOCKS or _compact(root.get_text()) != _compact(represented):
        return None
    blocks = [b for b in blocks if b['type'] != 'img' or min(b.get('width', 99), b.get('height', 99)) > 2]
    body = blocks_text(blocks).strip()
    evidence = {'version': EVIDENCE_VERSION, 'checked_at': now.isoformat(), 'access_clear': True,
                'source_paragraphs': source_paragraphs,
                **_metrics(url, body, blocks, author)}
    if evidence['chars'] < MIN_CHARS or evidence['paragraphs'] < MIN_PARAGRAPHS:
        return None
    return {'body': body, 'blocks': blocks, 'author': author, EVIDENCE_FIELD: evidence}


def valid_fulltext(record, now):
    evidence = record.get(EVIDENCE_FIELD)
    url, body, blocks, author = (record.get(k) for k in ('url', 'body', 'blocks', 'author'))
    if (not isinstance(evidence, dict) or type(evidence.get('version')) is not int
            or evidence['version'] != EVIDENCE_VERSION or evidence.get('access_clear') is not True
            or type(evidence.get('source_paragraphs')) is not int or evidence['source_paragraphs'] < MIN_PARAGRAPHS
            or not isinstance(url, str) or not url or article_url(url) != url
            or not isinstance(body, str) or not isinstance(author, str) or not author.strip()
            or not isinstance(blocks, list) or not blocks or len(blocks) > MAX_BLOCKS
            or not isinstance(now, datetime)):
        return False
    try:
        checked = datetime.fromisoformat(evidence['checked_at'])
        if checked.tzinfo is None or not timedelta(0) <= now - checked < FULLTEXT_TTL:
            return False
        metrics = _metrics(url, body, blocks, author)
        return (metrics['chars'] >= MIN_CHARS and metrics['paragraphs'] >= MIN_PARAGRAPHS
                and all(evidence.get(key) == value for key, value in metrics.items())
                and blocks_text(blocks).strip() == body)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return False


def public_article(item, now):
    if item.get('source_id') != SOURCE_ID:
        return item
    if item.get('summary_only') is not True and valid_fulltext(item, now):
        return item
    withheld = {'body', 'blocks', 'author', 'image_local', 'translation', EVIDENCE_FIELD}
    return {**{k: v for k, v in item.items() if k not in withheld}, 'image': None,
            'summary_only': True, 'translated': False}
