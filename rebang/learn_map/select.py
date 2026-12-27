"""Verified public site reader, 13-day AI/Dev eligibility filter, and deterministic paragraph selector.

Hard invariants (spec-v2-locked §5.2):
- Locks a single `meta.json` `publication_id` & `blogger_revision` via `dir_fd`/`O_NOFOLLOW`;
  rejects `meta.fixture == true`, optional Pages manifest mismatch, and mid-rollout mixed files.
- Covers channel banners, channel pages, `channel/*/merged.json` folded items, and blogger pages.
- Strictly rejects fixture/preview/body-pending/summary-only/video (`duration_ms > 0`)/future
  timestamp (`published_at > now`)/finance-table/blockless (`body`-only) items.
- Unified 13-day closed window `[today - 12d, today]` (Beijing calendar dates).
- Deterministic whole-paragraph selector: at most 8 complete paragraphs, `<= 1,100` visible chars;
  prioritizes first paragraph + negation/qualification/contrast/evaluation paragraphs; NEVER slices
  a paragraph in half.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
from typing import Any

from rebang.chinese_news import _is_preview_post
from rebang.learn_map.schema import (
    PAGES_MANIFEST_SCHEMA,
    SafePathError,
    StrictJSONError,
    is_strict_int,
    open_dir_nofollow,
    parse_aware_iso,
    read_regular_file_nofollow,
    read_regular_relpath_under_dir_fd,
    strict_json_loads,
    to_beijing,
    validate_public_https_url,
    within_trial_article_window,
)
from rebang.longform_points.select import is_video_item
from rebang.longform_points.verify import (
    allowed_slot_indices,
    article_char_count,
    compute_content_hash,
    extract_slots,
    has_finance_table,
    visible_length,
)

MAX_STAGE1_PARAS = 8
MAX_STAGE1_CHARS = 1_100
MIN_LEARN_ARTICLE_CHARS = 800

# Spec §5.2 deterministic negation / qualification / contrast / evaluation / boundary regex.
NEGATION_QUALIFIER_RE = re.compile(
    r'并不|并非|不能|不得|不是|尚未|未|无|仅|只|但|然而|不过|前提|条件|例外|'
    r'相比|对比|大致相当|不足|风险|局限|限制|评估|测试|基线'
)

_AI_DEV_CHANNEL_SLUGS = frozenset({'tools', 'tech-ai'})
_AI_DEV_EXCLUDED_SOURCES = frozenset({'nasa-earth'})
_AI_DEV_NON_TECH_CHANNELS = frozenset({'current', 'finance'})
_AI_DEV_KEYWORD_RE = re.compile(
    r'人工智能|大模型|语言模型|智能体|多模态|推理|微调|预训练|对齐|评测|编程|代码|架构|内核|算力|开源|芯片|编译器|数据库|'
    r'\b(?:AI|LLM|Agent|Agents|Transformer|SSM|MCP|WebMCP|RAG|GPU|TPU|NPU|ASIC|KV|TEPD|'
    r'OpenAI|Anthropic|DeepMind|Gemini|Claude|GPT|Codex|Copilot|PyTorch|DuckDB|Arrow|'
    r'LiteRT|TensorFlow|Rust|WAF|SDLC|Ontology|ONNX)\b',
    re.IGNORECASE,
)
_INFO_DENSITY_NUM_RE = re.compile(r'\d+(?:\.\d+)?%?')
_INFO_DENSITY_LATIN_RE = re.compile(r'[A-Za-z][A-Za-z0-9_.+#-]{1,}')


def _verify_pages_manifest(meta_bytes: bytes, meta_doc: Mapping[str, Any], manifest_path: Path) -> bool:
    try:
        manifest_bytes = read_regular_file_nofollow(manifest_path)
    except SafePathError:
        return False
    if manifest_bytes == meta_bytes:
        return True
    try:
        doc = strict_json_loads(manifest_bytes)
    except StrictJSONError:
        return False
    if not isinstance(doc, dict) or doc.get('schema') != PAGES_MANIFEST_SCHEMA:
        return False
    expected_sha = hashlib.sha256(meta_bytes).hexdigest()
    return (
        doc.get('meta_sha256') == expected_sha
        and doc.get('publication_id') == meta_doc.get('publication_id')
        and doc.get('blogger_revision') == meta_doc.get('blogger_revision')
    )


def load_verified_public_site_items(
    site_data_dir: Path | str,
    *,
    verified_pages_manifest: Path | str | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None, str | None]:
    """Load public items from `site-v11/data/` locked to a single verified `meta.json` publication.

    Includes channel banners, channel pages, `channel/*/merged.json` folded items, and blogger pages.
    Returns `(items_by_id, site_meta, error_reason)`.
    """
    site_dir = Path(site_data_dir)
    try:
        root_fd = open_dir_nofollow(site_dir, create=False)
    except SafePathError as exc:
        return {}, None, f'site_data_{exc.code}'

    try:
        try:
            meta_bytes = read_regular_relpath_under_dir_fd(root_fd, 'meta.json')
            meta_doc = strict_json_loads(meta_bytes)
        except (SafePathError, StrictJSONError) as exc:
            return {}, None, f'meta_invalid:{getattr(exc, "code", type(exc).__name__)}'

        if not isinstance(meta_doc, dict) or meta_doc.get('schema') != 'rebang.site-meta/1':
            return {}, None, 'meta_invalid_schema'
        if meta_doc.get('fixture') is True:
            return {}, None, 'fixture_site_rejected'

        publication_id = meta_doc.get('publication_id')
        blogger_revision = meta_doc.get('blogger_revision')
        today = meta_doc.get('today')
        if (
            not isinstance(publication_id, str) or not publication_id
            or not isinstance(blogger_revision, str) or not blogger_revision
            or not isinstance(today, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', today)
        ):
            return {}, None, 'meta_missing_identity'

        if verified_pages_manifest is not None:
            if not _verify_pages_manifest(meta_bytes, meta_doc, Path(verified_pages_manifest)):
                return {}, None, 'pages_manifest_mismatch'

        # Optional consistency check on bloggers.json if present
        try:
            bloggers_bytes = read_regular_relpath_under_dir_fd(root_fd, 'bloggers.json')
            bloggers_doc = strict_json_loads(bloggers_bytes)
            if not isinstance(bloggers_doc, dict) or bloggers_doc.get('blogger_revision') != blogger_revision:
                return {}, None, 'blogger_revision_mismatch'
        except SafePathError as exc:
            if exc.code != 'missing_file':
                return {}, None, f'bloggers_json_{exc.code}'
        except StrictJSONError:
            return {}, None, 'bloggers_json_invalid'

        try:
            idx_bytes = read_regular_relpath_under_dir_fd(root_fd, 'id-index.json')
            id_index = strict_json_loads(idx_bytes)
        except (SafePathError, StrictJSONError) as exc:
            return {}, None, f'id_index_invalid:{getattr(exc, "code", type(exc).__name__)}'

        if not isinstance(id_index, dict):
            return {}, None, 'id_index_not_dict'

        rel_files: list[str] = []
        seen_files: set[str] = set()
        for item_id, rel in id_index.items():
            if not isinstance(item_id, str) or not item_id or not isinstance(rel, str):
                return {}, None, 'id_index_invalid_entry'
            if not rel.endswith('.json') or rel.startswith('/') or '\\' in rel or '..' in rel.split('/'):
                return {}, None, 'id_index_invalid_relpath'
            if rel not in seen_files:
                seen_files.add(rel)
                rel_files.append(rel)

        items_by_id: dict[str, dict[str, Any]] = {}
        channel_by_id: dict[str, str] = {}

        # 1. Banners inside meta.json
        for ch in meta_doc.get('channels') or ():
            if not isinstance(ch, dict):
                continue
            slug = ch.get('slug') if isinstance(ch.get('slug'), str) else ''
            for item in ch.get('banner') or ():
                if isinstance(item, dict) and isinstance(item.get('id'), str) and item['id']:
                    items_by_id.setdefault(item['id'], item)
                    if slug:
                        channel_by_id.setdefault(item['id'], slug)

        # 2. All referenced channel pages, merged.json folded files, and blogger pages
        for rel in sorted(rel_files):
            if rel == 'meta.json':
                continue
            try:
                raw_bytes = read_regular_relpath_under_dir_fd(root_fd, rel)
                payload = strict_json_loads(raw_bytes)
            except (SafePathError, StrictJSONError) as exc:
                return {}, None, f'site_file_invalid:{rel}:{getattr(exc, "code", type(exc).__name__)}'
            if not isinstance(payload, dict):
                return {}, None, f'site_file_not_dict:{rel}'

            if rel.startswith('channel/'):
                if payload.get('publication_id') != publication_id:
                    return {}, None, 'publication_id_mismatch'
                ch_slug = payload.get('channel') if isinstance(payload.get('channel'), str) else ''
                for item in payload.get('items') or ():
                    if isinstance(item, dict) and isinstance(item.get('id'), str) and item['id']:
                        items_by_id.setdefault(item['id'], item)
                        if ch_slug:
                            channel_by_id.setdefault(item['id'], ch_slug)
            elif rel.startswith('blogger/'):
                if payload.get('blogger_revision') != blogger_revision:
                    return {}, None, 'blogger_revision_mismatch'
                for item in payload.get('items') or ():
                    if isinstance(item, dict) and isinstance(item.get('id'), str) and item['id']:
                        items_by_id.setdefault(item['id'], item)
            else:
                # Unexpected path outside channel/ or blogger/
                return {}, None, f'unexpected_id_index_path:{rel}'

        site_meta = {
            'publication_id': publication_id,
            'blogger_revision': blogger_revision,
            'today': today,
            'built_at': meta_doc.get('built_at'),
            'channel_by_id': channel_by_id,
        }
        return items_by_id, site_meta, None
    finally:
        os.close(root_fd)


def extract_item_url(item: Mapping[str, Any]) -> str:
    """Return canonical public article URL from a public item dict."""
    for key in ('article_url', 'url'):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ''


def extract_item_source_name(item: Mapping[str, Any]) -> str:
    """Return public human-readable source name from a public item dict."""
    for key in ('source_name', 'source'):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    blogger = item.get('blogger')
    if isinstance(blogger, Mapping):
        for key in ('display_name', 'name', 'handle'):
            val = blogger.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ''


def is_video_or_audio_item(item: Mapping[str, Any]) -> bool:
    """Reject videos including explicit `duration_ms > 0` or video platforms/media."""
    dur = item.get('duration_ms')
    if type(dur) in (int, float) and dur > 0:
        return True
    if is_video_item(item):
        return True
    media = item.get('media')
    if isinstance(media, list):
        for m in media:
            if isinstance(m, Mapping):
                m_dur = m.get('duration_ms')
                if type(m_dur) in (int, float) and m_dur > 0:
                    return True
                if m.get('type') in ('video', 'youtube', 'bilibili'):
                    return True
    blogger = item.get('blogger')
    if isinstance(blogger, Mapping) and blogger.get('platform') in ('youtube', 'bilibili'):
        return True
    return False


def is_preview_or_incomplete_item(item: Mapping[str, Any]) -> bool:
    """Reject preview, body-pending, or summary-only items."""
    if item.get('fixture') is True:
        return True
    if item.get('preview_policy') or item.get('subscription_preview') is True:
        return True
    if item.get('web_body_pending') is True or item.get('bodyPending') is True:
        return True
    if item.get('summary_only') is True:
        return True
    body_status = item.get('body_status') or item.get('news_body_status')
    if isinstance(body_status, str) and body_status in ('summary', 'preview', 'pending', 'missing', 'failed'):
        return True
    return _is_preview_post(item)


def _is_ai_dev_topic(item: Mapping[str, Any], *, channel_slug: str | None = None) -> bool:
    effective_ch = channel_slug or (item.get('channel') if isinstance(item.get('channel'), str) else '')
    sid = str(item.get('source_id') or '').strip().lower()
    if sid in _AI_DEV_EXCLUDED_SOURCES:
        return False
    if effective_ch in _AI_DEV_CHANNEL_SLUGS:
        return True
    if effective_ch in _AI_DEV_NON_TECH_CHANNELS:
        return False
    # Blogger posts (wechat / blog) or other sources require explicit AI/Dev keyword signal.
    title = item.get('title') if isinstance(item.get('title'), str) else ''
    if _AI_DEV_KEYWORD_RE.search(title):
        return True
    slots = extract_slots(item.get('blocks'))
    head_text = '\n'.join(slots[:5])
    return bool(_AI_DEV_KEYWORD_RE.search(head_text))


def is_eligible_learn_article(
    item: Mapping[str, Any],
    *,
    now: datetime,
    today: str,
    channel_slug: str | None = None,
    min_chars: int = MIN_LEARN_ARTICLE_CHARS,
    require_ai_dev: bool = True,
) -> tuple[bool, str | None]:
    """Validate whether a public item qualifies for `#/learn` extraction/publication."""
    if not isinstance(item, Mapping):
        return False, 'invalid_item'
    item_id = item.get('id')
    title = item.get('title')
    if not isinstance(item_id, str) or not item_id or not isinstance(title, str) or not title.strip():
        return False, 'missing_id_or_title'
    if is_preview_or_incomplete_item(item):
        return False, 'preview_or_incomplete'
    if is_video_or_audio_item(item):
        return False, 'video_excluded'

    # Strictly `blocks`-only (never plain `body`-only items so slot indices match builder.py 1:1).
    blocks = item.get('blocks')
    if not isinstance(blocks, list) or not blocks:
        return False, 'blocks_required'
    if has_finance_table(blocks):
        return False, 'finance_table_excluded'

    # Strict public HTTPS URL check.
    article_url = extract_item_url(item)
    if not validate_public_https_url(article_url):
        return False, 'invalid_article_url'

    source_name = extract_item_source_name(item)
    if not source_name:
        return False, 'missing_source_name'

    # Strict timestamp check: reject missing, naive, future (`published_at > now`), or outside 13-day closed window.
    pub_raw = item.get('published_at')
    if not isinstance(pub_raw, str) or not pub_raw.strip():
        return False, 'missing_published_at'
    now_bj = to_beijing(now)
    now_utc = now_bj.astimezone(timezone.utc)
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', pub_raw.strip()):
        if pub_raw.strip() > today:
            return False, 'future_published_at'
    else:
        try:
            pub_dt = parse_aware_iso(pub_raw)
        except ValueError:
            return False, 'invalid_published_at'
        if pub_dt.astimezone(timezone.utc) > now_utc:
            return False, 'future_published_at'

    if not within_trial_article_window(pub_raw, today):
        return False, 'outside_13d_window'

    chars = article_char_count(item)
    if chars < min_chars:
        return False, 'too_short'

    allowed = allowed_slot_indices(blocks, title=title)
    if not allowed:
        return False, 'no_allowed_slots'

    if require_ai_dev and not _is_ai_dev_topic(item, channel_slug=channel_slug):
        return False, 'not_ai_dev_topic'

    return True, None


def _paragraph_qualifier_hits(text: str) -> int:
    return len(set(NEGATION_QUALIFIER_RE.findall(text)))


def _paragraph_info_density(text: str) -> int:
    nums = len(_INFO_DENSITY_NUM_RE.findall(text))
    latins = len(_INFO_DENSITY_LATIN_RE.findall(text))
    return nums * 2 + latins


def select_stage1_paragraphs(
    item: Mapping[str, Any],
    *,
    max_paras: int = MAX_STAGE1_PARAS,
    max_chars: int = MAX_STAGE1_CHARS,
) -> list[dict[str, Any]]:
    """Deterministically select up to 8 complete paragraphs (`<= 1,100` visible chars).

    Priority (spec §5.2):
    1. First eligible paragraph (`min(allowed)`).
    2. Negation / qualification / contrast / evaluation / boundary paragraphs (`NEGATION_QUALIFIER_RE`).
    3. Remaining high information-density paragraphs (numbers + technical Latin terms).
    NEVER slices a paragraph in half; final result is ordered by original `para_idx` ascending.
    """
    if not is_strict_int(max_paras) or max_paras <= 0 or not is_strict_int(max_chars) or max_chars <= 0:
        return []
    blocks = item.get('blocks')
    if not isinstance(blocks, list) or not blocks or has_finance_table(blocks):
        return []
    title = item.get('title') if isinstance(item.get('title'), str) else ''
    slots = extract_slots(blocks)
    allowed = sorted(allowed_slot_indices(blocks, title=title))
    if not allowed:
        return []

    first_idx = allowed[0]
    tier2: list[tuple[int, int, int]] = []  # (-qualifier_hits, -info_density, idx)
    tier3: list[tuple[int, int]] = []  # (-info_density, idx)

    for idx in allowed[1:]:
        text = slots[idx]
        q_hits = _paragraph_qualifier_hits(text)
        density = _paragraph_info_density(text)
        if q_hits > 0:
            tier2.append((-q_hits, -density, idx))
        else:
            tier3.append((-density, idx))

    tier2.sort()
    tier3.sort()

    ordered_candidates = [first_idx] + [idx for _, _, idx in tier2] + [idx for _, idx in tier3]

    chosen_idxs: list[int] = []
    used_chars = 0
    for idx in ordered_candidates:
        if len(chosen_idxs) >= max_paras:
            break
        vlen = visible_length(slots[idx])
        if vlen <= 0:
            continue
        # Whole-paragraph only: NEVER truncate a paragraph that exceeds remaining budget.
        if used_chars + vlen > max_chars:
            continue
        chosen_idxs.append(idx)
        used_chars += vlen

    chosen_idxs.sort()
    return [
        {
            'para_idx': idx,
            'text': slots[idx],
            'vlen': visible_length(slots[idx]),
        }
        for idx in chosen_idxs
    ]


def rank_extract_candidates(
    items_by_id: Mapping[str, Mapping[str, Any]],
    *,
    now: datetime,
    today: str,
    channel_by_id: Mapping[str, str] | None = None,
    cached_hashes: Mapping[str, str] | None = None,
    attempted_item_keys: set[str] | frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Filter and deterministically rank eligible AI/Dev articles for Stage 1 extraction."""
    ch_map = channel_by_id or {}
    cached = cached_hashes or {}
    ranked: list[dict[str, Any]] = []

    for item_id, item in items_by_id.items():
        ch_slug = ch_map.get(item_id)
        ok, _ = is_eligible_learn_article(item, now=now, today=today, channel_slug=ch_slug)
        if not ok:
            continue
        chash = compute_content_hash(item)
        if cached.get(item_id) == chash:
            continue
        call_item_key = f'{item_id}@{chash[:16]}'
        if call_item_key in attempted_item_keys:
            continue
        paras = select_stage1_paragraphs(item)
        if not paras:
            continue
        pub_raw = str(item.get('published_at') or '')
        ranked.append({
            'item_id': item_id,
            'item': item,
            'channel_slug': ch_slug or '',
            'content_hash': chash,
            'call_item_key': call_item_key,
            'published_at': pub_raw,
            'source_name': extract_item_source_name(item),
            'article_url': extract_item_url(item),
            'selected_paragraphs': paras,
        })

    # Deterministic order: newest published_at first, then item_id ascending.
    ranked.sort(key=lambda r: r['item_id'])
    ranked.sort(key=lambda r: r['published_at'], reverse=True)
    return ranked
