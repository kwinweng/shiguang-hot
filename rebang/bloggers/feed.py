"""RSS 2.0 / Atom 订阅源 → 博主帖子条目。博客、Wechat2RSS（夕小瑶）、自建 RSSHub（即刻）共用。"""
import re
import xml.etree.ElementTree as ET
from html import escape
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from rebang.contract.schema import _is_url, sanitize_http_url
from .common import (BJT, BODY_CHARS, blocks_text, clip, detect_lang, html_blocks, html_images, html_to_text, iso,
                     native_id, normalize_overlong_title, parse_time, source_id, summary_of, unwrap_image_url)

from .subscriptions import editorial_url, excerpt

ATOM = '{http://www.w3.org/2005/Atom}'
CONTENT = '{http://purl.org/rss/1.0/modules/content/}encoded'
MEDIA = '{http://search.yahoo.com/mrss/}'


class FeedError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _text(el):
    return (el.text or '').strip() if el is not None else ''


_TEXT_PREVIEWS = {'codingnow', '1q43', 'biaodianfu', 'sean-goedecke'}
_FEED_SUMMARY_HTML_FALLBACK = frozenset({'sean-goedecke'})
_XML_BASE = '{http://www.w3.org/XML/1998/namespace}base'


def _preview_link(feed, nodes, href):
    """Use the subscription URI and inherited xml:base, never the home page."""
    href = href.strip()
    if not href or href.startswith('#'):
        return ''
    try:
        base = feed
        # An absolute URI is independent of inherited base declarations.
        bases = [] if urlsplit(href).scheme else [node.get(_XML_BASE, '') for node in nodes]
        for ref in bases + [href]:
            if not ref:
                continue
            if re.search(r'[\s\\\x00-\x1f\x7f]|%(?![0-9A-Fa-f]{2})', ref):
                return ''
            parts = urlsplit(ref)
            if parts.scheme:
                # urlsplit lowercases the scheme. Keep the original suffix byte-for-byte.
                base = parts.scheme + ref[len(parts.scheme):]
            elif (ref.startswith('//') and not parts.hostname) or ':' in parts.path.split('/')[0]:
                return ''
            else:
                base = urljoin(base, ref)
            if not _is_url(base, allow_empty=False):
                return ''
        return base
    except ValueError:
        return ''


def _strip_preview_media(html):
    soup = BeautifulSoup(html, 'html.parser')
    for tag in soup.select('img, picture, video, audio, iframe, svg, object, embed, figcaption, '
                           '.wp-caption-text, .wp-element-caption, .wp-caption-dd'):
        tag.decompose()
    return str(soup)


def _preview_summary(node):
    if node is None:
        return ''
    if node.tag == ATOM + 'summary' and node.get('type', 'text').strip().lower() not in ('html', 'xhtml'):
        # Atom defaults to plain text. Protect literal markup through the HTML text extractor.
        return escape(_text(node), quote=False)
    if len(node):
        for child in node.iter():
            child.tag = child.tag.removeprefix('{http://www.w3.org/1999/xhtml}')
        html = (node.text or '') + ''.join(ET.tostring(c, encoding='unicode', method='html') for c in node)
    else:
        html = _text(node)
    return _strip_preview_media(html)


def parse_feed(body, *, preview_feed=None):
    """返回 [{guid, title, url, published, html, summary_html, enclosure}]；不是订阅源抛 FeedError。"""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise FeedError('not_xml') from None
    summary = _preview_summary if preview_feed else _text
    entries = []
    if root.tag == ATOM + 'feed':
        for e in root.findall(ATOM + 'entry'):
            link = ''
            for l in e.findall(ATOM + 'link'):
                if l.get('rel', 'alternate') == 'alternate' and l.get('href'):
                    link = l.get('href')
                    if preview_feed:
                        link = _preview_link(preview_feed, (root, e, l), link)
                        if not link:
                            continue
                    break
            entries.append({
                'guid': _text(e.find(ATOM + 'id')),
                'title': html_to_text(_text(e.find(ATOM + 'title'))),
                'url': link,
                'published': _text(e.find(ATOM + 'published')) or _text(e.find(ATOM + 'updated')),
                'html': _text(e.find(ATOM + 'content')),
                'summary_html': summary(e.find(ATOM + 'summary')),
                'enclosure': None,
            })
        return entries
    channel = root.find('channel')
    if root.tag != 'rss' or channel is None:
        raise FeedError('not_feed')
    for it in channel.findall('item'):
        link_node = it.find('link')
        link = _text(link_node)
        if preview_feed and link:
            link = _preview_link(preview_feed, (root, channel, it, link_node), link)
        enclosure = None
        enc = it.find('enclosure')
        if enc is not None and (enc.get('type') or '').startswith('image/') and enc.get('url'):
            enclosure = enc.get('url')
        thumb = it.find(MEDIA + 'thumbnail')
        if thumb is None:
            thumb = it.find(MEDIA + 'content')
        if enclosure is None and thumb is not None and thumb.get('url') and (thumb.get('medium', 'image') == 'image'):
            enclosure = thumb.get('url')
        entries.append({
            'guid': _text(it.find('guid')),
            'title': html_to_text(_text(it.find('title'))),
            'url': link,
            'published': _text(it.find('pubDate')) or _text(it.find('{http://purl.org/dc/elements/1.1/}date')),
            'html': _text(it.find(CONTENT)),
            'summary_html': summary(it.find('description')),
            'enclosure': enclosure,
        })
    return entries


_WX_HEAD = re.compile(r'^(?:原创|\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?|.{1,12})$')


def _strip_wechat_header(text):
    """公众号正文开头的「原创 / 作者 / 日期 / 属地」短行不进摘要。只删开头连续的短行，正文不动。"""
    lines = text.split('\n')
    index = 0
    while index < len(lines) and index < 8 and (not lines[index].strip() or _WX_HEAD.match(lines[index].strip())):
        index += 1
    rest = '\n'.join(lines[index:]).strip()
    return rest or text


def _parse_since(value):
    """Parse optional YYYY-MM-DD / ISO timestamp as BJT-aware datetime; invalid/empty returns None."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', raw):
        return parse_time(f'{raw}T00:00:00+08:00')
    moment = parse_time(raw)
    return moment.astimezone(BJT) if moment is not None else None


def _is_paid_feed_entry(raw_html):
    """Detect Substack/newsletter paywall previews in feed HTML without dropping normal quotes."""
    if not isinstance(raw_html, str) or not raw_html.strip():
        return False
    from rebang.extract import _PAYWALL_DOM_SEL, _has_paid_audience, _has_paid_cue
    soup = BeautifulSoup(raw_html, 'html.parser')
    if _has_paid_audience(soup):
        return True
    for tag in soup.select('script, style, noscript, nav, footer, [role="navigation"], [role="contentinfo"], blockquote, q'):
        tag.decompose()
    return bool(soup.select(_PAYWALL_DOM_SEL) or _has_paid_cue(soup.get_text(' ', strip=True)))


def feed_posts(body, platform, account, fetched_at, limit=10):
    """订阅源正文 → 条目列表（新到旧，最多 limit 条）。没有可解析时间的条目丢弃，不编时间。"""
    handle = account['handle']
    sid = source_id(platform['id'], handle)
    policy = account.get("preview_policy")
    since_dt = _parse_since(account.get('since'))
    max_per_run = account.get('max_items_per_run')
    if isinstance(max_per_run, int) and not isinstance(max_per_run, bool) and max_per_run > 0:
        limit = min(limit, max_per_run)
    free_only = account.get('free_only') is True
    full_translate = account.get('full_translate') is True
    out = []
    text_only = platform['id'] == 'blog' and policy == 'feed_summary' and handle in _TEXT_PREVIEWS
    for entry in parse_feed(body, preview_feed=account['feed'] if text_only else None):
        moment = parse_time(entry['published'])
        base_feed = account.get('feed') or account.get('home') or ''
        url = entry['url'] if text_only else sanitize_http_url(entry['url'], base_feed)
        if text_only and not url:
            continue
        if moment is None or not (entry['title'] or entry['html'] or entry['summary_html']):
            continue
        if since_dt is not None and moment < since_dt:
            continue
        if policy == 'editorials' and not editorial_url(url):
            continue
        paid_preview = (free_only or full_translate) and _is_paid_feed_entry(entry['html'] or entry['summary_html'])
        if paid_preview and free_only:
            continue
        summary_candidate = html_to_text(entry['summary_html']) if entry['summary_html'] else ''
        use_html_fallback = (
            policy == 'feed_summary'
            and handle in _FEED_SUMMARY_HTML_FALLBACK
            and not summary_candidate
            and bool(entry['html'])
        )
        wechat = platform['id'] == 'wechat'
        if use_html_fallback:
            fallback_html = _strip_preview_media(entry['html']) if text_only else entry['html']
            html = ''
            blocks = []
            body_text = ''
            summary_text = html_to_text(fallback_html)
        else:
            html = entry['summary_html'] if policy == 'feed_summary' else entry['html'] or entry['summary_html']
            # 文章页按原文顺序渲染（段落/标题/图片/引用/列表），不再「整段纯文本 + 前 4 张图拼九宫格」
            blocks = html_blocks(html, url or account.get('home', ''), wechat=wechat)
            body_text = blocks_text(blocks) if blocks else html_to_text(html)
            if wechat and not blocks:
                body_text = _strip_wechat_header(body_text)
            summary_text = summary_candidate if entry['summary_html'] and platform['id'] != 'wechat' else body_text
        images = [] if text_only else html_images(html, url or account.get('home', ''))
        enc_url = sanitize_http_url(entry['enclosure'], url or base_feed) if (not text_only and entry['enclosure']) else ''
        if enc_url and enc_url not in [m['url'] for m in images]:
            images.insert(0, {'url': enc_url})
        if wechat:
            images = [
                dict(m, url=unwrapped)
                for m in images
                if _is_url((unwrapped := unwrap_image_url(m['url'])), allow_empty=False)
            ]
        item = {
            'id': f'{sid}:{native_id(entry["guid"], url)}',
            'kind': 'post',
            'channel': None,
            'source_id': sid,
            'source_name': account['name'],
            'title': entry['title'],
            'summary': summary_of(summary_text),
            'body': clip(body_text, BODY_CHARS),
            'url': url,
            'image': dict(images[0]) if images else None,
            'published_at': iso(moment),
            'fetched_at': fetched_at,
            'lang': detect_lang(entry['title'], summary_text[:1500]),
            'blogger': {
                'platform': platform['id'],
                'handle': handle,
                'display_name': account['name'],
                # 公众号图只走本地副本（blocks / image_local），不放外链九宫格
                'media': [] if wechat and blocks else [{'type': 'image', 'url': m['url']} for m in images],
                'quote': None,
            },
        }
        if text_only:
            del item['image'], item['blogger']['media']
        if blocks and (len(blocks) > 1 or blocks[0]['type'] != 'p'):
            item['blocks'] = blocks
        item = normalize_overlong_title(item)
        if policy:
            item = excerpt(item)
        elif paid_preview:
            item = {**excerpt(item), 'subscription_preview': True}
        out.append((moment, item))
    out.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in out[:limit]]
