"""Candidate loading, eligibility filtering, value-first ranking, and schedule checks for Wave-2B longform points.

Addresses A1, A9, A10, B1, B2, B4, C4:
- Reads ONLY from the previous published public `site-v11/data/` directory (never tg.db or private inputs).
- Filters: last 24h, non-video, non-preview, non-empty blocks, no finance tables, 2,000-8,000 visible chars, >=2 eligible slots.
- Priority: items selected in today's daily brief or `round.json` first; then cross-source round-robin.
- Source quota key: news by `source_id`, blogger posts (including WeChat) by per-account `platform:handle` (max 1 per source/day).
- Fixed 6 Beijing daytime hours: (7, 9, 11, 14, 17, 20).
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Set as AbstractSet
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import Any

from rebang.chinese_news import _is_preview_post
from rebang.longform_points.ledger import MAX_PER_SOURCE_PER_DAY, normalize_beijing
from rebang.longform_points.verify import (
    MIN_POINTS_PER_ARTICLE,
    allowed_slot_indices,
    article_char_count,
    compute_content_hash,
    has_finance_table,
)

SCHEDULE_HOURS: tuple[int, ...] = (7, 9, 11, 14, 17, 20)
CANDIDATE_WINDOW_HOURS = 24
MIN_ARTICLE_CHARS = 2_000
MAX_ARTICLE_CHARS = 8_000


def is_schedule_hour(now: datetime, *, schedule_hours: tuple[int, ...] = SCHEDULE_HOURS) -> bool:
    return normalize_beijing(now).hour in schedule_hours


def _parse_aware_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _item_timestamp(item: Mapping[str, Any]) -> datetime | None:
    return _parse_aware_time(item.get('published_at')) or _parse_aware_time(item.get('fetched_at'))


def is_video_item(item: Mapping[str, Any]) -> bool:
    """Mirror web-v11/lib.js:isVideoPost."""
    if item.get('kind') != 'post':
        return False
    blogger = item.get('blogger')
    if isinstance(blogger, dict) and blogger.get('platform') == 'youtube':
        return True
    media = item.get('media')
    if isinstance(media, list) and len(media) == 1 and isinstance(media[0], dict):
        if media[0].get('type') in ('youtube', 'video'):
            return True
    return False


def is_preview_item(item: Mapping[str, Any]) -> bool:
    """Return True for preview-only or body-pending items."""
    if item.get('preview_policy') or item.get('subscription_preview') is True:
        return True
    if item.get('web_body_pending') is True or item.get('bodyPending') is True:
        return True
    return _is_preview_post(item)


def source_quota_key(item: Mapping[str, Any]) -> str:
    """Compute per-source daily quota key (WeChat & all bloggers counted per account, news per source_id)."""
    if item.get('kind') == 'post':
        blogger = item.get('blogger')
        if isinstance(blogger, dict):
            platform = str(blogger.get('platform') or '').strip().lower()
            handle = str(blogger.get('handle') or blogger.get('display_name') or '').strip().lower()
            if platform and handle:
                return f'post:{platform}:{handle}'
        sid = str(item.get('source_id') or item.get('source_name') or item.get('id') or '').strip().lower()
        return f'post:unknown:{sid}'
    sid = str(item.get('source_id') or item.get('source_name') or item.get('id') or '').strip().lower()
    return f'news:{sid}'


def _read_json_safe(path: Path) -> Any:
    if not os.path.lexists(path) or path.is_symlink() or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return None


def load_public_site_items(site_data_dir: Path) -> list[dict[str, Any]]:
    """Load deduplicated public items from previous published `site-v11/data/` JSON files."""
    if not site_data_dir.is_dir():
        return []
    id_index = _read_json_safe(site_data_dir / 'id-index.json')
    if not isinstance(id_index, dict) or not id_index:
        return []

    rel_files: list[str] = []
    seen_files: set[str] = set()
    for rel in id_index.values():
        if not isinstance(rel, str) or not rel.endswith('.json'):
            continue
        if rel.endswith('/merged.json'):
            continue
        if rel in seen_files:
            continue
        seen_files.add(rel)
        rel_files.append(rel)

    items_by_id: dict[str, dict[str, Any]] = {}
    root_resolved = site_data_dir.resolve()
    for rel in sorted(rel_files):
        target = (site_data_dir / rel).resolve()
        if not target.is_relative_to(root_resolved):
            continue
        payload = _read_json_safe(target)
        if not isinstance(payload, dict):
            continue
        if rel == 'meta.json':
            for ch in payload.get('channels') or ():
                if not isinstance(ch, dict):
                    continue
                for item in ch.get('banner') or ():
                    if isinstance(item, dict) and isinstance(item.get('id'), str):
                        items_by_id.setdefault(item['id'], item)
        else:
            for item in payload.get('items') or ():
                if isinstance(item, dict) and isinstance(item.get('id'), str):
                    items_by_id.setdefault(item['id'], item)

    return list(items_by_id.values())


def load_priority_ids(site_data_dir: Path, *, today: str) -> set[str]:
    """Load item IDs featured in today's daily brief or data/round.json (C4 value-first signal)."""
    priority: set[str] = set()

    # 1. Today's daily brief (when non-degraded and matching today)
    brief_idx = _read_json_safe(site_data_dir / 'brief' / 'index.json')
    if (
        isinstance(brief_idx, dict)
        and brief_idx.get('schema') == 'rebang.brief-index/1'
        and brief_idx.get('degraded') is not True
        and brief_idx.get('latest_date') == today
    ):
        brief_doc = _read_json_safe(site_data_dir / 'brief' / f'{today}.json')
        if isinstance(brief_doc, dict) and brief_doc.get('schema') == 'rebang.brief/1':
            for row in brief_doc.get('channels') or ():
                if isinstance(row, dict) and isinstance(row.get('item_id'), str):
                    priority.add(row['item_id'])
            for grp in brief_doc.get('groups') or ():
                if not isinstance(grp, dict):
                    continue
                for row in grp.get('items') or ():
                    if isinstance(row, dict) and isinstance(row.get('item_id'), str):
                        priority.add(row['item_id'])

    # 2. Current round.json
    round_doc = _read_json_safe(site_data_dir / 'round.json')
    if isinstance(round_doc, dict) and round_doc.get('schema') == 'rebang.round/1':
        for row in round_doc.get('items') or ():
            if isinstance(row, dict) and isinstance(row.get('id'), str):
                priority.add(row['id'])

    return priority


def is_eligible_longform(
    item: Mapping[str, Any],
    *,
    now: datetime,
    window_hours: int = CANDIDATE_WINDOW_HOURS,
    min_chars: int = MIN_ARTICLE_CHARS,
    max_chars: int = MAX_ARTICLE_CHARS,
) -> tuple[bool, int]:
    """Check whether a public item qualifies as a 2,000-8,000 char non-video non-preview non-table longform."""
    if not isinstance(item, Mapping):
        return False, 0
    if not isinstance(item.get('id'), str) or not item['id']:
        return False, 0
    if is_video_item(item):
        return False, 0
    if is_preview_item(item):
        return False, 0
    blocks = item.get('blocks')
    if not isinstance(blocks, list) or not blocks:
        return False, 0
    if has_finance_table(blocks):
        return False, 0

    now_utc = normalize_beijing(now).astimezone(timezone.utc)
    ts = _item_timestamp(item)
    if ts is None:
        return False, 0
    ts_utc = ts.astimezone(timezone.utc)
    if ts_utc < now_utc - timedelta(hours=window_hours) or ts_utc > now_utc + timedelta(minutes=5):
        return False, 0

    chars = article_char_count(item)
    if not (min_chars <= chars <= max_chars):
        return False, chars

    title = item.get('title') if isinstance(item.get('title'), str) else ''
    if len(allowed_slot_indices(blocks, title=title)) < MIN_POINTS_PER_ARTICLE:
        return False, chars
    return True, chars


def select_candidates(
    items: list[dict[str, Any]],
    *,
    now: datetime,
    priority_ids: AbstractSet[str] = frozenset(),
    archived_hashes: Mapping[str, str] | None = None,
    attempted_items_today: AbstractSet[str] = frozenset(),
    used_sources_today: Mapping[str, int] | None = None,
    max_per_source: int = MAX_PER_SOURCE_PER_DAY,
) -> list[dict[str, Any]]:
    """Filter and rank eligible longform candidates: priority (brief/round) first, then cross-source round-robin."""
    archived = archived_hashes or {}
    used_src = dict(used_sources_today or {})
    eligible: list[dict[str, Any]] = []

    for item in items:
        ok, chars = is_eligible_longform(item, now=now)
        if not ok:
            continue
        iid = item['id']
        if iid in attempted_items_today:
            continue
        chash = compute_content_hash(item)
        if archived.get(iid) == chash:
            continue
        skey = source_quota_key(item)
        if used_src.get(skey, 0) >= max_per_source:
            continue
        ts = _item_timestamp(item) or datetime.min.replace(tzinfo=timezone.utc)
        eligible.append({
            'item': item,
            'item_id': iid,
            'source_key': skey,
            'char_count': chars,
            'content_hash': chash,
            'priority': iid in priority_ids,
            'ts': ts.astimezone(timezone.utc),
        })

    # Tier 0: featured in today's daily brief or round.json (newest first, id tie-break)
    tier_priority = [c for c in eligible if c['priority']]
    tier_priority.sort(key=lambda c: c['item_id'])
    tier_priority.sort(key=lambda c: c['ts'], reverse=True)

    # Tier 1: cross-source round-robin (newest source first, source_key tie-break)
    by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in eligible:
        if not c['priority']:
            by_source[c['source_key']].append(c)
    for bucket in by_source.values():
        bucket.sort(key=lambda c: c['item_id'])
        bucket.sort(key=lambda c: c['ts'], reverse=True)

    source_order = sorted(by_source.keys())
    source_order.sort(key=lambda sk: by_source[sk][0]['ts'], reverse=True)

    tier_rr: list[dict[str, Any]] = []
    idx = 0
    while True:
        added = False
        for sk in source_order:
            bucket = by_source[sk]
            if idx < len(bucket):
                tier_rr.append(bucket[idx])
                added = True
        if not added:
            break
        idx += 1

    # Respect per-source cap across the returned list (for multi-sample manual runs too)
    ordered: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    local_src_counts = dict(used_src)
    for cand in (*tier_priority, *tier_rr):
        iid = cand['item_id']
        skey = cand['source_key']
        if iid in seen_ids:
            continue
        if local_src_counts.get(skey, 0) >= max_per_source:
            continue
        seen_ids.add(iid)
        local_src_counts[skey] = local_src_counts.get(skey, 0) + 1
        ordered.append(cand)
    return ordered
