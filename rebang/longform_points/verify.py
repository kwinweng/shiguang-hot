"""Deterministic slot extraction, content hashing, and strict grounding verification for Wave-2B longform points.

Pure stdlib + internal repo helpers (zero network calls).
Shared by both the generator (rebang/longform_points/generate.py) and static site builder (rebang/site/builder.py)
so every published item is deterministically re-verified against current public body text.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from rebang.chinese_news import _block_texts, public_text
from rebang.contract.finance_table import valid_finance_table

MIN_SLOT_VISIBLE_CHARS = 15
MIN_QUOTE_CHARS = 8
MAX_QUOTE_CHARS = 64
MIN_POINT_VISIBLE_CHARS = 8
MAX_POINT_VISIBLE_CHARS = 120
MIN_POINTS_PER_ARTICLE = 2
MAX_POINTS_PER_ARTICLE = 3
TITLE_DUP_WINDOW_SLOTS = 4

# Keys explicitly forbidden in output records to avoid deploy/news-sync.sh:138-153 special handling.
FORBIDDEN_OUTPUT_KEYS = frozenset({
    'source',
    'source_id',
    'sourceId',
    'channel',
    'scope',
    'visibility',
    'bookmark_scope',
    'sources',
    'joint',
    'url',
    'href',
    'src',
    'start_url',
    'html',
})

_COUNT_SPACE_RE = re.compile(r'[\s\u0085]+')
_PLAIN_KEY_STRIP_RE = re.compile(r'[\s\u0085【】「」『』《》〈〉\[\]()（）"“”\'‘’]+')
_PLAIN_KEY_TRAIL_RE = re.compile(r'[。！？.!?…]+$')
_CONTROL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')

# Strict URL & HTML rejection inside AI summaries and quotes.
_FORBIDDEN_URL_RE = re.compile(
    r'(?:https?|ftp|file|javascript|vbscript|data|mailto)\s*:'
    r'|(?<![A-Za-z0-9:])//[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+'
    r'|(?<![A-Za-z0-9_])www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+'
    r'|(?<![A-Za-z0-9_])[A-Za-z0-9-]+\.(?:com|org|net|io|ai|cn|co|gov|edu|dev|app|me|tv|uk|jp|de|fr|hk|tw|sg)/',
    re.IGNORECASE,
)
_FULLWIDTH_LATIN_RE = re.compile(r'[\uff21-\uff3a\uff41-\uff5a]')
_FORBIDDEN_HTML_RE = re.compile(
    r'<\s*/?\s*[A-Za-z!/?][^>]*>'
    r'|<\s*(?:script|iframe|object|embed|svg|img|style|link|meta|form|input|body|html|a)\b'
    r'|<!--|-->',
    re.IGNORECASE,
)

# Grounding extractors for numbers, magnitude units, Unicode minus signs, Chinese numerals, dates, and Latin proper nouns.
_MINUS_SIGN_CHARS = '-\u2212\uff0d\u2010\u2011\u2012\u2013\u2014\ufe63负'
_CJK_NUM_CHAR = '零〇一二两三四五六七八九十百千万亿'
_BETWEEN_DIGITS_WS_RE = re.compile(r'(?<=\d)[\s\u0085]+(?=\d)')
_DATE_RE = re.compile(
    r'\d{4}[-/.]\d{1,2}(?:[-/.]\d{1,2})?'
    r'|\d{4}年\d{1,2}月(?:\d{1,2}[日号])?'
    r'|\d{1,2}月\d{1,2}[日号]'
    r'|\d{4}年'
    r'|\d{1,2}月'
    r'|\d{1,2}[日号]'
)
_PERCENT_ARABIC_RE = re.compile(r'\d+(?:,\d{3})*(?:\.\d+)?[%％]')
_PERCENT_CJK_RE = re.compile(r'百分之[零一二三四五六七八九十百千万两〇点.]+')
_ARABIC_MAGNITUDE_UNIT_RE = r'[余多]?(?:个百分点|百分点|万亿|千亿|百亿|十亿|千万|百万|十万|亿|万|千|百|倍|成|[%％])'
_SIGNED_NUM_RE = re.compile(
    rf'(?<![0-9A-Za-z])[{_MINUS_SIGN_CHARS}](\d+(?:,\d{{3}})*(?:\.\d+)*(?:{_ARABIC_MAGNITUDE_UNIT_RE})?)'
)
_ARABIC_NUM_UNIT_RE = re.compile(
    rf'(\d+(?:,\d{{3}})*(?:\.\d+)*)({_ARABIC_MAGNITUDE_UNIT_RE})?'
)
_CJK_QUANTITY_RE = re.compile(
    rf'[{_CJK_NUM_CHAR}]{{2,}}(?:点[零〇一二两三四五六七八九]+)?[倍成]?'
    rf'|[零〇一二两三四五六七八九十]点[零〇一二两三四五六七八九]+[十百千万亿倍成]*'
    rf'|[零〇一二两三四五六七八九十][倍成]'
    rf'|[百千万亿]倍'
    rf'|数[十百千万亿]+[倍成]?'
    rf'|(?:上|几|近|逾|超|过|破|以)(?!千问|百度(?!电)|万物|百姓)[十百千万亿]+(?![{_CJK_NUM_CHAR}])倍?'
)
_LATIN_TOKEN_RE = re.compile(r'[A-Za-z0-9]*[A-Za-z][A-Za-z0-9_.+#-]*')


def _compact_for_grounding(text: str) -> str:
    """Strip whitespace for token grounding without gluing adjacent digits (e.g. '10 20' stays '10 20')."""
    if not isinstance(text, str):
        return ''
    marked = _BETWEEN_DIGITS_WS_RE.sub('\x00', text)
    return _COUNT_SPACE_RE.sub('', marked).replace('\x00', ' ')


def strip_ws(text: str) -> str:
    """Remove all whitespace without fullwidth/halfwidth normalization (per B3)."""
    if not isinstance(text, str):
        return ''
    return _COUNT_SPACE_RE.sub('', text)


def visible_length(text: Any) -> int:
    """Count non-whitespace characters, matching web-v11/lib.js:visibleLength."""
    if not isinstance(text, str):
        return 0
    return len(_COUNT_SPACE_RE.sub('', text))


def plain_key(text: Any) -> str:
    """Normalized key for duplicate title checks, matching web-v11/lib.js:plainKey."""
    if not isinstance(text, str):
        return ''
    return _PLAIN_KEY_TRAIL_RE.sub('', _PLAIN_KEY_STRIP_RE.sub('', text)).lower()


def is_title_match(text: str, title: str) -> bool:
    """Return True if a leading block duplicates the article title (matches lib.js:isTitleMatch)."""
    title_key = plain_key(title)
    if not title_key:
        return False
    block_key = plain_key(text)
    if not block_key:
        return False
    if block_key == title_key:
        return True
    return (
        len(title_key) >= 10
        and len(block_key) >= 10
        and abs(len(block_key) - len(title_key)) <= 2
        and (title_key in block_key or block_key in title_key)
    )


def has_finance_table(blocks: Any) -> bool:
    """Return True if blocks contain any finance table block (excluded per A10 / B2)."""
    if not isinstance(blocks, list):
        return False
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if valid_finance_table(block):
            return True
        if 'table' in block and block.get('table') is not None:
            return True
    return False


def extract_slots(blocks: Any) -> list[str]:
    """Extract slot texts in default _block_texts mode (1:1 aligned with lib.js:annotateBlockTextSlots).

    Indices 0..len(slots)-1 map directly to `data-orig-slot` for articles without finance tables.
    """
    if not isinstance(blocks, list) or not blocks:
        return []
    out: list[str] = []
    for text in _block_texts(blocks, captions=False, finance_tables=False):
        out.append(text if isinstance(text, str) else '')
    return out


def allowed_slot_indices(blocks: Any, title: str = '') -> frozenset[int]:
    """Return eligible slot indices (excludes leading duplicate title and <15 visible-char noise)."""
    if has_finance_table(blocks):
        return frozenset()
    slots = extract_slots(blocks)
    allowed: list[int] = []
    for idx, text in enumerate(slots):
        if visible_length(text) < MIN_SLOT_VISIBLE_CHARS:
            continue
        if idx < TITLE_DUP_WINDOW_SLOTS and title and is_title_match(text, title):
            continue
        allowed.append(idx)
    return frozenset(allowed)


def article_char_count(item: Mapping[str, Any]) -> int:
    """Compute visible character count matching web-v11/lib.js:articleLength(title, blockTexts)."""
    blocks = item.get('blocks')
    if not isinstance(blocks, list) or not blocks:
        return 0
    title = item.get('title') if isinstance(item.get('title'), str) else ''
    parts = [text for text in extract_slots(blocks) if visible_length(text) > 0]
    if not parts:
        return 0

    def _norm(s: str) -> str:
        return re.sub(r'[【】\s\u0085]+', '', s)

    first = re.sub(r'^[\s\u0085]+', '', parts[0])
    nl = first.find('\n')
    heading = first if nl < 0 else first[:nl]
    bracketed = re.match(r'^【([^】]+)】', first)
    if _norm(title) and _norm(title) == _norm(heading):
        parts[0] = '' if nl < 0 else first[nl + 1:]
    elif bracketed and _norm(title) == _norm(bracketed.group(1)):
        parts[0] = first[len(bracketed.group(0)):]
    return visible_length(title) + sum(visible_length(part) for part in parts)


def compute_content_hash(item: Mapping[str, Any]) -> str:
    """Compute deterministic SHA-256 content hash over public title, slot texts, and table flag."""
    blocks = item.get('blocks')
    payload = {
        'title': item.get('title') if isinstance(item.get('title'), str) else '',
        'slots': extract_slots(blocks),
        'has_table': has_finance_table(blocks),
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), sort_keys=True).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def contains_forbidden_url_or_html(text: str) -> bool:
    """Return True if text contains any URL, URI scheme, or HTML tag/comment."""
    if not isinstance(text, str):
        return True
    if _FORBIDDEN_URL_RE.search(text):
        return True
    if _FORBIDDEN_HTML_RE.search(text):
        return True
    return False


def _extract_latin_terms(text: str) -> list[str]:
    terms: list[str] = []
    for match in _LATIN_TOKEN_RE.finditer(text):
        token = match.group(0).strip('._-')
        if len(token) >= 2 and any('a' <= ch.lower() <= 'z' for ch in token):
            terms.append(token)
    return terms


def _token_grounded_in_slot(point: str, slot_text: str) -> bool:
    """Verify every number/unit, Chinese numeral, percentage, date, and Latin proper noun (len>=2) appears in `slot_text`."""
    point_compact = _compact_for_grounding(point)
    slot_compact = _compact_for_grounding(slot_text)

    # 1. Dates
    for match in _DATE_RE.finditer(point_compact):
        tok = match.group(0)
        suffix = r'(?![0-9])' if tok[-1].isdigit() else ''
        pattern = rf'(?<![0-9]){re.escape(tok)}{suffix}'
        if not re.search(pattern, slot_compact):
            return False

    # 2. Percentages (Arabic & Chinese)
    for match in _PERCENT_ARABIC_RE.finditer(point_compact):
        tok = match.group(0)
        if not re.search(rf'(?<![0-9.,]){re.escape(tok)}', slot_compact):
            return False
    for match in _PERCENT_CJK_RE.finditer(point_compact):
        if match.group(0) not in slot_compact:
            return False

    # 3. Signed negative numbers including Unicode minus/dash variants (prevent +45% -> −45% bypass)
    for match in _SIGNED_NUM_RE.finditer(point_compact):
        num_and_unit = match.group(1)
        suffix = r'(?![0-9])(?!\.\d)(?!,\d)' if num_and_unit[-1].isdigit() else ''
        if not re.search(rf'(?<![0-9A-Za-z])[{_MINUS_SIGN_CHARS}]{re.escape(num_and_unit)}{suffix}', slot_compact):
            return False

    # 4. All Arabic numbers bound tightly with their magnitude unit (blocks 15亿->15万 & 10 20->1020)
    for match in _ARABIC_NUM_UNIT_RE.finditer(point_compact):
        num = match.group(1)
        unit = match.group(2) or ''
        if unit:
            unit_tail = r'(?![十百千万亿])' if unit[-1] in '十百千万' else ''
            pattern = rf'(?<![0-9])(?<!\d\.)(?<!\d,){re.escape(num + unit)}{unit_tail}'
        else:
            pattern = (
                rf'(?<![0-9])(?<!\d\.)(?<!\d,){re.escape(num)}'
                r'(?![0-9])(?!\.\d)(?!,\d)(?![余多]?(?:[万亿千百倍成%％]|个?百分点))'
            )
        if not re.search(pattern, slot_compact):
            return False

    # 5. Chinese numerals & quantifiers (e.g. 三百倍, 九成, 两万, 两千; allows common words 一家/一个/第一/进一步/统一)
    for match in _CJK_QUANTITY_RE.finditer(point_compact):
        tok = match.group(0)
        lead_guard = '' if tok[0] not in _CJK_NUM_CHAR else rf'(?<![{_CJK_NUM_CHAR}])'
        tail_guard = '' if tok[-1] in '倍成' else rf'(?![{_CJK_NUM_CHAR}倍成])'
        if not re.search(rf'{lead_guard}{re.escape(tok)}{tail_guard}', slot_compact):
            return False

    # 6. All Latin proper nouns / identifiers (length >= 2) with ASCII alphanumeric boundaries
    for term in _extract_latin_terms(point):
        if not re.search(rf'(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])', slot_text, re.IGNORECASE):
            return False

    return True


def verify_point(
    raw_point: Any,
    slots: Sequence[str],
    allowed_slots: frozenset[int],
) -> tuple[dict[str, Any] | None, str | None]:
    """Deterministically validate a single candidate point.

    Returns (clean_point_dict, None) on success or (None, reject_reason) on failure.
    """
    if not isinstance(raw_point, Mapping):
        return None, 'invalid_point_type'

    slot_idx = raw_point.get('slot_idx')
    if type(slot_idx) is not int:
        return None, 'invalid_slot_idx_type'
    if slot_idx not in allowed_slots or not (0 <= slot_idx < len(slots)):
        return None, 'slot_idx_not_allowed'

    quote = raw_point.get('quote')
    if not isinstance(quote, str):
        return None, 'invalid_quote_type'
    quote_trimmed = quote.strip()
    if not quote_trimmed or _CONTROL_CHAR_RE.search(quote_trimmed):
        return None, 'invalid_quote_control'
    if contains_forbidden_url_or_html(quote_trimmed):
        return None, 'quote_forbidden_url_or_html'
    clean_quote = strip_ws(quote_trimmed)
    if not (MIN_QUOTE_CHARS <= len(clean_quote) <= MAX_QUOTE_CHARS):
        return None, 'quote_length_out_of_range'
    slot_text = slots[slot_idx]
    if clean_quote not in strip_ws(slot_text):
        return None, 'quote_not_exact_substring'

    point = raw_point.get('point')
    if not isinstance(point, str):
        return None, 'invalid_point_text_type'
    point_trimmed = point.strip()
    if not point_trimmed or _CONTROL_CHAR_RE.search(point_trimmed):
        return None, 'invalid_point_control'
    point_vlen = visible_length(point_trimmed)
    if not (MIN_POINT_VISIBLE_CHARS <= point_vlen <= MAX_POINT_VISIBLE_CHARS):
        return None, 'point_length_out_of_range'
    if contains_forbidden_url_or_html(point_trimmed):
        return None, 'point_forbidden_url_or_html'
    if _FULLWIDTH_LATIN_RE.search(point_trimmed):
        return None, 'point_fullwidth_latin_forbidden'
    if not public_text(point_trimmed):
        return None, 'point_failed_public_text'
    if not _token_grounded_in_slot(point_trimmed, slot_text):
        return None, 'point_ungrounded_token'

    return {
        'slot_idx': slot_idx,
        'quote': quote_trimmed,
        'point': point_trimmed,
        'ai_summary': True,
    }, None


def verify_points_against_item(
    raw_points: Any,
    item: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Verify candidate points against a public article item.

    - Excludes finance-table items or blockless items.
    - Keeps at most 1 point per distinct allowed slot, capped at 3 points total.
    - Discards the entire article (returns []) if fewer than 2 valid points survive.
    """
    if not isinstance(item, Mapping):
        return [], ['invalid_item']
    blocks = item.get('blocks')
    if not isinstance(blocks, list) or not blocks:
        return [], ['empty_blocks']
    if has_finance_table(blocks):
        return [], ['finance_table_excluded']
    if not isinstance(raw_points, list):
        return [], ['invalid_points_list']

    slots = extract_slots(blocks)
    title = item.get('title') if isinstance(item.get('title'), str) else ''
    allowed = allowed_slot_indices(blocks, title=title)
    if len(allowed) < MIN_POINTS_PER_ARTICLE:
        return [], ['insufficient_allowed_slots']

    verified: list[dict[str, Any]] = []
    reasons: list[str] = []
    used_slots: set[int] = set()
    for candidate in raw_points:
        if len(verified) >= MAX_POINTS_PER_ARTICLE:
            break
        cleaned, reason = verify_point(candidate, slots, allowed)
        if cleaned is None:
            reasons.append(reason or 'rejected')
            continue
        if cleaned['slot_idx'] in used_slots:
            reasons.append('duplicate_slot_idx')
            continue
        used_slots.add(cleaned['slot_idx'])
        verified.append(cleaned)

    if len(verified) < MIN_POINTS_PER_ARTICLE:
        reasons.append('below_min_points')
        return [], reasons
    return verified, reasons
