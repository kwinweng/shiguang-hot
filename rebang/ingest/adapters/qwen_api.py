"""Qwen public JSON blog adapter (item:847 PR-847-A3 / B5).

Security & anti-duplication invariants:
- Fetches strictly over restricted HTTPS locked to ``allowed_hosts=['qwen.ai']`` with bounded
  ``max_bytes`` (default 10 MB, accommodating the ~5.18 MB zh-CN payload while blocking DoS).
- Single-page only: makes strictly one request and NEVER reads or follows ``next`` / pagination
  links or cursors from the JSON response.
- zh-CN only: enforces ``language=zh-CN`` on both the request URL and each article record to
  prevent en-US/zh-CN duplication.
- Strict slug-template URL construction: article URLs are ONLY rendered from a whitelist-validated
  ``path`` slug via ``https://qwen.ai/blog?id={slug}`` and checked against ``article_hosts``; any
  external or arbitrary URL fields inside the JSON response are completely ignored.
- Legacy RSS ID/URL parity: sets native ``id`` equal to ``https://qwen.ai/blog?id={slug}`` (exact
  match with the legacy ``qwen-blog`` RSS ``<guid>``/``<link>``) to prevent re-publishing old items.
- Self-bodied HTML blocks: cleans article HTML via ``html_blocks`` + ``_clean_extracted_blocks``
  + contract/gate/length checks, producing ``blocks`` for ``apply_self_bodied_blocks`` (zero
  article-page fetches, zero ``MAX_FETCH_PER_RUN`` consumption).
- Internal per-run cap: sorts by publication timestamp descending and enforces
  ``max_items_per_run`` (default 5) internally so all 42+ historical posts never flood a run.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from rebang.bloggers.common import blocks_text, html_blocks
from rebang.contract.schema import valid_body_blocks
from rebang.extract import MIN_BODY_CHARS, _clean_extracted_blocks, _has_paid_cue, _looks_like_gate
from rebang.ingest.adapters.first_seen import BEIJING, parse_timestamp
from shiguang.ingest import http

ALLOWED_QWEN_API_HOSTS = frozenset(('qwen.ai',))
QWEN_ARTICLE_URL_TEMPLATE = 'https://qwen.ai/blog?id={slug}'
QWEN_API_MAX_BYTES = 10 * 1024 * 1024  # 10 MB (real zh-CN payload is ~5.18 MB)
MAX_ARTICLE_HTML_BYTES = 2 * 1024 * 1024  # 2 MB per-article HTML safety cap
DEFAULT_MAX_ITEMS_PER_RUN = 5
REQUIRED_LANGUAGE = 'zh-CN'
_SUMMARY_CAP = 300
_SAFE_SLUG_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$')
_ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_WS_RE = re.compile(r'\s+')


def _plain(text: str | None, cap: int | None = None) -> str:
    cleaned = _WS_RE.sub(' ', str(text or '')).strip()
    if cap and len(cleaned) > cap:
        return cleaned[:cap].rstrip() + '…'
    return cleaned


def validate_qwen_api_url(url: str) -> str:
    """Validate Qwen public API URL: HTTPS on qwen.ai and strictly language=zh-CN."""
    http.validate_public_https_url(url, allowed_hosts=ALLOWED_QWEN_API_HOSTS)
    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
    if query.get('language') != [REQUIRED_LANGUAGE]:
        raise ValueError(f'qwen_api requires language={REQUIRED_LANGUAGE}')
    return url


def build_qwen_article_url(slug: object, *, allowed_hosts) -> str | None:
    """Construct canonical Qwen article URL strictly from a safe slug and verify article_hosts."""
    if not isinstance(slug, str) or not slug:
        return None
    if '..' in slug or not _SAFE_SLUG_RE.fullmatch(slug):
        return None
    url = QWEN_ARTICLE_URL_TEMPLATE.format(slug=slug)
    try:
        http.validate_public_https_url(url, allowed_hosts=allowed_hosts)
    except http.FetchFailure:
        return None
    return url


def _safe_cover_image(url: object) -> str | None:
    if not isinstance(url, str):
        return None
    candidate = url.strip()
    if not candidate:
        return None
    try:
        http.validate_public_https_url(candidate)
    except http.FetchFailure:
        return None
    return candidate


def _parse_since_dt(since: str | None) -> datetime | None:
    if not since:
        return None
    text = str(since).strip()
    if not _ISO_DATE_RE.fullmatch(text):
        return None
    try:
        d = date.fromisoformat(text)
    except ValueError:
        return None
    return datetime(d.year, d.month, d.day, tzinfo=BEIJING)


def _extract_qwen_blocks(raw_html: object, *, base_url: str) -> list[dict]:
    """Convert Qwen article HTML into cleaned, contract-valid, non-gated blocks."""
    if not isinstance(raw_html, str) or not raw_html.strip():
        return []
    if len(raw_html.encode('utf-8')) > MAX_ARTICLE_HTML_BYTES:
        return []
    soup = BeautifulSoup(raw_html, 'html.parser')
    container = (
        soup.select_one('.post-content')
        or soup.find('article')
        or soup.find('main')
        or soup.body
        or soup
    )
    for tag in container.select('a.anchor, script, style, noscript, nav, footer'):
        tag.decompose()
    blocks = html_blocks(str(container), base_url=base_url)
    blocks, _ = _clean_extracted_blocks(blocks)
    if not blocks or not valid_body_blocks(blocks):
        return []
    body = blocks_text(blocks).strip()
    if len(body) < MIN_BODY_CHARS:
        return []
    if _has_paid_cue(body) or _looks_like_gate(soup, body):
        return []
    return blocks


def _summary_from_article(extra: dict, blocks: list[dict]) -> str:
    for key in ('introduction', 'description'):
        val = extra.get(key)
        if isinstance(val, str) and val.strip():
            return _plain(val, _SUMMARY_CAP)
    for blk in blocks:
        if blk.get('type') == 'p' and isinstance(blk.get('text'), str) and blk['text'].strip():
            return _plain(blk['text'], _SUMMARY_CAP)
    return _plain(blocks_text(blocks), _SUMMARY_CAP)


def parse_qwen_articles(
    raw: bytes | bytearray | str,
    *,
    allowed_hosts,
    max_items_per_run: int = DEFAULT_MAX_ITEMS_PER_RUN,
    since: str | None = None,
    max_bytes: int = QWEN_API_MAX_BYTES,
) -> list[dict]:
    """Parse a single page of Qwen retrieval JSON into self-bodied ingest entries.

    Ignores all pagination fields (``next``, ``next_url``, ``next_page``, ``cursor``) and any
    article-level external URLs. Filters strictly to ``zh-CN``, sorts newest first, enforces
    ``max_items_per_run``, and generates cleaned ``blocks`` for ``apply_self_bodied_blocks``.
    """
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > max_bytes:
            raise http.FetchFailure('response_too_large')
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError as ex:
            raise ValueError('invalid_json') from ex
    elif isinstance(raw, str):
        if len(raw.encode('utf-8')) > max_bytes:
            raise http.FetchFailure('response_too_large')
        text = raw
    else:
        raise ValueError('invalid_json')

    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, ValueError) as ex:
        raise ValueError('invalid_json') from ex

    if not isinstance(payload, dict):
        raise ValueError('invalid_qwen_payload')
    if payload.get('success') is False:
        raise ValueError('qwen_api_unsuccessful')
    data = payload.get('data')
    if not isinstance(data, dict):
        raise ValueError('invalid_qwen_payload')
    articles = data.get('articles')
    if not isinstance(articles, list):
        raise ValueError('invalid_qwen_payload')
    if not articles:
        return []

    limit = max(0, int(max_items_per_run))
    if limit == 0:
        return []
    since_dt = _parse_since_dt(since)

    # First pass: validate metadata, filter language & slug, dedupe by canonical URL, sort newest first.
    by_url: dict[str, tuple[datetime, int, dict]] = {}
    for idx, article in enumerate(articles):
        if not isinstance(article, dict):
            continue
        if article.get('language') != REQUIRED_LANGUAGE:
            continue
        url = build_qwen_article_url(article.get('path'), allowed_hosts=allowed_hosts)
        if not url:
            continue
        title = _plain(article.get('title'))
        if not title:
            continue
        extra = article.get('extra') if isinstance(article.get('extra'), dict) else {}
        dt = parse_timestamp(extra.get('date'))
        if dt is None:
            continue
        if since_dt is not None and dt < since_dt:
            continue
        prev = by_url.get(url)
        if prev is None or dt > prev[0]:
            by_url[url] = (dt, idx, {'url': url, 'title': title, 'extra': extra, 'content': article.get('content')})

    candidates = sorted(by_url.values(), key=lambda row: (row[0], -row[1]), reverse=True)

    # Second pass: convert HTML -> blocks only for newest candidates up to max_items_per_run.
    out: list[dict] = []
    for dt, _, cand in candidates:
        blocks = _extract_qwen_blocks(cand['content'], base_url=cand['url'])
        if not blocks:
            continue
        extra = cand['extra']
        out.append({
            'id': cand['url'],
            'ts': dt.isoformat(timespec='seconds'),
            'title': cand['title'],
            'summary': _summary_from_article(extra, blocks),
            'url': cand['url'],
            'image': _safe_cover_image(extra.get('cover_small')),
            'published_at_verified': False,
            'blocks': blocks,
        })
        if len(out) >= limit:
            break
    return out


def collect_qwen_api(source: dict, *, fetch_fn, now=None, budget_check=None) -> list[dict]:
    """Fetch page 1 of the public Qwen JSON API via restricted HTTPS and return self-bodied entries."""
    cfg = source.get('adapter_config') or {}
    allowed_hosts = list(source.get('article_hosts') or ())
    if not allowed_hosts:
        raise ValueError(f"{source.get('id')}: qwen_api requires non-empty article_hosts")
    if not http.host_in_allowed_hosts('qwen.ai', allowed_hosts):
        raise http.FetchFailure('host_not_allowed')

    api_url = validate_qwen_api_url(source.get('url') or '')
    if budget_check is not None:
        budget_check()
    # Strictly single-page fetch: never follow next/pagination URLs from the response.
    raw = fetch_fn(api_url, allowed_hosts=sorted(ALLOWED_QWEN_API_HOSTS), max_bytes=QWEN_API_MAX_BYTES)
    return parse_qwen_articles(
        raw,
        allowed_hosts=allowed_hosts,
        max_items_per_run=cfg.get('max_items_per_run', DEFAULT_MAX_ITEMS_PER_RUN),
        since=cfg.get('since'),
        max_bytes=QWEN_API_MAX_BYTES,
    )
