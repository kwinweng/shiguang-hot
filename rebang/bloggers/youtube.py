"""YouTube 频道 → 博主帖子条目。全部是公开页面，不用 API 密钥、不登录、不带 Cookie。

主路：官方频道订阅 https://www.youtube.com/feeds/videos.xml?channel_id=UC…（Atom + media:group）。
这个接口 2026 年经常整段时间对存在的频道回 404/500（不是频道没了），所以：
  1. 订阅失败先隔一会儿重试一次；同一轮连续两个频道用尽 RSS 尝试后，后续频道先只探测一次；
  2. 仍失败就退到频道「视频」页（ytInitialData 里的 lockupViewModel：视频号、标题、封面、时长），
     发布时间和简介从视频页的 microformat（publishDate、shortDescription）取，按视频号缓存，
     每个频道每轮最多补 WATCH_BUDGET 个视频页；拿不到发布时间的视频这轮不出，不编时间；
  3. 两条路都失败，这个频道算 error，编排层沿用上次成功的内容并标日期。
播放：站内查看器用 youtube-nocookie 的嵌入播放器（media.type = "youtube"），播不了就给原视频链接。
"""
import json
from datetime import datetime
import re
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET
from pathlib import Path

from .common import BODY_CHARS, clip, detect_lang, iso, normalize_text, parse_time, source_id, summary_of
from .feed import FeedError, _parse_since

ATOM = '{http://www.w3.org/2005/Atom}'
YT = '{http://www.youtube.com/xml/schemas/2015}'
MEDIA = '{http://search.yahoo.com/mrss/}'
FEED = 'https://www.youtube.com/feeds/videos.xml?channel_id={}'
VIDEOS = 'https://www.youtube.com/channel/{}/videos'
WATCH = 'https://www.youtube.com/watch?v={}'
EMBED = 'https://www.youtube-nocookie.com/embed/{}'
THUMB = 'https://i.ytimg.com/vi/{}/hqdefault.jpg'
WATCH_BUDGET = 4          # 订阅挂掉时，每个频道每轮最多打开几个视频页补发布时间
RETRY_PAUSE = 20          # 订阅失败后隔几秒重试一次
MAX_CHAPTERS = 40
MIN_CHAPTERS = 2
CHAPTER_TITLE_MAX_CHARS = 120
_VID = re.compile(r'^[\w-]{11}$')
_CID = re.compile(r'^UC[\w-]{22}$')
_CHAPTER_LINE_RE = re.compile(
    r'^[ \t]*(?:[-*•·][ \t]+)?'
    r'(?:(\()|(\[)|(（))?'
    r'(?:(\d{1,2}):)?(\d{1,2}):(\d{2})'
    r'(?:(\))|(\])|(）))?'
    r'(?:[ \t]*[-–—|:：·•][ \t]*|[ \t]+)'
    r'(.+?)[ \t]*$'
)
_URL_IN_TEXT = re.compile(r'https?://\S+', re.I)
_CTRL_OR_ZW = re.compile(r'[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]+')
_CHAPTER_LEAD_SEP = re.compile(r'^[-–—|:：·•\s]+')
_CHAPTER_TRAIL_EMPTY_WRAP = re.compile(r'(?:\s*(?:\(\s*\)|\[\s*\]|（\s*）))+$')


def valid_channel_id(value):
    return bool(_CID.match(str(value or '')))


def _is_short_url(url):
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        path = urlsplit(url.strip()).path.lower()
    except ValueError:
        return False
    return path == '/shorts' or path.startswith('/shorts/') or '/shorts/' in path


# ---------- 订阅源 ----------

def parse_feed(body):
    """频道订阅 → [{video_id, title, published, description, thumb, views, is_short}]；不是 YouTube 订阅抛 FeedError。"""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise FeedError('not_xml') from None
    if root.tag != ATOM + 'feed':
        raise FeedError('not_feed')
    out = []
    for e in root.findall(ATOM + 'entry'):
        vid = (e.findtext(YT + 'videoId') or '').strip()
        if not _VID.match(vid):
            continue
        links = [
            (lnk.get('href') or '').strip()
            for lnk in e.findall(ATOM + 'link')
            if (lnk.get('href') or '').strip()
        ]
        group = e.find(MEDIA + 'group')
        desc = (group.findtext(MEDIA + 'description') if group is not None else '') or ''
        thumb = group.find(MEDIA + 'thumbnail') if group is not None else None
        stats = group.find(f'{MEDIA}community/{MEDIA}statistics') if group is not None else None
        views = stats.get('views') if stats is not None else None
        out.append({
            'video_id': vid,
            'title': (e.findtext(ATOM + 'title') or '').strip(),
            'published': (e.findtext(ATOM + 'published') or '').strip(),
            'description': desc,
            'thumb': thumb.get('url') if thumb is not None and (thumb.get('url') or '').startswith('https://') else '',
            'views': int(views) if views and views.isdigit() else None,
            'is_short': any(_is_short_url(href) for href in links),
        })
    return out


# ---------- 公开页面兜底与时长补全 ----------

def _initial_data(html, var):
    m = re.search(r'(?:var |window\[")' + re.escape(var) + r'(?:"\])?\s*=\s*(\{.*?\});\s*(?:var |</script>)', html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


def _walk(node, key):
    stack = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            if key in cur:
                yield cur[key]
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))


def parse_channel_page(html):
    """频道「视频」页 → [{video_id, title, thumb, duration_ms?}]（新到旧）。结构不认识返回 []。"""
    data = _initial_data(html, 'ytInitialData')
    if not data:
        return []
    out, seen = [], set()
    for lv in _walk(data, 'lockupViewModel'):
        if not isinstance(lv, dict) or lv.get('contentType') != 'LOCKUP_CONTENT_TYPE_VIDEO':
            continue
        vid = lv.get('contentId') or ''
        if not _VID.match(vid) or vid in seen:
            continue
        seen.add(vid)
        meta = ((lv.get('metadata') or {}).get('lockupMetadataViewModel') or {})
        title = ((meta.get('title') or {}).get('content') or '').strip()
        row = {'video_id': vid, 'title': title, 'thumb': ''}
        img = ((lv.get('contentImage') or {}).get('thumbnailViewModel') or {})
        sources = ((img.get('image') or {}).get('sources') or [])
        if sources and str(sources[-1].get('url', '')).startswith('https://'):
            row['thumb'] = sources[-1]['url']
        for badge in _walk(img, 'thumbnailBadgeViewModel'):
            ms = duration_ms((badge or {}).get('text'))
            if ms:
                row['duration_ms'] = ms
                break
        out.append(row)
    for vr in _walk(data, 'videoRenderer'):
        if not isinstance(vr, dict):
            continue
        vid = vr.get('videoId') or ''
        if not _VID.match(vid) or vid in seen:
            continue
        seen.add(vid)
        title_obj = vr.get('title') or {}
        runs = title_obj.get('runs') if isinstance(title_obj, dict) else None
        title = ''
        if isinstance(runs, list) and runs and isinstance(runs[0], dict):
            title = str(runs[0].get('text') or '').strip()
        elif isinstance(title_obj, dict):
            title = str(title_obj.get('simpleText') or '').strip()
        row = {'video_id': vid, 'title': title, 'thumb': ''}
        thumbs = ((vr.get('thumbnail') or {}).get('thumbnails') or [])
        if thumbs and isinstance(thumbs[-1], dict) and str(thumbs[-1].get('url', '')).startswith('https://'):
            row['thumb'] = thumbs[-1]['url']
        ms = duration_ms((vr.get('lengthText') or {}).get('simpleText'))
        if not ms:
            for ov in _walk(vr.get('thumbnailOverlays') or [], 'thumbnailOverlayTimeStatusRenderer'):
                ms = duration_ms(((ov or {}).get('text') or {}).get('simpleText'))
                if ms:
                    break
        if ms:
            row['duration_ms'] = ms
        out.append(row)
    return out


def duration_ms(text):
    """'15:14' / '1:02:03' → 毫秒；认不出返回 None。"""
    m = re.fullmatch(r'\s*(?:(\d+):)?(\d{1,2}):(\d{2})\s*', str(text or ''))
    if not m:
        return None
    h, mi, s = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
    if s >= 60 or (m.group(1) is not None and mi >= 60):
        return None
    total = (h * 60 + mi) * 60 + s
    return total * 1000 if total > 0 else None


def _clean_chapter_title(raw_title):
    if not isinstance(raw_title, str):
        return ''
    cleaned = _CTRL_OR_ZW.sub(' ', raw_title)
    cleaned = _URL_IN_TEXT.sub(' ', cleaned)
    cleaned = _CHAPTER_LEAD_SEP.sub('', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    cleaned = _CHAPTER_TRAIL_EMPTY_WRAP.sub('', cleaned).strip()
    if not cleaned:
        return ''
    return clip(cleaned, CHAPTER_TITLE_MAX_CHARS)


def parse_chapters(description, duration_ms=None, *, max_chapters=MAX_CHAPTERS):
    """从视频简介解析作者时间戳章节 → [{start_s, title}]；无合规章节返回 []。

    纯函数、零正则 lookbehind；支持 5 类常见时间戳格式，采用「取首段严格单调递增序列，遇回退即截断」
    （兼容末尾勘误时间戳），上限 max_chapters 章，已知 duration_ms 时过滤越界时间点。
    """
    if not isinstance(description, str) or not description.strip():
        return []
    if not isinstance(max_chapters, int) or isinstance(max_chapters, bool) or max_chapters < MIN_CHAPTERS:
        return []
    dur_ms = (
        duration_ms
        if isinstance(duration_ms, int) and not isinstance(duration_ms, bool) and duration_ms > 0
        else None
    )
    parsed = []
    for raw_line in description.splitlines():
        m = _CHAPTER_LINE_RE.match(raw_line)
        if not m:
            continue
        o1, o2, o3, h_str, m_str, s_str, c1, c2, c3, raw_title = m.groups()
        if bool(o1) != bool(c1) or bool(o2) != bool(c2) or bool(o3) != bool(c3):
            continue
        h = int(h_str) if h_str is not None else 0
        mi = int(m_str)
        s = int(s_str)
        if s >= 60 or mi >= 60 or h > 99:
            continue
        title = _clean_chapter_title(raw_title)
        if not title:
            continue
        parsed.append((h * 3600 + mi * 60 + s, title))
    if len(parsed) < MIN_CHAPTERS:
        return []
    runs = []
    current = [parsed[0]]
    for entry in parsed[1:]:
        if entry[0] > current[-1][0]:
            current.append(entry)
        else:
            runs.append(current)
            current = [entry]
    runs.append(current)
    for run in runs:
        filtered = [
            {'start_s': start_s, 'title': title}
            for start_s, title in run
            if dur_ms is None or start_s * 1000 < dur_ms
        ]
        if len(filtered) >= MIN_CHAPTERS:
            return filtered[:max_chapters]
    return []


def parse_watch_page(html):
    """视频页 → {published, description, duration_ms?}；没有发布时间返回 None。"""
    m = re.search(r'"publishDate":"([^"]+)"', html) or re.search(r'itemprop="datePublished" content="([^"]+)"', html)
    if m:
        published = m.group(1)
    else:
        # 机房 IP 常被要求「登录确认不是机器人」，页面没有 microformat，只剩 dateText（如 "Nov 14, 2026"，YouTube 按太平洋时间给日期）。
        # 只有日期没有时刻：取当天太平洋时间中午，卡片上的时刻因此是近似值（日期是真的）。
        d = re.search(r'"dateText":\{"simpleText":"(?:[^"]*?\s)?([A-Z][a-z]{2} \d{1,2}, \d{4})"', html)
        if not d:
            return None
        try:
            day = datetime.strptime(d.group(1), '%b %d, %Y')
        except ValueError:
            return None
        published = day.strftime('%Y-%m-%dT12:00:00-08:00')
    out = {'published': published, 'description': ''}
    d = re.search(r'"shortDescription":"((?:[^"\\]|\\.)*)"', html)
    if d:
        try:
            out['description'] = json.loads('"' + d.group(1) + '"')
        except ValueError:
            pass
    n = re.search(r'"lengthSeconds":"(\d+)"', html)
    if n:
        out['duration_ms'] = int(n.group(1)) * 1000
    return out


# ---------- 条目 ----------

def _item(platform, account, row, fetched_at):
    moment = parse_time(row.get('published'))
    if moment is None:
        return None, None
    vid = row['video_id']
    sid = source_id(platform['id'], account['handle'])
    raw_desc = row.get('description') or ''
    desc = normalize_text(raw_desc)
    thumb = THUMB.format(vid)
    media = {'type': 'youtube', 'url': EMBED.format(vid), 'preview_url': thumb}
    dur_ms = row.get('duration_ms')
    if isinstance(dur_ms, int) and not isinstance(dur_ms, bool) and dur_ms > 0:
        media['duration_ms'] = dur_ms
    else:
        dur_ms = None
    chapters = parse_chapters(raw_desc, duration_ms=dur_ms)
    if chapters:
        media['chapters'] = chapters
    item = {
        'id': f'{sid}:{vid}',
        'kind': 'post',
        'channel': None,
        'source_id': sid,
        'source_name': account['name'],
        'title': row.get('title') or '',
        'summary': summary_of(desc),
        'body': clip(desc, BODY_CHARS),
        'url': WATCH.format(vid),
        'image': {'url': thumb, 'width': 480, 'height': 360},
        'published_at': iso(moment),
        'fetched_at': fetched_at,
        'lang': detect_lang(row.get('title') or '', desc[:800]),
        'blogger': {
            'platform': platform['id'],
            'handle': account['handle'],
            'display_name': account['name'],
            'media': [media],
            'quote': None,
        },
    }
    if isinstance(row.get('views'), int):
        item['blogger']['metrics'] = {'view': row['views']}
    return moment, item


class RssRetry:
    """只供一轮频道抓取使用，按用尽 RSS 尝试的频道计数。"""

    FAILURE_LIMIT = 2

    def __init__(self):
        self.consecutive_failures = 0


def _fetch_channel_page_map(http, cid):
    """公开辅拉 /channel/<id>/videos 并按 video_id 索引；失败静默降级返回空字典。"""
    try:
        raw = http(VIDEOS.format(cid))
        html = raw.decode('utf-8', 'replace') if isinstance(raw, (bytes, bytearray)) else (raw if isinstance(raw, str) else '')
        listed = parse_channel_page(html)
    except (FeedError, OSError, UnicodeError, ValueError):
        return {}
    return {row['video_id']: row for row in listed if row.get('video_id')}


def channel_posts(http, platform, account, fetched_at, limit=10, cache=None, sleep=None, *, rss_retry=None):
    """返回 (条目列表, 'rss'|'page')；两条路都失败抛 FeedError。cache 按视频号缓存 watch 页/时长结果。

    单独调用默认重试一次。传入本轮 rss_retry 时，达到阈值后只探测一次。
    成功解析 Atom（含空结果）立即清零；频道页结果不参与计数。
    RSS 成功且非空时，辅拉一次公开 /channel/<id>/videos 合并 duration_ms 并过滤 /shorts/（整页全 Shorts 时安全保留）。
    """
    cid = account['handle']
    since_dt = _parse_since(account.get('since'))
    max_per_run = account.get('max_items_per_run')
    if isinstance(max_per_run, int) and not isinstance(max_per_run, bool) and max_per_run > 0:
        limit = min(limit, max_per_run)
    cache = cache if cache is not None else {}
    rows, via, last = None, None, FeedError('network')
    attempts = 2
    if rss_retry is not None and rss_retry.consecutive_failures >= rss_retry.FAILURE_LIMIT:
        attempts = 1
    for attempt in range(attempts):
        if attempt and sleep:
            sleep(RETRY_PAUSE)
        try:
            rows = parse_feed(http(FEED.format(cid)))
            via = 'rss'
            break
        except FeedError as exc:
            last = exc
    if rss_retry is not None:
        rss_retry.consecutive_failures = rss_retry.consecutive_failures + 1 if rows is None else 0
    if rows is None:
        try:
            listed = parse_channel_page(http(VIDEOS.format(cid)).decode('utf-8', 'replace'))
        except FeedError as exc:
            raise FeedError(f'rss_{last.code}+page_{exc.code}') from None
        if not listed:
            raise FeedError(f'rss_{last.code}+page_unparsed')
        rows, budget = [], WATCH_BUDGET
        for row in listed[:limit]:
            got = cache.get(row['video_id'])
            if (not isinstance(got, dict) or not got.get('published')) and budget > 0:
                budget -= 1
                try:
                    got = parse_watch_page(http(WATCH.format(row['video_id'])).decode('utf-8', 'replace'))
                except FeedError:
                    got = None
                if got:
                    cache[row['video_id']] = got
            if isinstance(got, dict) and got.get('published'):
                rows.append(dict(row, published=got['published'], description=got.get('description', ''),
                                 **({'duration_ms': got['duration_ms']} if got.get('duration_ms') and not row.get('duration_ms') else {})))
        via = 'page'
    elif rows:
        page_by_id = _fetch_channel_page_map(http, cid)
        non_shorts = [
            row for row in rows
            if not (row.get('is_short') and row['video_id'] not in page_by_id)
        ]
        if non_shorts:
            rows = non_shorts
        for row in rows:
            vid = row['video_id']
            prow = page_by_id.get(vid)
            if prow and prow.get('duration_ms'):
                row['duration_ms'] = prow['duration_ms']
                existing = cache.get(vid)
                if isinstance(existing, dict) and existing.get('published'):
                    cache[vid] = {**existing, 'duration_ms': prow['duration_ms']}
                elif row.get('published'):
                    cache[vid] = {
                        'published': row['published'],
                        'description': row.get('description', ''),
                        'duration_ms': prow['duration_ms'],
                    }
            elif not row.get('duration_ms'):
                cached = cache.get(vid)
                if isinstance(cached, dict) and cached.get('duration_ms'):
                    row['duration_ms'] = cached['duration_ms']
    out = []
    for row in rows:
        moment, item = _item(platform, account, row, fetched_at)
        if item and (since_dt is None or moment >= since_dt):
            out.append((moment, item))
    out.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in out[:limit]], via


def load_cache(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(path, cache, keep=600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    items = list(cache.items())[-keep:]
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(dict(items), ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
