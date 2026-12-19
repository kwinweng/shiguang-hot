"""Cookbook registry.yaml adapter: pure stdlib YAML parser, stateless anti-backfill, SSR URL mapping."""
from __future__ import annotations

import re
from datetime import date, datetime
from urllib.parse import urlsplit

from rebang.ingest.adapters.first_seen import BEIJING
from shiguang.ingest import http

_KEY_VALUE_RE = re.compile(r'^([A-Za-z0-9_-]+):(?:\s+(.*)|\s*)$')
_BLOCK_HEADER_RE = re.compile(r'^([|>])([+-]?)(?:\s*#.*)?$')
_ISO_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_TOKEN_RE = re.compile(r'\{(path|path_no_ext|path_slug|slug)\}')
_EXT_RE = re.compile(r'\.(?:ipynb|mdx?)$', re.I)
_ALLOWED_REGISTRY_HOSTS = frozenset(('raw.githubusercontent.com',))
DEFAULT_MAX_COOKBOOK_ITEMS = 50
_MAX_QUOTED_LINES = 64
_MAX_QUOTED_BYTES = 8 * 1024


def _strip_inline_comment(text: str) -> str:
    """Strip unquoted YAML trailing # comments."""
    in_single = False
    in_double = False
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            if i == 0 or text[i - 1] != '\\':
                in_double = not in_double
        elif ch == '#' and not in_single and not in_double and (i == 0 or text[i - 1].isspace()):
            return text[:i].rstrip()
        i += 1
    return text.rstrip()


def _parse_single_quoted(raw: str) -> str:
    inner = raw[1:-1]
    return inner.replace("''", "'")


def _parse_double_quoted(raw: str) -> str:
    inner = raw[1:-1]
    out: list[str] = []
    i = 0
    escapes = {'n': '\n', 'r': '\r', 't': '\t', '\\': '\\', '"': '"', '/': '/'}
    while i < len(inner):
        if inner[i] == '\\' and i + 1 < len(inner):
            nxt = inner[i + 1]
            out.append(escapes.get(nxt, nxt))
            i += 2
        else:
            out.append(inner[i])
            i += 1
    return ''.join(out)


def _parse_scalar(raw: str):
    text = _strip_inline_comment(raw.strip())
    if not text or text in ('null', 'Null', 'NULL', '~'):
        return None
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return _parse_single_quoted(text)
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return _parse_double_quoted(text)
    if text == '[]':
        return []
    if text.startswith('[') and text.endswith(']'):
        inner = text[1:-1].strip()
        return [_parse_scalar(part) for part in inner.split(',') if part.strip()] if inner else []
    low = text.lower()
    if low == 'true':
        return True
    if low == 'false':
        return False
    return text


def _scan_single_quote_segment(text: str, start: int = 0) -> bool:
    """Incrementally scan a single line segment for a closing single quote (O(len(text)))."""
    i = start
    n = len(text)
    while i < n:
        if text[i] == "'":
            if i + 1 < n and text[i + 1] == "'":
                i += 2
                continue
            rest = text[i + 1:].strip()
            return not rest or rest.startswith('#')
        i += 1
    return False


def _scan_double_quote_segment(text: str, start: int = 0) -> bool:
    """Incrementally scan a single line segment for a closing double quote (O(len(text)))."""
    i = start
    n = len(text)
    while i < n:
        if text[i] == '\\':
            i += 2
            continue
        if text[i] == '"':
            rest = text[i + 1:].strip()
            return not rest or rest.startswith('#')
        i += 1
    return False


def _is_closed_single_quote(text: str) -> bool:
    """Return True if a single-quoted YAML scalar starting at index 0 is properly closed."""
    return text.startswith("'") and _scan_single_quote_segment(text, 1)


def _is_closed_double_quote(text: str) -> bool:
    return text.startswith('"') and _scan_double_quote_segment(text, 1)


def _skip_entry_remainder(lines: list[str], idx: int) -> int:
    """Advance linearly past remaining indented lines of an invalid top-level YAML entry."""
    n = len(lines)
    while idx < n:
        nxt = lines[idx]
        s = nxt.strip()
        if s and _indent_of(nxt) == 0 and (nxt.startswith('- ') or s == '-'):
            break
        idx += 1
    return idx


def _indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(' '))


def parse_registry_yaml(raw: str | bytes) -> list[dict]:
    """Parse cookbook registry.yaml (top-level list of flat/list-valued mappings) using stdlib only.

    Supports comments, quoted/unquoted multi-line wrapped scalars, folded/literal block scalars
    (``>-``, ``>``, ``|-``, ``|``), booleans, and nested string lists (authors/tags/categories).
    """
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > http.DEFAULT_MAX_REGISTRY_BYTES:
            raise ValueError('registry_yaml_too_large')
        text = raw.decode('utf-8-sig', 'strict')
    elif isinstance(raw, str):
        if len(raw.encode('utf-8')) > http.DEFAULT_MAX_REGISTRY_BYTES:
            raise ValueError('registry_yaml_too_large')
        text = raw.lstrip('\ufeff')
    else:
        raise ValueError('registry.yaml must be str or bytes')

    lines = text.splitlines()
    items: list[dict] = []
    current: dict | None = None
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            i += 1
            continue

        indent = _indent_of(line)
        if indent == 0 and (line.startswith('- ') or stripped == '-'):
            current = {}
            items.append(current)
            if stripped == '-':
                i += 1
                continue
            body = line[2:]
            field_indent = 2
            i = _parse_field(lines, i, body, field_indent, current)
            continue

        if current is None:
            raise ValueError(f'unexpected top-level YAML line {i + 1}')

        if current.get('_invalid'):
            i = _skip_entry_remainder(lines, i)
            continue

        if indent >= 1:
            i = _parse_field(lines, i, line[indent:], indent, current)
            continue

        raise ValueError(f'unsupported top-level YAML line {i + 1}')

    valid_items = [item for item in items if not item.get('_invalid')]
    if not valid_items:
        raise ValueError('registry.yaml contains no entries')
    return valid_items


def _parse_field(lines: list[str], idx: int, content: str, key_indent: int, target: dict) -> int:
    m = _KEY_VALUE_RE.match(content)
    if not m:
        raise ValueError(f'invalid YAML mapping line {idx + 1}')
    key = m.group(1)
    raw_val = (m.group(2) or '').strip()
    n = len(lines)
    idx += 1

    # Case 1: Block scalar (>, >-, >+, |, |-, |+)
    bm = _BLOCK_HEADER_RE.match(raw_val)
    if bm:
        style = bm.group(1)
        block_lines: list[str] = []
        block_indent: int | None = None
        while idx < n:
            nxt = lines[idx]
            if not nxt.strip():
                block_lines.append('')
                idx += 1
                continue
            ind = _indent_of(nxt)
            if ind <= key_indent:
                break
            if block_indent is None:
                block_indent = ind
            block_lines.append(nxt[min(ind, block_indent):])
            idx += 1
        while block_lines and block_lines[-1] == '':
            block_lines.pop()
        if style == '>':
            target[key] = _fold_block_lines(block_lines)
        else:
            target[key] = '\n'.join(block_lines)
        return idx

    # Case 2: Empty value -> nested sequence (authors/tags/categories) or null
    if not raw_val or raw_val.startswith('#'):
        seq: list = []
        found_seq = False
        while idx < n:
            nxt = lines[idx]
            s = nxt.strip()
            if not s or s.startswith('#'):
                idx += 1
                continue
            ind = _indent_of(nxt)
            if ind < key_indent:
                break
            if ind == key_indent and not s.startswith('- '):
                break
            if s.startswith('- ') or s == '-':
                found_seq = True
                val_part = s[2:].strip() if s.startswith('- ') else ''
                seq.append(_parse_scalar(val_part))
                idx += 1
                continue
            # Unexpected nested mapping/line under empty key; stop at next sibling.
            break
        target[key] = seq if found_seq else None
        return idx

    # Case 3: Multi-line single-quoted or double-quoted scalar (incremental O(N) scan with hard caps)
    if raw_val.startswith("'") and not _is_closed_single_quote(raw_val):
        parts = [raw_val]
        total_bytes = len(raw_val.encode('utf-8'))
        closed = False
        while idx < n:
            nxt = lines[idx]
            s = nxt.strip()
            ind = _indent_of(nxt)
            if s and ind <= key_indent:
                break
            total_bytes += len(s.encode('utf-8')) + 1
            if len(parts) >= _MAX_QUOTED_LINES or total_bytes > _MAX_QUOTED_BYTES:
                target['_invalid'] = True
                return _skip_entry_remainder(lines, idx + 1)
            parts.append(s)
            idx += 1
            if _scan_single_quote_segment(s, 0):
                closed = True
                break
        if not closed:
            target['_invalid'] = True
            return _skip_entry_remainder(lines, idx)
        target[key] = _parse_scalar(' '.join(parts))
        return idx

    if raw_val.startswith('"') and not _is_closed_double_quote(raw_val):
        parts = [raw_val]
        total_bytes = len(raw_val.encode('utf-8'))
        closed = False
        while idx < n:
            nxt = lines[idx]
            s = nxt.strip()
            ind = _indent_of(nxt)
            if s and ind <= key_indent:
                break
            total_bytes += len(s.encode('utf-8')) + 1
            if len(parts) >= _MAX_QUOTED_LINES or total_bytes > _MAX_QUOTED_BYTES:
                target['_invalid'] = True
                return _skip_entry_remainder(lines, idx + 1)
            parts.append(s)
            idx += 1
            if _scan_double_quote_segment(s, 0):
                closed = True
                break
        if not closed:
            target['_invalid'] = True
            return _skip_entry_remainder(lines, idx)
        target[key] = _parse_scalar(' '.join(parts))
        return idx

    # Case 4: Single-line quoted scalar (do not swallow continuation lines)
    if (raw_val.startswith("'") and _is_closed_single_quote(raw_val)) or (
        raw_val.startswith('"') and _is_closed_double_quote(raw_val)
    ):
        target[key] = _parse_scalar(raw_val)
        return idx

    # Case 5: Plain scalar, possibly wrapped across indented continuation lines
    parts = [_strip_inline_comment(raw_val)]
    while idx < n:
        nxt = lines[idx]
        s = nxt.strip()
        if not s or s.startswith('#'):
            break
        ind = _indent_of(nxt)
        if ind <= key_indent:
            break
        parts.append(_strip_inline_comment(s))
        idx += 1
    target[key] = _parse_scalar(' '.join(p for p in parts if p))
    return idx


def _fold_block_lines(lines: list[str]) -> str:
    paragraphs: list[str] = []
    buf: list[str] = []
    for line in lines:
        if line == '':
            if buf:
                paragraphs.append(' '.join(buf))
                buf = []
        else:
            buf.append(line.strip())
    if buf:
        paragraphs.append(' '.join(buf))
    return '\n\n'.join(paragraphs)


def _safe_relative_path(raw_path: str) -> str | None:
    path = str(raw_path or '').strip()
    if not path or path.startswith('/') or '\\' in path or '://' in path:
        return None
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in path):
        return None
    segments = path.split('/')
    if any(seg in ('', '.', '..') for seg in segments):
        return None
    return '/'.join(segments)


def render_cookbook_url(entry: dict, template: str, *, allowed_hosts) -> str | None:
    """Map a registry.yaml entry to its official SSR rendered page URL and verify host allowlist."""
    rel_path = _safe_relative_path(entry.get('path'))
    if not rel_path:
        return None
    path_no_ext = _EXT_RE.sub('', rel_path)
    path_slug = re.sub(r'-+', '-', re.sub(r'[/_]+', '-', path_no_ext.lower())).strip('-')
    raw_slug = str(entry.get('slug') or '').strip()
    if raw_slug and (any(c.isspace() or c in '/\\?#' for c in raw_slug) or '..' in raw_slug):
        raw_slug = ''
    tokens = {
        'path': rel_path,
        'path_no_ext': path_no_ext,
        'path_slug': path_slug,
        'slug': raw_slug or path_slug,
    }
    url = _TOKEN_RE.sub(lambda m: tokens[m.group(1)], template)
    if '{' in url or '}' in url:
        return None
    try:
        http.validate_public_https_url(url, allowed_hosts=allowed_hosts)
    except http.FetchFailure:
        return None
    return url


def _parse_entry_date(value) -> date | None:
    text = str(value or '').strip()
    if not _ISO_DATE_RE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def select_cookbook_entries(entries: list[dict], *, since: str | None = None,
                            initial_backfill_limit: int = 5,
                            max_items_per_run: int | None = None) -> list[dict]:
    """Pure, stateless anti-backfill filter: date >= since OR top initial_backfill_limit newest."""
    since_date = _parse_entry_date(since) if since else None
    backfill = max(0, int(initial_backfill_limit))
    valid: list[tuple[date, int, dict]] = []
    for idx, entry in enumerate(entries or ()):
        if not isinstance(entry, dict):
            continue
        if entry.get('archived') is True:
            continue
        title = str(entry.get('title') or '').strip()
        rel_path = _safe_relative_path(entry.get('path'))
        entry_date = _parse_entry_date(entry.get('date'))
        if not title or not rel_path or entry_date is None:
            continue
        valid.append((entry_date, idx, dict(entry, title=title, path=rel_path, _parsed_date=entry_date)))

    # Sort newest date first; break ties by original order in registry.yaml.
    valid.sort(key=lambda row: (row[0], -row[1]), reverse=True)
    selected: list[dict] = []
    for rank, (entry_date, _, entry) in enumerate(valid):
        if rank < backfill or (since_date is not None and entry_date >= since_date):
            selected.append(entry)

    cap = DEFAULT_MAX_COOKBOOK_ITEMS if max_items_per_run is None else max(0, int(max_items_per_run))
    return selected[:cap]


def collect_cookbook_registry(source: dict, *, fetch_fn, now=None) -> list[dict]:
    """Fetch registry.yaml over restricted HTTPS (<= 2 MB, zero GitHub API) and map to SSR URLs."""
    cfg = source.get('adapter_config') or {}
    allowed_hosts = list(source.get('article_hosts') or ())
    if not allowed_hosts:
        raise ValueError(f"{source.get('id')}: cookbook_registry requires non-empty article_hosts")
    template = cfg.get('render_url_template')
    if not template:
        raise ValueError(f"{source.get('id')}: cookbook_registry requires render_url_template")
    registry_url = cfg.get('registry_url') or source['url']
    reg_host = http.canonical_host(urlsplit(registry_url).hostname or '')
    if not reg_host or reg_host not in _ALLOWED_REGISTRY_HOSTS:
        raise http.FetchFailure('host_not_allowed')

    raw = fetch_fn(registry_url, allowed_hosts=[reg_host], max_bytes=http.DEFAULT_MAX_REGISTRY_BYTES)
    parsed = parse_registry_yaml(raw)
    selected = select_cookbook_entries(
        parsed,
        since=cfg.get('since'),
        initial_backfill_limit=cfg.get('initial_backfill_limit', 5),
        max_items_per_run=cfg.get('max_items_per_run'),
    )
    out: list[dict] = []
    seen_urls: set[str] = set()
    for entry in selected:
        rendered_url = render_cookbook_url(entry, template, allowed_hosts=allowed_hosts)
        if not rendered_url or rendered_url in seen_urls:
            continue
        seen_urls.add(rendered_url)
        d = entry['_parsed_date']
        ts_iso = datetime(d.year, d.month, d.day, tzinfo=BEIJING).isoformat(timespec='seconds')
        out.append({
            'id': entry['path'],
            'ts': ts_iso,
            'title': entry['title'],
            'summary': str(entry.get('description') or '').strip(),
            'url': rendered_url,
            'image': None,
            'published_at_verified': False,
        })
    return out
