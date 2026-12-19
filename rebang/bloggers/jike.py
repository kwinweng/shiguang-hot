"""即刻：公共 RSSHub 实例的 /jike/user/<UUID> 路由（不登录、不带任何 Cookie）→ 博主帖子条目。

RSSHub 的即刻路由把「发布了: / 转发了: 」和截断的正文拼成标题，正文在 description 里；
转发的原帖放在 <div class="rsshub-quote">转发 <a>@名字</a>: 原文</div>。
这里把标题去掉（即刻帖子没有标题），频道自己的话进正文，被转发的原帖进 blogger.quote。
多个公共实例按顺序轮换、失败换下一个（实例是第三方的，可能限流或下线），全部失败才算这个账号失败。
"""
import argparse
import json
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .common import (BODY_CHARS, _safe_http_url, clip, detect_lang, html_images, html_to_text, html_videos, iso,
                     native_id, parse_time, source_id, summary_of)
from .feed import FeedError, parse_feed

_TITLE_PREFIX = re.compile(r'^(?:发布了|转发了)\s*[:：]\s*')
_PLACEHOLDER = '一条动态'
_MEDIA_LIMIT = 9
DEFAULT_MIRRORS = (
    'https://rsshub.ktachibana.party',
    'https://rsshub.cups.moe',
    'https://rsshub.rssforever.com',
)
# 2026-12-20 实测长期超时（>16s），从默认镜像池排除（显式传 --jike-rsshub 时仍尊重调用方）。
EXCLUDED_DEFAULT_MIRRORS = frozenset({'rsshub.liumingye.cn'})
_UUID_RE = re.compile(r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}')
_USER_PATH_UUID_RE = re.compile(
    r'/(?:users|u)/([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})(?:[/?#]|$)'
)
_HTML_USER_UUID_RE = re.compile(
    r'(?:okjike\.com/(?:users|u)/|"username"\s*:\s*")([0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})'
)
_ALLOWED_RESOLVE_HOSTS = frozenset({'okjike.com', 'www.okjike.com', 'm.okjike.com', 'web.okjike.com', 'okjk.co'})
_RESOLVE_UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) '
               'Chrome/130.0.0.0 Safari/537.36')
_RESOLVE_MAX_BYTES = 2 * 1024 * 1024
_RESOLVE_MAX_HOPS = 5


def _extract_media(html, base_url='https://m.okjike.com/', limit=_MEDIA_LIMIT):
    """从即刻 HTML 片段提取图片（最多 9 张）与视频（<video>/<source>/poster），各自按 URL 去重。"""
    out, seen = [], set()
    for img in html_images(html, base_url, limit=limit):
        url = sized(img['url'])
        if url in seen:
            continue
        seen.add(url)
        entry = {'type': 'image', 'url': url}
        for dim in ('width', 'height'):
            if img.get(dim):
                entry[dim] = img[dim]
        out.append(entry)
    for video in html_videos(html, base_url, limit=limit):
        entry = dict(video)
        if entry.get('preview_url'):
            sized_preview = sized(entry['preview_url'])
            if entry['url'] == entry['preview_url']:
                entry['url'] = sized_preview
            entry['preview_url'] = sized_preview
        if entry['url'] in seen:
            continue
        seen.add(entry['url'])
        out.append(entry)
    return out


def _split_quote(html, base_url='https://m.okjike.com/'):
    """description → (自己的话 html, 转发原帖 {handle, display_name, text, url?, media?} 或 None, 原帖里的媒体)"""
    soup = BeautifulSoup(html or '', 'html.parser')
    box = soup.select_one('div.rsshub-quote')
    if box is None:
        return str(soup), None, []
    quote_media = _extract_media(str(box), base_url)
    link = box.find('a')
    name, url = '', ''
    if link is not None:
        name = link.get_text('', strip=True).lstrip('@')
        href = _safe_http_url(link.get('href') or '')
        url = href if href.startswith('https://') else ''
        link.decompose()
    text = html_to_text(str(box))
    text = re.sub(r'^转发\s*[:：]?\s*', '', text).lstrip(':： ').strip()
    box.decompose()
    quote = None
    if name and (text or quote_media):
        handle = url.rstrip('/').rsplit('/', 1)[-1] if url else name
        quote = {'handle': handle, 'display_name': name, 'text': clip(text, 1500) if text else ''}
        if url:
            quote['url'] = url
        if quote_media:
            quote['media'] = quote_media
    return str(soup), quote, quote_media


def _avatar(body):
    """RSSHub 把即刻用户头像放在 <channel><image><url>；只收 https。"""
    import xml.etree.ElementTree as ET
    try:
        url = (ET.fromstring(body).findtext('channel/image/url') or '').strip()
    except ET.ParseError:
        return None
    return url if url.startswith('https://') else None


def sized(url):
    """即刻图床（七牛 imageMogr2）原图常有 2MB+；在原有处理链后加「宽超过 1080 才缩」，手机上够清楚，体积约 1/5。"""
    if 'ruguoapp.com/' in url and 'imageMogr2' in url and '/thumbnail/' not in url:
        return url + '/thumbnail/1080x%3E'
    return url


def jike_posts(body, platform, account, fetched_at, limit=10):
    handle = account['handle']
    sid = source_id(platform['id'], handle)
    out = []
    avatar = _avatar(body)
    for entry in parse_feed(body):
        moment = parse_time(entry['published'])
        url = entry['url'] if entry['url'].startswith(('http://', 'https://')) else ''
        if moment is None:
            continue
        base_url = url or 'https://m.okjike.com/'
        own_html, quote, _quote_media = _split_quote(entry['html'] or entry['summary_html'], base_url)
        text = html_to_text(own_html)
        own_media = _extract_media(own_html, base_url)
        if not text and quote is None:
            text = _TITLE_PREFIX.sub('', entry['title'] or '').strip()
            if text == _PLACEHOLDER and own_media:   # 只有图/视频：RSSHub 补的占位标题不当正文
                text = ''
        if not text and quote is None and not own_media:
            continue
        all_media = own_media + ((quote or {}).get('media') or [])
        first = next((m for m in all_media if m['type'] == 'image'), None) or next(
            (m for m in all_media if m.get('preview_url')), None)
        image = None
        if first:
            image = {'url': first.get('preview_url') or first['url']}
            for dim in ('width', 'height'):
                if first.get(dim):
                    image[dim] = first[dim]
        item = {
            'id': f'{sid}:{native_id(entry["guid"], url)}',
            'kind': 'post',
            'channel': None,
            'source_id': sid,
            'source_name': account['name'],
            'title': '',
            'summary': summary_of(text or (quote or {}).get('text', '')),
            'body': clip(text, BODY_CHARS),
            'url': url,
            'image': image,
            'published_at': iso(moment),
            'fetched_at': fetched_at,
            'lang': detect_lang(text, (quote or {}).get('text', '')[:500]),
            'blogger': {
                'platform': platform['id'],
                'handle': handle,
                'display_name': account['name'],
                'media': own_media,
                'quote': quote,
            },
        }
        if avatar:
            item['blogger']['avatar'] = avatar
        out.append((moment, item))
    out.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in out[:limit]]


def _is_excluded_default_mirror(url):
    try:
        host = (urlsplit(url).hostname or '').lower()
    except ValueError:
        return True
    return host in EXCLUDED_DEFAULT_MIRRORS


def _safe_rsshub_root(raw_url):
    """仅接受无凭据、无空白/控制符/查询串/片段且端口合法的 http(s) RSSHub 根地址。"""
    safe = _safe_http_url(raw_url)
    if not safe:
        return ''
    parts = urlsplit(safe)
    if parts.query or parts.fragment:
        return ''
    return safe.rstrip('/')


def roots_of(value, platform=None):
    """--jike-rsshub / REBANG_JIKE_RSSHUB 可写逗号分隔的多个根地址；没写就用默认公共实例清单（排除已失效超时镜像）。全部经 _safe_http_url 校验。"""
    if value:
        raw = [r.strip() for r in str(value).split(',') if r.strip()]
        out = []
        for item in raw:
            safe = _safe_rsshub_root(item)
            if safe and safe not in out:
                out.append(safe)
        return out
    configured = (platform or {}).get('rsshub_mirrors') if isinstance(platform, dict) else None
    raw = [str(r).strip() for r in (configured or DEFAULT_MIRRORS) if str(r).strip()]
    out = []
    for item in raw:
        safe = _safe_rsshub_root(item)
        if safe and not _is_excluded_default_mirror(safe) and safe not in out:
            out.append(safe)
    return out


def fetch_account(http, roots, account, start=0):
    """从第 start 个实例开始轮流试，返回 (feed 字节, 用到的根地址)；全部失败抛最后一个 FeedError。"""
    last = FeedError('no_mirror')
    order = roots[start % len(roots):] + roots[:start % len(roots)] if roots else []
    for root in order:
        try:
            body = http(f'{root}/jike/user/{account["handle"]}')
            parse_feed(body)          # 实例返回了错误页（200 + HTML）就换下一个
            return body, root
        except FeedError as exc:
            last = exc
    raise last


def _validate_resolve_url(raw_url):
    """仅允许公开即刻域名（okjike.com / okjk.co），禁止凭据、空白和控制符。"""
    safe = _safe_http_url(raw_url)
    if not safe:
        raise FeedError('bad_url')
    parts = urlsplit(safe)
    host = (parts.hostname or '').lower()
    if host not in _ALLOWED_RESOLVE_HOSTS:
        raise FeedError('unsupported_host')
    return safe


def extract_uuid_from_url(url):
    """从 /users/<UUID> 或 /u/<UUID> 路径提取即刻用户 UUID；没有返回 None。"""
    if not isinstance(url, str):
        return None
    m = _USER_PATH_UUID_RE.search(urlsplit(url).path)
    return m.group(1) if m else None


def extract_uuid_from_html(html):
    """从公开即刻页面 HTML 中提取用户 UUID（用于单条动态分享页兜底）。"""
    if not isinstance(html, str) or not html:
        return None
    m = _HTML_USER_UUID_RE.search(html)
    return m.group(1) if m else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirect)


def _fetch_jike_hop(url, timeout=15):
    """单跳只读请求，不带任何 Cookie，返回 (status, location_or_empty, body_bytes)。"""
    req = urllib.request.Request(url, headers={'User-Agent': _RESOLVE_UA, 'Accept': 'text/html,*/*;q=0.8'})
    try:
        with _NO_REDIRECT_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, '', resp.read(_RESOLVE_MAX_BYTES)
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            return exc.code, (exc.headers.get('Location') or '').strip(), b''
        raise FeedError(f'http_{exc.code}') from None
    except TimeoutError:
        raise FeedError('timeout') from None
    except (urllib.error.URLError, OSError, ValueError):
        raise FeedError('network') from None


def resolve_uuid(raw_url, *, fetch_hop=None, timeout=15):
    """解析即刻主页链接或分享短链 → (uuid, resolved_url)。只跟随公开即刻域名内重定向，不带 Cookie。"""
    current = _validate_resolve_url(raw_url)
    direct = extract_uuid_from_url(current)
    if direct:
        return direct, current
    hop_fn = fetch_hop or (lambda u: _fetch_jike_hop(u, timeout=timeout))
    for _ in range(_RESOLVE_MAX_HOPS):
        status, location, body = hop_fn(current)
        if status in (301, 302, 303, 307, 308) and location:
            next_url = _validate_resolve_url(urljoin(current, location))
            found = extract_uuid_from_url(next_url)
            if found:
                return found, next_url
            current = next_url
            continue
        html = body.decode('utf-8', errors='replace') if isinstance(body, (bytes, bytearray)) else str(body or '')
        found = extract_uuid_from_html(html)
        if found:
            return found, current
        raise FeedError('uuid_not_found')
    raise FeedError('too_many_redirects')


def _default_rsshub_http(timeout=15, opener=None):
    """禁止跟随任何 3xx 重定向，防止公开 RSSHub 镜像将请求重定向到跨站或内网地址（SSRF）。"""
    def fetch(url):
        safe = _safe_http_url(url)
        if not safe:
            raise FeedError('bad_url')
        req = urllib.request.Request(safe, headers={
            'User-Agent': _RESOLVE_UA,
            'Accept': 'application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5',
        })
        try:
            with (opener or _NO_REDIRECT_OPENER).open(req, timeout=timeout) as resp:
                return resp.read(_RESOLVE_MAX_BYTES)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                raise FeedError('redirect_blocked') from None
            raise FeedError('http_5xx' if 500 <= exc.code < 600 else f'http_{exc.code}') from None
        except TimeoutError:
            raise FeedError('timeout') from None
        except (urllib.error.URLError, OSError, ValueError):
            raise FeedError('network') from None
    return fetch


def _channel_title(body):
    try:
        return (ET.fromstring(body).findtext('channel/title') or '').strip()
    except ET.ParseError:
        return ''


def _display_name(channel_title, fallback):
    title = (channel_title or '').strip()
    for suffix in ('的即刻动态', ' - 即刻'):
        if title.endswith(suffix):
            title = title[:-len(suffix)].strip()
    return title or fallback


def resolve_user(raw_url, *, fetch_hop=None, http=None, rsshub=None, timeout=15):
    """解析即刻 URL → UUID，并走公开 RSSHub 镜像池验活，返回结构化结果与 bloggers.json 条目片段。"""
    uuid, resolved_url = resolve_uuid(raw_url, fetch_hop=fetch_hop, timeout=timeout)
    roots = roots_of(rsshub)
    if not roots:
        raise FeedError('no_mirror')
    body, root = fetch_account(http or _default_rsshub_http(timeout=timeout), roots, {'handle': uuid})
    entries = parse_feed(body)
    moments = [m for e in entries if (m := parse_time(e.get('published'))) is not None]
    latest = iso(max(moments)) if moments else None
    ch_title = _channel_title(body)
    name = _display_name(ch_title, uuid)
    return {
        'ok': True,
        'uuid': uuid,
        'resolved_url': resolved_url,
        'name': name,
        'channel_title': ch_title,
        'count': len(entries),
        'latest_published_at': latest,
        'via': root.split('://', 1)[-1],
        'bloggers_entry': {'handle': uuid, 'name': name},
    }


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python3 -m rebang.bloggers.jike')
    sub = ap.add_subparsers(dest='cmd', required=True)
    rs = sub.add_parser('resolve', help='只读解析即刻主页/分享短链 → UUID，并走镜像池验活输出 bloggers.json 片段')
    rs.add_argument('url', help='即刻用户主页或分享短链（okjike.com / okjk.co）')
    rs.add_argument('--rsshub', default=None, help='逗号分隔的 RSSHub 根地址；不写则用默认镜像池（已排除超时镜像）')
    rs.add_argument('--timeout', type=int, default=15, help='单次公开请求超时秒数')
    args = ap.parse_args(argv)
    try:
        result = resolve_user(args.url, rsshub=args.rsshub, timeout=args.timeout)
    except FeedError as exc:
        print(json.dumps({'ok': False, 'error': exc.code}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
