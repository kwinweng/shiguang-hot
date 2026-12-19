"""Persistent first_seen baseline and article publication-date fallback helpers (B3)."""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[3]
BEIJING = ZoneInfo('Asia/Shanghai')
DEFAULT_FIRST_SEEN_PATH = ROOT / 'var' / 'rebang' / 'cache' / 'first_seen.json'
FIRST_SEEN_SCHEMA = 'rebang.first-seen/1'

_TRACKING_PARAMS = frozenset((
    'fbclid', 'gclid', 'mc_cid', 'mc_eid', 'ref', 'ref_src', 'spm',
))
_DATE_ONLY = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_META_DATE_SELECTORS = (
    ('meta', {'property': re.compile(r'^(?:article:published_time|og:article:published_time)$', re.I)}),
    ('meta', {'name': re.compile(r'^(?:article:published_time|pubdate|publishdate|publish_date|dc\.date\.issued|date)$', re.I)}),
    ('meta', {'itemprop': re.compile(r'^datePublished$', re.I)}),
)


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=BEIJING)


def _iso(moment: datetime) -> str:
    return _aware(moment).astimezone(BEIJING).isoformat(timespec='seconds')


def parse_timestamp(value, *, require_timezone: bool = False) -> datetime | None:
    if isinstance(value, datetime):
        if require_timezone and value.tzinfo is None:
            return None
        return _aware(value).astimezone(BEIJING)
    text = str(value or '').strip()
    if not text:
        return None
    if _DATE_ONLY.fullmatch(text):
        if require_timezone:
            return None
        try:
            d = date.fromisoformat(text)
        except ValueError:
            return None
        return datetime(d.year, d.month, d.day, tzinfo=BEIJING)
    try:
        moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    if require_timezone and moment.tzinfo is None:
        return None
    return _aware(moment).astimezone(BEIJING)


def normalize_url(url: str) -> str:
    """Canonicalize a URL for first_seen storage and deduplication."""
    raw = str(url or '').strip()
    if not raw:
        return ''
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw
    scheme = parts.scheme.lower()
    host = (parts.hostname or '').lower().removesuffix('.')
    if not scheme or not host:
        return raw
    try:
        port = parts.port
    except ValueError:
        port = None
    default_port = (scheme == 'https' and port == 443) or (scheme == 'http' and port == 80)
    netloc = host if (port is None or default_port) else f'{host}:{port}'
    path = parts.path or '/'
    if path != '/' and path.endswith('/'):
        path = path.rstrip('/')
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith('utm_') and k.lower() not in _TRACKING_PARAMS
    ]
    query_pairs.sort()
    query = urlencode(query_pairs)
    return urlunsplit((scheme, netloc, path, query, ''))


class FirstSeenStore:
    """Atomic JSON store recording per-source URL first-seen timestamps and baseline suppression."""

    def __init__(self, path: str | Path | None = None):
        target = Path(path) if path is not None else DEFAULT_FIRST_SEEN_PATH
        if target.suffix.lower() != '.json':
            target = target / 'first_seen.json'
        self.path = target
        self._sources: dict[str, dict[str, dict]] = {}
        self._dirty = False
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            payload = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return
        raw_sources = payload.get('sources') if isinstance(payload, dict) else None
        if not isinstance(raw_sources, dict):
            return
        for sid, entries in raw_sources.items():
            if not isinstance(sid, str) or not isinstance(entries, dict):
                continue
            bucket: dict[str, dict] = {}
            for url, rec in entries.items():
                if not isinstance(url, str):
                    continue
                if isinstance(rec, str):
                    bucket[url] = {'first_seen': rec, 'baseline_only': False}
                elif isinstance(rec, dict) and isinstance(rec.get('first_seen'), str):
                    bucket[url] = dict(rec)
            if bucket:
                self._sources[sid] = bucket

    def has_source(self, source_id: str) -> bool:
        return bool(self._sources.get(source_id))

    def get_entry(self, source_id: str, url: str) -> dict | None:
        key = normalize_url(url)
        if not key:
            return None
        rec = (self._sources.get(source_id) or {}).get(key)
        return dict(rec) if isinstance(rec, dict) else None

    def get(self, source_id: str, url: str) -> str | None:
        rec = self.get_entry(source_id, url)
        return rec.get('first_seen') if rec else None

    def record(self, source_id: str, url: str, seen_at_iso: str, *, baseline_only: bool = False) -> dict:
        key = normalize_url(url)
        if not key:
            return {'first_seen': seen_at_iso, 'baseline_only': bool(baseline_only)}
        bucket = self._sources.setdefault(source_id, {})
        existing = bucket.get(key)
        if existing is not None:
            return dict(existing)
        rec = {'first_seen': seen_at_iso, 'baseline_only': bool(baseline_only)}
        bucket[key] = rec
        self._dirty = True
        return dict(rec)

    def set_article_meta(self, source_id: str, url: str, *, published_at: str | None = None,
                         published_at_verified: bool | None = None, title: str | None = None) -> None:
        key = normalize_url(url)
        if not key:
            return
        bucket = self._sources.setdefault(source_id, {})
        existing = bucket.get(key)
        if existing is None:
            return
        changed = False
        if published_at and existing.get('article_published_at') != published_at:
            existing['article_published_at'] = published_at
            changed = True
        if published_at_verified is not None and existing.get('article_published_at_verified') != bool(published_at_verified):
            existing['article_published_at_verified'] = bool(published_at_verified)
            changed = True
        if title and existing.get('article_title') != title:
            existing['article_title'] = title
            changed = True
        if changed:
            self._dirty = True

    def save(self) -> None:
        if not self._dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + '.tmp')
        payload = {'schema': FIRST_SEEN_SCHEMA, 'sources': self._sources}
        tmp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding='utf-8')
        os.replace(tmp, self.path)
        self._dirty = False


def apply_discovery_baseline(
    entries,
    *,
    since=None,
    initial_backfill_limit: int = 5,
    first_seen_store: FirstSeenStore | None = None,
    now=None,
    source_id: str = 'default',
):
    """Apply shared B3 discovery baseline rules to undated/discovery entries.

    Rules:
    - Entries with a trusted publication date (not needing fallback and not from sitemap lastmod)
      are compared against ``since`` when provided.
    - Undated entries never receive ``lastmod`` as ``published_at`` and never overwrite an existing
      ``first_seen`` timestamp with ``now``.
    - On the first run (empty baseline for ``source_id``), at most ``initial_backfill_limit``
      undated entries are admitted; all remaining entries are recorded as ``baseline_only`` so
      historical archives are never backfilled on subsequent runs.
    """
    now_dt = _aware(now).astimezone(BEIJING) if isinstance(now, datetime) else datetime.now(BEIJING)
    now_iso = _iso(now_dt)
    since_dt = parse_timestamp(since) if since else None
    has_history = first_seen_store.has_source(source_id) if first_seen_store is not None else False
    backfill_limit = max(0, int(initial_backfill_limit))
    backfill_used = 0
    admitted = []

    for raw in entries or ():
        entry = dict(raw)
        url = entry.get('url') or ''
        ts_from_lastmod = bool(entry.pop('ts_from_lastmod', False))
        if ts_from_lastmod:
            entry['ts'] = None
            entry['needs_date_fallback'] = True
            entry['published_at_verified'] = False

        trusted_dt = None
        if not entry.get('needs_date_fallback'):
            trusted_dt = parse_timestamp(entry.get('ts'))

        if trusted_dt is not None:
            if since_dt is not None and trusted_dt < since_dt:
                if first_seen_store is not None and url:
                    first_seen_store.record(source_id, url, now_iso, baseline_only=True)
                continue
            if first_seen_store is not None and url:
                rec = first_seen_store.record(source_id, url, now_iso, baseline_only=False)
                entry.setdefault('first_seen', rec['first_seen'])
            admitted.append(entry)
            continue

        entry['ts'] = None
        entry['needs_date_fallback'] = True
        entry['published_at_verified'] = False
        existing = first_seen_store.get_entry(source_id, url) if (first_seen_store is not None and url) else None

        if existing is not None:
            if existing.get('baseline_only'):
                continue
            cached_pub = existing.get('article_published_at')
            if cached_pub:
                cached_dt = parse_timestamp(cached_pub)
                if since_dt is not None and cached_dt is not None and cached_dt < since_dt:
                    continue
                entry['article_published_at'] = cached_pub
                entry['article_published_at_verified'] = bool(existing.get('article_published_at_verified'))
            if existing.get('article_title') and entry.get('needs_title_fallback'):
                entry['title'] = existing['article_title']
                entry['needs_title_fallback'] = False
            entry['first_seen'] = existing['first_seen']
            admitted.append(entry)
            continue

        if not has_history:
            if backfill_used < backfill_limit:
                backfill_used += 1
                if first_seen_store is not None and url:
                    rec = first_seen_store.record(source_id, url, now_iso, baseline_only=False)
                    entry['first_seen'] = rec['first_seen']
                else:
                    entry['first_seen'] = now_iso
                admitted.append(entry)
            elif first_seen_store is not None and url:
                first_seen_store.record(source_id, url, now_iso, baseline_only=True)
        else:
            if first_seen_store is not None and url:
                rec = first_seen_store.record(source_id, url, now_iso, baseline_only=False)
                entry['first_seen'] = rec['first_seen']
            else:
                entry['first_seen'] = now_iso
            admitted.append(entry)

    return admitted


def _iter_json_ld_dates(obj):
    if isinstance(obj, dict):
        val = obj.get('datePublished')
        if isinstance(val, str) and val.strip():
            yield val.strip()
        graph = obj.get('@graph')
        if isinstance(graph, list):
            for node in graph:
                yield from _iter_json_ld_dates(node)
        for key in ('mainEntity', 'mainEntityOfPage'):
            nested = obj.get(key)
            if isinstance(nested, (dict, list)):
                yield from _iter_json_ld_dates(nested)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_json_ld_dates(item)


def extract_article_published_at(html: str) -> tuple[str | None, bool]:
    """Extract publication timestamp from article <meta> tags or JSON-LD datePublished.

    Deliberately ignores dateModified / article:modified_time so edits do not resurrect old posts.
    Returns (beijing_iso, verified_timezone_bool) or (None, False).
    """
    if not isinstance(html, str) or not html.strip():
        return None, False
    soup = BeautifulSoup(html, 'html.parser')
    candidates: list[str] = []
    for tag_name, attrs in _META_DATE_SELECTORS:
        for tag in soup.find_all(tag_name, attrs=attrs):
            content = (tag.get('content') or '').strip()
            if content:
                candidates.append(content)
    for script in soup.find_all('script', attrs={'type': re.compile(r'application/ld\+json', re.I)}):
        raw = (script.string or script.get_text() or '').strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        candidates.extend(_iter_json_ld_dates(data))
    for time_tag in soup.find_all('time', attrs={'itemprop': re.compile(r'^datePublished$', re.I)}):
        dt = (time_tag.get('datetime') or time_tag.get_text(strip=True) or '').strip()
        if dt:
            candidates.append(dt)
    for raw in candidates:
        moment = parse_timestamp(raw, require_timezone=False)
        if moment is not None:
            verified = parse_timestamp(raw, require_timezone=True) is not None
            return _iso(moment), verified
    return None, False


def extract_article_title(html: str) -> str | None:
    """Extract a clean title from article HTML (<meta og:title>, <h1>, <title>)."""
    if not isinstance(html, str) or not html.strip():
        return None
    soup = BeautifulSoup(html, 'html.parser')
    for attrs in (
        {'property': re.compile(r'^og:title$', re.I)},
        {'name': re.compile(r'^twitter:title$', re.I)},
    ):
        tag = soup.find('meta', attrs=attrs)
        if tag:
            val = re.sub(r'\s+', ' ', str(tag.get('content') or '')).strip()
            if val:
                return val
    for tag_name in ('h1', 'title'):
        tag = soup.find(tag_name)
        if tag:
            val = re.sub(r'\s+', ' ', tag.get_text(' ', strip=True)).strip()
            if val:
                return val
    return None
