"""Read immutable, hourly X deliveries without scanning or writing the inbox."""
import json
import math
import os
import re
import stat
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from heapq import nlargest
from unicodedata import category
from urllib.parse import urlsplit

from . import X_STALE_HOURS
from .common import _CJK, iso, parse_time, source_id
from .x import _TCO, _avatar, display_post_text, normalize_post_text, x_posts

MAX_BYTES = 5 * 1024 * 1024
HOUR = timedelta(hours=1)
AGE = timedelta(hours=X_STALE_HOURS)
CLOCK_SKEW = timedelta(minutes=5)
POST_ID = re.compile(r'[0-9]{1,20}')
UTC_ISO = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)')
HANDLE = re.compile(r'[A-Za-z0-9_]{1,15}')
SHORT_LINK = re.compile(r'https://t\.co/[A-Za-z0-9]+')
_LEADING_MENTIONS = re.compile(r'^(?:@[A-Za-z0-9_]+(?:\s+|$))+')
_TRAILING_TCO = re.compile(r'(?:\s*https://t\.co/[A-Za-z0-9]+)+\s*$')
METRICS = ('reply', 'repost', 'like')
REPLY_CHARS = 280
SHORT_OTHER_REPLY_EFF_LEN = 120


# Unicode default-ignorable ranges outside General_Category=Format. These
# can affect shaping but supply no standalone body; do not strip them from cards.
_IGNORABLE_BODY = re.compile(
    r'[͏ᅟ-ᅠ឴-឵᠋-᠏⁥ㅤ'
    r'︀-️ﾠ￰-￸\U000e0000-\U000e0fff]'
)


def _has_visible_body(text):
    return any(not c.isspace() and category(c) not in ('Cc', 'Cf') and not _IGNORABLE_BODY.fullmatch(c)
               for c in text)


def _eligible_body(text, has_media):
    """Body already prepared for display; None means the whole card is ineligible."""
    if _has_visible_body(text):
        return text
    return '' if has_media else None


def _utc(value):
    if not isinstance(value, str) or not UTC_ISO.fullmatch(value):
        raise ValueError('expected UTC timestamp')
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate JSON key')
    return result


def _invalid_constant(value):
    raise ValueError('non-JSON constant')


def _image_url(value):
    if _text(value) is None or any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == '\\' for c in value):
        return False
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return False
    return (url.scheme == 'https' and bool(url.hostname)
            and url.username is None and url.password is None and port in (None, 443))


def _text(value):
    """An optional string that can be written back out as UTF-8 (no lone surrogates)."""
    if not isinstance(value, str):
        return None
    try:
        value.encode('utf-8')
    except UnicodeError:
        return None
    return value


def _web_url(value, hosts=None, schemes=('https',)):
    """Absolute http(s) URL without credentials; optionally limited to exact hosts."""
    if _text(value) is None or any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == '\\' for c in value):
        return False
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return False
    if url.scheme not in schemes or not url.hostname or url.username is not None or url.password is not None:
        return False
    if hosts is not None:
        return url.hostname in hosts and port in (None, 443)
    return True


def _post_ref(value):
    """(id, handle) of a referenced post; the reader builds its URL itself."""
    if not isinstance(value, dict):
        return None
    pid, handle = value.get('id'), value.get('handle')
    if not (isinstance(pid, str) and POST_ID.fullmatch(pid) and isinstance(handle, str) and HANDLE.fullmatch(handle)):
        return None
    return pid, handle


def _clean_quote_media(value, drop):
    """Clean optional quote image_urls / media into public media entries."""
    out, seen = [], set()
    if 'image_urls' in value and value['image_urls'] is not None:
        if not isinstance(value['image_urls'], list):
            drop()
        else:
            for url in value['image_urls']:
                if _image_url(url):
                    if url not in seen:
                        seen.add(url)
                        out.append({'type': 'image', 'url': url})
                else:
                    drop()
    if 'media' in value and value['media'] is not None:
        if not isinstance(value['media'], list):
            drop()
        else:
            for entry in value['media']:
                if isinstance(entry, dict) and entry.get('type') in ('image', 'photo'):
                    url = entry.get('url')
                    if _image_url(url):
                        if url not in seen:
                            seen.add(url)
                            out.append({'type': 'image', 'url': url})
                    else:
                        drop()
                    continue
                cleaned = _clean_media(entry, drop)
                if cleaned is None:
                    drop()
                    continue
                mp4 = (cleaned.get('variants') or [{}])[0].get('url')
                item_media = {
                    'type': 'video' if cleaned['type'] == 'video' else 'gif',
                    'url': mp4 or cleaned['preview_image_url'],
                    'preview_url': cleaned['preview_image_url'],
                }
                if 'duration_ms' in cleaned:
                    item_media['duration_ms'] = cleaned['duration_ms']
                if item_media['url'] not in seen:
                    seen.add(item_media['url'])
                    out.append(item_media)
    return out


def _clean_quote(value, drop):
    """One level of quoted post: {handle, display_name, text, url, published_at, media?}; nested quotes are ignored."""
    ref = _post_ref(value)
    if ref is None:
        return None
    q_media = _clean_quote_media(value, drop)
    raw = _text(value.get('text'))
    if 'text' in value and value['text'] is not None and raw is None:
        drop()
    text = normalize_post_text(raw) if raw is not None else ''
    text = _TCO.sub('', text) if q_media else (_TCO.sub('', text) or text)
    has_text = _has_visible_body(text)
    if not has_text and not q_media:
        return None
    if not has_text:
        text = ''
    pid, handle = ref
    name = value.get('name')
    if name is not None and (_text(name) is None or not name.strip()):
        drop()
        name = None
    published = None
    if value.get('published_at') is not None:
        try:
            published = iso(_utc(value['published_at']))
        except (ValueError, OverflowError):
            drop()
    out = {'handle': handle, 'display_name': name or handle, 'text': text,
           'url': f'https://x.com/{handle}/status/{pid}', 'published_at': published}
    if q_media:
        out['media'] = q_media
    return out


def _clean_reply(value, drop):
    """{handle, text?, url}; a bad or overlong summary drops only the summary."""
    ref = _post_ref(value)
    if ref is None:
        return None
    pid, handle = ref
    out = {'handle': handle}
    if 'text' in value:
        raw = _text(value['text'])
        text = normalize_post_text(raw) if raw is not None else ''
        text = re.sub(r'^(?:@\w+(?:\s+|$))+', '', _TCO.sub('', text) or text).strip()
        if raw is None or len(raw) > REPLY_CHARS:
            drop()
        elif _has_visible_body(text):
            out['text'] = text
    out['url'] = f'https://x.com/{handle}/status/{pid}'
    return out


def _clean_media(value, drop):
    """Video/GIF rows in the shape x._media() reads; no cover means no entry."""
    if not isinstance(value, dict) or value.get('type') not in ('video', 'gif') \
            or not _web_url(value.get('preview_url'), {'pbs.twimg.com'}):
        return None
    out = {'type': 'video' if value['type'] == 'video' else 'animated_gif',
           'preview_image_url': value['preview_url']}
    if 'url' in value:
        url = value['url']
        if _web_url(url, {'video.twimg.com'}) and urlsplit(url).path.endswith('.mp4'):
            out['variants'] = [{'content_type': 'video/mp4', 'url': url}]
        else:
            drop()
    if 'duration_ms' in value:
        if type(value['duration_ms']) is int and value['duration_ms'] >= 0:
            out['duration_ms'] = value['duration_ms']
        else:
            drop()
    return out


def _optional_fields(row, text):
    """Clean v2 optional fields. Any bad field is dropped alone; returns (fields, drop count)."""
    drops = 0

    def drop():
        nonlocal drops
        drops += 1

    out = {}
    author = row.get('author')
    if author is not None:
        if not isinstance(author, dict):
            drop()
        else:
            if 'avatar' in author:
                if _web_url(author['avatar'], {'pbs.twimg.com'}):
                    out['avatar'] = _avatar({'profile_image_url': author['avatar']})
                else:
                    drop()
            if 'verified' in author:
                if isinstance(author['verified'], bool):
                    out['verified'] = author['verified']
                else:
                    drop()
    if 'metrics' in row:
        metrics = row['metrics']
        if not isinstance(metrics, dict):
            drop()
        else:
            for key in METRICS:
                if key not in metrics:
                    continue
                if type(metrics[key]) is int and metrics[key] >= 0:
                    out.setdefault('metrics', {})[key] = metrics[key]
                else:
                    drop()
    if 'media' in row:
        if not isinstance(row['media'], list):
            drop()
        else:
            for entry in row['media']:
                cleaned = _clean_media(entry, drop)
                if cleaned is None:
                    drop()
                else:
                    out.setdefault('media', []).append(cleaned)
    if 'urls' in row:
        if not isinstance(row['urls'], list):
            drop()
        else:
            present = set(SHORT_LINK.findall(text))
            for entry in row['urls']:
                tco = entry.get('tco') if isinstance(entry, dict) else None
                expanded = entry.get('expanded') if isinstance(entry, dict) else None
                if (isinstance(tco, str) and SHORT_LINK.fullmatch(tco) and tco in present
                        and _web_url(expanded, schemes=('http', 'https'))):
                    out.setdefault('urls', {}).setdefault(tco, expanded)
                else:
                    drop()
    for key, clean in (('quote', _clean_quote), ('reply_to', _clean_reply)):
        if row.get(key) is not None:
            value = clean(row[key], drop)
            if value is None:
                drop()
            else:
                out[key] = value
    if 'is_retweet' in row:
        if isinstance(row['is_retweet'], bool):
            out['is_retweet'] = row['is_retweet']
        else:
            drop()
    return out, drops


def _expand_links(text, links):
    """Replace whole t.co tokens only, so t.co/abc never rewrites t.co/abcd."""
    return SHORT_LINK.sub(lambda m: links.get(m.group(0), m.group(0)), text) if links else text


def min_handle_coverage(known_count):
    """Minimum known handles required in a package to guard against truncated dumps."""
    if known_count <= 0:
        return 1
    return min(known_count, max(10, math.ceil(known_count * 0.7)))


def _read_package(directory, name, hour, handles):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags, dir_fd=directory)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError('not a bounded regular file')
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('oversized file')
    batch = json.loads(raw.decode('utf-8'), object_pairs_hook=_object, parse_constant=_invalid_constant)
    if not isinstance(batch, dict) or type(batch.get('schema_version')) is not int or batch['schema_version'] != 1:
        raise ValueError('unsupported schema')
    stamp = _utc(batch.get('generated_at'))
    if not hour <= stamp < hour + HOUR:
        raise ValueError('timestamp does not match package hour')
    seen_raw = set()
    observed = {}
    ignored_checked, ignored_failed = set(), set()
    for key in ('checked_handles', 'failed_handles'):
        values = batch.get(key)
        if not isinstance(values, list):
            raise ValueError('missing handle coverage')
        is_checked = key == 'checked_handles'
        for value in values:
            if not isinstance(value, str) or not value.isascii() or not HANDLE.fullmatch(value):
                raise ValueError('invalid handle')
            low = value.lower()
            if low in seen_raw:
                raise ValueError('repeated handle')
            seen_raw.add(low)
            canonical = handles.get(low)
            if canonical is None:
                (ignored_checked if is_checked else ignored_failed).add(low)
            else:
                observed[canonical] = is_checked
    # Guard against truncated dumps: require at least min(len(known), max(10, ceil(len(known) * 0.7))) matched handles.
    if not observed or len(observed) < min_handle_coverage(len(handles)):
        raise ValueError('incomplete handle coverage')
    rows = batch.get('posts')
    if not isinstance(rows, list):
        raise ValueError('missing posts')
    posts, dropped, ignored_posts = {}, 0, 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('invalid post')
        handle, pid, text, images = (row.get(key) for key in ('handle', 'id', 'text', 'image_urls'))
        if not isinstance(handle, str) or not handle.isascii() or not HANDLE.fullmatch(handle):
            raise ValueError('invalid post')
        low = handle.lower()
        if low in ignored_checked:
            ignored_posts += 1
            continue
        canonical = handles.get(low)
        if (not observed.get(canonical) or not isinstance(pid, str) or not POST_ID.fullmatch(pid)
                or not isinstance(text, str)
                or not isinstance(images, list) or not all(_image_url(url) for url in images)):
            raise ValueError('invalid post')
        text.encode('utf-8')
        published = _utc(row.get('published_at'))
        if row.get('url') != f'https://x.com/{handle}/status/{pid}' or published > stamp + CLOCK_SKEW:
            raise ValueError('invalid post URL or time')
        extras, drops = _optional_fields(row, text)
        dropped += drops
        if extras.pop('is_retweet', False):
            # A repost row is the repost action itself; the original lives only in the quote.
            if 'quote' not in extras:
                continue
            extras['quote'] = dict(extras['quote'], kind='forward')
            text = ''
        links = extras.pop('urls', None)
        # Decide eligibility once, after cleaning, before this ID can claim a version or a quota slot.
        shown = bool(images or extras.get('media') or extras.get('quote'))
        display = _expand_links(display_post_text(normalize_post_text(text), shown), links)
        text = _eligible_body(display, shown)
        if text is None:
            continue
        if pid in posts:
            raise ValueError('duplicate post')
        posts[pid] = (canonical, published, text, images, extras)
    if ignored_checked or ignored_failed or ignored_posts:
        print(
            f'x_inbox: {name} ignored {len(ignored_checked) + len(ignored_failed)} unknown handle(s)'
            f' and {ignored_posts} post(s)',
            file=sys.stderr,
        )
    if dropped:
        print(f'x_inbox: {name} dropped {dropped} invalid optional field(s)', file=sys.stderr)
    return stamp, observed, posts


def _packages(path, now, handles):
    """Yield fully checked packages from newest hour to oldest, with failure codes."""
    try:
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    except OSError:
        yield None, {}, {}, 'x_inbox_invalid'
        return

    # The boundary hour needs its actual generated_at to decide freshness.
    hour = (now + CLOCK_SKEW).replace(minute=0, second=0, microsecond=0)
    oldest = (now - AGE).replace(minute=0, second=0, microsecond=0)
    try:
        while hour >= oldest:
            name = hour.strftime('x-posts-%Y%m%dT%H00Z.json')
            try:
                made, checked, rows = _read_package(directory, name, hour, handles)
                if made < now - AGE:
                    yield made, {}, {}, 'x_dump_stale'
                elif made <= now + CLOCK_SKEW:
                    yield made, checked, rows, None
                else:
                    yield None, {}, {}, 'x_inbox_invalid'
                del rows
            except FileNotFoundError:
                pass
            except (OSError, ValueError, OverflowError, RecursionError):
                yield None, {}, {}, 'x_inbox_invalid'
            hour -= HOUR
    finally:
        os.close(directory)


def _is_short_other_reply(handle, text, has_media_or_quote, reply_to):
    """True when a post is a pure short reply to another account (demoted to priority=0)."""
    if has_media_or_quote or not isinstance(handle, str) or not handle or not isinstance(reply_to, dict):
        return False
    target = reply_to.get('handle')
    if not isinstance(target, str) or not target or target.lower() == handle.lower():
        return False
    clean = _TRAILING_TCO.sub('', _LEADING_MENTIONS.sub('', (text or '').strip())).strip()
    eff_len = len(clean) + len(_CJK.findall(clean))
    return eff_len <= SHORT_OTHER_REPLY_EFF_LEN


@dataclass(frozen=True)
class _Candidate:
    handle: str
    published: datetime
    version: datetime | None
    card: dict | None = None
    text: str = ''
    images: tuple = ()
    extras: dict | None = None
    priority: int = 1

    def order_key(self, pid):
        return self.priority, self.published, pid


def _index_cache(cached, handles):
    by_source = {source_id('x', handle): handle for handle in handles.values()}
    result = {}
    floor = datetime.min.replace(tzinfo=timezone.utc)
    for item in cached:
        sid, _, pid = item['id'].partition(':')
        handle = by_source.get(sid)
        published = parse_time(item.get('x_published_at') or item.get('published_at'))
        if handle is None or not POST_ID.fullmatch(pid) or published is None:
            continue
        blogger = item.get('blogger') or {}
        body = item.get('body') or item.get('summary') or ''
        has_media_or_quote = bool(item.get('image') or blogger.get('media') or blogger.get('quote'))
        display = _eligible_body(body, has_media_or_quote)
        if display is None:
            continue
        if not display:
            item = dict(item, body='', summary='')
        version = parse_time(item.get('x_package_at'))
        priority = 0 if _is_short_other_reply(handle, display, has_media_or_quote, blogger.get('reply_to')) else 1
        previous = result.get(pid)
        # Break ties deterministically if migrating an already-duplicated snapshot.
        if previous is None or (version or floor, handle) > (previous.version or floor, previous.handle):
            result[pid] = _Candidate(handle, published, version, card=item, priority=priority)
    return result


def read_inbox(path, platform, now, fetched_at, limit, cached):
    """Validate whole packages, select globally by native ID, then rank per author."""
    now = now.astimezone(timezone.utc)
    handles = {a['handle'].lower(): a['handle'] for a in platform['accounts']}
    remaining_cache = _index_cache(cached, handles)
    stamp, stale_stamp, observed, reason = None, None, {}, 'x_dump_missing'
    successes, seen = {}, set()
    winners = {handle: [] for handle in handles.values()}

    def keep_top():
        for handle, candidates in winners.items():
            winners[handle] = nlargest(limit, candidates, key=lambda entry: entry[1].order_key(entry[0]))

    for made, checked, rows, error in _packages(path, now, handles):
        if error == 'x_dump_stale':
            if reason == 'x_dump_missing':
                stale_stamp, reason = made, error
        elif error:
            reason = error
        else:
            if stamp is None:
                stamp, observed = made, checked
            for handle, succeeded in checked.items():
                if succeeded:
                    successes.setdefault(handle, made)
            for pid, (handle, published, text, images, extras) in rows.items():
                if pid in seen:
                    continue
                seen.add(pid)
                # This is the newest valid package for this ID, regardless of author.
                # Resolve it against the cached version before putting it in any quota.
                candidate = remaining_cache.pop(pid, None)
                if (candidate is None or candidate.version is None or candidate.version < made
                        or (candidate.version == made and not candidate.card.get('x_published_at'))):
                    has_media_or_quote = bool(images or extras.get('media') or extras.get('quote'))
                    priority = 0 if _is_short_other_reply(
                        handle, text, has_media_or_quote, extras.get('reply_to'),
                    ) else 1
                    candidate = _Candidate(
                        handle, published, made, text=text, images=tuple(images), extras=extras, priority=priority,
                    )
                winners[candidate.handle].append((pid, candidate))
            keep_top()
        del rows
    for pid, candidate in remaining_cache.items():
        winners[candidate.handle].append((pid, candidate))
    keep_top()

    users = {a['handle']: {'id': a['handle'], 'username': a['handle'], 'name': a['name']}
             for a in platform['accounts']}
    raw_posts, media, package_times, publication_times, cards_by_id, extras = {}, {}, {}, {}, {}, {}
    for handle, candidates in winners.items():
        for pid, candidate in candidates:
            if candidate.card is not None:
                cards_by_id[pid] = candidate.card
                continue
            package_times[pid] = candidate.version.isoformat()
            publication_times[pid] = candidate.published.isoformat()
            extras[pid] = candidate.extras or {}
            keys = [f'{pid}:{i}' for i in range(len(candidate.images))]
            media.update((key, {'type': 'photo', 'url': url}) for key, url in zip(keys, candidate.images))
            for index, video in enumerate(extras[pid].get('media', ())):
                keys.append(f'{pid}:v{index}')
                media[keys[-1]] = video
            raw_posts[pid] = {'id': pid, 'author_id': handle, 'created_at': candidate.published.isoformat(),
                              'text': candidate.text, '_main': True, 'attachments': {'media_keys': keys}}
    for items in x_posts((raw_posts, users, media), platform, fetched_at, limit, prepared_text=True).values():
        for item in items:
            pid = item['id'].partition(':')[2]
            item['x_package_at'] = package_times[pid]
            item['x_published_at'] = publication_times[pid]
            # Cleaned v2 fields go straight onto the card; nothing is added to users or raw_posts.
            item['blogger'].update((key, extras[pid][key]) for key in ('avatar', 'verified', 'metrics', 'quote', 'reply_to')
                                   if key in extras[pid])
            if item.get('image') is None:
                q_media = (item['blogger'].get('quote') or {}).get('media') or []
                first = next((m for m in q_media if m.get('type') == 'image'), None) or next(
                    (m for m in q_media if m.get('preview_url')), None)
                if first:
                    item['image'] = {'url': first.get('preview_url') or first['url']}
            cards_by_id[pid] = item
    missing = [pid for candidates in winners.values() for pid, _ in candidates if pid not in cards_by_id]
    if missing:
        print(f'x_inbox: skipped {len(missing)} post(s) without a card: {", ".join(sorted(missing))}', file=sys.stderr)
    cards = {handle: [cards_by_id[pid] for pid, _ in candidates if pid in cards_by_id]
             for handle, candidates in winners.items()}
    if stamp is None:
        return (stale_stamp if reason == 'x_dump_stale' else None), {}, {}, cards, reason
    return stamp, observed, successes, cards, None
