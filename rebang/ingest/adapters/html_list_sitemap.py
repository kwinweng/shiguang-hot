"""HTML list and Sitemap discovery adapters with host allowlisting and B3 anti-backfill."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from rebang.ingest.adapters.first_seen import (
    BEIJING,
    FirstSeenStore,
    apply_discovery_baseline,
    normalize_url,
    parse_timestamp,
)
from shiguang.ingest import http

_DOCTYPE_OR_ENTITY_RE = re.compile(rb'<!\s*(?:DOCTYPE|ENTITY)\b', re.I)
_MAX_CHILD_SITEMAPS = 20
_EPOCH_MIN = datetime(1970, 1, 1, tzinfo=timezone.utc).astimezone(BEIJING)


def _local_tag(tag: str) -> str:
    if '}' in tag:
        return tag.rsplit('}', 1)[1].lower()
    return tag.lower()


def _slug_title(url: str) -> str:
    path = unquote(urlsplit(url).path or '').strip('/')
    segment = path.rsplit('/', 1)[-1] if path else urlsplit(url).hostname or ''
    segment = re.sub(r'\.(?:html?|php|aspx?|md|ipynb)$', '', segment, flags=re.I)
    words = re.sub(r'[-_]+', ' ', segment).strip()
    return words or urlsplit(url).hostname or 'Untitled'


def _safe_xml_root(xml_bytes: bytes | str) -> ET.Element:
    raw = xml_bytes.encode('utf-8') if isinstance(xml_bytes, str) else bytes(xml_bytes)
    if _DOCTYPE_OR_ENTITY_RE.search(raw):
        raise ValueError('unsafe_xml: DOCTYPE/ENTITY forbidden')
    return ET.fromstring(raw)


def parse_sitemap_xml(xml_bytes: bytes | str) -> tuple[str, list[dict]]:
    """Parse a <urlset> or <sitemapindex> XML document safely (blocks DOCTYPE/ENTITY)."""
    root = _safe_xml_root(xml_bytes)
    kind = _local_tag(root.tag)
    if kind not in ('urlset', 'sitemapindex'):
        raise ValueError(f'not a sitemap: {kind}')
    child_tag = 'url' if kind == 'urlset' else 'sitemap'
    rows: list[dict] = []
    for node in root:
        if _local_tag(node.tag) != child_tag:
            continue
        loc = ''
        lastmod = None
        for sub in node:
            sub_name = _local_tag(sub.tag)
            text = (sub.text or '').strip()
            if sub_name == 'loc' and text:
                loc = text
            elif sub_name == 'lastmod' and text:
                lastmod = text
        if loc:
            rows.append({'url': loc, 'lastmod': lastmod})
    return kind, rows


def _lastmod_sort_key(row: dict) -> tuple[int, datetime]:
    dt = parse_timestamp(row.get('lastmod')) if row.get('lastmod') else None
    return (1, dt) if dt is not None else (0, _EPOCH_MIN)


def _filter_sitemap_urls(rows, *, allowed_hosts, url_pattern=None, exclude_pattern=None):
    url_re = re.compile(url_pattern) if isinstance(url_pattern, str) else url_pattern
    excl_re = re.compile(exclude_pattern) if isinstance(exclude_pattern, str) else exclude_pattern
    deduped: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        raw_url = (row.get('url') or '').strip()
        try:
            http.validate_public_https_url(raw_url, allowed_hosts=allowed_hosts)
        except http.FetchFailure:
            continue
        if url_re and not url_re.search(raw_url):
            continue
        if excl_re and excl_re.search(raw_url):
            continue
        norm = normalize_url(raw_url)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        deduped.append({'url': raw_url, 'lastmod': row.get('lastmod')})
    deduped.sort(key=_lastmod_sort_key, reverse=True)
    return deduped


def parse_sitemap(xml_bytes: bytes | str, *, allowed_hosts, url_pattern=None, exclude_pattern=None,
                  max_items: int | None = None) -> list[dict]:
    """Pure sitemap <urlset> parser: validates hosts, sorts by lastmod desc, never writes lastmod to ts."""
    kind, rows = parse_sitemap_xml(xml_bytes)
    if kind != 'urlset':
        raise ValueError('expected urlset')
    filtered = _filter_sitemap_urls(rows, allowed_hosts=allowed_hosts,
                                    url_pattern=url_pattern, exclude_pattern=exclude_pattern)
    if max_items is not None:
        filtered = filtered[:max(0, int(max_items))]
    out = []
    for row in filtered:
        url = row['url']
        out.append({
            'id': normalize_url(url),
            'ts': None,
            'needs_date_fallback': True,
            'published_at_verified': False,
            'title': _slug_title(url),
            'needs_title_fallback': True,
            'summary': '',
            'url': url,
            'image': None,
            'lastmod': row.get('lastmod'),
        })
    return out


def collect_sitemap(source: dict, *, fetch_fn, now, first_seen_store: FirstSeenStore | None = None,
                    budget_check=None) -> list[dict]:
    """Fetch and parse a sitemap or 1-level sitemapindex with host allowlist and discovery baseline.

    G3: Checks ``budget_check()`` before each child sitemap fetch so budget exhaustion aborts immediately.
    N1 (replaces over-broad G4):
      - Tracks ``failed_sitemaps`` per source in ``FirstSeenStore``.
      - Only a child sitemap previously recorded in ``failed_sitemaps`` suppresses its unseen URLs as
        ``baseline_only`` upon first recovery (and is then cleared from ``failed_sitemaps``).
      - Healthy sibling child sitemaps admit new articles normally even if another sibling fails this round.
      - Brand-new child sitemaps (never failed, never completed) appearing after source history exists
        admit up to ``initial_backfill_limit`` newest unseen URLs (by ``lastmod`` desc) and record the rest
        as ``baseline_only``.
    """
    cfg = source.get('adapter_config') or {}
    allowed_hosts = list(source.get('article_hosts') or ())
    if not allowed_hosts:
        raise ValueError(f"{source.get('id')}: sitemap requires non-empty article_hosts")
    source_host = urlsplit(source['url']).hostname
    sitemap_hosts = list(dict.fromkeys(allowed_hosts + ([source_host] if source_host else [])))
    if budget_check is not None:
        budget_check()
    raw = fetch_fn(source['url'], allowed_hosts=sitemap_hosts, max_bytes=http.DEFAULT_MAX_PAGE_BYTES)
    kind, rows = parse_sitemap_xml(raw)
    all_url_rows: list[dict] = []
    succeeded_children: list[str] = []
    failed_children: list[str] = []
    url_pattern = cfg.get('url_pattern')
    exclude_pattern = cfg.get('exclude_pattern')
    backfill_limit = max(0, int(cfg.get('initial_backfill_limit', 5)))
    prior_has_history = first_seen_store.has_source(source['id']) if first_seen_store is not None else False
    prior_completed = first_seen_store.completed_sitemaps(source['id']) if first_seen_store is not None else set()
    prior_failed = first_seen_store.failed_sitemaps(source['id']) if first_seen_store is not None else set()

    if kind == 'urlset':
        all_url_rows = rows
    else:
        # Depth strictly limited to 1: child sitemaps that are themselves sitemapindex are ignored.
        child_sitemaps = sorted(rows, key=_lastmod_sort_key, reverse=True)[:_MAX_CHILD_SITEMAPS]
        for child in child_sitemaps:
            if budget_check is not None:
                budget_check()
            child_url = child['url']
            child_norm = normalize_url(child_url)
            try:
                http.validate_public_https_url(child_url, allowed_hosts=sitemap_hosts)
            except http.FetchFailure:
                continue
            try:
                child_raw = fetch_fn(child_url, allowed_hosts=sitemap_hosts, max_bytes=http.DEFAULT_MAX_PAGE_BYTES)
                child_kind, child_rows = parse_sitemap_xml(child_raw)
            except (http.FetchFailure, ValueError, ET.ParseError):
                failed_children.append(child_url)
                continue
            if child_kind == 'urlset':
                succeeded_children.append(child_url)
                recovering_child = child_norm in prior_failed
                new_child = (not recovering_child) and prior_has_history and (child_norm not in prior_completed)
                if recovering_child:
                    for r in child_rows:
                        row_copy = dict(r)
                        row_copy['_baseline_only_new'] = True
                        all_url_rows.append(row_copy)
                elif new_child:
                    child_filtered = _filter_sitemap_urls_with_flags(
                        child_rows,
                        allowed_hosts=allowed_hosts,
                        url_pattern=url_pattern,
                        exclude_pattern=exclude_pattern,
                    )
                    unseen_admitted = 0
                    for r in child_filtered:
                        row_copy = dict(r)
                        already_known = (
                            first_seen_store is not None
                            and first_seen_store.get_entry(source['id'], r['url']) is not None
                        )
                        if not already_known:
                            if unseen_admitted < backfill_limit:
                                unseen_admitted += 1
                                row_copy['_backfill_admitted_new'] = True
                            else:
                                row_copy['_baseline_only_new'] = True
                        all_url_rows.append(row_copy)
                else:
                    all_url_rows.extend(dict(r) for r in child_rows)

    filtered = _filter_sitemap_urls_with_flags(
        all_url_rows,
        allowed_hosts=allowed_hosts,
        url_pattern=url_pattern,
        exclude_pattern=exclude_pattern,
    )
    discovered = [
        {
            'id': normalize_url(row['url']),
            'ts': None,
            'needs_date_fallback': True,
            'published_at_verified': False,
            'title': _slug_title(row['url']),
            'needs_title_fallback': True,
            'summary': '',
            'url': row['url'],
            'image': None,
            'lastmod': row.get('lastmod'),
            **({'_baseline_only_new': True} if row.get('_baseline_only_new') else {}),
            **({'_backfill_admitted_new': True} if row.get('_backfill_admitted_new') else {}),
        }
        for row in filtered
    ]
    admitted = apply_discovery_baseline(
        discovered,
        source_id=source['id'],
        since=cfg.get('since'),
        initial_backfill_limit=backfill_limit,
        first_seen_store=first_seen_store,
        now=now,
        baseline_only_new=False,
    )
    if first_seen_store is not None:
        for child_url in failed_children:
            first_seen_store.mark_sitemap_failed(source['id'], child_url)
        for child_url in succeeded_children:
            first_seen_store.mark_sitemap_completed(source['id'], child_url)
    max_items = cfg.get('max_items_per_run', 5)
    return _cap_admitted(admitted, max_items)


def _filter_sitemap_urls_with_flags(rows, *, allowed_hosts, url_pattern=None, exclude_pattern=None):
    url_re = re.compile(url_pattern) if isinstance(url_pattern, str) else url_pattern
    excl_re = re.compile(exclude_pattern) if isinstance(exclude_pattern, str) else exclude_pattern
    by_norm: dict[str, dict] = {}
    for row in rows:
        raw_url = (row.get('url') or '').strip()
        try:
            http.validate_public_https_url(raw_url, allowed_hosts=allowed_hosts)
        except http.FetchFailure:
            continue
        if url_re and not url_re.search(raw_url):
            continue
        if excl_re and excl_re.search(raw_url):
            continue
        norm = normalize_url(raw_url)
        if not norm:
            continue
        row_baseline = bool(row.get('_baseline_only_new'))
        row_backfill = bool(row.get('_backfill_admitted_new'))
        existing = by_norm.get(norm)
        if existing is not None:
            if _lastmod_sort_key(row) > _lastmod_sort_key(existing):
                existing['lastmod'] = row.get('lastmod')
            if not row_baseline and existing.get('_baseline_only_new'):
                existing.pop('_baseline_only_new', None)
            if row_backfill:
                existing['_backfill_admitted_new'] = True
            continue
        item = {'url': raw_url, 'lastmod': row.get('lastmod')}
        if row_baseline:
            item['_baseline_only_new'] = True
        if row_backfill:
            item['_backfill_admitted_new'] = True
        by_norm[norm] = item
    deduped = list(by_norm.values())
    deduped.sort(key=_lastmod_sort_key, reverse=True)
    return deduped


def parse_html_list(html: str | bytes, *, base_url: str, allowed_hosts, link_selector: str | None = None,
                    url_pattern=None, exclude_pattern=None, max_items: int | None = None) -> list[dict]:
    """Extract article links from an HTML listing page, enforcing host allowlist and dedup."""
    if isinstance(html, (bytes, bytearray)):
        html = html.decode('utf-8', 'replace')
    url_re = re.compile(url_pattern) if isinstance(url_pattern, str) else url_pattern
    excl_re = re.compile(exclude_pattern) if isinstance(exclude_pattern, str) else exclude_pattern
    soup = BeautifulSoup(html or '', 'html.parser')
    nodes = soup.select(link_selector) if link_selector else soup.select('a[href]')
    seen: set[str] = set()
    out: list[dict] = []
    for node in nodes:
        anchor = node if (node.name == 'a' and node.get('href')) else node.find('a', href=True)
        if anchor is None:
            continue
        href = str(anchor.get('href') or '').strip()
        if not href or href.startswith('#'):
            continue
        try:
            full_url = urljoin(base_url, href)
            http.validate_public_https_url(full_url, allowed_hosts=allowed_hosts)
        except (ValueError, http.FetchFailure):
            continue
        if url_re and not url_re.search(full_url):
            continue
        if excl_re and excl_re.search(full_url):
            continue
        norm = normalize_url(full_url)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        heading = anchor.find(['h1', 'h2', 'h3', 'h4']) or (node.find(['h1', 'h2', 'h3', 'h4']) if node is not anchor else None)
        raw_title = (
            (heading.get_text(' ', strip=True) if heading else '')
            or anchor.get_text(' ', strip=True)
            or str(anchor.get('aria-label') or anchor.get('title') or '').strip()
        )
        title = re.sub(r'\s+', ' ', raw_title).strip()
        needs_title_fallback = not bool(title)
        if needs_title_fallback:
            title = _slug_title(full_url)
        out.append({
            'id': norm,
            'ts': None,
            'needs_date_fallback': True,
            'published_at_verified': False,
            'title': title,
            'needs_title_fallback': needs_title_fallback,
            'summary': '',
            'url': full_url,
            'image': None,
        })
        if max_items is not None and len(out) >= max_items:
            break
    return out


def collect_html_list(source: dict, *, fetch_fn, now, first_seen_store: FirstSeenStore | None = None) -> list[dict]:
    """Fetch an HTML index page and extract host-allowlisted article links under B3 baseline."""
    cfg = source.get('adapter_config') or {}
    allowed_hosts = list(source.get('article_hosts') or ())
    if not allowed_hosts:
        raise ValueError(f"{source.get('id')}: html_list requires non-empty article_hosts")
    source_host = urlsplit(source['url']).hostname
    page_hosts = list(dict.fromkeys(allowed_hosts + ([source_host] if source_host else [])))
    raw = fetch_fn(source['url'], allowed_hosts=page_hosts, max_bytes=http.DEFAULT_MAX_PAGE_BYTES)
    base_url = cfg.get('base_url') or source['url']
    discovered = parse_html_list(
        raw,
        base_url=base_url,
        allowed_hosts=allowed_hosts,
        link_selector=cfg.get('link_selector'),
        url_pattern=cfg.get('url_pattern'),
        exclude_pattern=cfg.get('exclude_pattern'),
        max_items=None,
    )
    admitted = apply_discovery_baseline(
        discovered,
        source_id=source['id'],
        since=cfg.get('since'),
        initial_backfill_limit=cfg.get('initial_backfill_limit', 5),
        first_seen_store=first_seen_store,
        now=now,
    )
    max_items = cfg.get('max_items_per_run', 5)
    return _cap_admitted(admitted, max_items)


def _cap_admitted(admitted: list[dict], max_items: int) -> list[dict]:
    limit = max(0, int(max_items))
    if len(admitted) <= limit:
        return admitted
    # Prefer entries with the newest effective timestamp (article date or first_seen), preserving ties.
    indexed = list(enumerate(admitted))
    indexed.sort(
        key=lambda pair: (
            parse_timestamp(pair[1].get('article_published_at') or pair[1].get('first_seen')) or _EPOCH_MIN,
            -pair[0],
        ),
        reverse=True,
    )
    return [entry for _, entry in indexed[:limit]]
