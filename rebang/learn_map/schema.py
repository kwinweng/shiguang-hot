"""Strict constants, schemas, URL validation, sensitive-term scanning, and safe I/O primitives for `#/learn`.

PURE STDLIB ONLY (zero third-party imports) so disabled/expired fast-paths and isolated worker
subprocesses incur zero extra imports and zero disk writes.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import unicodedata
from typing import Any
from urllib.parse import urlsplit

# ---------- Trial Window & Identity ----------

BEIJING = timezone(timedelta(hours=8))

TRIAL_ID = 'news-1041-trial-20261227-20270110'
TRIAL_START_ISO = '2026-12-27T00:00:00+08:00'
TRIAL_END_ISO = '2027-01-11T00:00:00+08:00'
TRIAL_START = datetime(2026, 12, 27, 0, 0, 0, tzinfo=BEIJING)
TRIAL_END = datetime(2027, 1, 11, 0, 0, 0, tzinfo=BEIJING)
TRIAL_FIRST_DATE = '2026-12-27'
TRIAL_LAST_DATE = '2027-01-10'
ARTICLE_WINDOW_DAYS = 13  # closed interval [today - 12d, today]

# ---------- Locked Model & Version Provenance ----------

MODEL = '3.8-flash'
REASONING_EFFORT = 'low'
ALLOW_DEEPSEEK_FALLBACK = False
MAX_RETRIES = 0

PROMPT_VERSION = 'learn-map-prompt/2'
VERIFY_VERSION = 'learn-map-verify/2'

LEDGER_SCHEMA = 'rebang.learn-map-ledger/1'
CACHE_RECORD_SCHEMA = 'rebang.learn-map-article/1'
ISSUE_ARCHIVE_SCHEMA = 'rebang.learn-map-issue/1'
SITE_DATA_SCHEMA = 'rebang.learn-map/1'
PRIVATE_SUGGESTIONS_SCHEMA = 'rebang.learn-map-private/1'
PAGES_MANIFEST_SCHEMA = 'rebang.learn-map-pages-manifest/1'

# ---------- Fixed 5 Subtopics (Immutable) ----------

FIXED_SUBTOPICS: tuple[dict[str, str], ...] = (
    {'id': 'T1', 'name': '基础模型与推理前沿'},
    {'id': 'T2', 'name': '智能体架构与上下文工程'},
    {'id': 'T3', 'name': 'AI 编程与工程验证实践'},
    {'id': 'T4', 'name': '开源基础设施与端侧算力'},
    {'id': 'T5', 'name': '安全边界、对齐与可靠性治理'},
)
FIXED_SUBTOPIC_IDS: tuple[str, ...] = tuple(item['id'] for item in FIXED_SUBTOPICS)
FIXED_SUBTOPIC_NAMES: dict[str, str] = {item['id']: item['name'] for item in FIXED_SUBTOPICS}

# ---------- Security & Output Hygiene Constants ----------

MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_URL_LENGTH = 2048
MAX_SAFE_USAGE_INT = (1 << 53) - 1

FORBIDDEN_OUTPUT_KEYS: frozenset[str] = frozenset({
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

# Narrowed for verbatim original quotes/titles (intentionally excludes 'launchd' and 'private').
QUOTE_FORBIDDEN_INTERNAL_TERMS: tuple[str, ...] = (
    'tg.db',
    'ai-gateway.env',
    'approvals.md',
    '作战实验室',
    '小玉米',
    '小辣椒',
    '阿欢',
    'shiguang-hot',
)

# Full sensitive blocklist for AI-generated public fields.
PUBLIC_AI_FORBIDDEN_TERMS: tuple[str, ...] = QUOTE_FORBIDDEN_INTERNAL_TERMS + (
    '私库',
    '个人收藏',
    '团队改进建议',
    '内部短板',
    'news-1041',
    'learn-map-private',
    'war_room_suggestions',
    'deepseek-api-key',
    '/api/fav/v1',
)

_ZERO_WIDTH_RE = re.compile(r'[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u00ad]')
_WS_RE = re.compile(r'[\s\u0085]+')
_DATE_ONLY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_DOMAIN_LABEL_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$')
_TLD_LABEL_RE = re.compile(r'^(?:[a-z]{2,63}|xn--[a-z0-9-]{2,59})$')
_NUMERIC_LABEL_RE = re.compile(r'^(?:0[xX][0-9a-fA-F]+|0[0-7]*|[0-9]+)$')
_FORBIDDEN_HOST_SUFFIXES = ('.localhost', '.local', '.internal', '.home.arpa', '.localdomain')

_DIR_FLAGS = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)
_REG_FLAGS = (
    os.O_RDONLY
    | os.O_NOFOLLOW
    | getattr(os, 'O_NONBLOCK', 0)
    | getattr(os, 'O_CLOEXEC', 0)
    | getattr(os, 'O_NOCTTY', 0)
)


class StrictJSONError(ValueError):
    """Raised when JSON is malformed, exceeds byte limit, or contains duplicate keys/NaN."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class SafePathError(OSError):
    """Raised when a file or any ancestor violates symlink/hardlink/regular-file invariants."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# ---------- Strict Type & JSON Helpers ----------

def is_strict_int(value: Any) -> bool:
    """Return True iff value is an int and NOT a bool."""
    return type(value) is int


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise StrictJSONError('duplicate_json_key')
        out[key] = val
    return out


def _reject_json_constant(token: str) -> Any:
    raise StrictJSONError(f'forbidden_json_constant:{token}')


def strict_json_loads(raw: str | bytes, *, max_bytes: int = MAX_JSON_BYTES) -> Any:
    """Parse strict UTF-8 JSON rejecting duplicate keys, NaN/Infinity, and oversized inputs."""
    if isinstance(raw, bytes):
        if len(raw) > max_bytes:
            raise StrictJSONError('json_too_large')
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            raise StrictJSONError('invalid_utf8') from None
    elif isinstance(raw, str):
        if len(raw.encode('utf-8')) > max_bytes:
            raise StrictJSONError('json_too_large')
        text = raw
    else:
        raise StrictJSONError('invalid_json_type')

    try:
        return json.loads(
            text,
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except StrictJSONError:
        raise
    except (ValueError, RecursionError, TypeError):
        raise StrictJSONError('malformed_json') from None


# ---------- Strict Timezone & Trial Window Helpers ----------

def parse_aware_iso(raw: Any) -> datetime:
    """Parse an ISO-8601 timestamp requiring explicit timezone offset; rejects naive strings."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError('invalid_iso_timestamp')
    cleaned = raw.strip()
    if cleaned.endswith(('Z', 'z')):
        cleaned = cleaned[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        raise ValueError('invalid_iso_timestamp') from None
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError('timezone_required')
    return dt


def to_beijing(dt: datetime) -> datetime:
    """Convert a timezone-aware datetime to Beijing (+08:00); refuses naive datetimes."""
    if not isinstance(dt, datetime) or dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError('timezone_required')
    return dt.astimezone(BEIJING)


def is_trial_expired(now: datetime) -> bool:
    """Return True when now >= 2027-01-11T00:00:00+08:00."""
    return to_beijing(now) >= TRIAL_END


def is_within_trial_window(now: datetime) -> bool:
    """Return True iff now is inside [2026-12-27T00:00:00+08:00, 2027-01-11T00:00:00+08:00)."""
    now_bj = to_beijing(now)
    return TRIAL_START <= now_bj < TRIAL_END


def parse_article_bj_date(published_at: Any) -> date | None:
    """Extract Beijing calendar date from an aware ISO timestamp or strict YYYY-MM-DD date."""
    if not isinstance(published_at, str) or not published_at.strip():
        return None
    raw = published_at.strip()
    if _DATE_ONLY_RE.fullmatch(raw):
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None
    try:
        dt = parse_aware_iso(raw)
    except ValueError:
        return None
    return dt.astimezone(BEIJING).date()


def within_trial_article_window(published_at: Any, today: str | date) -> bool:
    """Unified 13-day closed interval check: [today - 12d, today] in Beijing calendar dates."""
    if isinstance(today, date) and not isinstance(today, datetime):
        today_date = today
    elif isinstance(today, str) and _DATE_ONLY_RE.fullmatch(today):
        try:
            today_date = date.fromisoformat(today)
        except ValueError:
            return False
    else:
        return False

    pub_date = parse_article_bj_date(published_at)
    if pub_date is None:
        return False
    earliest = today_date - timedelta(days=ARTICLE_WINDOW_DAYS - 1)
    return earliest <= pub_date <= today_date


# ---------- Strict Public HTTPS URL Validation ----------

def validate_public_https_url(raw_url: Any) -> bool:
    """Strictly validate an external public HTTPS URL.

    Rejects: non-https, userinfo, non-443 ports, backslashes, whitespace/control chars,
    localhost/.local/.internal, IPv4/IPv6 literals, ambiguous numeric/octal/hex IP hosts,
    single-label hosts, and malformed domains.
    """
    if not isinstance(raw_url, str) or not raw_url or len(raw_url) > MAX_URL_LENGTH:
        return False
    if raw_url != raw_url.strip():
        return False
    if '\\' in raw_url:
        return False
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        return False
    if not raw_url.startswith('https://'):
        return False

    try:
        parts = urlsplit(raw_url)
        port = parts.port
        hostname = parts.hostname
    except Exception:  # noqa: BLE001
        return False

    if parts.scheme != 'https':
        return False
    if parts.username is not None or parts.password is not None or '@' in parts.netloc:
        return False
    if '[' in parts.netloc or ']' in parts.netloc:
        return False
    if port not in (None, 443):
        return False
    if not hostname:
        return False

    host = hostname.lower()
    if host.endswith('.') or '..' in host:
        return False
    if host == 'localhost' or host.endswith(_FORBIDDEN_HOST_SUFFIXES):
        return False

    # Reject any direct IPv4/IPv6 literal (covers loopback, private, link-local, reserved, etc.)
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass

    labels = host.split('.')
    if len(labels) < 2:
        return False
    # Reject ambiguous numeric/octal/hex IPv4 encodings (e.g. 0177.0.0.1, 0x7f.0.0.1, 127.1)
    if all(_NUMERIC_LABEL_RE.fullmatch(label) for label in labels):
        return False
    if not _TLD_LABEL_RE.fullmatch(labels[-1]):
        return False
    for label in labels[:-1]:
        if not _DOMAIN_LABEL_RE.fullmatch(label):
            return False

    return True


# ---------- Forbidden Keys & Sensitive Term Scanning ----------

def contains_forbidden_output_keys(obj: Any) -> str | None:
    """Recursively inspect dicts/lists and return the first forbidden key found, else None."""
    if isinstance(obj, Mapping):
        for key, val in obj.items():
            if isinstance(key, str) and key in FORBIDDEN_OUTPUT_KEYS:
                return key
            found = contains_forbidden_output_keys(val)
            if found is not None:
                return found
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            found = contains_forbidden_output_keys(item)
            if found is not None:
                return found
    return None


def normalize_for_sensitive_scan(text: str) -> str:
    """Normalize text via zero-width stripping + NFKC + casefold for sensitive-term scanning."""
    stripped = _ZERO_WIDTH_RE.sub('', text)
    return unicodedata.normalize('NFKC', stripped).casefold()


def find_forbidden_sensitive_term(
    text: Any,
    *,
    terms: tuple[str, ...] = PUBLIC_AI_FORBIDDEN_TERMS,
) -> str | None:
    """Return the first matched sensitive term on NFKC-normalized (and space-collapsed) text."""
    if not isinstance(text, str) or not text:
        return None
    norm = normalize_for_sensitive_scan(text)
    collapsed = _WS_RE.sub('', norm)
    for term in terms:
        needle = normalize_for_sensitive_scan(term)
        if needle in norm or needle in collapsed:
            return term
    return None


def find_sensitive_term_recursive(
    obj: Any,
    *,
    terms: tuple[str, ...] = PUBLIC_AI_FORBIDDEN_TERMS,
) -> str | None:
    """Recursively scan all string values and keys in a JSON structure for sensitive terms."""
    if isinstance(obj, str):
        return find_forbidden_sensitive_term(obj, terms=terms)
    if isinstance(obj, Mapping):
        for k, v in obj.items():
            if isinstance(k, str):
                hit = find_forbidden_sensitive_term(k, terms=terms)
                if hit is not None:
                    return hit
            hit = find_sensitive_term_recursive(v, terms=terms)
            if hit is not None:
                return hit
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            hit = find_sensitive_term_recursive(item, terms=terms)
            if hit is not None:
                return hit
    return None


# ---------- Provenance Compatibility ----------

def make_provenance(*, code_sha: str = 'unknown') -> dict[str, str]:
    return {
        'trial_id': TRIAL_ID,
        'code_sha': str(code_sha or 'unknown'),
        'model': MODEL,
        'prompt_version': PROMPT_VERSION,
        'verify_version': VERIFY_VERSION,
    }


def is_provenance_compatible(prov: Any) -> bool:
    """Return True iff provenance matches current trial_id, model, prompt_version, and verify_version."""
    if not isinstance(prov, Mapping):
        return False
    return (
        prov.get('trial_id') == TRIAL_ID
        and prov.get('model') == MODEL
        and prov.get('prompt_version') == PROMPT_VERSION
        and prov.get('verify_version') == VERIFY_VERSION
        and isinstance(prov.get('code_sha'), str)
        and bool(prov.get('code_sha'))
    )


# ---------- Safe dir_fd / O_NOFOLLOW Path Walking ----------

def _split_abs_components(path: Path | str) -> list[str]:
    abs_path = os.path.abspath(os.fspath(path))
    parts = [part for part in abs_path.split('/') if part]
    if not parts:
        raise SafePathError('bad_path')
    return parts


def open_dir_nofollow(path: Path | str, *, create: bool = False, mode: int | None = None) -> int:
    """Walk from `/` opening every directory component with O_NOFOLLOW; rejects any symlink ancestor.

    When `create=True`, creates missing components (using `mode` if given, else `0o755`).
    Only tightens an existing leaf directory's permissions via `os.fchmod(fd, mode)` when `mode`
    is explicitly provided (`mode=None` leaves existing shared directory permissions untouched).
    """
    components = _split_abs_components(path)
    try:
        fd = os.open('/', _DIR_FLAGS)
    except OSError:
        raise SafePathError('root_unreadable') from None
    try:
        for idx, part in enumerate(components):
            is_last = idx == len(components) - 1
            try:
                child = os.open(part, _DIR_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise SafePathError('missing_dir') from None
                mkdir_mode = mode if mode is not None else 0o755
                try:
                    os.mkdir(part, mkdir_mode, dir_fd=fd)
                    child = os.open(part, _DIR_FLAGS, dir_fd=fd)
                except OSError:
                    raise SafePathError('cannot_create_dir') from None
            except OSError:
                raise SafePathError('symlink_or_unreadable_dir') from None
            os.close(fd)
            fd = child
            st = os.fstat(fd)
            if not stat.S_ISDIR(st.st_mode):
                raise SafePathError('not_directory')
            if is_last and create and mode is not None:
                if st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) != mode:
                    os.fchmod(fd, mode)
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_regular_file_nofollow(
    path: Path | str,
    *,
    max_bytes: int = MAX_JSON_BYTES,
    require_single_link: bool = True,
) -> bytes:
    """Open and read a regular file walking every ancestor with dir_fd + O_NOFOLLOW.

    Refuses any symlink (file or ancestor), FIFO/device/dir, hardlink (`st_nlink != 1`),
    or file exceeding `max_bytes`.
    """
    components = _split_abs_components(path)
    if len(components) < 1:
        raise SafePathError('bad_path')
    parent_parts = components[:-1]
    filename = components[-1]

    if parent_parts:
        parent_fd = open_dir_nofollow('/' + '/'.join(parent_parts), create=False)
    else:
        try:
            parent_fd = os.open('/', _DIR_FLAGS)
        except OSError:
            raise SafePathError('root_unreadable') from None

    try:
        try:
            file_fd = os.open(filename, _REG_FLAGS, dir_fd=parent_fd)
        except FileNotFoundError:
            raise SafePathError('missing_file') from None
        except OSError:
            raise SafePathError('symlink_or_unreadable_file') from None
    finally:
        os.close(parent_fd)

    try:
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            raise SafePathError('not_regular_file')
        os.set_blocking(file_fd, True)
        if require_single_link and st.st_nlink != 1:
            raise SafePathError('hard_link_forbidden')
        if st.st_size > max_bytes:
            raise SafePathError('file_too_large')
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(file_fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise SafePathError('file_too_large')
        return b''.join(chunks)
    except SafePathError:
        raise
    except OSError:
        raise SafePathError('read_failed') from None
    finally:
        os.close(file_fd)


def read_regular_relpath_under_dir_fd(
    root_fd: int,
    rel_path: str,
    *,
    max_bytes: int = MAX_JSON_BYTES,
    require_single_link: bool = False,
) -> bytes:
    """Safely read a validated relative path under an already-opened directory fd using O_NOFOLLOW."""
    if not isinstance(rel_path, str) or not rel_path or rel_path.startswith('/') or '\\' in rel_path:
        raise SafePathError('invalid_rel_path')
    parts = rel_path.split('/')
    if any(p in ('', '.', '..') for p in parts):
        raise SafePathError('invalid_rel_path')

    cur_fd = root_fd
    owned_fds: list[int] = []
    try:
        for seg in parts[:-1]:
            try:
                nxt = os.open(seg, _DIR_FLAGS, dir_fd=cur_fd)
            except FileNotFoundError:
                raise SafePathError('missing_dir') from None
            except OSError:
                raise SafePathError('symlink_or_unreadable_dir') from None
            owned_fds.append(nxt)
            cur_fd = nxt
        try:
            file_fd = os.open(parts[-1], _REG_FLAGS, dir_fd=cur_fd)
        except FileNotFoundError:
            raise SafePathError('missing_file') from None
        except OSError:
            raise SafePathError('symlink_or_unreadable_file') from None
        try:
            st = os.fstat(file_fd)
            if not stat.S_ISREG(st.st_mode):
                raise SafePathError('not_regular_file')
            os.set_blocking(file_fd, True)
            if require_single_link and st.st_nlink != 1:
                raise SafePathError('hard_link_forbidden')
            if st.st_size > max_bytes:
                raise SafePathError('file_too_large')
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(file_fd, min(65536, max_bytes + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > max_bytes:
                    raise SafePathError('file_too_large')
            return b''.join(chunks)
        finally:
            os.close(file_fd)
    finally:
        for fd in reversed(owned_fds):
            os.close(fd)
