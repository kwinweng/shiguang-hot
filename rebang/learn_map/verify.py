"""Two-layer faithfulness gate for `#/learn`: Layer-1 deterministic grounding + Layer-2 adversarial checks.

Hard invariants (spec-v2-locked §5.3 & 9-category matrix):
- Quote: `8–64` visible chars, preserves inter-digit whitespace boundary (`10 20` != `1020`),
  re-sliced verbatim from `slots[quote_para_idx]`, never trusts model-rewritten quote text.
- Insight: `8–160` visible chars (no 45-char floor), grounded in `title + evidence_para_idxs`
  (plus verified `source_name` Latin publisher tokens only — never numbers).
- Multi-paragraph evidence: `quote_para_idx` and `evidence_para_idxs` (1..3 unique strict ints,
  no bools, subset of Stage-1 input paragraphs and `allowed_slot_indices`, containing `quote_para_idx`).
- Grounding: dates, percentages, signed negative & positive polarity (`-20%` vs `+20%`),
  numbers bound to magnitude + measurement units (`30小时` vs `30秒`), comparative polarity
  (`小于` vs `大于`, `<` vs `>`), Chinese quantifiers, and Latin proper nouns (`len >= 2`,
  Unicode hyphen `\u2010-\u2014\u2212` normalized to `-`).
- Narrowed sensitive terms for quotes (excludes `launchd`/`private`), full NFKC blocklist for AI
  text, recursive `FORBIDDEN_OUTPUT_KEYS` check, strict HTML/URL rejection.
- Per-`aid` keyword validation (never union-masked), strong `(aid, para_idx)` `evidence_refs` on
  `evolution_summary`, `top_takeaways` (`0..2`), and `war_room_suggestions` (`0..2`).
- Stage 2 & Stage 3b fail-closed adversarial review verification: only `verdict == "pass"` with
  `issues == []` passes; `fail` NEVER flips to `pass`; `unknown`/missing/duplicate/malformed drops.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence, Set as AbstractSet
import re
from typing import Any

from rebang.chinese_news import public_text
from rebang.learn_map.schema import (
    FIXED_SUBTOPIC_IDS,
    PUBLIC_AI_FORBIDDEN_TERMS,
    QUOTE_FORBIDDEN_INTERNAL_TERMS,
    contains_forbidden_output_keys,
    find_forbidden_sensitive_term,
    is_strict_int,
    validate_public_https_url,
)
from rebang.longform_points.verify import (
    allowed_slot_indices,
    extract_slots,
    has_finance_table,
    visible_length,
)

MIN_QUOTE_CHARS = 8
MAX_QUOTE_CHARS = 64
MIN_INSIGHT_CHARS = 8
MAX_INSIGHT_CHARS = 160
MIN_EVOLUTION_CHARS = 12
MAX_EVOLUTION_CHARS = 420
MIN_TAKEAWAY_TITLE_CHARS = 6
MAX_TAKEAWAY_TITLE_CHARS = 80
MIN_TAKEAWAY_WHY_CHARS = 12
MAX_TAKEAWAY_WHY_CHARS = 360
MIN_KEYWORD_CHARS = 2
MAX_KEYWORD_CHARS = 40
MIN_KEYWORD_BRIEF_CHARS = 6
MAX_KEYWORD_BRIEF_CHARS = 80
MAX_TOP_TAKEAWAYS = 2
MAX_PRIVATE_SUGGESTIONS = 2
MAX_EVIDENCE_PARAS = 3

_STAGE1_ALLOWED_KEYS = frozenset({'subtopic_id', 'quote_para_idx', 'evidence_para_idxs', 'quote', 'insight'})
_STAGE2_ALLOWED_KEYS = frozenset({'verdict', 'issues', 'summary'})
_STAGE2_ALLOWED_VERDICTS = frozenset({'pass', 'fail', 'unknown'})

_CONTROL_CHAR_RE = re.compile(r'[\x00-\x1f\x7f]')
_WS_RE = re.compile(r'[\s\u0085]+')
_BETWEEN_DIGITS_WS_RE = re.compile(r'(?<=\d)[\s\u0085]+(?=\d)')
_FULLWIDTH_LATIN_RE = re.compile(r'[\uff21-\uff3a\uff41-\uff5a]')
_UNICODE_HYPHEN_RE = re.compile(r'[\u2010\u2011\u2012\u2013\u2014\u2212\ufe63]')

_FORBIDDEN_URL_RE = re.compile(
    r'(?:https?|ftp|file|javascript|vbscript|data|mailto)\s*:'
    r'|(?<![A-Za-z0-9:])//[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+'
    r'|(?<![A-Za-z0-9_])www\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+'
    r'|(?<![A-Za-z0-9_])[A-Za-z0-9-]+\.(?:com|org|net|io|ai|cn|co|gov|edu|dev|app|me|tv|uk|jp|de|fr|hk|tw|sg)/'
    r'|(?<![0-9.])(?:(?:25[0-5]|2[0-4]\d|1?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|1?\d\d?)(?![0-9.])',
    re.IGNORECASE,
)

# Blocks HTML tags/comments while allowing math comparisons like `p < 0.05` or `x < 10`.
_FORBIDDEN_HTML_RE = re.compile(
    r'<\s*/?\s*[A-Za-z!/?][^>]*>'
    r'|<\s*(?:script|iframe|object|embed|svg|img|style|link|meta|form|input|body|html)\b'
    r'|<\s*a\s+[A-Za-z]'
    r'|<!--|-->',
    re.IGNORECASE,
)

_MINUS_SIGN_CHARS = r'\-\u2212\uff0d\u2010\u2011\u2012\u2013\u2014\ufe63负'
_PLUS_SIGN_CHARS = r'\+\uff0b正'
_CJK_NUM_CHAR = '零〇一二两三四五六七八九十百千万亿'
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
_MEASURE_UNIT_RE = (
    r'毫秒|微秒|纳秒|分钟|小时|个月|秒|天|周|年|美元|亿元|万元|港元|元|'
    r'TB|GB|MB|KB|PB|GHz|MHz|kHz|Hz|ms|kW'
)
_SIGNED_NEG_NUM_RE = re.compile(
    rf'(?<![0-9A-Za-z%％])[{_MINUS_SIGN_CHARS}](\d+(?:,\d{{3}})*(?:\.\d+)*(?:{_ARABIC_MAGNITUDE_UNIT_RE})?)'
)
_SIGNED_POS_NUM_RE = re.compile(
    rf'(?<![0-9A-Za-z%％])[{_PLUS_SIGN_CHARS}](\d+(?:,\d{{3}})*(?:\.\d+)*(?:{_ARABIC_MAGNITUDE_UNIT_RE})?)'
)
_ARABIC_NUM_UNIT_RE = re.compile(
    rf'(\d+(?:,\d{{3}})*(?:\.\d+)*)({_ARABIC_MAGNITUDE_UNIT_RE})?'
)
_NUM_MEASURE_UNIT_RE = re.compile(
    rf'(?<![0-9A-Za-z.])(\d+(?:,\d{{3}})*(?:\.\d+)*)({_MEASURE_UNIT_RE})(?![A-Za-z])'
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

_COMP_LT_RE = re.compile(
    r'(?:小于|低于|少于|不足|不到|不超过|<|＜)(\d+(?:,\d{3})*(?:\.\d+)*(?:[%％]|' + _MEASURE_UNIT_RE + r')?)'
)
_COMP_GT_RE = re.compile(
    r'(?:大于|高于|多于|超过|逾|>|＞)(\d+(?:,\d{3})*(?:\.\d+)*(?:[%％]|' + _MEASURE_UNIT_RE + r')?)'
)
_KW_SPLIT_RE = re.compile(r'[\s/、,+&|（）()【】「」『』《》:：;；]+')
_HAN_RUN_RE = re.compile(r'[\u4e00-\u9fff]{2,}')


def contains_forbidden_url_or_html(text: Any) -> bool:
    if not isinstance(text, str):
        return True
    if _FORBIDDEN_URL_RE.search(text):
        return True
    if _FORBIDDEN_HTML_RE.search(text):
        return True
    return False


def _normalize_hyphens(text: str) -> str:
    return _UNICODE_HYPHEN_RE.sub('-', text)


def _compact_preserving_digit_boundary(text: str) -> tuple[str, list[int]]:
    """Strip whitespace while inserting `\x00` sentinel between digits (`10 20` stays `10\x0020`).

    Returns `(compact_str, orig_index_map)` where `orig_index_map[k]` is the character index in
    `text` corresponding to `compact_str[k]`.
    """
    out_chars: list[str] = []
    out_pos: list[int] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch.isspace() or ch == '\u0085':
            j = i + 1
            while j < n and (text[j].isspace() or text[j] == '\u0085'):
                j += 1
            prev_is_digit = i > 0 and text[i - 1].isascii() and text[i - 1].isdigit()
            next_is_digit = j < n and text[j].isascii() and text[j].isdigit()
            if prev_is_digit and next_is_digit:
                out_chars.append('\x00')
                out_pos.append(i)
            i = j
            continue
        out_chars.append(ch)
        out_pos.append(i)
        i += 1
    return ''.join(out_chars), out_pos


def extract_exact_quote_from_slot(candidate_quote: Any, slot_text: str) -> tuple[str | None, str | None]:
    """Validate `candidate_quote` as an exact contiguous substring of `slot_text` and re-slice from `slot_text`.

    - Preserves inter-digit whitespace boundary (`10 20` != `1020`).
    - Rejects any punctuation/character/hyphen modification.
    - Enforces `8 <= visible_length <= 64`, no control chars, no URL/HTML, no quote-forbidden terms.
    - Returns `(verbatim_slice_from_slot, None)` on success or `(None, reason)` on failure.
    """
    if not isinstance(candidate_quote, str):
        return None, 'invalid_quote_type'
    trimmed = candidate_quote.strip()
    if not trimmed or _CONTROL_CHAR_RE.search(trimmed):
        return None, 'invalid_quote_control'
    if contains_forbidden_url_or_html(trimmed):
        return None, 'quote_forbidden_url_or_html'
    if find_forbidden_sensitive_term(trimmed, terms=QUOTE_FORBIDDEN_INTERNAL_TERMS) is not None:
        return None, 'quote_forbidden_sensitive_term'

    q_compact, _ = _compact_preserving_digit_boundary(trimmed)
    q_vlen = visible_length(trimmed)
    if not (MIN_QUOTE_CHARS <= q_vlen <= MAX_QUOTE_CHARS):
        return None, 'quote_length_out_of_range'

    slot_compact, slot_positions = _compact_preserving_digit_boundary(slot_text)
    pos = slot_compact.find(q_compact)
    if pos < 0:
        return None, 'quote_not_exact_substring'

    # Re-slice directly from original slot_text (never trust model's copy).
    orig_start = slot_positions[pos]
    orig_end = slot_positions[pos + len(q_compact) - 1] + 1
    sliced = slot_text[orig_start:orig_end].strip()
    if not (MIN_QUOTE_CHARS <= visible_length(sliced) <= MAX_QUOTE_CHARS):
        return None, 'quote_length_out_of_range'
    if contains_forbidden_url_or_html(sliced):
        return None, 'quote_forbidden_url_or_html'
    if find_forbidden_sensitive_term(sliced, terms=QUOTE_FORBIDDEN_INTERNAL_TERMS) is not None:
        return None, 'quote_forbidden_sensitive_term'
    return sliced, None


def _compact_for_grounding(text: str) -> str:
    if not isinstance(text, str):
        return ''
    marked = _BETWEEN_DIGITS_WS_RE.sub('\x00', text)
    return _WS_RE.sub('', marked).replace('\x00', ' ')


def _extract_latin_terms(text: str) -> list[str]:
    norm = _normalize_hyphens(text)
    terms: list[str] = []
    for match in _LATIN_TOKEN_RE.finditer(norm):
        token = match.group(0).strip('._-')
        if len(token) >= 2 and any('a' <= ch.lower() <= 'z' for ch in token):
            terms.append(token)
    return terms


def tokens_grounded_in_evidence(
    claim_text: str,
    evidence_text: str,
    *,
    source_latin_names: Sequence[str] = (),
) -> tuple[bool, str | None]:
    """Verify every date, percentage, sign, number+unit, comparator polarity, CJK quantity, and Latin proper noun.

    `source_latin_names` optionally supplies verified publisher Latin tokens (e.g. `Anthropic`, `OpenAI`)
    for Latin-token attribution ONLY — NEVER for numbers, dates, percentages, or units.
    """
    claim_compact = _compact_for_grounding(claim_text)
    ev_compact = _compact_for_grounding(evidence_text)

    # 1. Dates
    for match in _DATE_RE.finditer(claim_compact):
        tok = match.group(0)
        suffix = r'(?![0-9])' if tok[-1].isdigit() else ''
        if not re.search(rf'(?<![0-9]){re.escape(tok)}{suffix}', ev_compact):
            return False, 'ungrounded_date'

    # 2. Percentages (Arabic & CJK)
    for match in _PERCENT_ARABIC_RE.finditer(claim_compact):
        tok = match.group(0)
        if not re.search(rf'(?<![0-9.,]){re.escape(tok)}', ev_compact):
            return False, 'ungrounded_percent'
    for match in _PERCENT_CJK_RE.finditer(claim_compact):
        if match.group(0) not in ev_compact:
            return False, 'ungrounded_percent_cjk'

    # 3. Signed negative numbers (blocks +20% -> -20% inversion)
    for match in _SIGNED_NEG_NUM_RE.finditer(claim_compact):
        num_and_unit = match.group(1)
        suffix = r'(?![0-9])(?!\.\d)(?!,\d)' if num_and_unit[-1].isdigit() else ''
        if not re.search(rf'(?<![0-9A-Za-z])[{_MINUS_SIGN_CHARS}]{re.escape(num_and_unit)}{suffix}', ev_compact):
            return False, 'ungrounded_negative_sign'

    # 4. Signed positive numbers (blocks -20% -> +20% inversion when evidence only has negative)
    for match in _SIGNED_POS_NUM_RE.finditer(claim_compact):
        num_and_unit = match.group(1)
        suffix = r'(?![0-9])(?!\.\d)(?!,\d)' if num_and_unit[-1].isdigit() else ''
        non_neg_pattern = rf'(?<![0-9A-Za-z{_MINUS_SIGN_CHARS}]){re.escape(num_and_unit)}{suffix}'
        pos_pattern = rf'(?<![0-9A-Za-z])[{_PLUS_SIGN_CHARS}]{re.escape(num_and_unit)}{suffix}'
        if not (re.search(pos_pattern, ev_compact) or re.search(non_neg_pattern, ev_compact)):
            return False, 'ungrounded_positive_sign'

    # 5. Measurement units bound to numbers (blocks `30小时` -> `30秒`)
    for match in _NUM_MEASURE_UNIT_RE.finditer(claim_compact):
        num, unit = match.group(1), match.group(2)
        if not re.search(rf'(?<![0-9.,]){re.escape(num + unit)}(?![A-Za-z])', ev_compact):
            return False, 'ungrounded_measurement_unit'

    # 6. Comparator polarity checks (blocks `小于 -> 大于`, `低于 -> 高于`, `<0.999` vs `>0.999`)
    ev_lt_nums = {m.group(1) for m in _COMP_LT_RE.finditer(ev_compact)}
    ev_gt_nums = {m.group(1) for m in _COMP_GT_RE.finditer(ev_compact)}
    for match in _COMP_LT_RE.finditer(claim_compact):
        val = match.group(1)
        if val in ev_gt_nums and val not in ev_lt_nums:
            return False, 'comparator_polarity_inverted'
    for match in _COMP_GT_RE.finditer(claim_compact):
        val = match.group(1)
        if val in ev_lt_nums and val not in ev_gt_nums:
            return False, 'comparator_polarity_inverted'

    # 7. Arabic numbers bound with magnitude units (blocks `15亿` -> `15万` & `10 20` -> `1020`)
    for match in _ARABIC_NUM_UNIT_RE.finditer(claim_compact):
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
        if not re.search(pattern, ev_compact):
            return False, 'ungrounded_number'

    # 8. Chinese numerals & quantifiers
    for match in _CJK_QUANTITY_RE.finditer(claim_compact):
        tok = match.group(0)
        lead_guard = '' if tok[0] not in _CJK_NUM_CHAR else rf'(?<![{_CJK_NUM_CHAR}])'
        tail_guard = '' if tok[-1] in '倍成' else rf'(?![{_CJK_NUM_CHAR}倍成])'
        if not re.search(rf'{lead_guard}{re.escape(tok)}{tail_guard}', ev_compact):
            return False, 'ungrounded_cjk_quantity'

    # 9. Latin proper nouns (`len >= 2`) with Unicode hyphen normalization
    ev_latin_scope = _normalize_hyphens(evidence_text)
    if source_latin_names:
        extra_latin: list[str] = []
        for s_name in source_latin_names:
            if isinstance(s_name, str):
                extra_latin.extend(_extract_latin_terms(s_name))
        if extra_latin:
            ev_latin_scope = ev_latin_scope + '\n' + ' '.join(extra_latin)

    for term in _extract_latin_terms(claim_text):
        if not re.search(rf'(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])', ev_latin_scope, re.IGNORECASE):
            return False, f'ungrounded_latin:{term}'

    return True, None


def _validate_public_ai_text(
    raw: Any,
    *,
    min_chars: int,
    max_chars: int,
    field_name: str,
    require_public_text: bool = True,
) -> tuple[str | None, str | None]:
    if not isinstance(raw, str):
        return None, f'invalid_{field_name}_type'
    trimmed = raw.strip()
    if not trimmed or _CONTROL_CHAR_RE.search(trimmed):
        return None, f'invalid_{field_name}_control'
    vlen = visible_length(trimmed)
    if not (min_chars <= vlen <= max_chars):
        return None, f'{field_name}_length_out_of_range'
    if contains_forbidden_url_or_html(trimmed):
        return None, f'{field_name}_forbidden_url_or_html'
    if _FULLWIDTH_LATIN_RE.search(trimmed):
        return None, f'{field_name}_fullwidth_latin_forbidden'
    if find_forbidden_sensitive_term(trimmed, terms=PUBLIC_AI_FORBIDDEN_TERMS) is not None:
        return None, f'{field_name}_forbidden_sensitive_term'
    if require_public_text and not public_text(trimmed):
        return None, f'{field_name}_failed_public_text'
    return trimmed, None


# ---------- Stage 1 Deterministic Verification ----------

def verify_stage1_candidate(
    raw_candidate: Any,
    item: Mapping[str, Any],
    *,
    input_para_idxs: AbstractSet[int] | None = None,
    source_name: str = '',
) -> tuple[dict[str, Any] | None, str | None]:
    """Deterministically verify a Stage-1 single-article extraction against live `item` blocks.

    Returns `(clean_verified_dict, None)` on pass or `(None, reject_reason)` on fail.
    """
    if not isinstance(raw_candidate, Mapping):
        return None, 'invalid_candidate_type'
    unknown_keys = set(raw_candidate.keys()) - _STAGE1_ALLOWED_KEYS
    if unknown_keys:
        return None, 'unknown_candidate_keys'
    if contains_forbidden_output_keys(raw_candidate) is not None:
        return None, 'forbidden_output_key'

    blocks = item.get('blocks')
    if not isinstance(blocks, list) or not blocks:
        return None, 'empty_blocks'
    if has_finance_table(blocks):
        return None, 'finance_table_excluded'

    title = item.get('title') if isinstance(item.get('title'), str) else ''
    if not title.strip() or contains_forbidden_url_or_html(title):
        return None, 'invalid_title'
    if find_forbidden_sensitive_term(title, terms=QUOTE_FORBIDDEN_INTERNAL_TERMS) is not None:
        return None, 'title_forbidden_sensitive_term'

    subtopic_id = raw_candidate.get('subtopic_id')
    if not isinstance(subtopic_id, str) or subtopic_id not in FIXED_SUBTOPIC_IDS:
        return None, 'invalid_subtopic_id'

    slots = extract_slots(blocks)
    allowed = allowed_slot_indices(blocks, title=title)
    permitted = allowed if input_para_idxs is None else (allowed & frozenset(input_para_idxs))

    quote_para_idx = raw_candidate.get('quote_para_idx')
    if not is_strict_int(quote_para_idx):
        return None, 'invalid_quote_para_idx_type'
    if quote_para_idx not in permitted or not (0 <= quote_para_idx < len(slots)):
        return None, 'quote_para_idx_not_allowed'

    raw_ev_idxs = raw_candidate.get('evidence_para_idxs')
    if not isinstance(raw_ev_idxs, list) or not (1 <= len(raw_ev_idxs) <= MAX_EVIDENCE_PARAS):
        return None, 'invalid_evidence_para_idxs'
    ev_idxs: list[int] = []
    seen_ev: set[int] = set()
    for idx in raw_ev_idxs:
        if not is_strict_int(idx):
            return None, 'invalid_evidence_para_idx_type'
        if idx in seen_ev:
            return None, 'duplicate_evidence_para_idx'
        if idx not in permitted or not (0 <= idx < len(slots)):
            return None, 'evidence_para_idx_not_allowed'
        seen_ev.add(idx)
        ev_idxs.append(idx)
    if quote_para_idx not in seen_ev:
        return None, 'quote_para_not_in_evidence_paras'

    sliced_quote, q_err = extract_exact_quote_from_slot(raw_candidate.get('quote'), slots[quote_para_idx])
    if sliced_quote is None:
        return None, q_err or 'quote_rejected'

    clean_insight, i_err = _validate_public_ai_text(
        raw_candidate.get('insight'),
        min_chars=MIN_INSIGHT_CHARS,
        max_chars=MAX_INSIGHT_CHARS,
        field_name='insight',
    )
    if clean_insight is None:
        return None, i_err or 'insight_rejected'

    evidence_text = title + '\n' + '\n'.join(slots[idx] for idx in sorted(ev_idxs))
    eff_source = source_name or (
        item.get('source_name') if isinstance(item.get('source_name'), str)
        else (item.get('source') if isinstance(item.get('source'), str) else '')
    )
    grounded, g_err = tokens_grounded_in_evidence(
        clean_insight,
        evidence_text,
        source_latin_names=(eff_source,) if eff_source else (),
    )
    if not grounded:
        return None, g_err or 'insight_ungrounded'

    return {
        'subtopic_id': subtopic_id,
        'quote_para_idx': quote_para_idx,
        'evidence_para_idxs': sorted(ev_idxs),
        'quote': sliced_quote,
        'insight': clean_insight,
    }, None


# ---------- Stage 2 Adversarial Verification (Fail-Closed) ----------

def verify_stage2_response(
    raw_response: Any,
    *,
    slots: Sequence[str],
    allowed_para_idxs: AbstractSet[int],
) -> tuple[bool, str, dict[str, Any]]:
    """Strictly validate Stage-2 adversarial review output (fail-closed).

    - ONLY `verdict == "pass"` with `issues == []` passes.
    - `verdict == "fail"` NEVER flips to pass (counter-evidence quote verified for audit stats only).
    - `verdict == "unknown"`, missing fields, unknown keys, or invalid types fail closed.
    """
    audit: dict[str, Any] = {
        'verdict': 'invalid',
        'issue_count': 0,
        'verified_counter_quotes': 0,
        'unverified_counter_quotes': 0,
    }
    if not isinstance(raw_response, Mapping):
        return False, 'stage2_invalid_root', audit
    unknown = set(raw_response.keys()) - _STAGE2_ALLOWED_KEYS
    if unknown:
        return False, 'stage2_unknown_keys', audit

    verdict = raw_response.get('verdict')
    if not isinstance(verdict, str) or verdict not in _STAGE2_ALLOWED_VERDICTS:
        return False, 'stage2_invalid_verdict', audit
    audit['verdict'] = verdict

    issues = raw_response.get('issues')
    if not isinstance(issues, list):
        return False, 'stage2_invalid_issues', audit
    audit['issue_count'] = len(issues)

    if verdict == 'pass':
        if issues:
            return False, 'stage2_pass_with_issues', audit
        return True, 'pass', audit

    if verdict == 'unknown':
        return False, 'stage2_verdict_unknown', audit

    # verdict == 'fail': inspect counter-evidence for audit metrics only, NEVER flip fail -> pass.
    for issue in issues:
        if not isinstance(issue, Mapping):
            continue
        c_idx = issue.get('counter_evidence_para_idx')
        c_quote = issue.get('counter_evidence_quote')
        if (
            is_strict_int(c_idx)
            and c_idx in allowed_para_idxs
            and 0 <= c_idx < len(slots)
            and isinstance(c_quote, str)
            and c_quote.strip()
        ):
            s_comp, _ = _compact_preserving_digit_boundary(slots[c_idx])
            q_comp, _ = _compact_preserving_digit_boundary(c_quote.strip())
            if q_comp and q_comp in s_comp:
                audit['verified_counter_quotes'] += 1
            else:
                audit['unverified_counter_quotes'] += 1
        else:
            audit['unverified_counter_quotes'] += 1

    return False, 'stage2_verdict_fail', audit


# ---------- Stage 3a / 3b / 3c Verification ----------

def _validate_evidence_refs(
    raw_refs: Any,
    articles_by_aid: Mapping[str, Mapping[str, Any]],
    *,
    required_subtopic_id: str | None = None,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    if not isinstance(raw_refs, list) or not raw_refs:
        return None, 'empty_evidence_refs'
    clean: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for ref in raw_refs:
        if not isinstance(ref, Mapping):
            return None, 'invalid_evidence_ref_type'
        if set(ref.keys()) != {'aid', 'para_idx'}:
            return None, 'invalid_evidence_ref_keys'
        aid = ref.get('aid')
        para_idx = ref.get('para_idx')
        if not isinstance(aid, str) or aid not in articles_by_aid:
            return None, 'unknown_evidence_aid'
        if not is_strict_int(para_idx):
            return None, 'invalid_evidence_para_idx_type'
        art = articles_by_aid[aid]
        if required_subtopic_id is not None and art.get('subtopic_id') != required_subtopic_id:
            return None, 'cross_subtopic_evidence_aid'
        art_ev_idxs = art.get('evidence_para_idxs') or ()
        if para_idx not in art_ev_idxs:
            return None, 'evidence_para_not_bound_to_article'
        key = (aid, para_idx)
        if key not in seen:
            seen.add(key)
            clean.append({'aid': aid, 'para_idx': para_idx})
    return (clean, None) if clean else (None, 'empty_evidence_refs')


def _evidence_text_for_refs(
    refs: Sequence[Mapping[str, Any]],
    articles_by_aid: Mapping[str, Mapping[str, Any]],
    slots_by_aid: Mapping[str, Sequence[str]],
) -> tuple[str, list[str]]:
    chunks: list[str] = []
    sources: list[str] = []
    seen_aids: set[str] = set()
    for ref in refs:
        aid = ref['aid']
        p_idx = ref['para_idx']
        art = articles_by_aid[aid]
        if aid not in seen_aids:
            seen_aids.add(aid)
            if isinstance(art.get('title'), str):
                chunks.append(art['title'])
            if isinstance(art.get('source_name'), str) and art['source_name']:
                sources.append(art['source_name'])
        slots = slots_by_aid.get(aid) or ()
        if 0 <= p_idx < len(slots):
            chunks.append(slots[p_idx])
    return '\n'.join(chunks), sources


def _keyword_matches_article(
    keyword: str,
    article: Mapping[str, Any],
    slots: Sequence[str],
) -> bool:
    """Verify a keyword is individually evidenced in ONE specific article (never union-masked)."""
    ev_idxs = article.get('evidence_para_idxs') or ()
    corpus_parts = [
        str(article.get('title') or ''),
        str(article.get('quote') or ''),
        str(article.get('insight') or ''),
    ]
    for idx in ev_idxs:
        if is_strict_int(idx) and 0 <= idx < len(slots):
            corpus_parts.append(slots[idx])
    corpus = _normalize_hyphens('\n'.join(corpus_parts))
    corpus_low = corpus.casefold()
    corpus_nospace = _WS_RE.sub('', corpus_low)

    kw_norm = _normalize_hyphens(keyword).strip()
    if not kw_norm:
        return False
    if _WS_RE.sub('', kw_norm.casefold()) in corpus_nospace:
        return True

    # Split compound keywords (e.g. "WebMCP / 沙箱 UI", "LiteRT / 异构内核") into atomic parts.
    # Require EVERY non-trivial part or at least one explicit entity term when compound `/` is used.
    segments = [seg.strip() for seg in re.split(r'\s*[/／、]\s*', kw_norm) if seg.strip()]
    for seg in segments:
        seg_latins = _extract_latin_terms(seg)
        seg_hans = _HAN_RUN_RE.findall(seg)
        if seg_latins:
            # At least one concrete Latin technical term from this segment must exist in this article.
            if any(
                re.search(rf'(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])', corpus, re.IGNORECASE)
                for t in seg_latins
            ):
                return True
        if seg_hans:
            # Require at least one 2+ Han core phrase (exact substring) in this article.
            for phrase in seg_hans:
                if phrase.casefold() in corpus_nospace:
                    return True
                # For 4+ char descriptive phrases, check 2-char entity chunks only if whole phrase doesn't match
                if len(phrase) >= 4:
                    # Check prefixes/suffixes of length >= 2 that are distinctive (>= 3 chars for 4+ phrase)
                    for sub_len in (3, 4):
                        if len(phrase) >= sub_len:
                            for start in range(0, len(phrase) - sub_len + 1):
                                if phrase[start:start + sub_len].casefold() in corpus_nospace:
                                    return True
    return False


def verify_stage3a_synthesis(
    raw_3a: Any,
    *,
    articles_by_aid: Mapping[str, Mapping[str, Any]],
    slots_by_aid: Mapping[str, Sequence[str]],
) -> dict[str, Any]:
    """Layer-1 verification for Stage 3a (`subtopic_evolutions`, `top_takeaways`, `keyword_index`).

    Failing summaries become `None`; failing takeaways/keywords are dropped cleanly while preserving
    all verified individual article cards.
    """
    result: dict[str, Any] = {
        'subtopic_evolutions': {sid: None for sid in FIXED_SUBTOPIC_IDS},
        'top_takeaways': [],
        'keyword_index': [],
        'rejected': [],
    }
    if not isinstance(raw_3a, Mapping):
        result['rejected'].append('stage3a_not_mapping')
        return result
    if contains_forbidden_output_keys(raw_3a) is not None:
        result['rejected'].append('stage3a_forbidden_output_key')
        return result

    # 1. Subtopic evolution summaries (T1..T5)
    raw_evos = raw_3a.get('subtopic_evolutions')
    if isinstance(raw_evos, Mapping):
        for sid in FIXED_SUBTOPIC_IDS:
            sub_aids = [aid for aid, a in articles_by_aid.items() if a.get('subtopic_id') == sid]
            if not sub_aids:
                result['subtopic_evolutions'][sid] = None
                continue
            entry = raw_evos.get(sid)
            if entry is None:
                continue
            if not isinstance(entry, Mapping):
                result['rejected'].append(f'evo_{sid}_not_mapping')
                continue
            refs, ref_err = _validate_evidence_refs(
                entry.get('evidence_refs'),
                articles_by_aid,
                required_subtopic_id=sid,
            )
            if refs is None:
                result['rejected'].append(f'evo_{sid}_{ref_err}')
                continue
            text, t_err = _validate_public_ai_text(
                entry.get('evolution_summary'),
                min_chars=MIN_EVOLUTION_CHARS,
                max_chars=MAX_EVOLUTION_CHARS,
                field_name='evolution_summary',
            )
            if text is None:
                result['rejected'].append(f'evo_{sid}_{t_err}')
                continue
            ev_text, src_names = _evidence_text_for_refs(refs, articles_by_aid, slots_by_aid)
            ok, g_err = tokens_grounded_in_evidence(text, ev_text, source_latin_names=src_names)
            if not ok:
                result['rejected'].append(f'evo_{sid}_{g_err}')
                continue
            result['subtopic_evolutions'][sid] = {
                'id': f'EVO:{sid}',
                'subtopic_id': sid,
                'evolution_summary': text,
                'evidence_refs': refs,
            }

    # 2. Top takeaways (0..2)
    raw_tks = raw_3a.get('top_takeaways')
    if isinstance(raw_tks, list):
        for idx, entry in enumerate(raw_tks[:MAX_TOP_TAKEAWAYS], 1):
            if not isinstance(entry, Mapping):
                result['rejected'].append(f'tk_{idx}_not_mapping')
                continue
            refs, ref_err = _validate_evidence_refs(entry.get('evidence_refs'), articles_by_aid)
            if refs is None:
                result['rejected'].append(f'tk_{idx}_{ref_err}')
                continue
            title, t_err = _validate_public_ai_text(
                entry.get('title'),
                min_chars=MIN_TAKEAWAY_TITLE_CHARS,
                max_chars=MAX_TAKEAWAY_TITLE_CHARS,
                field_name='takeaway_title',
            )
            if title is None:
                result['rejected'].append(f'tk_{idx}_{t_err}')
                continue
            why_now, w_err = _validate_public_ai_text(
                entry.get('why_now'),
                min_chars=MIN_TAKEAWAY_WHY_CHARS,
                max_chars=MAX_TAKEAWAY_WHY_CHARS,
                field_name='takeaway_why_now',
            )
            if why_now is None:
                result['rejected'].append(f'tk_{idx}_{w_err}')
                continue
            ev_text, src_names = _evidence_text_for_refs(refs, articles_by_aid, slots_by_aid)
            ok, g_err = tokens_grounded_in_evidence(
                title + '\n' + why_now,
                ev_text,
                source_latin_names=src_names,
            )
            if not ok:
                result['rejected'].append(f'tk_{idx}_{g_err}')
                continue
            ev_aids = sorted({r['aid'] for r in refs})
            result['top_takeaways'].append({
                'id': f'TK{len(result["top_takeaways"]) + 1}',
                'title': title,
                'why_now': why_now,
                'evidence_refs': refs,
                'evidence_aids': ev_aids,
            })

    # 3. Keyword index (PER-AID grounding — never union-masked!)
    raw_kws = raw_3a.get('keyword_index')
    if isinstance(raw_kws, list):
        seen_kw_norm: set[str] = set()
        for idx, entry in enumerate(raw_kws[:16], 1):
            if not isinstance(entry, Mapping):
                result['rejected'].append(f'kw_{idx}_not_mapping')
                continue
            keyword, k_err = _validate_public_ai_text(
                entry.get('keyword'),
                min_chars=MIN_KEYWORD_CHARS,
                max_chars=MAX_KEYWORD_CHARS,
                field_name='keyword',
                require_public_text=False,
            )
            if keyword is None:
                result['rejected'].append(f'kw_{idx}_{k_err}')
                continue
            kw_key = _WS_RE.sub('', _normalize_hyphens(keyword).casefold())
            if kw_key in seen_kw_norm:
                continue
            brief, b_err = _validate_public_ai_text(
                entry.get('brief'),
                min_chars=MIN_KEYWORD_BRIEF_CHARS,
                max_chars=MAX_KEYWORD_BRIEF_CHARS,
                field_name='keyword_brief',
            )
            if brief is None:
                result['rejected'].append(f'kw_{idx}_{b_err}')
                continue
            raw_aids = entry.get('aids')
            if not isinstance(raw_aids, list) or not raw_aids:
                result['rejected'].append(f'kw_{idx}_empty_aids')
                continue

            valid_aids: list[str] = []
            seen_aids: set[str] = set()
            for aid in raw_aids:
                if not isinstance(aid, str) or aid not in articles_by_aid or aid in seen_aids:
                    continue
                if _keyword_matches_article(keyword, articles_by_aid[aid], slots_by_aid.get(aid) or ()):
                    seen_aids.add(aid)
                    valid_aids.append(aid)
                else:
                    result['rejected'].append(f'kw_{idx}_dropped_unmatched_aid:{aid}')

            if not valid_aids:
                result['rejected'].append(f'kw_{idx}_no_valid_aids')
                continue

            # Ground keyword & brief tokens against the remaining valid articles' evidence paragraphs
            refs = [
                {'aid': aid, 'para_idx': p_idx}
                for aid in valid_aids
                for p_idx in (articles_by_aid[aid].get('evidence_para_idxs') or ())
            ]
            ev_text, src_names = _evidence_text_for_refs(refs, articles_by_aid, slots_by_aid)
            ok, g_err = tokens_grounded_in_evidence(
                keyword + '\n' + brief,
                ev_text,
                source_latin_names=src_names,
            )
            if not ok:
                result['rejected'].append(f'kw_{idx}_{g_err}')
                continue

            seen_kw_norm.add(kw_key)
            result['keyword_index'].append({
                'id': f'KW{len(result["keyword_index"]) + 1}',
                'keyword': keyword,
                'brief': brief,
                'aids': sorted(valid_aids),
            })

    return result


def verify_stage3b_review(
    raw_3b: Any,
    stage3a_verified: Mapping[str, Any],
) -> dict[str, Any]:
    """Fail-closed per-object coverage filter for Stage 3b adversarial review.

    Only objects explicitly present in `reviews` with unique `id`, `verdict == "pass"`, and
    `issues == []` survive. Missing, duplicate, unknown, failed, or malformed reviews drop the
    corresponding object cleanly while keeping verified single-article cards untouched.
    """
    filtered: dict[str, Any] = {
        'subtopic_evolutions': {sid: None for sid in FIXED_SUBTOPIC_IDS},
        'top_takeaways': [],
        'keyword_index': [],
        'dropped_ids': [],
    }
    expected_ids: set[str] = set()
    for sid in FIXED_SUBTOPIC_IDS:
        evo = (stage3a_verified.get('subtopic_evolutions') or {}).get(sid)
        if isinstance(evo, Mapping) and isinstance(evo.get('id'), str):
            expected_ids.add(evo['id'])
    for tk in stage3a_verified.get('top_takeaways') or ():
        if isinstance(tk, Mapping) and isinstance(tk.get('id'), str):
            expected_ids.add(tk['id'])
    for kw in stage3a_verified.get('keyword_index') or ():
        if isinstance(kw, Mapping) and isinstance(kw.get('id'), str):
            expected_ids.add(kw['id'])

    if not expected_ids:
        return filtered

    if not isinstance(raw_3b, Mapping) or not isinstance(raw_3b.get('reviews'), list):
        filtered['dropped_ids'] = sorted(expected_ids)
        return filtered

    passed_ids: set[str] = set()
    seen_ids: set[str] = set()
    duplicate_ids: set[str] = set()

    for item in raw_3b['reviews']:
        if not isinstance(item, Mapping):
            continue
        oid = item.get('id')
        if not isinstance(oid, str) or oid not in expected_ids:
            continue
        if oid in seen_ids:
            duplicate_ids.add(oid)
            passed_ids.discard(oid)
            continue
        seen_ids.add(oid)
        verdict = item.get('verdict')
        issues = item.get('issues')
        if verdict == 'pass' and isinstance(issues, list) and len(issues) == 0:
            passed_ids.add(oid)

    passed_ids -= duplicate_ids

    for sid in FIXED_SUBTOPIC_IDS:
        evo = (stage3a_verified.get('subtopic_evolutions') or {}).get(sid)
        if isinstance(evo, Mapping) and evo.get('id') in passed_ids:
            filtered['subtopic_evolutions'][sid] = dict(evo)
        elif isinstance(evo, Mapping) and isinstance(evo.get('id'), str):
            filtered['dropped_ids'].append(evo['id'])

    for tk in stage3a_verified.get('top_takeaways') or ():
        if isinstance(tk, Mapping) and tk.get('id') in passed_ids:
            filtered['top_takeaways'].append(dict(tk))
        elif isinstance(tk, Mapping) and isinstance(tk.get('id'), str):
            filtered['dropped_ids'].append(tk['id'])

    for kw in stage3a_verified.get('keyword_index') or ():
        if isinstance(kw, Mapping) and kw.get('id') in passed_ids:
            filtered['keyword_index'].append(dict(kw))
        elif isinstance(kw, Mapping) and isinstance(kw.get('id'), str):
            filtered['dropped_ids'].append(kw['id'])

    filtered['dropped_ids'].sort()
    return filtered


def verify_stage3c_private_suggestions(
    raw_3c: Any,
    *,
    articles_by_aid: Mapping[str, Mapping[str, Any]],
    slots_by_aid: Mapping[str, Sequence[str]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Verify Stage 3c war-room private suggestions (0..2 items, 0 allowed).

    Enforces separation of `observed_facts` (full Layer-1 grounding against `evidence_refs`)
    and `suggestion` (hygiene + no URL/HTML/control chars). Failing fact check drops the whole item.
    """
    if not isinstance(raw_3c, Mapping):
        return [], ['stage3c_not_mapping']
    raw_list = raw_3c.get('suggestions')
    if not isinstance(raw_list, list):
        return [], ['stage3c_missing_suggestions_list']

    verified: list[dict[str, Any]] = []
    rejected: list[str] = []

    for idx, entry in enumerate(raw_list[:MAX_PRIVATE_SUGGESTIONS], 1):
        if not isinstance(entry, Mapping):
            rejected.append(f'sugg_{idx}_not_mapping')
            continue
        refs, ref_err = _validate_evidence_refs(entry.get('evidence_refs'), articles_by_aid)
        if refs is None:
            rejected.append(f'sugg_{idx}_{ref_err}')
            continue

        title = entry.get('title')
        observed_facts = entry.get('observed_facts')
        suggestion = entry.get('suggestion')
        if (
            not isinstance(title, str) or not (6 <= visible_length(title.strip()) <= 100)
            or not isinstance(observed_facts, str) or not (12 <= visible_length(observed_facts.strip()) <= 500)
            or not isinstance(suggestion, str) or not (12 <= visible_length(suggestion.strip()) <= 500)
        ):
            rejected.append(f'sugg_{idx}_invalid_text_lengths')
            continue

        t_clean = title.strip()
        f_clean = observed_facts.strip()
        s_clean = suggestion.strip()
        if any(
            _CONTROL_CHAR_RE.search(val) or contains_forbidden_url_or_html(val)
            for val in (t_clean, f_clean, s_clean)
        ):
            rejected.append(f'sugg_{idx}_forbidden_url_html_or_control')
            continue

        ev_text, src_names = _evidence_text_for_refs(refs, articles_by_aid, slots_by_aid)
        ok, g_err = tokens_grounded_in_evidence(
            f_clean,
            ev_text,
            source_latin_names=src_names,
        )
        if not ok:
            rejected.append(f'sugg_{idx}_facts_{g_err}')
            continue

        verified.append({
            'id': f'SG{len(verified) + 1}',
            'title': t_clean,
            'observed_facts': f_clean,
            'suggestion': s_clean,
            'evidence_refs': refs,
            'evidence_aids': sorted({r['aid'] for r in refs}),
        })

    return verified, rejected


def verify_live_article_for_site(
    archived_article: Mapping[str, Any],
    live_item: Mapping[str, Any],
    *,
    today: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Re-verify one archived issue article against a live public item during `write_learn_map_site_data()`."""
    from rebang.learn_map.select import (
        extract_item_source_name,
        extract_item_url,
        is_preview_or_incomplete_item,
        is_video_or_audio_item,
    )
    from rebang.learn_map.schema import within_trial_article_window
    from rebang.longform_points.verify import compute_content_hash

    if not isinstance(archived_article, Mapping) or not isinstance(live_item, Mapping):
        return None, 'invalid_record'
    if is_preview_or_incomplete_item(live_item) or is_video_or_audio_item(live_item):
        return None, 'live_item_ineligible'

    blocks = live_item.get('blocks')
    if not isinstance(blocks, list) or not blocks or has_finance_table(blocks):
        return None, 'live_item_blocks_invalid'

    arch_hash = archived_article.get('content_hash')
    if not isinstance(arch_hash, str) or not arch_hash:
        return None, 'missing_content_hash'
    if compute_content_hash(live_item) != arch_hash:
        return None, 'content_hash_changed'

    live_source = extract_item_source_name(live_item)
    live_url = extract_item_url(live_item)
    live_pub = str(live_item.get('published_at') or '').strip()
    live_title = str(live_item.get('title') or '').strip()

    if not validate_public_https_url(live_url):
        return None, 'live_url_invalid'
    if not within_trial_article_window(live_pub, today):
        return None, 'live_item_outside_13d_window'

    if (
        archived_article.get('source_name') != live_source
        or archived_article.get('article_url') != live_url
        or archived_article.get('published_at') != live_pub
        or archived_article.get('title') != live_title
    ):
        return None, 'live_metadata_mismatch'

    candidate = {
        'subtopic_id': archived_article.get('subtopic_id'),
        'quote_para_idx': archived_article.get('quote_para_idx'),
        'evidence_para_idxs': archived_article.get('evidence_para_idxs'),
        'quote': archived_article.get('quote'),
        'insight': archived_article.get('insight'),
    }
    verified, err = verify_stage1_candidate(candidate, live_item, source_name=live_source)
    if verified is None:
        return None, err or 'live_reverify_failed'

    aid = archived_article.get('aid')
    item_id = archived_article.get('item_id')
    if not isinstance(aid, str) or not re.fullmatch(r'A\d{2}', aid):
        return None, 'invalid_aid'
    if not isinstance(item_id, str) or item_id != live_item.get('id'):
        return None, 'item_id_mismatch'

    return {
        'aid': aid,
        'item_id': item_id,
        'subtopic_id': verified['subtopic_id'],
        'title': live_title,
        'source_name': live_source,
        'published_at': live_pub,
        'article_url': live_url,
        'quote_para_idx': verified['quote_para_idx'],
        'evidence_para_idxs': verified['evidence_para_idxs'],
        'quote': verified['quote'],
        'insight': verified['insight'],
    }, None
