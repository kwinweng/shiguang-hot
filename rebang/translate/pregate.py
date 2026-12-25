"""文章级外文入译前初筛模块（AI Gateway POST /v1/decisions, model="decision-2"）。

设计约束：
1. 仅在文章级入译入口（rebang.ingest.core.apply_translation / rebang.bloggers.common.apply_translation /
   rebang.bloggers.subscriptions.translate_preview）触发，绝不对 pending.json 碎片段落调用。
2. 零浪费跳过：跳过原始中文源（lang.startswith("zh")）、禁译引擎（Translator('none')）、已命中翻译缓存条目；
   对同文章按规范 URL 与内容稳定哈希持久化去重缓存（独立 JSON 文件，严禁读写 tg.db / pending.json / cache.json，
   读写均拒软硬链），并具备按键并发 singleflight 去重。
3. 保守双条件判定：仅当 worth_translating.noul < 0.35 且 noise_category.choice != "substantive" 时判为噪音；
   其余一律放行。严格校验 answers.type 与 usage（total_tokens/total_input_tokens/total_output_tokens），
   任一不符一律 fail-open 且不落缓存。
4. 模式开关（REBANG_DECISION_PREGATE_MODE，默认 off）：
   - off：完全关闭，零开销、零网关请求（默认安全可一键回滚，并清理历史跳过标记）。
   - shadow：调用初筛、持久化去重缓存并输出脱敏结构化日志，但绝不拦截入译。
   - enforce：命中双条件噪音时跳过入译队列，保留原文与原链不删条目，打标 translation_skipped_reason=noise_category。
5. 严格 Fail-Open 与进程内熔断：
   - 先查本轮熔断与凭据/配置状态，再查去重缓存；一旦熔断或无凭据，冷热条目均 0 请求、全部 fail-open 放行。
   - 首个 429/GATEWAY_BUDGET_EXCEEDED 或连续 3 次网络/超时/5xx 错误立即当轮进程内熔断；成功或非目标错误重置连续计数。
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import http.client
import json
import logging
import math
import os
import re
import secrets
import stat
import threading
import time
import urllib.error
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from rebang.ai_gateway import (
    ALLOWED_DECISION_MODELS,
    DECISION_DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_DECISION_MODEL,
    ENV_GATEWAY_DECISION_MODEL,
    ENV_GATEWAY_TOKEN,
    ENV_GATEWAY_URL,
    KNOWN_GATEWAY_ERROR_CODES,
    GatewayConfig,
    GatewayConfigError,
    GatewayDecisionError,
    GatewayRedirectError,
    classify_gateway_http_error,
    classify_gateway_transport_error,
    post_gateway_decisions,
    redact_secrets,
    resolve_decision_gateway_config,
    validate_decision_usage,
)

ROOT = Path(__file__).resolve().parents[2]
BEIJING = timezone(timedelta(hours=8))
_LOG = logging.getLogger(__name__)

ENV_PREGATE_MODE = 'REBANG_DECISION_PREGATE_MODE'
ENV_PREGATE_CACHE = 'REBANG_DECISION_PREGATE_CACHE'
ENV_PREGATE_LOG = 'REBANG_DECISION_PREGATE_LOG'

VALID_MODES = frozenset({'off', 'shadow', 'enforce'})
DEFAULT_MODE = 'off'
DEFAULT_TRANSLATE_CACHE = ROOT / 'var' / 'rebang' / 'translate' / 'cache.json'
DEFAULT_PREGATE_CACHE = ROOT / 'var' / 'rebang' / 'translate' / 'decision-pregate-cache.json'
CACHE_SCHEMA = 'rebang.decision-pregate-cache/2'
TEMPLATE_VERSION = 'v1'

EXCERPT_LIMIT = 300
NOUL_THRESHOLD = 0.35
DEFAULT_TIMEOUT_SECONDS = DECISION_DEFAULT_TIMEOUT_SECONDS
CIRCUIT_CONSECUTIVE_ERROR_THRESHOLD = 3
MAX_CACHE_ENTRIES = 10_000

ALLOWED_NOISE_CATEGORIES = frozenset({
    'substantive',
    'ad_promo',
    'teaser_notice',
    'chatter_spam',
})
_FORBIDDEN_DB_SUFFIXES = frozenset({'.db', '.sqlite', '.sqlite3'})
_FORBIDDEN_FILE_NAMES = frozenset({
    'tg.db',
    'pending.json',
    'cache.json',
    'translations.json',
    '.cache.lock',
})
_HEX32_RE = re.compile(r'^[0-9a-f]{32}$')
_WS_RE = re.compile(r'\s+')
_UNSET = object()


@dataclass
class _InFlightEntry:
    event: threading.Event


_SINGLEFLIGHT_LOCK = threading.Lock()
_INFLIGHT_MAP: dict[tuple[tuple[str, Any], str], _InFlightEntry] = {}
_SHARED_PATH_CACHE: dict[str, tuple[tuple[int, int, int] | None, dict[str, dict[str, Any]]]] = {}

DECISION_QUESTIONS: dict[str, dict[str, Any]] = {
    'worth_translating': {
        'type': 'noul',
        'instructions': (
            'Is this foreign-language item worth translating for a curated Chinese '
            'tech/finance/world reader? YES if it contains real reporting, research, '
            'technical/engineering details, postmortems, macro/financial data, '
            'benchmarks, or concrete arguments—even with a casual or provocative '
            'title. NO if it is a sponsored post, affiliate deal/discount, pure '
            'event/podcast/webinar teaser without takeaways, hiring/hiatus/donation/'
            'milestone/maintenance notice, one-line social chatter/retweet/poll, '
            'empty corporate PR/award/exec-hire blurb, or crypto/gambling/clickbait spam.'
        ),
    },
    'noise_category': {
        'type': 'choice',
        'instructions': 'Pick the single best category.',
        'criteria': {
            'substantive': (
                'Substantive reporting, research, engineering, analysis, benchmark, '
                'or data-backed essay (even with provocative headline).'
            ),
            'ad_promo': (
                'Sponsored post, affiliate deal, coupon/sale, paid promo, or empty '
                'corporate PR/award/executive-hire release.'
            ),
            'teaser_notice': (
                'Pure event/podcast/webinar teaser lacking takeaways, or hiring/'
                'hiatus/schedule/maintenance/donation/milestone notice.'
            ),
            'chatter_spam': (
                'One-line social reaction, retweet, personal update, poll, '
                'unsubstantiated rumor, or crypto/gambling/clickbait spam.'
            ),
        },
    },
}


def _safe_utf8_text(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    try:
        value.encode('utf-8')
        return value
    except UnicodeEncodeError:
        return value.encode('utf-8', errors='replace').decode('utf-8')


def _is_valid_utf8_str(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


def _single_line(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    return _WS_RE.sub(' ', _safe_utf8_text(value)).strip()


def _sanitize_meta(value: Any, limit: int, secret_values: Iterable[str]) -> str:
    """先完整脱敏再截断，杜绝长字段边界切出凭据前缀片段。"""
    full = _single_line(value)
    if not full:
        return ''
    redacted = redact_secrets(full, secret_values)
    return redacted[:limit]


def is_chinese_lang(lang: Any) -> bool:
    return isinstance(lang, str) and lang.strip().lower().startswith('zh')


def is_translation_disabled(translator: Any) -> bool:
    """判断翻译器是否为 None 或明确禁用（engine=='none'）。"""
    if translator is None:
        return True
    if getattr(translator, 'engine', None) == 'none':
        return True
    if isinstance(translator, (tuple, list)):
        if not translator:
            return True
        fn = translator[0]
        tr_self = getattr(fn, '__self__', None)
        if getattr(tr_self, 'engine', None) == 'none':
            return True
        if len(translator) > 1 and translator[1] == 'none':
            return True
    return False


def _extract_blocks_text(blocks: Any, limit: int) -> str:
    if not isinstance(blocks, list):
        return ''
    parts: list[str] = []
    total = 0
    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = block.get('type')
        if btype in ('p', 'h', 'quote') and isinstance(block.get('text'), str):
            chunk = _single_line(block['text'])
            if chunk:
                parts.append(chunk)
                total += len(chunk) + 1
        elif btype in ('ul', 'ol') and isinstance(block.get('items'), list):
            for row in block['items']:
                chunk = _single_line(row)
                if chunk:
                    parts.append(chunk)
                    total += len(chunk) + 1
                    if total >= limit:
                        break
        if total >= limit:
            break
    return ' '.join(parts)[:limit]


def extract_excerpt(item: Mapping[str, Any], limit: int = EXCERPT_LIMIT) -> str:
    """提取文章摘要片段并截断至前 limit（默认 300）字符。"""
    for field in ('summary', 'body'):
        text = _single_line(item.get(field))
        if text:
            return text[:limit]
    blocks_excerpt = _extract_blocks_text(item.get('blocks'), limit)
    if blocks_excerpt:
        return blocks_excerpt
    quote = item.get('quote')
    if isinstance(quote, Mapping):
        qtext = _single_line(quote.get('text'))
        if qtext:
            return qtext[:limit]
    blogger = item.get('blogger')
    if isinstance(blogger, Mapping) and isinstance(blogger.get('quote'), Mapping):
        bqtext = _single_line(blogger['quote'].get('text'))
        if bqtext:
            return bqtext[:limit]
    return ''


def _canonical_url(url: Any) -> str:
    raw = _single_line(url)
    if not raw:
        return ''
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return raw
    scheme = (parts.scheme or '').lower()
    host = (parts.hostname or '').lower().rstrip('.')
    if scheme not in ('http', 'https') or not host:
        return raw
    default_port = 443 if scheme == 'https' else 80
    host_part = f'[{host}]' if ':' in host else host
    netloc = host_part if port in (None, default_port) else f'{host_part}:{port}'
    path = parts.path.rstrip('/') or '/'
    return urlunsplit((scheme, netloc, path, parts.query, ''))


def build_decision_input(item: Mapping[str, Any]) -> str:
    """构造精简双题模板的 input 文本（单行清洗字段，excerpt 截断 300 字符）。"""
    blogger = item.get('blogger') if isinstance(item.get('blogger'), Mapping) else {}
    source_name = (
        _single_line(item.get('source_name'))
        or _single_line(blogger.get('display_name'))
        or _single_line(item.get('source_id'))
        or 'unknown'
    )
    if item.get('kind') == 'post':
        channel_or_platform = _single_line(blogger.get('platform')) or 'post'
    else:
        channel_or_platform = _single_line(item.get('channel')) or _single_line(item.get('kind')) or 'news'
    lang = _single_line(item.get('lang')) or 'und'
    url = _canonical_url(item.get('url'))
    title = _single_line(item.get('title'))
    excerpt_300 = extract_excerpt(item, EXCERPT_LIMIT)
    return (
        f'Source: {source_name} ({channel_or_platform})\n'
        f'Lang: {lang}\n'
        f'URL: {url}\n'
        f'Title: {title}\n'
        f'Excerpt: {excerpt_300}'
    )


def content_hash_for(item: Mapping[str, Any], input_text: str | None = None) -> str:
    """基于模板版本、规范 URL（不依赖临时 id）与初筛内容构造 32 位十六进制稳定去重哈希。"""
    text = build_decision_input(item) if input_text is None else input_text
    canon_url = _canonical_url(item.get('url'))
    identity = f'url:{canon_url}' if canon_url else 'content'
    raw = f'{TEMPLATE_VERSION}\0{identity}\0{text}'.encode()
    return hashlib.sha256(raw).hexdigest()[:32]


def is_dual_condition_noise(noul: float, noise_category: str) -> bool:
    """保守双条件判定：仅 noul < 0.35 且 noise_category != 'substantive' 判为噪音。"""
    return float(noul) < NOUL_THRESHOLD and noise_category != 'substantive'


def _parse_noul_value(raw_noul: Any) -> float:
    """严格校验 noul：排除 bool，int 先比范围防 10**400 OverflowError，float 须有限且在 [0, 1]。"""
    if isinstance(raw_noul, bool) or not isinstance(raw_noul, (int, float)):
        raise TypeError('malformed_response')
    if isinstance(raw_noul, int):
        if raw_noul < 0 or raw_noul > 1:
            raise ValueError('malformed_response')
        return float(raw_noul)
    if not math.isfinite(raw_noul) or not (0.0 <= raw_noul <= 1.0):
        raise ValueError('malformed_response')
    return float(raw_noul)


def parse_decision_answers(answers: Any) -> tuple[float, str, bool]:
    """严格校验 /v1/decisions 的 answers（含题型字段），返回 (noul, noise_category, is_noise)。"""
    if not isinstance(answers, Mapping):
        raise TypeError('malformed_response')
    wt = answers.get('worth_translating')
    nc = answers.get('noise_category')
    if not isinstance(wt, Mapping) or not isinstance(nc, Mapping):
        raise TypeError('malformed_response')
    if wt.get('type') != 'noul' or nc.get('type') != 'choice':
        raise ValueError('malformed_response')

    noul = _parse_noul_value(wt.get('noul'))
    choice = nc.get('choice')
    if not isinstance(choice, str) or choice not in ALLOWED_NOISE_CATEGORIES:
        raise ValueError('malformed_response')

    return noul, choice, is_dual_condition_noise(noul, choice)


def resolve_pregate_mode(env: Mapping[str, str] | None = None) -> str:
    """解析 REBANG_DECISION_PREGATE_MODE（off|shadow|enforce，默认 off；非法值安全回退 off）。"""
    environ = os.environ if env is None else env
    raw = environ.get(ENV_PREGATE_MODE)
    if raw is None or not str(raw).strip():
        return DEFAULT_MODE
    mode = str(raw).strip().lower()
    if mode in VALID_MODES:
        return mode
    _LOG.warning('decision_pregate: invalid mode env value, falling back to off')
    return DEFAULT_MODE


def resolve_pregate_cache_path(
    *,
    translator: Any = None,
    cache_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """解析去重缓存文件路径：显式环境变量 > 翻译缓存同目录 > cache_dir > 仅内存。"""
    environ = os.environ if env is None else env
    env_path = (environ.get(ENV_PREGATE_CACHE) or '').strip()
    if env_path:
        return Path(env_path)

    tr_cache = None
    if translator is not None:
        if hasattr(translator, 'cache'):
            tr_cache = getattr(translator, 'cache', None)
        elif isinstance(translator, (tuple, list)) and translator:
            fn = translator[0]
            tr_self = getattr(fn, '__self__', None)
            if tr_self is not None and hasattr(tr_self, 'cache'):
                tr_cache = getattr(tr_self, 'cache', None)
    tr_path = getattr(tr_cache, 'path', None)
    if tr_path is not None:
        return Path(tr_path).with_name('decision-pregate-cache.json')
    if cache_dir is not None:
        return Path(cache_dir) / 'decision-pregate-cache.json'
    return None


def _norm_path_key(path: Path) -> str:
    return os.path.normcase(str(path)).lower()


def _is_same_existing_file(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except (OSError, RuntimeError):
        return False


def _file_stat_sig(path: Path) -> tuple[int, int, int] | None:
    """返回普通单链接文件的 (st_ino, st_mtime_ns, st_size)，不存在返回 None，软/硬链返回 (-1, -1, -1)。"""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return (-1, -1, -1)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        return (-1, -1, -1)
    return (st.st_ino, st.st_mtime_ns, st.st_size)


def _forbidden_translate_paths(env: Mapping[str, str] | None = None) -> list[Path]:
    environ = os.environ if env is None else env
    candidates = [
        DEFAULT_TRANSLATE_CACHE,
        DEFAULT_TRANSLATE_CACHE.with_name('pending.json'),
        DEFAULT_TRANSLATE_CACHE.with_name('.cache.lock'),
    ]
    raw_tr = (environ.get('REBANG_TRANSLATE_CACHE') or '').strip()
    if raw_tr:
        tr_p = Path(raw_tr)
        candidates.extend([
            tr_p,
            tr_p.with_name('pending.json'),
            tr_p.with_name('.cache.lock'),
        ])
    resolved: list[Path] = []
    for p in candidates:
        try:
            resolved.append(p.resolve(strict=False))
        except (OSError, RuntimeError):
            resolved.append(p)
    return resolved


def _validate_safe_path(
    path: Path,
    *,
    env: Mapping[str, str] | None = None,
    disallowed_paths: Iterable[Path] = (),
) -> Path:
    """拒绝数据库路径、翻译缓存/pending.json（含大小写别名与 samefile）以及自指软链和重叠路径。"""
    if not _is_valid_utf8_str(str(path)):
        raise ValueError('invalid_path_encoding')
    name = path.name
    if not name or path.suffix.lower() in _FORBIDDEN_DB_SUFFIXES or name.lower() in _FORBIDDEN_FILE_NAMES:
        raise ValueError('forbidden_path')
    try:
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError):
        raise ValueError('unsafe_symlink_loop') from None
    if resolved.suffix.lower() in _FORBIDDEN_DB_SUFFIXES or resolved.name.lower() in _FORBIDDEN_FILE_NAMES:
        raise ValueError('forbidden_path')

    forbidden: list[Path] = _forbidden_translate_paths(env)
    for other in disallowed_paths:
        try:
            forbidden.append(other.resolve(strict=False))
        except (OSError, RuntimeError):
            forbidden.append(other)

    resolved_key = _norm_path_key(resolved)
    for target in forbidden:
        if resolved_key == _norm_path_key(target) or _is_same_existing_file(path, target):
            raise ValueError('forbidden_path')
    return path


def _check_existing_regular_single_link(path: Path) -> int | None:
    """若目标已存在，必须为普通文件（非软链）且 st_nlink == 1（非硬链）；返回原权限或 None。"""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise OSError(errno.ELOOP, 'unsafe_link_or_file_type')
    return stat.S_IMODE(st.st_mode)


def _valid_cache_row(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    try:
        noul = _parse_noul_value(row.get('noul'))
    except (TypeError, ValueError):
        return None
    choice = row.get('noise_category')
    model = row.get('model')
    template = row.get('template')
    if not _is_valid_utf8_str(choice) or choice not in ALLOWED_NOISE_CATEGORIES:
        return None
    if not _is_valid_utf8_str(model) or model not in ALLOWED_DECISION_MODELS:
        return None
    if not _is_valid_utf8_str(template) or template != TEMPLATE_VERSION:
        return None
    evaluated_at = row.get('evaluated_at')
    if evaluated_at is not None and not _is_valid_utf8_str(evaluated_at):
        return None
    clean = {
        'noul': noul,
        'noise_category': choice,
        'is_noise': is_dual_condition_noise(noul, choice),
        'model': model,
        'template': TEMPLATE_VERSION,
        'evaluated_at': evaluated_at or '',
    }
    try:
        json.dumps(clean, ensure_ascii=False).encode('utf-8')
    except (ValueError, TypeError, UnicodeEncodeError, RecursionError):
        return None
    return clean


def _read_cache_entries(path: Path) -> dict[str, dict[str, Any]]:
    """安全只读去重缓存：使用 O_NOFOLLOW + fstat（常规文件且 st_nlink == 1），严格校验 schema 与 UTF-8。"""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return {}
    except OSError:
        _LOG.warning('decision_pregate: refusing unreadable or symlinked dedupe cache')
        return {}

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            _LOG.warning('decision_pregate: refusing non-regular or hardlinked dedupe cache')
            os.close(fd)
            return {}
        with os.fdopen(fd, 'r', encoding='utf-8') as fh:
            raw_text = fh.read()
    except (OSError, UnicodeDecodeError):
        _LOG.warning('decision_pregate: ignoring unreadable dedupe cache')
        return {}

    try:
        doc = json.loads(raw_text)
    except (ValueError, RecursionError):
        _LOG.warning('decision_pregate: ignoring malformed dedupe cache JSON')
        return {}
    if not isinstance(doc, dict) or doc.get('schema') != CACHE_SCHEMA:
        _LOG.warning('decision_pregate: ignoring cache with mismatched schema')
        return {}
    rows = doc.get('entries')
    if not isinstance(rows, dict):
        return {}
    cleaned: dict[str, dict[str, Any]] = {}
    skipped = 0
    for key, row in rows.items():
        try:
            if not _is_valid_utf8_str(key) or not _HEX32_RE.fullmatch(key):
                skipped += 1
                continue
            valid = _valid_cache_row(row)
            if valid is not None:
                cleaned[key] = valid
            else:
                skipped += 1
        except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
            skipped += 1
    if skipped:
        _LOG.warning('decision_pregate: ignored %d invalid dedupe cache rows', skipped)
    return cleaned


def _write_atomic_json(path: Path, data: dict[str, Any]) -> None:
    """使用同目录独占随机临时文件（O_CREAT|O_EXCL|O_NOFOLLOW）原子写入并拒绝软硬链目标。"""
    existing_mode = _check_existing_regular_single_link(path)
    mode = existing_mode if existing_mode is not None else 0o600
    payload_bytes = json.dumps(data, ensure_ascii=False, indent=1).encode('utf-8')

    tmp_path: Path | None = None
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    for _ in range(8):
        candidate = path.with_name(f'.{path.name}.{secrets.token_hex(12)}.tmp')
        try:
            fd = os.open(candidate, open_flags, mode)
            tmp_path = candidate
            break
        except FileExistsError:
            continue
    if tmp_path is None:
        raise OSError(errno.EEXIST, 'unable_to_allocate_temp_file')

    try:
        with os.fdopen(fd, 'wb') as fh:
            fh.write(payload_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        _check_existing_regular_single_link(path)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _append_log_line_safe(log_path: Path, line: str) -> None:
    """以 O_NOFOLLOW + fstat（常规文件且 st_nlink == 1）安全追加单行日志，绝不写软硬链目标。"""
    _check_existing_regular_single_link(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(log_path, flags, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise OSError(errno.ELOOP, 'unsafe_log_target')
        data = (line + '\n').encode('utf-8')
        view = memoryview(data)
        written = 0
        while written < len(data):
            n = os.write(fd, view[written:])
            if n <= 0:
                raise OSError(errno.EIO, 'short_log_write')
            written += n
    finally:
        os.close(fd)


class DecisionPreGateCache:
    """独立轻量 JSON 去重缓存（保留原始浮点精度，拒软硬链，绝不写 tg.db/pending.json）。"""

    def __init__(
        self,
        path: str | Path | None = DEFAULT_PREGATE_CACHE,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        if path is not None:
            try:
                validated = _validate_safe_path(Path(path), env=env)
                _validate_safe_path(
                    validated.with_name(f'.{validated.name}.lock'),
                    env=env,
                    disallowed_paths=(validated,),
                )
                self.path: Path | None = validated
            except ValueError as exc:
                if str(exc) == 'unsafe_symlink_loop':
                    _LOG.warning('decision_pregate: self-referential symlink cache rejected; falling back to in-memory cache')
                    self.path = None
                else:
                    raise
        else:
            self.path = None
        self._lock = threading.Lock()
        self._disk_sig: tuple[int, int, int] | None = _file_stat_sig(self.path) if self.path is not None else None
        self.entries: dict[str, dict[str, Any]] = _read_cache_entries(self.path) if self.path is not None else {}
        self._dirty: set[str] = set()

    @property
    def dirty(self) -> bool:
        with self._lock:
            return bool(self._dirty)

    @property
    def disk_sig(self) -> tuple[int, int, int] | None:
        with self._lock:
            return self._disk_sig

    def get(self, content_hash: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.entries.get(content_hash)
            return dict(row) if row is not None else None

    def set_cached_clean(self, content_hash: str, row: Mapping[str, Any]) -> None:
        valid = _valid_cache_row(dict(row))
        if valid is None:
            return
        with self._lock:
            self.entries[content_hash] = valid

    def refresh_if_disk_changed(self) -> None:
        if self.path is None:
            return
        cur_sig = _file_stat_sig(self.path)
        if cur_sig is None or cur_sig == (-1, -1, -1):
            return
        with self._lock:
            if cur_sig == self._disk_sig:
                return
        disk = _read_cache_entries(self.path)
        with self._lock:
            for key, row in disk.items():
                if key not in self._dirty:
                    self.entries[key] = row
            self._disk_sig = cur_sig

    def put(
        self,
        content_hash: str,
        *,
        noul: float,
        noise_category: str,
        is_noise: bool,
        model: str = DEFAULT_DECISION_MODEL,
        evaluated_at: str | None = None,
    ) -> dict[str, Any]:
        ts = evaluated_at or datetime.now(BEIJING).isoformat(timespec='seconds')
        exact_noul = _parse_noul_value(noul)
        row = {
            'noul': exact_noul,
            'noise_category': noise_category,
            'is_noise': bool(is_noise),
            'model': model,
            'template': TEMPLATE_VERSION,
            'evaluated_at': ts,
        }
        with self._lock:
            self.entries[content_hash] = row
            self._dirty.add(content_hash)
        return dict(row)

    def save(self) -> None:
        if self.path is None:
            return
        with self._lock:
            if not self._dirty:
                return
            dirty_snapshot = {k: dict(self.entries[k]) for k in self._dirty if k in self.entries}
        if not dirty_snapshot:
            return

        lock_fd: int | None = None
        try:
            _check_existing_regular_single_link(self.path)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.path.with_name(f'.{self.path.name}.lock')
            _check_existing_regular_single_link(lock_path)
            lock_flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
            lock_fd = os.open(lock_path, lock_flags, 0o600)
            lst = os.fstat(lock_fd)
            if not stat.S_ISREG(lst.st_mode) or lst.st_nlink != 1:
                raise OSError(errno.ELOOP, 'unsafe_lock_file')
            fcntl.flock(lock_fd, fcntl.LOCK_EX)

            disk = _read_cache_entries(self.path)
            for key, row in dirty_snapshot.items():
                valid = _valid_cache_row(row)
                if valid is not None and _HEX32_RE.fullmatch(key):
                    disk[key] = valid
            if len(disk) > MAX_CACHE_ENTRIES:
                ordered = sorted(
                    disk.items(),
                    key=lambda kv: (kv[1].get('evaluated_at') or '', kv[0]),
                )
                disk = dict(ordered[-MAX_CACHE_ENTRIES:])
            _write_atomic_json(self.path, {'schema': CACHE_SCHEMA, 'entries': disk})
            new_sig = _file_stat_sig(self.path)
            with self._lock:
                self.entries.update(disk)
                self._disk_sig = new_sig
                for key, expected_row in dirty_snapshot.items():
                    if self.entries.get(key) == expected_row:
                        self._dirty.discard(key)
            scope_key = _cache_scope_key(self)
            if scope_key[0] == 'path' and new_sig != (-1, -1, -1):
                with _SINGLEFLIGHT_LOCK:
                    _SHARED_PATH_CACHE[scope_key[1]] = (new_sig, {k: dict(v) for k, v in disk.items()})
        except (OSError, ValueError, TypeError, UnicodeEncodeError, RecursionError):
            _LOG.warning('decision_pregate: failed to persist dedupe cache safely (fail-open)')
        finally:
            if lock_fd is not None:
                try:
                    os.close(lock_fd)
                except OSError:
                    pass


def _cache_scope_key(cache: DecisionPreGateCache) -> tuple[str, Any]:
    if cache.path is None:
        return ('mem', id(cache))
    try:
        resolved = cache.path.resolve(strict=False)
    except (OSError, RuntimeError):
        return ('mem', id(cache))
    return ('path', _norm_path_key(resolved))


@dataclass(frozen=True)
class PreGateVerdict:
    skip: bool
    action: str
    is_noise: bool | None = None
    noul: float | None = None
    noise_category: str | None = None
    cache_hit: bool = False
    reason: str = 'ok'
    content_hash: str | None = None
    circuit_tripped: bool = False


class DecisionPreGate:
    """文章级 decision-2 入译前初筛器（去重缓存、按键并发 singleflight、脱敏日志、严格 fail-open 与进程内熔断）。"""

    def __init__(
        self,
        *,
        mode: str = DEFAULT_MODE,
        config: GatewayConfig | None = None,
        config_error: str | None = None,
        cache: DecisionPreGateCache | None = None,
        log_path: str | Path | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        post_fn: Callable[..., tuple[dict[str, Any], dict[str, int]]] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        extra_secrets: Iterable[str] = (),
    ) -> None:
        self.mode = mode if mode in VALID_MODES else DEFAULT_MODE
        self.config = config
        self.config_error = config_error
        self.cache = cache if cache is not None else DecisionPreGateCache(None)
        validated_log: Path | None = None
        if log_path is not None:
            disallowed = (self.cache.path,) if self.cache.path is not None else ()
            try:
                validated_log = _validate_safe_path(Path(log_path), disallowed_paths=disallowed)
            except (ValueError, OSError, RuntimeError):
                _LOG.warning('decision_pregate: invalid log path rejected; disabling file log')
                validated_log = None
        self.log_path = validated_log
        self.timeout = float(timeout)
        self._post_fn = post_fn or post_gateway_decisions
        self._monotonic = monotonic
        self._extra_secrets: tuple[str, ...] = tuple(
            s for s in extra_secrets if isinstance(s, str) and s
        )

        self._state_lock = threading.Lock()
        self.circuit_open: bool = False
        self.circuit_reason: str | None = None
        self.consecutive_errors: int = 0
        self.events: list[dict[str, Any]] = []
        self.stats: dict[str, int] = {
            'evaluated': 0,
            'cache_hit': 0,
            'gateway_calls': 0,
            'passed': 0,
            'skipped': 0,
            'shadow_noise': 0,
            'fail_open': 0,
            'circuit_open': 0,
        }

    @property
    def enabled(self) -> bool:
        return self.mode in ('shadow', 'enforce')

    @property
    def dirty(self) -> bool:
        return self.cache.dirty

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        mode: str | None = None,
        cache_path: str | Path | None | object = _UNSET,
        log_path: str | Path | None | object = _UNSET,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        allow_loopback: bool = False,
        post_fn: Callable[..., tuple[dict[str, Any], dict[str, int]]] | None = None,
    ) -> DecisionPreGate:
        environ = os.environ if env is None else env
        effective_mode = mode if mode in VALID_MODES else resolve_pregate_mode(environ)
        if effective_mode == 'off':
            return cls(mode='off', cache=DecisionPreGateCache(None), timeout=timeout, post_fn=post_fn)

        if cache_path is _UNSET:
            raw_cache = (environ.get(ENV_PREGATE_CACHE) or '').strip()
            resolved_cache: Path | None = Path(raw_cache) if raw_cache else DEFAULT_PREGATE_CACHE
        elif cache_path is None:
            resolved_cache = None
        else:
            resolved_cache = Path(cache_path)

        if log_path is _UNSET:
            raw_log = (environ.get(ENV_PREGATE_LOG) or '').strip()
            resolved_log: Path | None = Path(raw_log) if raw_log else None
        elif log_path is None:
            resolved_log = None
        else:
            resolved_log = Path(log_path)

        cache_obj: DecisionPreGateCache
        if resolved_cache is not None:
            try:
                cache_obj = DecisionPreGateCache(resolved_cache, env=environ)
            except ValueError:
                _LOG.warning('decision_pregate: invalid cache path rejected; falling back to in-memory cache')
                cache_obj = DecisionPreGateCache(None)
                resolved_cache = None
        else:
            cache_obj = DecisionPreGateCache(None)

        if resolved_log is not None:
            disallowed = (resolved_cache,) if resolved_cache is not None else ()
            try:
                _validate_safe_path(resolved_log, env=environ, disallowed_paths=disallowed)
            except (ValueError, OSError, RuntimeError):
                _LOG.warning('decision_pregate: invalid log path rejected; disabling file log')
                resolved_log = None

        raw_token = environ.get(ENV_GATEWAY_TOKEN)
        extra_secrets = (raw_token.strip(),) if isinstance(raw_token, str) and raw_token.strip() else ()

        config: GatewayConfig | None = None
        config_error: str | None = None
        try:
            config = resolve_decision_gateway_config(
                environ,
                model_env=ENV_GATEWAY_DECISION_MODEL,
                default_model=DEFAULT_DECISION_MODEL,
                allow_loopback=allow_loopback,
            )
            if config is None:
                config_error = 'missing_credentials'
        except GatewayConfigError as exc:
            config = None
            config_error = exc.code

        return cls(
            mode=effective_mode,
            config=config,
            config_error=config_error,
            cache=cache_obj,
            log_path=resolved_log,
            timeout=timeout,
            post_fn=post_fn,
            extra_secrets=extra_secrets,
        )

    def _secrets(self) -> tuple[str, ...]:
        vals: list[str] = []
        if self.config is not None and self.config.token:
            vals.append(self.config.token)
        for s in self._extra_secrets:
            if s and s not in vals:
                vals.append(s)
        return tuple(vals)

    def _emit_event(
        self,
        *,
        action: str,
        item: Mapping[str, Any],
        lang: str,
        content_hash: str,
        cache_hit: bool,
        reason: str,
        noul: float | None = None,
        noise_category: str | None = None,
        is_noise: bool | None = None,
        http_status: int | None = None,
        error_code: str | None = None,
        circuit_tripped: bool = False,
        usage: Mapping[str, int] | None = None,
        elapsed_ms: int = 0,
    ) -> None:
        try:
            secret_values = self._secrets()
            safe_error_code = (
                error_code
                if isinstance(error_code, str) and error_code in KNOWN_GATEWAY_ERROR_CODES
                else None
            )
            safe_category = (
                noise_category
                if isinstance(noise_category, str) and noise_category in ALLOWED_NOISE_CATEGORIES
                else None
            )
            event: dict[str, Any] = {
                'event': 'decision_pregate',
                'mode': self.mode,
                'action': action,
                'item_id': _sanitize_meta(item.get('id'), 128, secret_values),
                'source_id': _sanitize_meta(item.get('source_id'), 64, secret_values),
                'lang': _sanitize_meta(lang, 24, secret_values),
                'content_hash': content_hash,
                'cache_hit': cache_hit,
                'model': self.config.model if self.config is not None else DEFAULT_DECISION_MODEL,
                'noul': round(float(noul), 4) if noul is not None else None,
                'noise_category': safe_category,
                'is_noise': is_noise,
                'reason': reason,
                'http_status': http_status,
                'error_code': safe_error_code,
                'circuit_tripped': circuit_tripped,
                'usage': dict(usage) if usage else {},
                'elapsed_ms': max(0, int(elapsed_ms)),
            }
            line = json.dumps(event, ensure_ascii=False, sort_keys=True)
            with self._state_lock:
                self.events.append(event)
            _LOG.info('%s', line)
            if self.log_path is not None:
                try:
                    _append_log_line_safe(self.log_path, line)
                except (OSError, ValueError, UnicodeEncodeError):
                    _LOG.warning('decision_pregate: failed to append structured log safely (fail-open)')
        except Exception:  # noqa: BLE001
            _LOG.warning('decision_pregate: failed to emit structured event (fail-open)')

    def _classify_post_exception(self, exc: BaseException) -> tuple[str, str, int | None, str | None, bool]:
        """统一归一化网关调用异常为 (category, reason, http_status, error_code, immediate_trip)。"""
        if isinstance(exc, GatewayDecisionError):
            return exc.category, exc.reason, exc.http_status, exc.error_code, exc.trip_circuit
        if isinstance(exc, urllib.error.HTTPError):
            try:
                fb = classify_gateway_http_error(exc)
            finally:
                with contextlib.suppress(Exception):
                    exc.close()
            trip = bool(fb.http_status == 429 or fb.error_code == 'GATEWAY_BUDGET_EXCEEDED')
            return 'http', fb.reason, fb.http_status, fb.error_code, trip
        if isinstance(exc, GatewayRedirectError):
            return 'redirect', 'redirect_forbidden', None, None, False
        if isinstance(exc, http.client.IncompleteRead):
            return 'protocol', 'truncated_response', None, None, False
        if isinstance(exc, (TimeoutError, urllib.error.URLError, OSError, http.client.HTTPException)):
            fb = classify_gateway_transport_error(exc)
            return 'transport', fb.reason, None, None, False
        if isinstance(exc, GatewayConfigError):
            return 'config', exc.code, None, None, True
        if isinstance(exc, (ValueError, TypeError, OverflowError, RecursionError)):
            msg = str(exc)
            if 'response_too_large' in msg:
                reason = 'response_too_large'
            elif 'truncated_response' in msg:
                reason = 'truncated_response'
            else:
                reason = 'malformed_response'
            return 'protocol', reason, None, None, False
        return 'protocol', 'malformed_response', None, None, False

    def evaluate(self, item: Mapping[str, Any], *, source_lang: str | None = None) -> PreGateVerdict:
        """评估单篇文章是否应跳过入译队列。

        顺序：模式检查 -> 原始中文跳过 -> 熔断/凭据检查 -> 缓存/按键 singleflight -> 上游调用。
        任何异常、缺凭据或熔断均严格 fail-open（不跳过、不写失败缓存）。
        """
        if not self.enabled:
            return PreGateVerdict(skip=False, action='disabled', reason='mode_off')

        if is_chinese_lang(source_lang) or is_chinese_lang(item.get('lang')):
            return PreGateVerdict(skip=False, action='skip_zh', reason='zh_source')

        lang = _single_line(item.get('lang')) or 'und'
        input_text = build_decision_input(item)
        c_hash = content_hash_for(item, input_text)

        with self._state_lock:
            self.stats['evaluated'] += 1

        scope_key = _cache_scope_key(self.cache)
        sf_key = (scope_key, c_hash)
        my_entry: _InFlightEntry | None = None
        while True:
            wait_entry: _InFlightEntry | None = None
            cached: dict[str, Any] | None = None
            verdict_out: PreGateVerdict | None = None
            action_out = ''

            with self._state_lock:
                # B5: 先查本轮熔断与凭据状态，再查去重缓存；熔断或缺凭据时冷热条目一律 fail-open。
                if self.circuit_open:
                    self.stats['circuit_open'] += 1
                    self.stats['fail_open'] += 1
                    reason = self.circuit_reason or 'circuit_open'
                    action_out = 'circuit_open'
                    verdict_out = PreGateVerdict(
                        skip=False,
                        action='circuit_open',
                        reason=reason,
                        content_hash=c_hash,
                        circuit_tripped=True,
                    )
                elif self.config is None:
                    reason = self.config_error or 'missing_credentials'
                    self.circuit_open = True
                    self.circuit_reason = reason
                    self.stats['fail_open'] += 1
                    action_out = 'fail_open'
                    verdict_out = PreGateVerdict(
                        skip=False,
                        action='fail_open',
                        reason=reason,
                        content_hash=c_hash,
                        circuit_tripped=True,
                    )

            if verdict_out is None:
                cached = self.cache.get(c_hash)
                if cached is None and scope_key[0] == 'path' and self.cache.path is not None:
                    cur_sig = _file_stat_sig(self.cache.path)
                    if cur_sig is not None and cur_sig != (-1, -1, -1) and cur_sig != self.cache.disk_sig:
                        self.cache.refresh_if_disk_changed()
                        cached = self.cache.get(c_hash)
                else:
                    cur_sig = _file_stat_sig(self.cache.path) if (scope_key[0] == 'path' and self.cache.path is not None) else None

                if cached is None:
                    with _SINGLEFLIGHT_LOCK:
                        if scope_key[0] == 'path' and cur_sig != (-1, -1, -1):
                            shared_pair = _SHARED_PATH_CACHE.get(scope_key[1])
                            if shared_pair is not None:
                                shared_sig, shared_entries = shared_pair
                                if shared_sig == cur_sig:
                                    hit_row = shared_entries.get(c_hash)
                                    if hit_row is not None:
                                        cached = dict(hit_row)
                                else:
                                    _SHARED_PATH_CACHE.pop(scope_key[1], None)
                        if cached is None:
                            existing = _INFLIGHT_MAP.get(sf_key)
                            if existing is not None:
                                wait_entry = existing
                            else:
                                my_entry = _InFlightEntry(threading.Event())
                                _INFLIGHT_MAP[sf_key] = my_entry

                if cached is not None:
                    self.cache.set_cached_clean(c_hash, cached)
                    noul = float(cached['noul'])
                    choice = str(cached['noise_category'])
                    is_noise = is_dual_condition_noise(noul, choice)
                    skip = self.mode == 'enforce' and is_noise
                    action_out = 'skip' if skip else ('shadow_noise' if is_noise else 'pass')
                    with self._state_lock:
                        self.stats['cache_hit'] += 1
                        if skip:
                            self.stats['skipped'] += 1
                        elif is_noise:
                            self.stats['shadow_noise'] += 1
                        else:
                            self.stats['passed'] += 1
                    verdict_out = PreGateVerdict(
                        skip=skip,
                        action=action_out,
                        is_noise=is_noise,
                        noul=noul,
                        noise_category=choice,
                        cache_hit=True,
                        reason='cache_hit',
                        content_hash=c_hash,
                    )

            if verdict_out is not None:
                self._emit_event(
                    action=action_out,
                    item=item,
                    lang=lang,
                    content_hash=c_hash,
                    cache_hit=verdict_out.cache_hit,
                    reason=verdict_out.reason,
                    noul=verdict_out.noul,
                    noise_category=verdict_out.noise_category,
                    is_noise=verdict_out.is_noise,
                    circuit_tripped=verdict_out.circuit_tripped,
                )
                return verdict_out

            if wait_entry is not None:
                wait_entry.event.wait()
                continue
            with self._state_lock:
                self.stats['gateway_calls'] += 1
            break

        assert my_entry is not None
        assert self.config is not None
        started = self._monotonic()
        decided_row: dict[str, Any] | None = None
        try:
            try:
                answers, raw_usage = self._post_fn(
                    self.config,
                    input_text=input_text,
                    questions=DECISION_QUESTIONS,
                    timeout=self.timeout,
                )
                usage = validate_decision_usage(raw_usage)
                noul, choice, is_noise = parse_decision_answers(answers)
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                elapsed_ms = int((self._monotonic() - started) * 1000)
                category, reason, http_status, error_code, immediate_trip = self._classify_post_exception(exc)
                tripped = False
                with self._state_lock:
                    if immediate_trip:
                        self.circuit_open = True
                        self.circuit_reason = reason
                        tripped = True
                    elif (category == 'http' and http_status is not None and 500 <= http_status <= 599) or category == 'transport':
                        self.consecutive_errors += 1
                        if self.consecutive_errors >= CIRCUIT_CONSECUTIVE_ERROR_THRESHOLD:
                            self.circuit_open = True
                            self.circuit_reason = 'consecutive_errors'
                            tripped = True
                    else:
                        # B5: 非目标错误（4xx != 429、redirect、protocol）重置连续失败计数。
                        self.consecutive_errors = 0
                    self.stats['fail_open'] += 1

                self._emit_event(
                    action='fail_open',
                    item=item,
                    lang=lang,
                    content_hash=c_hash,
                    cache_hit=False,
                    reason=reason,
                    http_status=http_status,
                    error_code=error_code,
                    circuit_tripped=tripped,
                    elapsed_ms=elapsed_ms,
                )
                return PreGateVerdict(
                    skip=False,
                    action='fail_open',
                    reason=reason,
                    content_hash=c_hash,
                    circuit_tripped=tripped,
                )

            elapsed_ms = int((self._monotonic() - started) * 1000)
            skip = self.mode == 'enforce' and is_noise
            action = 'skip' if skip else ('shadow_noise' if is_noise else 'pass')
            with self._state_lock:
                self.consecutive_errors = 0
                decided_row = self.cache.put(
                    c_hash,
                    noul=noul,
                    noise_category=choice,
                    is_noise=is_noise,
                    model=self.config.model,
                )
                if skip:
                    self.stats['skipped'] += 1
                elif is_noise:
                    self.stats['shadow_noise'] += 1
                else:
                    self.stats['passed'] += 1

            self._emit_event(
                action=action,
                item=item,
                lang=lang,
                content_hash=c_hash,
                cache_hit=False,
                reason='ok',
                noul=noul,
                noise_category=choice,
                is_noise=is_noise,
                usage=usage,
                elapsed_ms=elapsed_ms,
            )
            return PreGateVerdict(
                skip=skip,
                action=action,
                is_noise=is_noise,
                noul=noul,
                noise_category=choice,
                cache_hit=False,
                reason='ok',
                content_hash=c_hash,
            )
        finally:
            end_sig = _file_stat_sig(self.cache.path) if (scope_key[0] == 'path' and self.cache.path is not None) else None
            with _SINGLEFLIGHT_LOCK:
                if decided_row is not None and scope_key[0] == 'path' and end_sig != (-1, -1, -1):
                    existing_shared = _SHARED_PATH_CACHE.get(scope_key[1])
                    if existing_shared is not None and existing_shared[0] == end_sig:
                        shared_entries = existing_shared[1]
                    else:
                        shared_entries = {}
                    shared_entries[c_hash] = dict(decided_row)
                    if len(shared_entries) > MAX_CACHE_ENTRIES:
                        oldest_key = next(iter(shared_entries))
                        shared_entries.pop(oldest_key, None)
                    _SHARED_PATH_CACHE[scope_key[1]] = (end_sig, shared_entries)
                _INFLIGHT_MAP.pop(sf_key, None)
            my_entry.event.set()

    def save(self) -> None:
        self.cache.save()


def _env_fingerprint(
    env: Mapping[str, str],
    cache_path: Path | None,
) -> tuple[Any, ...]:
    raw_token = env.get(ENV_GATEWAY_TOKEN) or ''
    token_hash = hashlib.sha256(raw_token.encode('utf-8', errors='replace')).hexdigest()[:16] if raw_token else ''
    return (
        resolve_pregate_mode(env),
        env.get(ENV_GATEWAY_URL) or '',
        token_hash,
        env.get(ENV_GATEWAY_DECISION_MODEL) or '',
        str(cache_path) if cache_path is not None else '',
        (env.get(ENV_PREGATE_LOG) or '').strip(),
    )


def pregate_for_translator(
    translator: Any,
    *,
    cache_dir: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    allow_loopback: bool = False,
) -> DecisionPreGate:
    """在同一个 translator 批生命周期内复用同一 DecisionPreGate（保留熔断态、不跨批/进程污染）。"""
    environ = os.environ if env is None else env
    cache_path = resolve_pregate_cache_path(translator=translator, cache_dir=cache_dir, env=environ)
    fp = _env_fingerprint(environ, cache_path)
    owner = translator
    if isinstance(translator, (tuple, list)) and translator:
        owner = getattr(translator[0], '__self__', None)
    if owner is not None and hasattr(owner, '__dict__'):
        existing = getattr(owner, '_decision_pregate_state', None)
        if isinstance(existing, tuple) and len(existing) == 2 and existing[0] == fp:
            return existing[1]
        gate = DecisionPreGate.from_env(environ, cache_path=cache_path, allow_loopback=allow_loopback)
        with contextlib.suppress(AttributeError, TypeError):
            owner._decision_pregate_state = (fp, gate)
        return gate
    return DecisionPreGate.from_env(environ, cache_path=cache_path, allow_loopback=allow_loopback)
