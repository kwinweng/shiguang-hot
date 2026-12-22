"""0-Token deterministic cross-side literal mentions ('同样提到') for v4.0 Lane L3.

Extracts high-confidence literal identifiers (specific model/version strings like
`K3.2`, `Claude 4.5`, `Qwen3-32B`, `GPT-5.2` and explicit code repositories
`owner/repo` like `openai/codex-cli`) from public Chinese site items and links
channel news <-> blogger posts strictly by exact token equality.

Hard guarantees:
- 0-Token, pure deterministic offline computation, zero external network calls.
- Rejects broad company/industry/acronym terms (`AI`, `OpenAI`, `SpaceX`, `芯片`, `苹果`, etc.).
- Strict ASCII token boundaries: `K3.2` never matches `K3.20` or `vK3.2x`.
- Cross-side only (news <-> post), max 5 items per entry (prefer 1 per author/source).
- Never folds or hides any item from original channel/blogger streams.
"""
from __future__ import annotations

import re

SCHEMA = 'rebang.cross-mentions/1'
UI_LABEL = '同样提到'
MAX_MENTIONS_PER_ITEM = 5

# Defense-in-depth blocklist of broad terms / generic acronyms that must NEVER trigger cross-mentions.
BROAD_BLOCKLIST = frozenset({
    'ai', 'ml', 'dl', 'llm', 'llms', 'vlm', 'agi', 'asi', 'gpu', 'gpus', 'cpu', 'cpus',
    'tpu', 'npu', 'api', 'apis', 'sdk', 'cli', 'ide', 'rag', 'mcp', 'agent', 'agents',
    'openai', 'spacex', 'apple', 'google', 'meta', 'nvidia', 'microsoft', 'amazon',
    'tesla', 'anthropic', 'deepseek', 'claude', 'gpt', 'gemini', 'qwen', 'llama',
    'grok', 'kimi', 'mistral', 'cohere', 'xai', 'github', 'gitlab', 'linux', 'macos',
    'windows', 'android', 'ios', 'iphone', 'ipad', 'mac', 'python', 'rust', 'node',
    'react', 'docker', 'kubernetes', 'k8s', 'cuda', 'web3', 'crypto', 'bitcoin',
    'btc', 'eth', 'usd', 'cny', 'rmb', 'gdp', 'cpi', 'ipo', 'etf', 'fed', 'sec',
    '芯片', '苹果', '华为', '小米', '腾讯', '阿里', '字节', '百度', '谷歌', '微软',
    '英伟达', '特斯拉', '大模型', '模型', '人工智能', '科技', '开源', '发布', '更新',
})

# Common non-repository slash pairs that appear in technical/editorial prose.
NON_REPO_SLUGS = frozenset({
    'http/1.0', 'http/1.1', 'http/2', 'http/3', 'tcp/ip', 'ui/ux', 'ux/ui',
    'ci/cd', 'i/o', 'a/b', 'q/a', 'os/x', 'pc/mac', 'mac/pc', 'ios/android',
    'android/ios', 'read/write', 'true/false', 'yes/no', 'on/off', 'and/or',
    'input/output', 'client/server', 'front/back', 'src/main', 'app/page',
    'tokens/s', 'token/s', 'tok/s', 'gb/s', 'mb/s', 'kb/s', 'tb/s', 'pb/s',
    'km/h', 'm/s', 'w/h', 'kw/h', 'per/sec', 'day/night', 'pros/cons',
    'up/down', 'in/out', 'min/max', 'left/right', 'top/bottom',
})

DOMAIN_TLDS = frozenset({
    'com', 'org', 'net', 'io', 'dev', 'ai', 'app', 'cn', 'co', 'me', 'tv',
    'gov', 'edu', 'test', 'local', 'example', 'info', 'biz', 'xyz', 'gg',
    'sh', 'uk', 'jp', 'de', 'fr', 'tw', 'hk', 'kr', 'sg', 'cc', 'to', 'ly',
})

_GITHUB_URL_RE = re.compile(
    r'https?://(?:www\.)?github\.com/([A-Za-z0-9][A-Za-z0-9_.-]{1,38})/([A-Za-z0-9][A-Za-z0-9._-]{1,63})(?=[/?#\s"\')\]>,;]|$)',
    re.IGNORECASE,
)
_URL_RE = re.compile(r'https?://\S+', re.IGNORECASE)

# Standalone owner/repo slug (boundary checked explicitly without lookbehind for JS parity).
_REPO_SLUG_RE = re.compile(r'([A-Za-z][A-Za-z0-9_-]{1,38})/([A-Za-z0-9][A-Za-z0-9._-]{1,63})')

# Compact dotted model/version: e.g. K3.2, GPT-5.2, Qwen2.5, Claude-3.5, DeepSeek-V3.2
_MODEL_DOTTED_RE = re.compile(r'[A-Z][A-Za-z0-9-]{0,19}\d+\.\d+(?:\.\d+)?')
# Hyphenated model/spec with digit: e.g. Qwen3-32B, DeepSeek-R1, DeepSeek-V3, GPT-4o, o3-mini, Llama-3.3-70B
_MODEL_HYPHEN_RE = re.compile(
    r'[A-Za-z][A-Za-z0-9]{0,19}-(?:[A-Za-z]{0,4}\d+[A-Za-z0-9.]*|\d+[A-Za-z][A-Za-z0-9.]*)(?:-[A-Za-z0-9.]+)?'
)
# Spaced capitalized product/model + dotted version: e.g. Claude 4.5, Gemini 2.5, Llama 3.3, Python 3.13, iOS 18.4
_MODEL_SPACED_RE = re.compile(r'[A-Za-z][A-Za-z0-9+]{1,19}\s+\d+\.\d+(?:\.\d+)?')

# Bare generic version prefixes without a product/model name (e.g. v1.0, v2.3.1, ver1.2)
_BARE_VERSION_RE = re.compile(r'^(?:v|ver|rc|rev|rel|build|patch|step|part|ch|sec|fig|eq|no)[.-]?\d+(?:\.\d+)*$', re.IGNORECASE)
# Metric/date/unit false positives (e.g. Q1-2026, FY2026-Q1, H1-2026, UTF-8, ISO-8601, HTTP-2)
_GENERIC_CODE_RE = re.compile(
    r'^(?:q[1-4]|h[12]|fy\d{2,4}|utf-\d+|iso-\d+|sha-?\d+|md5|http-?\d+|ipv[46]|tls-?\d+(?:\.\d+)?|'
    r'x86-?64|arm-?64|es20\d{2}|rfc-?\d+|cve-\d{4}-\d+|s\d+e\d+|b2b|b2c|c2c|p2p|e2e|l[1-4](?:a|b)?|pr-\d+|item-\d+)$',
    re.IGNORECASE,
)

_BOUNDARY_CHARS = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./-')


def _is_boundary(text: str, start: int, end: int) -> bool:
    if start > 0 and text[start - 1] in _BOUNDARY_CHARS:
        return False
    if end < len(text) and text[end] in _BOUNDARY_CHARS:
        return False
    return True


def _valid_repo(owner: str, repo: str) -> bool:
    o_low = owner.lower()
    r_low = repo.lower()
    if f'{o_low}/{r_low}' in NON_REPO_SLUGS:
        return False
    if len(owner) < 2 or len(repo) < 2:
        return False
    if o_low in ('http', 'https', 'ftp', 'mailto', 'file', 'data', 'blob', 'tree', 'issues', 'pull', 'pulls', 'releases', 'wiki'):
        return False
    if r_low in ('issues', 'pulls', 'releases', 'actions', 'wiki', 'settings', 'blob', 'tree', 'commits', 'tags', 'branches'):
        return False
    if '.' in owner:
        tld = o_low.rsplit('.', 1)[-1]
        if tld in DOMAIN_TLDS or o_low.startswith('www.'):
            return False
    if repo.isdigit() or owner.isdigit():
        return False
    # Reject generic short English slash pairs (e.g. a/b, in/out) unless at least one side has
    # a hyphen/underscore/digit or both sides are >= 3 chars with repo >= 3 chars.
    if len(owner) < 3 and len(repo) < 4 and '-' not in repo and '_' not in repo:
        return False
    if len(repo) < 3 and '-' not in repo and '_' not in repo and not any(ch.isdigit() for ch in repo):
        return False
    return True


def _valid_model_token(raw: str) -> bool:
    s = ' '.join(raw.strip().split())
    if len(s) < 3:
        return False
    low = s.lower()
    if low in BROAD_BLOCKLIST:
        return False
    if not any('a' <= ch <= 'z' for ch in low) or not any('0' <= ch <= '9' for ch in low):
        return False
    if _BARE_VERSION_RE.match(low) or _GENERIC_CODE_RE.match(low):
        return False
    # Spaced model name: reject common non-model English words before a decimal (e.g. "about 3.5", "up 2.1", "top 1.5").
    if ' ' in s:
        head = s.split(' ', 1)[0]
        head_low = head.lower()
        if head_low in {
            'about', 'above', 'after', 'around', 'below', 'between', 'chapter', 'day', 'days',
            'down', 'drop', 'dropped', 'fell', 'for', 'from', 'gain', 'gained', 'grew', 'growth',
            'hour', 'hours', 'in', 'into', 'just', 'last', 'less', 'like', 'min', 'max', 'more',
            'near', 'nearly', 'next', 'now', 'of', 'on', 'only', 'or', 'over', 'page', 'part',
            'past', 'per', 'phase', 'plus', 'point', 'points', 'rate', 'rose', 'round', 'score',
            'section', 'since', 'step', 'than', 'the', 'this', 'to', 'top', 'under', 'up', 'usd',
            'version', 'week', 'weeks', 'with', 'year', 'years', 'stage', 'level', 'tier', 'rank',
        }:
            return False
        if not any('A' <= ch <= 'Z' for ch in head):
            return False
    return True


def extract_literal_tokens(text: str) -> list[dict[str, str]]:
    """Extract deterministic high-confidence literal tokens from plain text.

    Returns deduplicated list of dicts: ``{'key': canonical_key, 'token': display_label, 'kind': 'repo_slug'|'model_version'}``.
    """
    if not isinstance(text, str) or not text.strip():
        return []
    found: dict[str, dict[str, str]] = {}

    def record(kind: str, raw: str) -> None:
        cleaned = ' '.join(raw.strip().split())
        key = f'{kind}:{cleaned.lower()}'
        if key not in found:
            found[key] = {'key': key, 'token': cleaned, 'kind': kind}

    # 1) GitHub URLs -> owner/repo
    for m in _GITHUB_URL_RE.finditer(text):
        owner, repo = m.group(1), m.group(2)
        if repo.endswith('.git'):
            repo = repo[:-4]
        if _valid_repo(owner, repo):
            record('repo_slug', f'{owner}/{repo}')

    # Strip URLs before scanning prose so URL hosts/paths cannot produce false tokens.
    prose = _URL_RE.sub(' ', text)

    # 2) Standalone owner/repo slugs in prose
    for m in _REPO_SLUG_RE.finditer(prose):
        if not _is_boundary(prose, m.start(), m.end()):
            continue
        owner, repo = m.group(1), m.group(2)
        if _valid_repo(owner, repo):
            record('repo_slug', f'{owner}/{repo}')

    # 3) Model / version strings (strict boundary; longest / most specific patterns checked cleanly)
    for pattern in (_MODEL_HYPHEN_RE, _MODEL_DOTTED_RE, _MODEL_SPACED_RE):
        for m in pattern.finditer(prose):
            if not _is_boundary(prose, m.start(), m.end()):
                continue
            raw = m.group(0)
            if _valid_model_token(raw):
                record('model_version', raw)

    # Sort deterministically: repo_slug first, then model_version, then canonical key.
    return sorted(found.values(), key=lambda x: (0 if x['kind'] == 'repo_slug' else 1, x['key']))


def item_text_for_mentions(item: dict) -> str:
    """Collect public Chinese text fields of an item for literal token extraction."""
    parts: list[str] = []
    for key in ('title', 'summary', 'body'):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val)
    for block in item.get('blocks') or ():
        if isinstance(block, dict):
            txt = block.get('text')
            if isinstance(txt, str) and txt.strip():
                parts.append(txt)
            for sub in block.get('items') or ():
                if isinstance(sub, str) and sub.strip():
                    parts.append(sub)
    url = item.get('url')
    if isinstance(url, str) and 'github.com/' in url.lower():
        parts.append(url)
    return '\n'.join(parts)


def _author_key(item: dict) -> str:
    if item.get('kind') == 'post':
        b = item.get('blogger') or {}
        plat = str(b.get('platform') or '').strip().lower()
        handle = str(b.get('handle') or '').strip().lower()
        if plat or handle:
            return f'post:{plat}:{handle}'
    return f'news:{str(item.get("source_id") or item.get("source_name") or item.get("id") or "").strip().lower()}'


def _display_source(item: dict) -> str:
    if item.get('kind') == 'post':
        b = item.get('blogger') or {}
        return str(b.get('display_name') or b.get('handle') or item.get('source_name') or '').strip()
    return str(item.get('source_name') or item.get('source_id') or '').strip()


def _display_title(item: dict) -> str:
    for key in ('title', 'summary', 'body'):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            line = val.strip().splitlines()[0].strip()
            return line[:120] + ('…' if len(line) > 120 else '')
    return str(item.get('id') or '')


def _item_time(item: dict) -> str:
    return str(item.get('published_at') or item.get('fetched_at') or '')


def build_cross_mentions(
    news_items: list[dict],
    post_items: list[dict],
    *,
    stamp: dict,
    publication: dict,
    max_per_item: int = MAX_MENTIONS_PER_ITEM,
) -> dict:
    """Build deterministic cross-side (news <-> post) literal mention index."""
    all_items = [*news_items, *post_items]
    tokens_by_id: dict[str, dict[str, dict[str, str]]] = {}
    inverted: dict[str, list[dict]] = {}

    for item in all_items:
        ident = item.get('id')
        if not isinstance(ident, str) or not ident:
            continue
        toks = extract_literal_tokens(item_text_for_mentions(item))
        if not toks:
            continue
        tokens_by_id[ident] = {t['key']: t for t in toks}
        for tok in toks:
            inverted.setdefault(tok['key'], []).append(item)

    by_id: dict[str, dict] = {}
    for item in all_items:
        ident = item.get('id')
        if not ident or ident not in tokens_by_id:
            continue
        my_kind = item.get('kind')
        my_tokens = tokens_by_id[ident]
        # Candidate cross-side items: news <-> post only.
        shared_by_other: dict[str, tuple[dict, list[dict[str, str]]]] = {}
        for tkey, tinfo in my_tokens.items():
            for other in inverted.get(tkey, ()):
                oid = other.get('id')
                if not oid or oid == ident or other.get('kind') == my_kind:
                    continue
                if oid not in shared_by_other:
                    shared_by_other[oid] = (other, [])
                shared_by_other[oid][1].append(tinfo)

        if not shared_by_other:
            continue

        ranked = sorted(
            shared_by_other.values(),
            key=lambda pair: (
                -len(pair[1]),
                0 if any(t['kind'] == 'repo_slug' for t in pair[1]) else 1,
                _item_time(pair[0]),
            ),
            reverse=False,
        )
        # Re-sort cleanly with explicit descending time & ascending id tie-breaker.
        ranked.sort(
            key=lambda pair: (
                -len(pair[1]),
                0 if any(t['kind'] == 'repo_slug' for t in pair[1]) else 1,
            )
        )
        # Group-stable sort: first sort by time desc, id asc, then stable sort by specificity.
        ranked = sorted(shared_by_other.values(), key=lambda pair: pair[0]['id'])
        ranked.sort(key=lambda pair: _item_time(pair[0]), reverse=True)
        ranked.sort(key=lambda pair: (
            -len(pair[1]),
            0 if any(t['kind'] == 'repo_slug' for t in pair[1]) else 1,
        ))

        # Pass 1: prefer 1 item per distinct author/source; Pass 2: fill remaining slots up to max_per_item.
        picked: list[tuple[dict, list[dict[str, str]]]] = []
        seen_authors: set[str] = set()
        deferred: list[tuple[dict, list[dict[str, str]]]] = []
        for entry in ranked:
            akey = _author_key(entry[0])
            if akey not in seen_authors:
                seen_authors.add(akey)
                picked.append(entry)
                if len(picked) >= max_per_item:
                    break
            else:
                deferred.append(entry)
        if len(picked) < max_per_item and deferred:
            picked.extend(deferred[: max_per_item - len(picked)])

        entry_tokens: list[str] = []
        seen_tok_labels: set[str] = set()
        out_rows = []
        for other, matched in picked:
            matched_sorted = sorted(matched, key=lambda t: (0 if t['kind'] == 'repo_slug' else 1, t['key']))
            tok_labels = [t['token'] for t in matched_sorted]
            for lbl in tok_labels:
                if lbl not in seen_tok_labels:
                    seen_tok_labels.add(lbl)
                    entry_tokens.append(lbl)
            b = other.get('blogger') or {}
            out_rows.append({
                'id': other['id'],
                'kind': other.get('kind'),
                'title': _display_title(other),
                'source': _display_source(other),
                'platform': b.get('platform') if other.get('kind') == 'post' else None,
                'channel': other.get('channel') if other.get('kind') == 'news' else None,
                'published_at': other.get('published_at') or other.get('fetched_at') or None,
                'time_kind': other.get('time_kind') or ('published' if other.get('published_at') else 'first_seen'),
                'tokens': tok_labels,
                'url': other.get('url') or None,
            })

        by_id[ident] = {
            'tokens': entry_tokens,
            'items': out_rows,
        }

    return {
        'schema': SCHEMA,
        **publication,
        **stamp,
        'label': UI_LABEL,
        'by_id': by_id,
    }
