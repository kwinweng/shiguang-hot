"""微博：用副号 Cookie 直接读 weibo.com 桌面版 ajax 接口（不走 m.weibo.cn，不装 weibo-crawler）。

- Cookie：``~/.config/rebang/weibo-cookie.txt``（采集时 ``REBANG_WEIBO_COOKIE`` / ``--weibo-cookie-file`` 可改；``save-cookie``/``check`` 只用账号家目录下这个固定路径），仓库外、0600，
  一行浏览器 Cookie 值（从 weibo.com 请求头复制，不带 ``Cookie:`` 前缀）。代码只在发请求时读进内存，
  不打印、不写日志、不放进异常信息或输出文件。
- 接口：``/ajax/statuses/mymblog?uid=…&page=1`` 取主页第一页；``isLongText`` 的帖再调 ``/ajax/statuses/longtext?id=<mblogid>``
  补全文（按 mblogid 缓存，同一条只取一次）。请求之间至少隔 ``PAUSE`` 秒，只抓 bloggers.json 里的账号。
- Cookie 失效：``ok`` 不是 1、跳到登录页或回的不是 JSON → ``WeiboError('login_expired')``；编排层把整平台标 login_expired，
  后面的账号不再请求，站上沿用上次成功的内容（run.py 通用逻辑）。
- 输出目录（默认 ``var/rebang/weibo-crawler/``，``--weibo-output`` 可改）：放 longtext 缓存和每个账号最近一次原始回包（不含 Cookie）。
"""
import argparse
import io
import json
import os
import re
import secrets
import selectors
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from .. import private_file
from .common import (BODY_CHARS, _safe_http_url, clip, detect_lang, html_images, html_to_text, html_videos, iso,
                     native_id, normalize_text, parse_time as common_parse_time, source_id, summary_of)
from .feed import FeedError, parse_feed

DEFAULT_COOKIE = Path(os.environ.get("REBANG_WEIBO_COOKIE")
                      or Path(private_file.default_home()) / ".config" / "rebang" / "weibo-cookie.txt")
DEFAULT_OUTPUT = Path(__file__).resolve().parents[2] / "var" / "rebang" / "weibo-crawler"
BASE = 'https://weibo.com'
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) '
      'Chrome/130.0.0.0 Safari/537.36')
RSSHUB_MIRRORS = (
    'https://rsshub.ktachibana.party',
    'https://rsshub.cups.moe',
)
RSSHUB_TIMEOUT = 15
RSSHUB_MAX_BYTES = 5 * 1024 * 1024
_VISITOR_BASE = 'https://passport.weibo.com'
_VISITOR_SUB_RE = re.compile(r'"sub"\s*:\s*"([^"\r\n;]+)"')
_VISITOR_SUBP_RE = re.compile(r'"subp"\s*:\s*"([^"\r\n;]+)"')
_VISITOR_TID_RE = re.compile(r'"tid"\s*:\s*"([^"\r\n;]+)"')
_PROFILE_HOSTS = frozenset({'weibo.com', 'www.weibo.com', 'm.weibo.cn', 'weibo.cn'})
_CUSTOM_HANDLE_RE = re.compile(r'^[A-Za-z0-9_-]{2,64}$')
_RESERVED_SEGMENTS = frozenset({
    'u', 'n', 'p', 'ajax', 'login', 'logout', 'detail', 'status', 'profile',
    'home', 'hot', 'tv', 'ttarticle', 'newlogin', 'signup', 'search', 's',
})
_MBLOGID_PATH_RE = re.compile(r'^/(\d+)/([A-Za-z0-9]+)(?:[/?#]|$)')
PAUSE = 3.0
QUOTE_LONGTEXT_LIMIT = 10
LONGTEXT_FAIL_TTL = 6 * 3600
CACHE_NAME = 'longtext-cache.json'
CACHE_KEEP = 400
COMMENTS_CACHE_NAME = 'comments-cache.json'
COMMENTS_CACHE_KEEP = 400
COMMENTS_TTL = 6 * 3600
COMMENTS_WINDOW = 48 * 3600
COMMENTS_PER_ACCOUNT = 2
COMMENTS_GLOBAL_LIMIT = 6
COMMENTS_MAX = 10
_ZW = re.compile(r'[\u200b\u200c\u200d\ufeff]')
_VIDEO_KEYS = ('mp4_720p_mp4', 'mp4_hd_url', 'stream_url_hd', 'mp4_sd_url', 'stream_url')
_PURE_FORWARD_TEXTS = frozenset({'', '转发微博', 'repost'})


class QuoteLongtextBudget:
    """单轮微博原帖 longtext 补抓的全局预算与熔断状态（跨账号共享）。"""

    def __init__(self, limit=QUOTE_LONGTEXT_LIMIT):
        self.limit = max(0, int(limit))
        self.used = 0
        self.aborted = False

    @property
    def available(self):
        return not self.aborted and self.used < self.limit


class CommentsBudget:
    """单轮微博热评 buildComments 补抓的全局预算与熔断状态（跨账号共享）。"""

    def __init__(self, global_limit=COMMENTS_GLOBAL_LIMIT, per_account=COMMENTS_PER_ACCOUNT):
        self.global_limit = max(0, int(global_limit))
        self.per_account = max(0, int(per_account))
        self.used = 0
        self.aborted = False

    @property
    def available(self):
        return not self.aborted and self.used < self.global_limit


class WeiboError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def cookie_configured(cookie_file):
    """只看路径是否指向一个存在的普通文件；不读内容。"""
    return bool(cookie_file) and os.path.isfile(cookie_file)


def clean_cookie(value):
    """去掉首尾空白和可选的 ``Cookie:`` 前缀；空值、多行或带控制字符的当作不可用。"""
    value = (value or '').strip()
    for prefix in ('Cookie:', 'cookie:'):
        if value.startswith(prefix):
            value = value[len(prefix):].strip()
    if not value or any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in value):
        raise WeiboError('cookie_unreadable')
    return value


def read_cookie(cookie_file):
    """读进内存给请求用；空文件当未配置。出错只报代码，不带内容。

    用 private_file 安全打开：整条路径不跟软链接、目录和文件都只本人可用、单一硬链接、无 ACL，
    并在读的同一个文件描述符上校验，检查后被换掉也只会打开失败。不合格一律当未配置。"""
    try:
        value = private_file.read_private(cookie_file).strip()
    except (private_file.PrivateFileError, OSError, ValueError, TypeError):
        raise WeiboError('cookie_unreadable') from None
    return clean_cookie(value)


def _origin(url):
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        return None
    return parts.scheme.lower(), (parts.hostname or '').lower(), port or (443 if parts.scheme.lower() == 'https' else 80)


def _looks_like_login(url):
    return 'passport.weibo' in url or '/login' in url or 'login.sina' in url


class RedirectBlocked(urllib.error.URLError):
    def __init__(self, location):
        super().__init__('redirect_blocked')
        self.location = location


class SameOriginRedirect(urllib.request.HTTPRedirectHandler):
    """带 Cookie 的请求只在同一个 HTTPS 源（scheme+host+port 都一样）里跟随跳转；
    跨域、降级到 http 或原请求本身不是 https 都不跟，Cookie 不会被带到别处。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        source = _origin(req.full_url)
        if source is None or source[0] != 'https' or _origin(newurl) != source:
            raise RedirectBlocked(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(SameOriginRedirect)


def http_json(url, cookie, timeout=25, opener=None):
    """GET weibo.com ajax → dict；登录失效抛 login_expired，其它网络问题抛 network/http_xxx。异常里不带 Cookie。"""
    req = urllib.request.Request(url, headers={
        'Cookie': cookie, 'User-Agent': UA, 'Referer': BASE + '/', 'Accept': 'application/json, text/plain, */*',
        'X-Requested-With': 'XMLHttpRequest'})
    try:
        with (opener or _OPENER).open(req, timeout=timeout) as resp:
            final, body = resp.geturl(), resp.read()
    except RedirectBlocked as exc:
        # 跳去登录页（跨域到 passport）就是 Cookie 失效；其它跨域/降级跳转不跟，按这次没取到处理。
        raise WeiboError('login_expired' if _looks_like_login(exc.location) else 'redirect_blocked') from None
    except urllib.error.HTTPError as exc:
        raise WeiboError('login_expired' if exc.code in (401, 403) else f'http_{exc.code}') from None
    except (urllib.error.URLError, OSError, ValueError):
        raise WeiboError('network') from None
    if _looks_like_login(final):
        raise WeiboError('login_expired')
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise WeiboError('login_expired') from None   # 失效时回的是登录/访客页 HTML
    check(data)
    return data


def check(data):
    if not isinstance(data, dict) or data.get('ok') != 1:
        raise WeiboError('login_expired')
    return data


def parse_time(value):
    try:
        return datetime.strptime(str(value).strip(), '%a %b %d %H:%M:%S %z %Y')
    except (TypeError, ValueError):
        return None


def _https(url):
    if not isinstance(url, str):
        return None
    url = url.strip()
    if not url.startswith(('http://', 'https://')):
        return None
    if any(c == '\\' or c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return None
    upgraded = 'https://' + url.split('://', 1)[1]
    try:
        parts = urlsplit(upgraded)
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname or parts.username is not None or parts.password is not None or port == 0:
        return None
    return upgraded


def _avatar(user):
    """头像地址带 ~2 小时过期的签名（Expires/ssig）；sinaimg 去掉查询串照样能取，存不过期的那份。"""
    url = _https((user or {}).get('avatar_hd') or (user or {}).get('profile_image_url'))
    if url and '.sinaimg.cn/' in url:
        url = url.split('?', 1)[0]
    return url


def _clean(text):
    return normalize_text(_ZW.sub('', text or ''))


# 常见微博表情代码 → emoji；不在表里的原样保留（不猜）。
EMOTICONS = {
    '笑cry': '😂', '允悲': '🥲', '哈哈': '😄', '嘻嘻': '😁', '微笑': '🙂', '可爱': '😊', '太开心': '😆',
    '偷笑': '🤭', '笑而不语': '😏', '坏笑': '😏', '害羞': '☺️', '爱你': '😍', '好喜欢': '😍', '亲亲': '😘',
    '憧憬': '🤩', '抱抱': '🤗', '心': '❤️', '伤心': '💔', '泪': '😢', '悲伤': '😢', '委屈': '🥺', '可怜': '🥺',
    '失望': '😞', 'doge': '🐶', '二哈': '🐶', '喵喵': '🐱', '思考': '🤔', '疑问': '❓', '费解': '😕', '汗': '😓',
    '黑线': '😑', '怒': '😠', '抓狂': '😫', '哼': '😤', '鄙视': '😒', '白眼': '🙄', '衰': '😩', '晕': '😵',
    '吃惊': '😮', '酷': '😎', '吐': '🤮', '困': '😪', '哈欠': '🥱', '睡': '😴', '生病': '🤒', '钱': '🤑',
    '馋嘴': '🤤', '舔屏': '🤤', '嘘': '🤫', '闭嘴': '🤐', '拜拜': '👋', '摊手': '🤷', '吃瓜': '🍉',
    '鼓掌': '👏', '赞': '👍', 'good': '👍', '弱': '👎', 'ok': '👌', '耶': '✌️', '拳头': '👊', '握手': '🤝',
    '作揖': '🙏', '加油': '💪', '给力': '💪', '围观': '👀', '蜡烛': '🕯️', '蛋糕': '🎂', '礼物': '🎁',
    '鲜花': '💐', '太阳': '☀️', '月亮': '🌙', '干杯': '🍻', '音乐': '🎵', '话筒': '🎤', 'awsl': '🥰',
    '泪奔': '😭', '笑哈哈': '😆', '捂脸': '🤦', '尴尬': '😅', '捂嘴哭': '🥹', '咖啡': '☕', '柯基': '🐶', '许愿星': '🌠',
}
# 确认是微博表情、但没有合适 emoji 的：直接删掉（活动 / 运营类表情居多）。
EMOTICON_DROP = frozenset({'并不简单', '开学季', '不愧是你', '宏观警示', '污'})
_EMOTICON = re.compile(r'\[([^\[\]\n]{1,8})\]')
# 网址整段跳过（里面的 [..] 不是表情）；t.cn 短链只占自己的 token，后面紧跟的表情照样换
# 网址只认可打印 ASCII（不含空白、引号、尖括号）：正文里紧跟网址的中文、emoji 和表情代码不算进网址
# 方括号只有后面还接着网址字符时才算网址的一部分（?f[ok]=1），网址末尾紧跟的 [允悲] / [doge] 是表情
_URL_CH = r'[!#-&(-;=?-Z^-~]'
_URL_PATTERN = r'https?://(?:' + _URL_CH + r'|\[' + _URL_CH + r'{0,8}\](?=' + _URL_CH + r'))+'
_URL_IN_TEXT = re.compile(_URL_PATTERN)
_EMOTICON_OR_URL = re.compile(r'(https?://t\.cn/[A-Za-z0-9]+|' + _URL_PATTERN + r')|\[([^\[\]\n]{1,8})\]')
# 微博 HTML 版正文里表情是 <img alt="[并不简单]" …>：这是「确实是表情」的证据，表里没有也能删
_HTML_EMOTICON = re.compile(r'<img\b[^>]*?\balt=["\']?\[([^\[\]<>"\'\n]{1,8})\]', re.I)


def html_emoticons(html):
    """HTML 正文里以 <img alt="[..]"> 出现的表情代码集合。"""
    return frozenset(_HTML_EMOTICON.findall(html)) if isinstance(html, str) and '<img' in html.lower() else frozenset()


def emoticons(text, proven=frozenset()):
    """表里有的换 emoji；确认是表情（EMOTICON_DROP 或 HTML 里出现过）但表里没有的删掉；其余 [..]（编号、书名）原样保留。"""
    def swap(m):
        if m.group(1):
            return m.group(1)
        code = m.group(2)
        if code in EMOTICONS:
            return EMOTICONS[code]
        return '' if code in EMOTICON_DROP or code in proven else m.group(0)
    return _EMOTICON_OR_URL.sub(swap, text or '')


# 广告 / 曝光追踪参数（如评论配图链接上的 mark_id=999_reallog_mark_ad…）：去掉参数，链接本身保留
_TRACKING_KEYS = frozenset({'mark_id'})


def strip_tracking(text):
    def fix(m):
        url = m.group(0)
        if '?' not in url:
            return url
        head, _, rest = url.partition('?')
        query, hash_, frag = rest.partition('#')
        kept = [p for p in query.split('&') if p and not (
            p.split('=', 1)[0].lower() in _TRACKING_KEYS or 'mark_ad' in unquote(p).lower())]
        if len(kept) == len([p for p in query.split('&') if p]):
            return url
        return head + ('?' + '&'.join(kept) if kept else '') + hash_ + frag
    return _URL_IN_TEXT.sub(fix, text or '') if text and 'http' in text else (text or '')


# 正文里第一个 //@某人: 起是转发链；开头的「回复@某人:」是回复前缀。都不是博主这次说的话。
# 前面是 ':' 的不算（http://@… 一类地址），名字要跟着冒号，避免把正文里偶然的 // 切掉。
_CHAIN = re.compile(r'(?<!:)//@[^\s:：/@]{1,30}[:：]')
_REPLY_PREFIX = re.compile(r'^回复@[^\s:：/@]{1,30}[:：]')


def split_forward_chain(text):
    """(博主自己的话, 转发链纯文本)。拆不出来就 (原文, '')；不丢字，只是换位置。"""
    text = text or ''
    prefix = ''
    m = _REPLY_PREFIX.match(text)
    if m:
        prefix, text = m.group(0), text[m.end():]
    m = _CHAIN.search(text)
    own, chain = (text[:m.start()], text[m.start():]) if m else (text, '')
    # 每段 //@ 单独一行，前端折叠时好读
    segments = [seg.strip() for seg in re.split(r'(?<!:)(?=//@[^\s:：/@]{1,30}[:：])', chain) if seg.strip()]
    lines = ([prefix] if prefix else []) + segments
    return _clean(own), _clean('\n'.join(lines))


_TCN = re.compile(r'https?://t\.cn/([A-Za-z0-9]+)')


def _tcn_token(url):
    m = _TCN.fullmatch(url.strip()) if isinstance(url, str) else None
    return m.group(1) if m else None


def _web_url(url):
    if not isinstance(url, str):
        return None
    url = url.strip()
    if not url.startswith(('http://', 'https://')) or any(ch.isspace() for ch in url) or _tcn_token(url):
        return None
    return url


def _shown_cards(w, quote_shown):
    """已经在卡片里显示的东西（视频 / 引用原帖），它们的 t.cn 在正文里是重复的。返回 (短链 token 集, page_id 集, 原帖标识集)。"""
    tokens, pages, rt_ids = set(), set(), set()
    infos = [w.get('page_info')] + [it.get('data') for it in (w.get('mix_media_info') or {}).get('items') or []
                                    if isinstance(it, dict) and it.get('type') == 'video']
    for info in infos:
        if isinstance(info, dict) and _video(info):
            token = _tcn_token(info.get('short_url'))
            if token:
                tokens.add(token)
            if info.get('page_id'):
                pages.add(str(info['page_id']))
    rt = w.get('retweeted_status')
    if quote_shown and isinstance(rt, dict):
        rt_ids = {str(v) for v in (rt.get('mblogid'), rt.get('idstr'), rt.get('mid')) if v}
    return tokens, pages, rt_ids


def expand_short_links(text, w, quote_shown=False):
    """t.cn → url_struct 里的真实地址；指向已显示的视频或引用原帖的 t.cn 直接删掉；查不到的原样保留。"""
    if not text or 't.cn/' not in text:
        return text or ''
    tokens, pages, rt_ids = _shown_cards(w, quote_shown)
    drop, real = set(), {}
    for entry in w.get('url_struct') or []:
        if not isinstance(entry, dict):
            continue
        token = _tcn_token(entry.get('short_url'))
        if not token:
            continue
        long_url = _web_url(entry.get('long_url')) or _web_url(entry.get('ori_url'))
        page_id = str(entry.get('page_id') or '')
        if token in tokens or (page_id and page_id in pages):
            drop.add(token)
        elif rt_ids and long_url and any(rid in long_url for rid in rt_ids):
            drop.add(token)
        elif long_url:
            real[token] = long_url
    drop |= tokens

    def swap(m):
        token = m.group(1)
        if token in drop:
            return ''
        return real.get(token, m.group(0))

    return _TCN.sub(swap, text)


def _post_text(raw, w, quote_shown=False):
    """一段微博正文（帖子 / 引用原帖 / 热评共用）：表情 → 短链展开 → 去追踪参数 → 空白整理。"""
    # 先换表情再展开短链：展开后的真实网址里的 [..] 不能被当成表情改掉
    proven = html_emoticons(w.get('text')) if isinstance(w, dict) else frozenset()
    text = expand_short_links(emoticons(_ZW.sub('', raw or ''), proven), w, quote_shown)
    return _clean(strip_tracking(text))


def comment_text(text):
    """热评正文：转发链（//@某人:…）是被转的原话，不是评论者自己说的，去掉；只剩转发链的评论返回空串。
    同一套表情 / 追踪参数清洗，可重复调用（发布时会对旧缓存再洗一遍）。"""
    text = strip_tracking(emoticons(_ZW.sub('', text or '')))
    m = _CHAIN.search(text)
    if m:
        text = text[:m.start()]
    return _clean(text)


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _pic(info):
    """图：取原图（largest → mw2000 → original → large）；gif/实况带视频地址的按 gif。"""
    if not isinstance(info, dict):
        return None
    best = next((info[k] for k in ('largest', 'mw2000', 'original', 'large') if isinstance(info.get(k), dict) and _https(info[k].get('url'))), None)
    if not best:
        return None
    entry = {'type': 'image', 'url': _https(best['url'])}
    for dim in ('width', 'height'):
        v = best.get(dim)
        if isinstance(v, str) and v.isdigit():
            v = int(v)
        if isinstance(v, int) and v > 0:
            entry[dim] = v
    if info.get('type') == 'gif' and _https(info.get('video')):
        entry = {'type': 'gif', 'url': _https(info['video']), 'preview_url': entry['url']}
    return entry


def _video(page_info):
    if not isinstance(page_info, dict):
        return None
    obj_type = page_info.get('object_type')
    card_type = page_info.get('type')
    is_video_card = (
        obj_type == 'video'
        or (card_type == 'video' and obj_type not in ('webpage', 'article'))
        or obj_type == 'story'
    )
    if not is_video_card:
        return None
    mi = page_info.get('media_info') if isinstance(page_info.get('media_info'), dict) else {}
    url = next((_https(mi.get(k)) for k in _VIDEO_KEYS if _https(mi.get(k))), None)
    raw_cover = page_info.get('page_pic')
    cover = _https(raw_cover.get('url') if isinstance(raw_cover, dict) else raw_cover)
    if not url and not cover:
        return None
    if url:
        entry = {'type': 'video', 'url': url}
        if cover:
            entry['preview_url'] = cover
    else:
        entry = {'type': 'video', 'url': _https(page_info.get('page_url')) or cover, 'preview_url': cover}
    duration = mi.get('duration')
    if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration > 0:
        entry['duration_ms'] = int(duration * 1000)
    return entry


def _url_host_path(url):
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    return (host, parts.path) if host else None


def _video_dedup_key(video):
    if not isinstance(video, dict) or not isinstance(video.get('url'), str):
        return None
    parts = urlsplit(video['url'])
    host = (parts.hostname or '').lower()
    if not host:
        return None
    if (host == 'weibo.com' or host.endswith('.weibo.com') or host == 'm.weibo.cn') and parts.query:
        return (host, parts.path, parts.query)
    return (host, parts.path)


def media_of(w, *, drop_video_host_path=None):
    out = []
    infos = w.get('pic_infos') or {}
    for pid in w.get('pic_ids') or list(infos):
        m = _pic(infos.get(pid))
        if m:
            out.append(m)
    for it in (w.get('mix_media_info') or {}).get('items') or []:
        m = _pic(it.get('data')) if it.get('type') == 'pic' else _video(it.get('data')) if it.get('type') == 'video' else None
        if m:
            out.append(m)
    v = _video(w.get('page_info'))
    if v and not (drop_video_host_path and (_video_dedup_key(v) == drop_video_host_path or _url_host_path(v['url']) == drop_video_host_path)):
        out.append(v)
    seen, unique = set(), []
    for m in out:
        if m['url'] not in seen:
            seen.add(m['url'])
            unique.append(m)
    return unique


def _quote(rt, longtext=None, outer=None):
    if not isinstance(rt, dict):
        return None
    user = rt.get('user') or {}
    rt_mid = rt.get('mblogid')
    raw_lt = (longtext or {}).get(rt_mid) if rt_mid else None
    full = raw_lt if isinstance(raw_lt, str) and raw_lt else ''
    raw_text = full or rt.get('text_raw') or ''
    # 原帖自己的 url_struct 可能不全，外层帖的也拿来查（只用于展开，视频 / 引用判定仍按原帖自己的卡片）
    outer_struct = (outer or {}).get('url_struct') if isinstance(outer, dict) else None
    lookup = {**rt, 'url_struct': list(rt.get('url_struct') or []) + list(outer_struct or [])} if outer_struct else rt
    # 原帖正文只有视频短链时，删完是空的；引用框（作者、原帖链接、视频归属）不能因此消失，回退到原文
    text = _post_text(raw_text, lookup) or _clean(emoticons(raw_text))
    q_media = media_of(rt)
    if not (user.get('screen_name') and user.get('idstr') and rt_mid and (text or q_media)):
        return None   # 原帖被删 / 无正文且无媒体 / 拿不全：不画引用框
    moment = parse_time(rt.get('created_at'))
    q = {'handle': str(user['idstr']), 'display_name': user['screen_name'], 'text': clip(text, BODY_CHARS) if text else '',
         'url': f'{BASE}/{user["idstr"]}/{rt_mid}', 'published_at': iso(moment) if moment else None}
    q_avatar = _avatar(user)
    if q_avatar:
        q['avatar'] = q_avatar
    if q_media:
        q['media'] = q_media
    return q


def _sanitize_cached_comments(rows, limit=COMMENTS_MAX):
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        handle = row.get('handle')
        text = row.get('text')
        if not (isinstance(handle, str) and handle.strip() and isinstance(text, str) and text.strip()):
            continue
        entry = {'handle': handle.strip(), 'text': clip(text.strip(), BODY_CHARS)}
        if isinstance(row.get('id'), str) and row['id'].strip():
            entry['id'] = row['id'].strip()
        if isinstance(row.get('display_name'), str) and row['display_name'].strip():
            entry['display_name'] = row['display_name'].strip()
        like = _int(row.get('like'))
        if like is not None:
            entry['like'] = like
        if isinstance(row.get('published_at'), str) and row['published_at'].strip():
            entry['published_at'] = row['published_at'].strip()
        out.append(entry)
        if len(out) >= limit:
            break
    return out


def parse_comments(payload, limit=COMMENTS_MAX):
    """解析 buildComments 回包：优先 text_raw、忽略楼中楼与防盗链头像、按 like_counts 降序稳定排序后截断 [:limit]。"""
    if not isinstance(payload, dict) or not isinstance(payload.get('data'), list):
        return []
    out = []
    for row in payload['data']:
        if not isinstance(row, dict):
            continue
        raw = row.get('text_raw')
        text = comment_text(_post_text(raw, row)) if isinstance(raw, str) and raw.strip() else ''
        if not text and isinstance(row.get('text'), str):
            text = comment_text(emoticons(html_to_text(row['text']), html_emoticons(row['text'])))
        user = row.get('user') if isinstance(row.get('user'), dict) else {}
        handle = str(user.get('idstr') or user.get('id') or '').strip()
        if not (handle and text):
            continue
        entry = {'handle': handle, 'text': clip(text, BODY_CHARS)}
        cid = str(row.get('idstr') or row.get('id') or '').strip()
        if cid:
            entry['id'] = cid
        display_name = _clean(user.get('screen_name') or '')
        if display_name:
            entry['display_name'] = display_name
        like = _int(row.get('like_counts'))
        if like is not None:
            entry['like'] = like
        moment = parse_time(row.get('created_at'))
        if moment:
            entry['published_at'] = iso(moment)
        out.append(entry)
    out.sort(key=lambda c: c.get('like') if isinstance(c.get('like'), int) else -1, reverse=True)
    return out[:max(0, int(limit))]


def map_posts(posts, platform, account, fetched_at, longtext=None, limit=10, comments=None):
    """mymblog 的 data.list → 博主条目（按发布时间倒序取 limit 条）。longtext: {mblogid: 全文 | 冷却记录}；comments: {idstr: {fetched_at, comments}}。"""
    longtext = longtext or {}
    comments = comments or {}
    sid = source_id(platform['id'], account['handle'])
    items = []
    for w in posts or []:
        moment = parse_time(w.get('created_at'))
        mblogid = w.get('mblogid')
        user = w.get('user') or {}
        uid = str(user.get('idstr') or user.get('id') or account.get('uid') or account['handle'])
        if not moment or not mblogid:   # isAd 在自己主页上多是作者推广自己的文章，不是第三方广告，不过滤
            continue
        raw_lt = longtext.get(mblogid)
        own_full = raw_lt if isinstance(raw_lt, str) and raw_lt else ''
        rt = w.get('retweeted_status')
        quote = _quote(rt, longtext, outer=w) if rt else None
        full_text = _post_text(own_full or w.get('text_raw') or '', w, quote_shown=quote is not None)
        text, chain = split_forward_chain(full_text)
        if not text and quote is None:
            text, chain = full_text, ''   # 原帖没了：转发链是唯一能看的内容，留在正文里不拆
        if quote is not None and text.casefold() in _PURE_FORWARD_TEXTS:
            quote['kind'] = 'forward'
            text = ''
        # 仅在存在原帖时比对外层与原帖 page_info 视频（去协议与 query 后 host+path 相同则删外层镜像；page_url 保留 query 防误删不同视频），绝不动博主自配 pic_infos
        rt_video = _video(rt.get('page_info')) if (quote is not None and isinstance(rt, dict)) else None
        drop_video = _video_dedup_key(rt_video) if rt_video else None
        media = media_of(w, drop_video_host_path=drop_video)
        if not media and rt and quote is None:
            media = media_of(rt)   # 无正文原帖的媒体继续放外层
        if not (text or media or quote):
            continue
        name = user.get('screen_name') or account['name']
        # handle 必须是名单里的 handle（建站按它把帖子归到人）；数字 uid 前端不显示「@」
        blogger = {'platform': platform['id'], 'handle': account['handle'], 'display_name': name, 'media': media, 'quote': quote}
        if chain:
            blogger['forward_chain'] = clip(chain, BODY_CHARS)
        avatar = _avatar(user)
        if avatar:
            blogger['avatar'] = avatar
        if isinstance(user.get('verified'), bool):
            blogger['verified'] = user['verified']
        metrics = {k: v for k, v in (('like', _int(w.get('attitudes_count'))), ('reply', _int(w.get('comments_count'))),
                                     ('repost', _int(w.get('reposts_count')))) if v is not None}
        if metrics:
            blogger['metrics'] = metrics
        post_id = str(w.get('idstr') or w.get('id') or '').strip()
        raw_cmt = comments.get(post_id) if post_id else None
        cmt_rows = raw_cmt.get('comments') if isinstance(raw_cmt, dict) else (raw_cmt if isinstance(raw_cmt, list) else None)
        # 缓存里的热评可能是旧版清洗写的：发布前按同一套规则再洗一遍，洗空（只剩转发链）的不出
        post_comments = []
        for c in _sanitize_cached_comments(cmt_rows) if cmt_rows else []:
            cleaned = comment_text(c['text'])
            if cleaned:
                post_comments.append(dict(c, text=clip(cleaned, BODY_CHARS)))
        if post_comments:
            blogger['comments'] = post_comments
        all_media = media + ((quote or {}).get('media') or [])
        first = next((m for m in all_media if m['type'] == 'image'), None) or next((m for m in all_media if m.get('preview_url')), None)
        image = None
        if first:
            image = {'url': first.get('preview_url') or first['url']}
            for dim in ('width', 'height'):
                if first.get(dim):
                    image[dim] = first[dim]
        items.append((moment, {
            'id': f'{sid}:{w.get("idstr") or w.get("id") or mblogid}', 'kind': 'post', 'channel': None,
            'source_id': sid, 'source_name': account['name'], 'title': '',
            'summary': summary_of(text), 'body': clip(text, BODY_CHARS),
            'url': f'{BASE}/{uid}/{mblogid}', 'image': image,
            'published_at': iso(moment), 'fetched_at': fetched_at,
            'lang': detect_lang(text) if text else 'zh', 'blogger': blogger,
        }))
    items.sort(key=lambda pair: pair[0], reverse=True)
    return [it for _, it in items[:limit]]


def account_uid(account):
    uid = str(account.get('uid') or account['handle'])
    if not uid.isdigit():
        raise WeiboError('uid_missing')
    return uid


def _now_ts(now=None):
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        return now.timestamp()
    return float(now)


def _cache_has_fresh(cache, mid, now_ts):
    if mid not in cache:
        return False
    entry = cache[mid]
    if isinstance(entry, str):
        return True
    if isinstance(entry, dict):
        failed_at = entry.get('failed_at')
        if isinstance(failed_at, (int, float)) and not isinstance(failed_at, bool):
            return 0 <= (now_ts - failed_at) < LONGTEXT_FAIL_TTL
    return False


def fetch_account(account, cookie, get=http_json, sleep=None, cache=None, limit=10, raw_dir=None, pause=PAUSE,
                  quote_budget=None, now=None):
    """取一个账号的第一页 + 需要的长文（含原帖长文限额补抓）。

    仅 mymblog 可判定全平台 login_expired；任何 longtext 错误（含 ok≠1 / 403 / 非 JSON / 限流 / 网络）
    均记录失败冷却、绝不抛 login_expired、绝不影响主帖；原帖 longtext 出错时中止本轮其余原帖长文补抓。"""
    uid = account_uid(account)
    data = check(get(f'{BASE}/ajax/statuses/mymblog?uid={uid}&page=1&feature=0', cookie))
    posts = (data.get('data') or {}).get('list') or []
    if raw_dir:
        save_json(Path(raw_dir) / f'raw-{uid}.json', data)
    cache = cache if cache is not None else {}
    now_ts = _now_ts(now)
    step_pause = max(pause, PAUSE)
    quote_budget = quote_budget if quote_budget is not None else QuoteLongtextBudget()
    recent = sorted((w for w in posts if parse_time(w.get('created_at'))), key=lambda w: parse_time(w['created_at']), reverse=True)[:limit]
    for w in recent:
        mid = w.get('mblogid')
        if w.get('isLongText') and isinstance(mid, str) and mid and not _cache_has_fresh(cache, mid, now_ts):
            if sleep:
                sleep(step_pause)
            try:
                lt = check(get(f'{BASE}/ajax/statuses/longtext?id={mid}', cookie))
                # 空串也记下：接口说没有长文就不再每轮重问，正文用列表里的 text_raw
                cache[mid] = ((lt.get('data') or {}).get('longTextContent') or '').strip()
            except (WeiboError, Exception):
                cache[mid] = {'failed_at': int(now_ts)}
        rt = w.get('retweeted_status')
        rt_user = rt.get('user') if isinstance(rt, dict) else None
        rt_mid = rt.get('mblogid') if isinstance(rt, dict) else None
        if (isinstance(rt, dict) and rt.get('isLongText') and isinstance(rt_mid, str) and rt_mid
                and isinstance(rt_user, dict) and rt_user.get('screen_name') and rt_user.get('idstr')
                and quote_budget.available and not _cache_has_fresh(cache, rt_mid, now_ts)):
            if sleep:
                sleep(step_pause)
            quote_budget.used += 1
            try:
                lt = check(get(f'{BASE}/ajax/statuses/longtext?id={rt_mid}', cookie))
                cache[rt_mid] = ((lt.get('data') or {}).get('longTextContent') or '').strip()
            except (WeiboError, Exception):
                cache[rt_mid] = {'failed_at': int(now_ts)}
                quote_budget.aborted = True
    return posts, cache


def _comments_cache_fresh(cache, post_id, now_ts):
    entry = cache.get(post_id)
    if not isinstance(entry, dict):
        return False
    fetched_at = entry.get('fetched_at')
    if isinstance(fetched_at, (int, float)) and not isinstance(fetched_at, bool):
        return 0 <= (now_ts - fetched_at) < COMMENTS_TTL
    return False


def fetch_comments(posts, account, cookie, get=http_json, sleep=None, cache=None, budget=None,
                   limit=10, pause=PAUSE, now=None):
    """按保守预算补抓单个账号近期帖子的微博热评（buildComments）。

    错误绝对隔离：遇 ok≠1 / 403 / 非 JSON / 限流 / 网络 / 畸形回包等任何异常，绝不抛 login_expired、
    绝不影响主帖或后续账号；仅中止本轮热评补抓，并对该帖记录 fetched_at 6h 冷却。"""
    cache = cache if cache is not None else {}
    budget = budget if budget is not None else CommentsBudget()
    if not budget.available or budget.per_account <= 0:
        return cache
    now_ts = _now_ts(now)
    step_pause = max(pause, PAUSE)
    fallback_uid = str(account.get('uid') or account.get('handle') or '').strip()
    recent = sorted(
        (w for w in (posts or []) if isinstance(w, dict) and parse_time(w.get('created_at'))),
        key=lambda w: parse_time(w['created_at']),
        reverse=True,
    )[:limit]
    acct_used = 0
    for w in recent:
        if not budget.available or acct_used >= budget.per_account:
            break
        post_id = str(w.get('idstr') or w.get('id') or '').strip()
        if not post_id.isdigit():
            continue
        if not (_int(w.get('comments_count')) or 0):
            continue
        moment = parse_time(w.get('created_at'))
        age = now_ts - moment.timestamp()
        if age < -300 or age > COMMENTS_WINDOW:
            continue
        if _comments_cache_fresh(cache, post_id, now_ts):
            continue
        user = w.get('user') if isinstance(w.get('user'), dict) else {}
        post_uid = str(user.get('idstr') or user.get('id') or fallback_uid).strip()
        if not post_uid.isdigit():
            continue
        if sleep:
            sleep(step_pause)
        budget.used += 1
        acct_used += 1
        url = (
            f'{BASE}/ajax/statuses/buildComments?flow=0&is_reload=1&id={post_id}'
            f'&is_show_bulletin=2&is_mix=0&count={COMMENTS_MAX}&uid={post_uid}&fetch_level=0&locale=zh-CN'
        )
        try:
            payload = check(get(url, cookie))
            if not isinstance(payload.get('data'), list):
                raise WeiboError('bad_comments_payload')
            parsed = parse_comments(payload, limit=COMMENTS_MAX)
            cache[post_id] = {'fetched_at': int(now_ts), 'comments': parsed}
        except (WeiboError, Exception):
            prev = cache.get(post_id)
            prev_comments = (
                _sanitize_cached_comments(prev.get('comments'))
                if isinstance(prev, dict) and isinstance(prev.get('comments'), list)
                else []
            )
            cache[post_id] = {'fetched_at': int(now_ts), 'comments': prev_comments}
            budget.aborted = True
            break
    return cache


def load_cache(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for k, v in data.items():
        if not isinstance(k, str):
            continue
        if isinstance(v, str):
            out[k] = v
        elif isinstance(v, dict) and isinstance(v.get('failed_at'), (int, float)) and not isinstance(v.get('failed_at'), bool):
            out[k] = {'failed_at': int(v['failed_at'])}
    return out


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, path)


def save_cache(path, cache):
    keep = dict(list(cache.items())[-CACHE_KEEP:])
    save_json(path, keep)


def load_comments_cache(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    for k, v in data.items():
        if not isinstance(k, str) or not k.strip() or not isinstance(v, dict):
            continue
        fetched_at = v.get('fetched_at')
        if not (isinstance(fetched_at, (int, float)) and not isinstance(fetched_at, bool)):
            continue
        rows = v.get('comments')
        if not isinstance(rows, list):
            continue
        out[k.strip()] = {'fetched_at': int(fetched_at), 'comments': _sanitize_cached_comments(rows)}
    return out


def save_comments_cache(path, cache):
    ordered = sorted(
        ((k, v) for k, v in cache.items() if isinstance(k, str) and isinstance(v, dict)
         and isinstance(v.get('fetched_at'), (int, float)) and not isinstance(v.get('fetched_at'), bool)
         and isinstance(v.get('comments'), list)),
        key=lambda kv: kv[1]['fetched_at'],
    )[-COMMENTS_CACHE_KEEP:]
    keep = {k: {'fetched_at': int(v['fetched_at']), 'comments': _sanitize_cached_comments(v['comments'])}
            for k, v in ordered}
    save_json(path, keep)


def fixed_cookie_path():
    """save-cookie / check 用的唯一位置：系统账号库（pwd）里的家目录下固定路径，和发布器一致。
    不看 HOME，也不看 REBANG_WEIBO_COOKIE，避免写到别处却提示成功。"""
    return Path(private_file.account_home()) / '.config' / 'rebang' / 'weibo-cookie.txt'


def read_stdin_limited(stream):
    """最多读 MAX_BYTES+1 字节；超了直接报 too_large，什么都不写。返回文本。"""
    raw = getattr(stream, 'buffer', stream).read(private_file.MAX_BYTES + 1)
    if isinstance(raw, str):
        raw = raw.encode('utf-8', 'surrogateescape')
    if len(raw) > private_file.MAX_BYTES:
        raise WeiboError('too_large')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        raise WeiboError('cookie_unreadable') from None


def read_pbpaste(popen=None, timeout=10):
    """直接调用 pbpaste 读入内存（最多 MAX_BYTES+1 字节），总超时覆盖读取和等待；确认退出码为 0 后才返回，失败不碰旧 Cookie。"""
    try:
        proc = (popen or subprocess.Popen)(['pbpaste'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        raise WeiboError('clipboard_failed') from None
    deadline = time.monotonic() + timeout
    limit = private_file.MAX_BYTES + 1
    try:
        stream = proc.stdout
        if stream is None:
            raw = b''
        else:
            try:
                fd = stream.fileno()
            except (AttributeError, OSError):
                fd = None
            if fd is not None:
                chunks, size = [], 0
                with selectors.DefaultSelector() as sel:
                    sel.register(fd, selectors.EVENT_READ)
                    while size < limit:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired('pbpaste', timeout)
                        if not sel.select(remaining):
                            raise subprocess.TimeoutExpired('pbpaste', timeout)
                        chunk = os.read(fd, limit - size)
                        if not chunk:
                            break
                        chunks.append(chunk)
                        size += len(chunk)
                raw = b''.join(chunks)
            else:
                raw = stream.read(limit)
        if len(raw) > private_file.MAX_BYTES:
            proc.kill()
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            raise WeiboError('too_large')
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired('pbpaste', timeout)
        rc = proc.wait(timeout=remaining)
    except (subprocess.TimeoutExpired, OSError, ValueError):
        # 任何失败（超时、选择器建不起来如 EMFILE、只剩 select() 时的高 fd ValueError）都先结束并回收子进程
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except (subprocess.TimeoutExpired, OSError):
            pass
        raise WeiboError('clipboard_failed') from None
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
    if rc != 0:
        raise WeiboError('clipboard_failed')
    if isinstance(raw, str):
        raw = raw.encode('utf-8', 'surrogateescape')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        raise WeiboError('cookie_unreadable') from None


# ---------- Cookie 失效时公共 RSSHub 镜像池降级兜底（绝不传 Cookie，健康仍保持 login_expired） ----------

_WEIBO_MEDIA_HOST_SUFFIXES = ('.sinaimg.cn', '.weibocdn.com')


def _safe_rsshub_root(raw_url):
    """仅接受无凭据、无空白/控制符/查询串/片段且端口合法的 http(s) RSSHub 根地址。"""
    safe = _safe_http_url(raw_url)
    if not safe:
        return ''
    parts = urlsplit(safe)
    if parts.query or parts.fragment:
        return ''
    return safe.rstrip('/')


def rsshub_roots(value=None, platform=None):
    """微博 RSSHub 镜像池；显式传入 value（逗号分隔或列表）优先，否则优先 ktachibana/cups。全部经 _safe_http_url 校验。"""
    if value is not None:
        if isinstance(value, str):
            raw = [r.strip() for r in value.split(',') if r.strip()]
        else:
            raw = [str(r).strip() for r in value if str(r).strip()]
    else:
        configured = (platform or {}).get('rsshub_mirrors') if isinstance(platform, dict) else None
        raw = [str(r).strip() for r in (configured or RSSHUB_MIRRORS) if str(r).strip()]
    out = []
    for item in raw:
        safe = _safe_rsshub_root(item)
        if safe and safe not in out:
            out.append(safe)
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """禁止 RSSHub 公开抓取跟随任何 3xx 重定向，防止跨站或跳向内网地址（SSRF）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_RSSHUB_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirect)


def _default_rsshub_http(timeout=RSSHUB_TIMEOUT, opener=None):
    def fetch(url):
        safe = _safe_http_url(url)
        if not safe:
            raise FeedError('bad_url')
        req = urllib.request.Request(safe, headers={
            'User-Agent': UA,
            'Accept': 'application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5',
        })
        try:
            with (opener or _RSSHUB_NO_REDIRECT_OPENER).open(req, timeout=timeout) as resp:
                return resp.read(RSSHUB_MAX_BYTES)
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                raise FeedError('redirect_blocked') from None
            raise FeedError('http_5xx' if 500 <= exc.code < 600 else f'http_{exc.code}') from None
        except TimeoutError:
            raise FeedError('timeout') from None
        except (urllib.error.URLError, OSError, ValueError):
            raise FeedError('network') from None
    return fetch


def fetch_rsshub_account(http, roots, account, start=0, timeout=RSSHUB_TIMEOUT):
    """按轮转顺序尝试公共 RSSHub 镜像拉取 /weibo/user/<uid>，带超时与非 XML 防护；不带任何 Cookie。"""
    uid = account_uid(account)
    if not roots:
        raise FeedError('no_mirror')
    fetcher = http or _default_rsshub_http(timeout=timeout)
    order = roots[start % len(roots):] + roots[:start % len(roots)]
    last = FeedError('no_mirror')
    for root in order:
        url = f'{root}/weibo/user/{uid}'
        try:
            body = fetcher(url)
            parse_feed(body)  # 拒绝 200 HTML 限流/验证页
            return body, root
        except FeedError as exc:
            last = exc
        except TimeoutError:
            last = FeedError('timeout')
        except (ConnectionError, OSError):
            last = FeedError('network')
    raise last


def _weibo_media_https(raw):
    """仅放行微博官方图床/视频 CDN 白名单（*.sinaimg.cn / *.weibocdn.com）的 HTTPS 地址，严防第三方 XML 注入外域/内网 SSRF。"""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned.lower().startswith('https://'):
        return None
    url = _https(cleaned)
    if not url:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or '').lower().rstrip('.')
    if port not in (None, 443) or not host:
        return None
    if not any(host == suffix.lstrip('.') or host.endswith(suffix) for suffix in _WEIBO_MEDIA_HOST_SUFFIXES):
        return None
    return url


def _rsshub_channel_avatar(body):
    try:
        raw = (ET.fromstring(body).findtext('channel/image/url') or '').strip()
    except ET.ParseError:
        return None
    url = _weibo_media_https(raw)
    if url and '.sinaimg.cn/' in url:
        url = url.split('?', 1)[0]
    return url


def _rsshub_media(html_fragment, base_url=BASE + '/', limit=9):
    out, seen = [], set()
    for img in html_images(html_fragment, base_url, limit=limit):
        url = _weibo_media_https(img['url'])
        if not url or url in seen:
            continue
        seen.add(url)
        entry = {'type': 'image', 'url': url}
        for dim in ('width', 'height'):
            if img.get(dim):
                entry[dim] = img[dim]
        out.append(entry)
    for video in html_videos(html_fragment, base_url, limit=limit):
        url = _weibo_media_https(video.get('url'))
        if not url or url in seen:
            continue
        seen.add(url)
        entry = {'type': 'video', 'url': url}
        preview = _weibo_media_https(video.get('preview_url'))
        if preview:
            entry['preview_url'] = preview
        out.append(entry)
    return out


def _rsshub_split_quote(html_fragment, base_url=BASE + '/'):
    """从 RSSHub 微博 description 提取 <blockquote> 转发原帖，返回 (主帖 html, quote 或 None)。"""
    soup = BeautifulSoup(html_fragment or '', 'html.parser')
    box = soup.find('blockquote')
    if box is None:
        return str(soup), None
    q_media = _rsshub_media(str(box), base_url)
    link = box.find('a')
    q_name, q_url = '', ''
    if link is not None:
        q_name = link.get_text('', strip=True).lstrip('@').strip()
        href = _https(link.get('href') or '')
        q_url = href or ''
        link.decompose()
    q_raw = html_to_text(str(box))
    q_raw = re.sub(r'^(?:[-—•]\s*)?转发\s*[:：]?\s*', '', q_raw).lstrip(':： \u2002').strip()
    q_text = _clean(strip_tracking(emoticons(q_raw)))
    box.decompose()
    quote = None
    if q_name and (q_text or q_media):
        q_handle = urlsplit(q_url).path.strip('/').rsplit('/', 1)[-1] if q_url else q_name
        quote = {'handle': q_handle or q_name, 'display_name': q_name, 'text': clip(q_text, BODY_CHARS) if q_text else ''}
        if q_url:
            quote['url'] = q_url
        if q_media:
            quote['media'] = q_media
    return str(soup), quote


def rsshub_posts(body, platform, account, fetched_at, limit=10):
    """RSSHub /weibo/user/<uid> XML → 标准微博博主条目（图片保留 sinaimg 原链，由 media.localize_weibo 带 Referer 本地化）。"""
    uid = account_uid(account)
    sid = source_id(platform['id'], account['handle'])
    avatar = _rsshub_channel_avatar(body)
    items = []
    for entry in parse_feed(body):
        moment = common_parse_time(entry.get('published'))
        if moment is None:
            continue
        url = _https(entry.get('url')) or _https(entry.get('guid')) or ''
        base_url = url or f'{BASE}/u/{uid}'
        raw_html = entry.get('html') or entry.get('summary_html') or ''
        own_html, quote = _rsshub_split_quote(raw_html, base_url)
        own_media = _rsshub_media(own_html, base_url)
        proven = html_emoticons(own_html)
        full_text = _clean(strip_tracking(emoticons(html_to_text(own_html), proven)))
        text, chain = split_forward_chain(full_text)
        if not text and quote is None:
            text, chain = full_text, ''
        if quote is not None and text.casefold() in _PURE_FORWARD_TEXTS:
            quote['kind'] = 'forward'
            text = ''
        if not (text or own_media or quote):
            continue
        m = _MBLOGID_PATH_RE.match(urlsplit(url).path) if url else None
        post_key = m.group(2) if m else native_id(entry.get('guid'), url)
        blogger = {
            'platform': platform['id'],
            'handle': account['handle'],
            'display_name': account['name'],
            'media': own_media,
            'quote': quote,
        }
        if chain:
            blogger['forward_chain'] = clip(chain, BODY_CHARS)
        if avatar:
            blogger['avatar'] = avatar
        all_media = own_media + ((quote or {}).get('media') or [])
        first = next((item for item in all_media if item['type'] == 'image'), None) or next(
            (item for item in all_media if item.get('preview_url')), None)
        image = None
        if first:
            image = {'url': first.get('preview_url') or first['url']}
            for dim in ('width', 'height'):
                if first.get(dim):
                    image[dim] = first[dim]
        items.append((moment, {
            'id': f'{sid}:{post_key}',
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
            'lang': detect_lang(text or (quote or {}).get('text', '')) if (text or (quote or {}).get('text')) else 'zh',
            'blogger': blogger,
        }))
    items.sort(key=lambda pair: pair[0], reverse=True)
    return [it for _, it in items[:limit]]


# ---------- 免登访客解析微博主页 URL → 数字 uid 与昵称（只读，绝不读写本地 Cookie） ----------

def parse_profile_url(raw_url):
    """解析微博主页 URL → ('uid', '<数字>') 或 ('custom', '<个性域名>')。拒绝非微博域名与非法字符。"""
    url = _https(raw_url)
    if not url:
        raise WeiboError('bad_url')
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    if host not in _PROFILE_HOSTS:
        raise WeiboError('unsupported_host')
    segs = [s for s in parts.path.split('/') if s]
    if not segs:
        raise WeiboError('bad_url')
    if segs[0] in ('u', 'profile') and len(segs) >= 2 and segs[1].isdigit():
        return 'uid', segs[1]
    if segs[0].isdigit():
        return 'uid', segs[0]
    first = segs[0]
    if first.lower() not in _RESERVED_SEGMENTS and _CUSTOM_HANDLE_RE.fullmatch(first):
        return 'custom', first
    raise WeiboError('bad_url')


def _visitor_post(url, form, timeout=15, opener=None):
    req = urllib.request.Request(
        url,
        data=urlencode(form).encode('utf-8'),
        headers={
            'User-Agent': UA,
            'Referer': f'{_VISITOR_BASE}/visitor/visitor',
            'Content-Type': 'application/x-www-form-urlencoded',
        },
    )
    try:
        with (opener or _OPENER).open(req, timeout=timeout) as resp:
            return resp.read(256 * 1024).decode('utf-8', errors='replace')
    except RedirectBlocked:
        raise WeiboError('redirect_blocked') from None
    except urllib.error.HTTPError as exc:
        raise WeiboError(f'http_{exc.code}') from None
    except TimeoutError:
        raise WeiboError('timeout') from None
    except (urllib.error.URLError, OSError, ValueError):
        raise WeiboError('network') from None


def _visitor_get(url, timeout=15, opener=None):
    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Referer': f'{_VISITOR_BASE}/visitor/visitor',
    })
    try:
        with (opener or _OPENER).open(req, timeout=timeout) as resp:
            return resp.read(256 * 1024).decode('utf-8', errors='replace')
    except RedirectBlocked:
        raise WeiboError('redirect_blocked') from None
    except urllib.error.HTTPError as exc:
        raise WeiboError(f'http_{exc.code}') from None
    except TimeoutError:
        raise WeiboError('timeout') from None
    except (urllib.error.URLError, OSError, ValueError):
        raise WeiboError('network') from None


def _extract_visitor_cookie(text):
    m_sub = _VISITOR_SUB_RE.search(text or '')
    if not m_sub:
        return None
    sub = m_sub.group(1).strip()
    m_subp = _VISITOR_SUBP_RE.search(text or '')
    subp = m_subp.group(1).strip() if m_subp else ''
    cookie = f'SUB={sub}; SUBP={subp}' if subp else f'SUB={sub}'
    return clean_cookie(cookie)


def fetch_visitor_cookie(timeout=15, opener=None):
    """通过新浪公开访客端点换取一次性访客 SUB/SUBP（仅驻留内存，绝不落盘、绝不打印）。"""
    body2 = _visitor_post(f'{_VISITOR_BASE}/visitor/genvisitor2', {
        'cb': 'visitor_gray_callback',
        'ver': '20250916',
        'request_id': 'rebang_resolve',
        'tid': '',
        'from': 'weibo',
        'webdriver': 'false',
        'rid': '01resolve',
        'return_url': BASE + '/',
    }, timeout=timeout, opener=opener)
    cookie = _extract_visitor_cookie(body2)
    if cookie:
        return cookie
    body1 = _visitor_post(f'{_VISITOR_BASE}/visitor/genvisitor', {
        'cb': 'gen_callback',
        'fp': json.dumps({'os': '2', 'browser': 'Chrome130,0,0,0', 'fonts': 'undefined',
                          'screenInfo': '1440*900*24', 'plugins': ''}),
    }, timeout=timeout, opener=opener)
    m_tid = _VISITOR_TID_RE.search(body1 or '')
    if not m_tid:
        raise WeiboError('visitor_cookie_failed')
    inc_url = f'{_VISITOR_BASE}/visitor/visitor?' + urlencode({
        'a': 'incarnate', 't': m_tid.group(1), 'w': '2', 'c': '095',
        'gc': '', 'cb': 'cross_domain', 'from': 'weibo', '_rand': '0.123',
    })
    body_inc = _visitor_get(inc_url, timeout=timeout, opener=opener)
    cookie = _extract_visitor_cookie(body_inc)
    if not cookie:
        raise WeiboError('visitor_cookie_failed')
    return cookie


def resolve_uid(raw_url, *, get_visitor=None, get_profile=None, timeout=15):
    """免登访客解析微博主页 URL → 数字 uid 与昵称（只读，不读不写本地 Cookie）。"""
    kind, ident = parse_profile_url(raw_url)
    visitor_cookie = (get_visitor or (lambda: fetch_visitor_cookie(timeout=timeout)))()
    if kind == 'uid':
        api_url = f'{BASE}/ajax/profile/info?uid={ident}'
    else:
        api_url = f'{BASE}/ajax/profile/info?custom={quote(ident, safe="")}'
    data = check((get_profile or (lambda u, c: http_json(u, c, timeout=timeout)))(api_url, visitor_cookie))
    user = (data.get('data') or {}).get('user')
    if not isinstance(user, dict):
        raise WeiboError('uid_not_found')
    uid = str(user.get('idstr') or user.get('id') or '').strip()
    if not uid.isdigit():
        raise WeiboError('uid_not_found')
    screen_name = _clean(user.get('screen_name') or '')
    if kind == 'custom':
        home = f'{BASE}/{ident}'
        entry = {'handle': ident, 'uid': uid, 'name': screen_name or ident, 'home': home}
    else:
        home = f'{BASE}/u/{uid}'
        entry = {'handle': uid, 'name': screen_name or uid, 'home': home}
    return {
        'ok': True,
        'kind': kind,
        'uid': uid,
        'handle': entry['handle'],
        'name': screen_name or None,
        'home': home,
        'bloggers_entry': entry,
    }


# ---------- 纯终端扫码登录（复刻 weread.py login，严守 NOT-DOING：绝不做 GUI 弹窗，绝不泄露凭据） ----------

_LOGIN_ALLOWED_HOSTS = frozenset({'login.sina.com.cn', 'passport.weibo.cn', 'passport.weibo.com', 'weibo.com'})
_LOGIN_WEIBO_COM_HOSTS = frozenset({'passport.weibo.com', 'weibo.com'})
_LOGIN_QR_IMAGE_URL = 'https://login.sina.com.cn/sso/qrcode/image?entry=weibo&size=180&callback=STK_1'
_LOGIN_QR_CHECK_URL = 'https://login.sina.com.cn/sso/qrcode/check'
_LOGIN_SSO_URL = 'https://login.sina.com.cn/sso/login.php'
_LOGIN_WBSSO_URL = 'https://passport.weibo.com/wbsso/login'
_LOGIN_SCAN_HOST = frozenset({'passport.weibo.cn'})
_LOGIN_MAX_BYTES = 256 * 1024
_LOGIN_MAX_REDIRECTS = 3
_LOGIN_MAX_CROSSDOMAIN = 6
_LOGIN_MAX_TRANSIENT_ERRORS = 10
LOGIN_WAIT_SECONDS = 180
LOGIN_POLL_INTERVAL = 2.0
LOGIN_VERIFY_UID = '1560906700'
_LOGIN_TOKEN_RE = re.compile(r'^[A-Za-z0-9._~%+/=-]{6,512}$')
_COOKIE_NAME_RE = re.compile(r'^[A-Za-z0-9_.-]{1,64}$')
_COOKIE_VAL_RE = re.compile(r'^[^\x00-\x20\x7f;]{1,4096}$')
_COOKIE_PRIORITY = ('SUB', 'SUBP', 'ALF', 'SSOLoginState', 'WBPSESS', 'XSRF-TOKEN')
_JSONP_RE = re.compile(r'^[^{]*(\{.*\})[^}]*$', re.S)


def _validate_login_url(raw_url, allowed_hosts=_LOGIN_ALLOWED_HOSTS):
    """仅允许官方登录域名白名单上的 HTTPS URL（443 端口、无凭据、无空白/控制符）。"""
    if not isinstance(raw_url, str):
        raise WeiboError('login_host_blocked')
    cleaned = raw_url.strip()
    if (not cleaned or not cleaned.lower().startswith('https://')
            or any(c == '\\' or c.isspace() or ord(c) < 0x20 or ord(c) == 0x7f for c in cleaned)):
        raise WeiboError('login_host_blocked')
    try:
        parts = urlsplit(cleaned)
        port = parts.port
    except ValueError:
        raise WeiboError('login_host_blocked') from None
    host = (parts.hostname or '').lower().rstrip('.')
    if (parts.scheme.lower() != 'https' or host not in allowed_hosts
            or parts.username is not None or parts.password is not None or port not in (None, 443)):
        raise WeiboError('login_host_blocked')
    return cleaned


def _is_login_allowed_url(raw_url, allowed_hosts=_LOGIN_ALLOWED_HOSTS):
    try:
        _validate_login_url(raw_url, allowed_hosts=allowed_hosts)
        return True
    except WeiboError:
        return False


def _parse_set_cookies(headers):
    """从响应头提取安全的 Set-Cookie 键值对（忽略空值、deleted 与 Max-Age<=0；不打印任何值）。"""
    if headers is None:
        return {}
    raw_lines = []
    if hasattr(headers, 'get_all'):
        raw_lines = list(headers.get_all('Set-Cookie') or ())
    elif isinstance(headers, dict):
        for key, val in headers.items():
            if str(key).lower() == 'set-cookie':
                if isinstance(val, (list, tuple)):
                    raw_lines.extend(str(v) for v in val)
                else:
                    raw_lines.append(str(val))
    elif isinstance(headers, (list, tuple)):
        for entry in headers:
            if isinstance(entry, tuple) and len(entry) == 2 and str(entry[0]).lower() == 'set-cookie':
                raw_lines.append(str(entry[1]))
            elif isinstance(entry, str):
                name, sep, value = entry.partition(':')
                if sep and name.strip().lower() == 'set-cookie':
                    raw_lines.append(value.strip())
    out = {}
    for line in raw_lines:
        parts = [p.strip() for p in str(line).split(';')]
        pair = parts[0] if parts else ''
        name, eq, value = pair.partition('=')
        name, value = name.strip(), value.strip()
        if not eq or not value or value.lower() == 'deleted':
            continue
        expired = False
        for attr in parts[1:]:
            akey, aeq, aval = attr.partition('=')
            if aeq and akey.strip().lower() == 'max-age':
                try:
                    if int(aval.strip()) <= 0:
                        expired = True
                        break
                except ValueError:
                    pass
        if expired:
            continue
        if _COOKIE_NAME_RE.fullmatch(name) and _COOKIE_VAL_RE.fullmatch(value):
            out[name] = value
    return out


def _parse_jsonp(text):
    """解析新浪 JSONP/JSON 回包为 dict；异常只抛短错误码，绝不带回包原文。"""
    if not isinstance(text, str) or not text.strip():
        raise WeiboError('login_bad_response')
    m = _JSONP_RE.match(text.strip())
    if not m:
        raise WeiboError('login_bad_response')
    try:
        data = json.loads(m.group(1))
    except (ValueError, RecursionError):
        raise WeiboError('login_bad_response') from None
    if not isinstance(data, dict):
        raise WeiboError('login_bad_response')
    return data


def _login_fetch(url, *, referer=BASE + '/', timeout=15, opener=None):
    """官方登录域白名单内只读请求：手动逐跳校验 3xx（最多 3 跳，跨出白名单立即拦断），收集 Set-Cookie。
    异常仅返回短代码，绝不携带 URL、qrid、alt、回包或 Cookie。"""
    current = _validate_login_url(url)
    cookies = {}
    client = opener or _RSSHUB_NO_REDIRECT_OPENER
    for _ in range(_LOGIN_MAX_REDIRECTS + 1):
        req = urllib.request.Request(current, headers={
            'User-Agent': UA,
            'Referer': referer,
            'Accept': 'application/json, text/plain, */*',
        })
        try:
            with client.open(req, timeout=timeout) as resp:
                cookies.update(_parse_set_cookies(resp.headers))
                body = resp.read(_LOGIN_MAX_BYTES).decode('utf-8', errors='replace')
                return body, cookies
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                cookies.update(_parse_set_cookies(exc.headers))
                location = (exc.headers.get('Location') or '').strip() if exc.headers else ''
                if not location:
                    raise WeiboError('redirect_blocked') from None
                next_url = urljoin(current, location)
                try:
                    current = _validate_login_url(next_url)
                except WeiboError:
                    raise WeiboError('redirect_blocked') from None
                continue
            raise WeiboError(f'http_{exc.code}') from None
        except TimeoutError:
            raise WeiboError('timeout') from None
        except (urllib.error.URLError, OSError, ValueError):
            raise WeiboError('network') from None
    raise WeiboError('too_many_redirects')


def _extract_scan_url(qrid, image_field):
    """构造或校验扫码目标链接（仅允许 https://passport.weibo.cn/signin/qrcode/scan?...）。"""
    if isinstance(image_field, str) and image_field.strip():
        raw_img = image_field.strip()
        if raw_img.startswith('//'):
            raw_img = 'https:' + raw_img
        try:
            data_vals = parse_qs(urlsplit(raw_img).query).get('data') or []
        except ValueError:
            data_vals = []
        if data_vals and data_vals[0].strip():
            candidate = _validate_login_url(data_vals[0].strip(), allowed_hosts=_LOGIN_SCAN_HOST)
            if not urlsplit(candidate).path.startswith('/signin/qrcode/scan'):
                raise WeiboError('login_host_blocked')
            return candidate
    return f'https://passport.weibo.cn/signin/qrcode/scan?{urlencode({"qr": qrid})}'


def _create_default_qr_dir(cookie_path):
    """在本人私有父目录（如 ~/.config/rebang）下原子创建唯一 0700 临时子目录，
    避开 macOS 共享临时父目录触发的 directory_shared，绝不跟软链接，绝不读写同级 weibo-cookie.txt。"""
    parent = Path(cookie_path).parent
    parents, name = private_file._split(parent)
    parent_fd = private_file._walk(parents + [name], create=True)
    try:
        for _ in range(8):
            sub = f'weibo-qr-{secrets.token_hex(8)}'
            try:
                os.mkdir(sub, 0o700, dir_fd=parent_fd)
            except FileExistsError:
                continue
            try:
                child_fd = os.open(sub, private_file._DIR_FLAGS, dir_fd=parent_fd)
                try:
                    os.fchmod(child_fd, 0o700)
                finally:
                    os.close(child_fd)
            except OSError:
                try:
                    os.rmdir(sub, dir_fd=parent_fd)
                except OSError:
                    pass
                raise
            return parent / sub
    except OSError:
        raise WeiboError('qr_dir_failed') from None
    finally:
        os.close(parent_fd)
    raise WeiboError('qr_dir_failed')


def _write_qr_png(scan_url, png_path):
    """用 segno 生成二维码 PNG 并通过目录描述符以 0600 原子落盘（不跟软链接、不落共享目录）。"""
    try:
        import segno
    except ImportError:
        return False
    buf = io.BytesIO()
    segno.make(scan_url, error='m').save(buf, kind='png', scale=10, border=3)
    data = buf.getvalue()
    target = Path(png_path)
    folder = private_file.open_private_dir(target.parent)
    temp = None
    try:
        for _ in range(8):
            cand = f'.{target.name}.{secrets.token_hex(8)}.tmp'
            try:
                fd = os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                             | getattr(os, 'O_CLOEXEC', 0), 0o600, dir_fd=folder)
            except FileExistsError:
                continue
            temp = cand
            break
        else:
            raise WeiboError('qr_write_failed')
        try:
            os.fchmod(fd, 0o600)
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temp, target.name, src_dir_fd=folder, dst_dir_fd=folder)
        temp = None
        return True
    except OSError:
        raise WeiboError('qr_write_failed') from None
    finally:
        if temp is not None:
            try:
                os.unlink(temp, dir_fd=folder)
            except OSError:
                pass
        os.close(folder)


def _render_terminal_qr(scan_url, stream):
    """仅在显式要求终端打印或交互 TTY 下输出二维码方块，不打印原始 scan_url/qrid 文本。"""
    try:
        import segno
    except ImportError:
        return False
    segno.make(scan_url, error='m').terminal(out=stream, compact=True)
    stream.flush()
    return True


def _cookie_pairs(cookie_str):
    pairs = {}
    for part in (cookie_str or '').split(';'):
        name, eq, value = part.strip().partition('=')
        name, value = name.strip(), value.strip()
        if eq and name and value:
            pairs[name] = value
    return pairs


def _format_cookie_header(cookies):
    """将提取的 Set-Cookie 字典拼成单行 Cookie 头（必须含有效 SUB），并经 clean_cookie 校验。"""
    sub = cookies.get('SUB')
    if not isinstance(sub, str) or not sub.strip() or sub.strip().lower() == 'deleted':
        raise WeiboError('cookie_missing_sub')
    ordered = [k for k in _COOKIE_PRIORITY if k in cookies]
    ordered += sorted(k for k in cookies if k not in _COOKIE_PRIORITY)
    raw = '; '.join(f'{k}={cookies[k]}' for k in ordered)
    cleaned = clean_cookie(raw)
    if len((cleaned + '\n').encode('utf-8')) > private_file.MAX_BYTES:
        raise WeiboError('too_large')
    return cleaned, sorted(ordered)


def verify_cookie(cookie, *, get=None, uid=LOGIN_VERIFY_UID, timeout=15):
    """落盘前只读校验：确认含有效 SUB 且 weibo.com/ajax/statuses/mymblog 返回 ok=1（非访客态、非 login_expired）。
    任何失败均抛 WeiboError（不含 Cookie 内容），调用方绝不覆盖已有 Cookie 文件。"""
    cleaned = clean_cookie(cookie)
    pairs = _cookie_pairs(cleaned)
    sub = pairs.get('SUB', '')
    if not sub or sub.lower() == 'deleted':
        raise WeiboError('cookie_missing_sub')
    probe_url = f'{BASE}/ajax/statuses/mymblog?uid={uid}&page=1&feature=0'
    getter = get or (lambda u, c: http_json(u, c, timeout=timeout))
    data = check(getter(probe_url, cleaned))
    if not isinstance((data.get('data') or {}).get('list'), list):
        raise WeiboError('cookie_unverified')
    return True


def _log_line(line):
    print(line, flush=True)


def login(
    *,
    qr_png=None,
    terminal_qr=False,
    wait=LOGIN_WAIT_SECONDS,
    poll_interval=LOGIN_POLL_INTERVAL,
    cookie_path=None,
    fetch=None,
    verify=None,
    log=_log_line,
    sleep=time.sleep,
    clock=time.monotonic,
    qr_writer=None,
    terminal_stream=None,
    timeout=15,
):
    """纯终端微博小号扫码登录：
      1) 获取 qrid 与扫码链接（绝不输出 qrid/scan_url/alt/Cookie 到日志或异常）；
      2) 轮询 qrcode/check 直到确认拿到 alt、过期、取消或超时；
      3) 仅在官方白名单域名内换票收集 Set-Cookie（SUB/SUBP/ALF 等）；
      4) 落盘前先用新 Cookie 做 1 次只读 mymblog 校验，失败绝不覆盖旧文件；
      5) 校验通过后经 private_file.write_private 原子写入 0600 文件。"""
    if cookie_path is None:
        cookie_path = fixed_cookie_path()
    wait = max(1, min(int(wait), 600))
    poll_interval = max(0.0, float(poll_interval))
    timeout = max(1, min(int(timeout), 60))
    fetcher = fetch or (lambda u: _login_fetch(u, timeout=timeout))

    # ① 获取二维码与 qrid
    body, _ = fetcher(_LOGIN_QR_IMAGE_URL)
    qr_resp = _parse_jsonp(body)
    if str(qr_resp.get('retcode')) != '20000000':
        raise WeiboError('qr_fetch_failed')
    qr_data = qr_resp.get('data') if isinstance(qr_resp.get('data'), dict) else {}
    qrid = str(qr_data.get('qrid') or '').strip()
    if not _LOGIN_TOKEN_RE.fullmatch(qrid):
        raise WeiboError('qr_invalid')
    scan_url = _extract_scan_url(qrid, qr_data.get('image'))

    png_saved = None
    if qr_png:
        writer = qr_writer or _write_qr_png
        if writer(scan_url, qr_png):
            png_saved = str(qr_png)
    term_shown = False
    if terminal_qr:
        stream = terminal_stream or sys.stdout
        term_shown = _render_terminal_qr(scan_url, stream)
    if not png_saved and not term_shown:
        raise WeiboError('qr_render_unavailable')

    log(json.dumps({
        'step': 'scan',
        'qr_png': png_saved,
        'terminal_qr': term_shown,
        'wait_seconds': wait,
        'how': '请用手机微博小号扫描二维码并在手机上确认登录（支持 Ctrl+C 取消）',
    }, ensure_ascii=False))

    # ② 轮询扫码状态拿 alt
    deadline = clock() + wait
    scanned_logged = False
    transient_errors = 0
    alt = None
    while clock() < deadline:
        check_url = f'{_LOGIN_QR_CHECK_URL}?{urlencode({"entry": "weibo", "qrid": qrid, "callback": "STK_1"})}'
        try:
            chk_body, _ = fetcher(check_url)
            chk = _parse_jsonp(chk_body)
            transient_errors = 0
        except WeiboError as exc:
            if exc.code in ('network', 'timeout'):
                transient_errors += 1
                if transient_errors >= _LOGIN_MAX_TRANSIENT_ERRORS:
                    raise
                rem = deadline - clock()
                if rem > 0 and poll_interval > 0:
                    sleep(min(poll_interval, rem))
                continue
            raise
        retcode = str(chk.get('retcode') or '')
        if retcode == '50114001':
            pass  # 未扫码，继续轮询
        elif retcode == '50114002':
            if not scanned_logged:
                scanned_logged = True
                log(json.dumps({'step': 'scanned', 'how': '已扫码，请在手机上点击确认登录'}, ensure_ascii=False))
        elif retcode == '20000000':
            alt_val = str((chk.get('data') or {}).get('alt') or '').strip() if isinstance(chk.get('data'), dict) else ''
            if not _LOGIN_TOKEN_RE.fullmatch(alt_val):
                raise WeiboError('login_missing_alt')
            alt = alt_val
            break
        elif retcode == '50114004':
            log(json.dumps({'step': 'expired', 'how': '二维码已过期，请重新运行 login'}, ensure_ascii=False))
            return False
        elif retcode in ('50114003', '50114015'):
            log(json.dumps({'step': 'cancelled', 'how': '登录已取消，旧 Cookie 未改动'}, ensure_ascii=False))
            return False
        else:
            log(json.dumps({'step': 'failed', 'error': 'qr_check_failed'}, ensure_ascii=False))
            return False
        rem = deadline - clock()
        if rem <= 0:
            break
        if poll_interval > 0:
            sleep(min(poll_interval, rem))

    if not alt:
        log(json.dumps({'step': 'timeout', 'how': '等待扫码超时，请重新运行 login（旧 Cookie 未改动）'}, ensure_ascii=False))
        return False

    # ③ 用 alt 向官方 SSO 换票，严格白名单域名内收集 Set-Cookie
    sso_url = f'{_LOGIN_SSO_URL}?' + urlencode({
        'entry': 'weibo', 'returntype': 'TEXT', 'crossdomain': '1',
        'cdult': '3', 'domain': 'weibo.com', 'alt': alt, 'savestate': '30', 'callback': 'STK_1',
    })
    sso_body, sso_cookies = fetcher(sso_url)
    sso = _parse_jsonp(sso_body)
    if str(sso.get('retcode')) not in ('0', '20000000'):
        raise WeiboError('sso_login_failed')

    blocked_off_allowlist = False
    raw_cross = sso.get('crossDomainUrlList')
    if not isinstance(raw_cross, list):
        raw_cross = sso.get('arrURL')
    weibo_cross = []
    other_cross = []
    if isinstance(raw_cross, list):
        for entry in raw_cross[:32]:
            if not isinstance(entry, str) or not entry.strip():
                continue
            cand = entry.strip()
            if not _is_login_allowed_url(cand):
                blocked_off_allowlist = True
                continue
            host = (urlsplit(cand).hostname or '').lower().rstrip('.')
            if host in _LOGIN_WEIBO_COM_HOSTS:
                if cand not in weibo_cross:
                    weibo_cross.append(cand)
            elif cand not in other_cross:
                other_cross.append(cand)

    if not weibo_cross:
        raw_ticket = str(sso.get('ticket') or '').strip()
        if _LOGIN_TOKEN_RE.fullmatch(raw_ticket):
            weibo_cross.append(f'{_LOGIN_WBSSO_URL}?' + urlencode({
                'action': 'login', 'returntype': 'TEXT', 'ticket': raw_ticket,
                'ssosavestate': str(int(time.time()) + 30 * 86400),
            }))

    other_cookies = dict(sso_cookies)
    weibo_cookies = {}
    cross_fetched = 0
    for cand in weibo_cross:
        if cross_fetched >= _LOGIN_MAX_CROSSDOMAIN:
            break
        cross_fetched += 1
        _, extra_cookies = fetcher(cand)
        weibo_cookies.update(extra_cookies)
    for cand in other_cross:
        if cross_fetched >= _LOGIN_MAX_CROSSDOMAIN:
            break
        cross_fetched += 1
        try:
            _, extra_cookies = fetcher(cand)
        except WeiboError as exc:
            if exc.code in ('redirect_blocked', 'login_host_blocked') or 'SUB' not in weibo_cookies:
                raise
            continue
        other_cookies.update(extra_cookies)

    if 'SUB' in weibo_cookies:
        # 仅保留 passport.weibo.com / weibo.com 下发的 .weibo.com 会话 Cookie，
        # 避免 login.sina.com.cn (.sina.com.cn) 或 passport.weibo.cn (.weibo.cn) 的同名 SUB/SUBP 覆盖。
        cookies = dict(weibo_cookies)
        if 'ALF' not in cookies and 'ALF' in other_cookies:
            cookies['ALF'] = other_cookies['ALF']
    else:
        cookies = dict(other_cookies)
        cookies.update(weibo_cookies)

    if 'SUB' not in cookies and blocked_off_allowlist:
        raise WeiboError('login_host_blocked')

    cookie_str, cookie_names = _format_cookie_header(cookies)

    # ④ 落盘前只读校验（确认含有效 SUB 且非 login_expired；失败绝不覆盖旧文件）
    verifier = verify or (lambda c: verify_cookie(c, timeout=timeout))
    if not verifier(cookie_str):
        raise WeiboError('cookie_unverified')

    # ⑤ 校验通过后经 private_file.write_private 原子写入 0600 文件
    try:
        private_file.write_private(cookie_path, cookie_str + '\n')
    except private_file.PrivateFileError as exc:
        raise WeiboError(f'cookie_save_{exc.code}') from None

    log(json.dumps({
        'step': 'done',
        'saved': True,
        'cookie_file': str(cookie_path),
        'cookie_names': cookie_names,
    }, ensure_ascii=False))
    return True


def main(argv=None, stdin=None):
    """python3 -m rebang.bloggers.weibo save-cookie [--pbpaste] | check | resolve-uid <url> | login。
    save-cookie / login 只写账号家目录（pwd）下的固定路径 ~/.config/rebang/weibo-cookie.txt；
    resolve-uid 纯只读免登访客反查，不碰本地任何凭据文件。"""
    ap = argparse.ArgumentParser(prog='python3 -m rebang.bloggers.weibo')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sc = sub.add_parser('save-cookie', help='从标准输入或 --pbpaste 读一行 Cookie 值，写到账号家目录下固定的 0600 文件（不打印内容）')
    sc.add_argument('--pbpaste', action='store_true', help='直接调用 macOS pbpaste 读入内存，确认退出码为 0 后才覆盖旧文件')
    sub.add_parser('check', help='只检查固定位置的 Cookie 文件能否被采集器安全读取（不打印内容）')
    ru = sub.add_parser('resolve-uid', help='免登访客解析微博主页 URL → 数字 idstr、昵称与 bloggers.json 片段（只读，不碰本地 Cookie）')
    ru.add_argument('url', help='微博主页 URL（支持 /u/<uid> 或个性域名）')
    ru.add_argument('--timeout', type=int, default=15, help='公开请求超时秒数')
    lg = sub.add_parser('login', help='纯终端扫码登录微博小号，校验通过后原子落盘 0600 Cookie 文件（不做 GUI 弹窗）')
    lg.add_argument('--qr-png', default=None, help='二维码 PNG 输出路径（须在本人 0700 实体目录内，指向软链路径会被安全拒绝）；默认在账号私有配置目录下自动创建临时 0700 子目录并退出时清理')
    lg.add_argument('--terminal-qr', action='store_true', help='在终端打印二维码方块（不输出 qrid 文本）')
    lg.add_argument('--wait', type=int, default=LOGIN_WAIT_SECONDS, help='最多等待扫码秒数（默认 180）')
    lg.add_argument('--poll', type=float, default=LOGIN_POLL_INTERVAL, help='轮询间隔秒数（默认 2.0）')
    lg.add_argument('--timeout', type=int, default=15, help='单次官方登录接口请求超时秒数')
    args = ap.parse_args(argv)
    if args.cmd == 'resolve-uid':
        try:
            result = resolve_uid(args.url, timeout=args.timeout)
        except WeiboError as exc:
            print(json.dumps({'ok': False, 'error': exc.code}, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    try:
        cookie_file = str(fixed_cookie_path())
    except (KeyError, OSError):
        key = 'saved' if args.cmd in ('save-cookie', 'login') else 'usable'
        print(json.dumps({key: False, 'error': 'no_account_home'}))
        return 1
    if args.cmd == 'check':
        ok = private_file.check_private(cookie_file)
        print(json.dumps({'cookie_file': cookie_file, 'usable': ok}))
        return 0 if ok else 1
    problem = private_file.account_problem()
    if problem:
        payload = {'step': 'failed', 'error': problem} if args.cmd == 'login' else {'saved': False, 'error': problem}
        print(json.dumps(payload, ensure_ascii=False))
        return 1
    if args.cmd == 'login':
        auto_dir = None
        qr_png = args.qr_png
        try:
            if not qr_png and not args.terminal_qr:
                # 在本人私有父目录（~/.config/rebang）下创建临时 0700 子目录，避开共享系统临时目录；
                # 严禁对用户显式传入的 --qr-png 放宽任何校验，也不触碰同级 weibo-cookie.txt。
                auto_dir = _create_default_qr_dir(cookie_file)
                qr_png = str(auto_dir / 'weibo-login-qr.png')
            ok = login(
                qr_png=qr_png,
                terminal_qr=args.terminal_qr,
                wait=args.wait,
                poll_interval=args.poll,
                cookie_path=Path(cookie_file),
                timeout=args.timeout,
            )
            return 0 if ok else 1
        except KeyboardInterrupt:
            print(json.dumps({'step': 'cancelled', 'how': '已取消，旧 Cookie 未改动'}, ensure_ascii=False))
            return 130
        except WeiboError as exc:
            print(json.dumps({'step': 'failed', 'error': exc.code}, ensure_ascii=False))
            return 1
        except private_file.PrivateFileError as exc:
            print(json.dumps({'step': 'failed', 'error': exc.code}, ensure_ascii=False))
            return 1
        finally:
            if auto_dir is not None:
                shutil.rmtree(auto_dir, ignore_errors=True)
    try:
        raw_text = read_pbpaste() if args.pbpaste else read_stdin_limited(stdin or sys.stdin)
        value = clean_cookie(raw_text)
        line = value + '\n'
        if len(line.encode('utf-8')) > private_file.MAX_BYTES:
            raise WeiboError('too_large')
        private_file.write_private(cookie_file, line)
    except WeiboError as exc:
        print(json.dumps({'saved': False, 'error': exc.code}))
        return 1
    except private_file.PrivateFileError as exc:
        print(json.dumps({'saved': False, 'error': exc.code, 'cookie_file': cookie_file}))
        return 1
    print(json.dumps({'saved': True, 'cookie_file': cookie_file}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
