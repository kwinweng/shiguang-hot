"""Read immutable, hourly X deliveries without scanning or writing the inbox."""
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from heapq import nlargest
from unicodedata import category
from urllib.parse import urlsplit

from . import X_STALE_HOURS
from .common import parse_time, source_id
from .x import display_post_text, normalize_post_text, x_posts

MAX_BYTES = 5 * 1024 * 1024
HOUR = timedelta(hours=1)
AGE = timedelta(hours=X_STALE_HOURS)
CLOCK_SKEW = timedelta(minutes=5)
POST_ID = re.compile(r'[0-9]{1,20}')
UTC_ISO = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|\+00:00)')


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
    if not isinstance(value, str) or any(c.isspace() or ord(c) < 32 or c == '\\' for c in value):
        return False
    value.encode('utf-8')
    url = urlsplit(value)
    return url.scheme == 'https' and bool(url.hostname) and url.username is None and url.port in (None, 443)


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
    observed = {}
    for key in ('checked_handles', 'failed_handles'):
        values = batch.get(key)
        if not isinstance(values, list):
            raise ValueError('missing handle coverage')
        for value in values:
            handle = handles.get(value.lower()) if isinstance(value, str) and value.isascii() else None
            if handle is None or handle in observed:
                raise ValueError('unknown or repeated handle')
            observed[handle] = key == 'checked_handles'
    if len(observed) != len(handles):
        raise ValueError('incomplete handle coverage')
    rows = batch.get('posts')
    if not isinstance(rows, list):
        raise ValueError('missing posts')
    posts = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('invalid post')
        handle, pid, text, images = (row.get(key) for key in ('handle', 'id', 'text', 'image_urls'))
        canonical = handles.get(handle.lower()) if isinstance(handle, str) and handle.isascii() else None
        if (not observed.get(canonical) or not isinstance(pid, str) or not POST_ID.fullmatch(pid)
                or not isinstance(text, str)
                or not isinstance(images, list) or not all(_image_url(url) for url in images)):
            raise ValueError('invalid post')
        text.encode('utf-8')
        published = _utc(row.get('published_at'))
        if row.get('url') != f'https://x.com/{handle}/status/{pid}' or published > stamp + CLOCK_SKEW:
            raise ValueError('invalid post URL or time')
        # Decide eligibility once, before this ID can claim a version or a quota slot.
        display = display_post_text(normalize_post_text(text), bool(images))
        text = _eligible_body(display, bool(images))
        if text is None:
            continue
        if pid in posts:
            raise ValueError('duplicate post')
        posts[pid] = (canonical, published, text, images)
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


@dataclass(frozen=True)
class _Candidate:
    handle: str
    published: datetime
    version: datetime | None
    card: dict | None = None
    text: str = ''
    images: tuple = ()

    def order_key(self, pid):
        return self.published, pid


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
        display = _eligible_body(body, bool(item.get('image') or blogger.get('media') or blogger.get('quote')))
        if display is None:
            continue
        if not display:
            item = dict(item, body='', summary='')
        version = parse_time(item.get('x_package_at'))
        previous = result.get(pid)
        # Break ties deterministically if migrating an already-duplicated snapshot.
        if previous is None or (version or floor, handle) > (previous.version or floor, previous.handle):
            result[pid] = _Candidate(handle, published, version, card=item)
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
            for pid, (handle, published, text, images) in rows.items():
                if pid in seen:
                    continue
                seen.add(pid)
                # This is the newest valid package for this ID, regardless of author.
                # Resolve it against the cached version before putting it in any quota.
                candidate = remaining_cache.pop(pid, None)
                if (candidate is None or candidate.version is None or candidate.version < made
                        or (candidate.version == made and not candidate.card.get('x_published_at'))):
                    candidate = _Candidate(handle, published, made, text=text, images=tuple(images))
                winners[candidate.handle].append((pid, candidate))
            keep_top()
        del rows
    for pid, candidate in remaining_cache.items():
        winners[candidate.handle].append((pid, candidate))
    keep_top()

    users = {a['handle']: {'id': a['handle'], 'username': a['handle'], 'name': a['name']}
             for a in platform['accounts']}
    raw_posts, media, package_times, publication_times, cards_by_id = {}, {}, {}, {}, {}
    for handle, candidates in winners.items():
        for pid, candidate in candidates:
            if candidate.card is not None:
                cards_by_id[pid] = candidate.card
                continue
            package_times[pid] = candidate.version.isoformat()
            publication_times[pid] = candidate.published.isoformat()
            keys = [f'{pid}:{i}' for i in range(len(candidate.images))]
            media.update((key, {'type': 'photo', 'url': url}) for key, url in zip(keys, candidate.images))
            raw_posts[pid] = {'id': pid, 'author_id': handle, 'created_at': candidate.published.isoformat(),
                              'text': candidate.text, '_main': True, 'attachments': {'media_keys': keys}}
    for items in x_posts((raw_posts, users, media), platform, fetched_at, limit, prepared_text=True).values():
        for item in items:
            pid = item['id'].partition(':')[2]
            item['x_package_at'] = package_times[pid]
            item['x_published_at'] = publication_times[pid]
            cards_by_id[pid] = item
    cards = {handle: [cards_by_id[pid] for pid, _ in candidates] for handle, candidates in winners.items()}
    if stamp is None:
        return (stale_stamp if reason == 'x_dump_stale' else None), {}, {}, cards, reason
    return stamp, observed, successes, cards, None
