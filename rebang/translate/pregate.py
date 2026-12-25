"""文章级外文入译前初筛模块（AI Gateway POST /v1/decisions, model="decision-2"）。

设计约束：
1. 仅在文章级入译入口（rebang.ingest.core.apply_translation / rebang.bloggers.common.apply_translation /
   rebang.bloggers.subscriptions.translate_preview）触发，绝不对 pending.json 碎片段落调用。
2. 零浪费跳过：跳过中文源（lang.startswith("zh")）、跳过已命中翻译缓存条目、对同文章按稳定内容哈希持久化
   去重缓存（独立 JSON 文件，严禁读写 tg.db 或任何 sqlite 数据库）。
3. 保守双条件判定：仅当 worth_translating.noul < 0.35 且 noise_category.choice != "substantive" 时判为噪音；
   其余一律放行。
4. 模式开关（REBANG_DECISION_PREGATE_MODE，默认 off）：
   - off：完全关闭，零开销、零网关请求（默认安全可一键回滚）。
   - shadow：调用初筛、持久化去重缓存并输出脱敏结构化日志，但绝不拦截入译。
   - enforce：命中双条件噪音时跳过入译队列，保留原文与原链不删条目，打标 translation_skipped_reason=noise_category。
5. 严格 Fail-Open 与进程内熔断：
   - 缺凭据、配置非法、超时（10s）、网络错误、重定向、429/GATEWAY_BUDGET_EXCEEDED、5xx、非 200 或畸形返回体
     一律 fail-open 放行入译并记录脱敏日志（不缓存失败结果）。
   - 首个 429/GATEWAY_BUDGET_EXCEEDED 或连续 3 次网络/超时/5xx 错误立即当轮进程内熔断，后续条目跳过网关直接放行。
"""
from __future__ import annotations

import fcntl
import hashlib
import http.client
import json
import logging
import math
import os
import re
import socket
import time
import urllib.error
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from rebang.ai_gateway import (
    ALLOWED_DECISION_MODELS,
    DECISION_DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_DECISION_MODEL,
    ENV_GATEWAY_DECISION_MODEL,
    GatewayConfig,
    GatewayConfigError,
    GatewayRedirectError,
    KNOWN_GATEWAY_ERROR_CODES,
    classify_gateway_http_error,
    classify_gateway_transport_error,
    post_gateway_decisions,
    redact_secrets,
    resolve_decision_gateway_config,
)

ROOT = Path(__file__).resolve().parents[2]
BEIJING = timezone(timedelta(hours=8))
_LOG = logging.getLogger(__name__)

ENV_PREGATE_MODE = 'REBANG_DECISION_PREGATE_MODE'
ENV_PREGATE_CACHE = 'REBANG_DECISION_PREGATE_CACHE'
ENV_PREGATE_LOG = 'REBANG_DECISION_PREGATE_LOG'

VALID_MODES = frozenset({'off', 'shadow', 'enforce'})
DEFAULT_MODE = 'off'
DEFAULT_PREGATE_CACHE = ROOT / 'var' / 'rebang' / 'translate' / 'decision-pregate-cache.json'
CACHE_SCHEMA = 'rebang.decision-pregate-cache/1'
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
_WS_RE = re.compile(r'\s+')
_UNSET = object()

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


def _single_line(value: Any) -> str:
    if not isinstance(value, str):
        return ''
    return _WS_RE.sub(' ', value).strip()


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
    url = _single_line(item.get('url'))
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
    """基于模板版本、条目稳定标识与初筛输入构造 32 位十六进制去重哈希。"""
    text = build_decision_input(item) if input_text is None else input_text
    item_key = _single_line(item.get('id')) or _single_line(item.get('url'))
    raw = f'{TEMPLATE_VERSION}\0{item_key}\0{text}'.encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:32]


def is_dual_condition_noise(noul: float, noise_category: str) -> bool:
    """保守双条件判定：仅 noul < 0.35 且 noise_category != 'substantive' 判为噪音。"""
    return float(noul) < NOUL_THRESHOLD and noise_category != 'substantive'


def parse_decision_answers(answers: Any) -> tuple[float, str, bool]:
    """严格校验 /v1/decisions 的 answers 字段，返回 (noul, noise_category, is_noise)。"""
    if not isinstance(answers, Mapping):
        raise ValueError('malformed_response')
    wt = answers.get('worth_translating')
    nc = answers.get('noise_category')
    if not isinstance(wt, Mapping) or not isinstance(nc, Mapping):
        raise ValueError('malformed_response')

    raw_noul = wt.get('noul')
    if isinstance(raw_noul, bool) or not isinstance(raw_noul, (int, float)):
        raise ValueError('malformed_response')
    noul = float(raw_noul)
    if not math.isfinite(noul) or not (0.0 <= noul <= 1.0):
        raise ValueError('malformed_response')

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


def _validate_cache_path(path: Path) -> Path:
    if path.suffix.lower() in _FORBIDDEN_DB_SUFFIXES or path.name == 'tg.db':
        raise ValueError('forbidden_db_cache_path')
    return path


def _valid_cache_row(row: Any) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    raw_noul = row.get('noul')
    choice = row.get('noise_category')
    model = row.get('model')
    template = row.get('template')
    if isinstance(raw_noul, bool) or not isinstance(raw_noul, (int, float)):
        return None
    noul = float(raw_noul)
    if not math.isfinite(noul) or not (0.0 <= noul <= 1.0):
        return None
    if not isinstance(choice, str) or choice not in ALLOWED_NOISE_CATEGORIES:
        return None
    if not isinstance(model, str) or model not in ALLOWED_DECISION_MODELS:
        return None
    if template != TEMPLATE_VERSION:
        return None
    evaluated_at = row.get('evaluated_at')
    if evaluated_at is not None and not isinstance(evaluated_at, str):
        evaluated_at = None
    return {
        'noul': noul,
        'noise_category': choice,
        'is_noise': is_dual_condition_noise(noul, choice),
        'model': model,
        'template': TEMPLATE_VERSION,
        'evaluated_at': evaluated_at or '',
    }


def _read_cache_entries(path: Path) -> dict[str, dict[str, Any]]:
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        _LOG.warning('decision_pregate: ignoring unreadable or malformed dedupe cache')
        return {}
    if not isinstance(doc, dict):
        return {}
    rows = doc.get('entries')
    if not isinstance(rows, dict):
        return {}
    cleaned: dict[str, dict[str, Any]] = {}
    for key, row in rows.items():
        if not isinstance(key, str) or not key:
            continue
        valid = _valid_cache_row(row)
        if valid is not None:
            cleaned[key] = valid
    return cleaned


def _write_atomic_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    try:
        os.chmod(tmp, path.stat().st_mode & 0o7777)
    except FileNotFoundError:
        pass
    os.replace(tmp, path)


class DecisionPreGateCache:
    """独立轻量 JSON 去重缓存（按稳定内容哈希持久化初筛结论，绝不写 tg.db）。"""

    def __init__(self, path: str | Path | None = DEFAULT_PREGATE_CACHE) -> None:
        self.path: Path | None = _validate_cache_path(Path(path)) if path is not None else None
        self.entries: dict[str, dict[str, Any]] = _read_cache_entries(self.path) if self.path is not None else {}
        self._dirty: set[str] = set()

    @property
    def dirty(self) -> bool:
        return bool(self._dirty)

    def get(self, content_hash: str) -> dict[str, Any] | None:
        return self.entries.get(content_hash)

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
        row = {
            'noul': round(float(noul), 6),
            'noise_category': noise_category,
            'is_noise': bool(is_noise),
            'model': model,
            'template': TEMPLATE_VERSION,
            'evaluated_at': ts,
        }
        self.entries[content_hash] = row
        self._dirty.add(content_hash)
        return row

    def save(self) -> None:
        if self.path is None or not self._dirty:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            lock_path = self.path.with_name(f'.{self.path.name}.lock')
            with open(lock_path, 'a', encoding='utf-8') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                disk = _read_cache_entries(self.path)
                for key in self._dirty:
                    if key in self.entries:
                        disk[key] = self.entries[key]
                if len(disk) > MAX_CACHE_ENTRIES:
                    ordered = sorted(
                        disk.items(),
                        key=lambda kv: (kv[1].get('evaluated_at') or '', kv[0]),
                    )
                    disk = dict(ordered[-MAX_CACHE_ENTRIES:])
                _write_atomic_json(self.path, {'schema': CACHE_SCHEMA, 'entries': disk})
                self.entries = disk
                self._dirty.clear()
        except OSError:
            _LOG.warning('decision_pregate: failed to persist dedupe cache (fail-open)')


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
    """文章级 decision-2 入译前初筛器（含去重缓存、模式开关、脱敏日志、严格 fail-open 与进程内熔断）。"""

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
    ) -> None:
        self.mode = mode if mode in VALID_MODES else DEFAULT_MODE
        self.config = config
        self.config_error = config_error
        self.cache = cache if cache is not None else DecisionPreGateCache(None)
        self.log_path = Path(log_path) if log_path is not None else None
        self.timeout = float(timeout)
        self._post_fn = post_fn or post_gateway_decisions
        self._monotonic = monotonic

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
    ) -> 'DecisionPreGate':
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
        if resolved_log is not None:
            try:
                _validate_cache_path(resolved_log)
            except ValueError:
                _LOG.warning('decision_pregate: invalid log path rejected; disabling file log')
                resolved_log = None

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

        try:
            cache_obj = DecisionPreGateCache(resolved_cache)
        except ValueError:
            _LOG.warning('decision_pregate: invalid cache path rejected; falling back to in-memory cache')
            cache_obj = DecisionPreGateCache(None)

        return cls(
            mode=effective_mode,
            config=config,
            config_error=config_error,
            cache=cache_obj,
            log_path=resolved_log,
            timeout=timeout,
            post_fn=post_fn,
        )

    def _secrets(self) -> tuple[str, ...]:
        if self.config is not None and self.config.token:
            return (self.config.token,)
        return ()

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
            'item_id': _single_line(item.get('id'))[:128],
            'source_id': _single_line(item.get('source_id'))[:64],
            'lang': lang[:24],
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
        self.events.append(event)
        line = redact_secrets(json.dumps(event, ensure_ascii=False, sort_keys=True), self._secrets())
        _LOG.info('%s', line)
        if self.log_path is not None:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.log_path, 'a', encoding='utf-8') as fh:
                    fh.write(line + '\n')
            except OSError:
                _LOG.warning('decision_pregate: failed to append structured log (fail-open)')

    def _trip_circuit(self, reason: str) -> None:
        self.circuit_open = True
        self.circuit_reason = reason

    def evaluate(self, item: Mapping[str, Any]) -> PreGateVerdict:
        """评估单篇文章是否应跳过入译队列。任何异常或不可用均严格 fail-open。"""
        if not self.enabled:
            return PreGateVerdict(skip=False, action='disabled', reason='mode_off')

        lang = _single_line(item.get('lang')) or 'und'
        if lang.lower().startswith('zh'):
            return PreGateVerdict(skip=False, action='skip_zh', reason='zh_source')

        self.stats['evaluated'] += 1
        input_text = build_decision_input(item)
        c_hash = content_hash_for(item, input_text)

        cached = self.cache.get(c_hash)
        if cached is not None:
            self.stats['cache_hit'] += 1
            noul = float(cached['noul'])
            choice = str(cached['noise_category'])
            is_noise = is_dual_condition_noise(noul, choice)
            skip = self.mode == 'enforce' and is_noise
            action = 'skip' if skip else ('shadow_noise' if is_noise else 'pass')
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
                cache_hit=True,
                reason='cache_hit',
                noul=noul,
                noise_category=choice,
                is_noise=is_noise,
            )
            return PreGateVerdict(
                skip=skip,
                action=action,
                is_noise=is_noise,
                noul=noul,
                noise_category=choice,
                cache_hit=True,
                reason='cache_hit',
                content_hash=c_hash,
            )

        if self.circuit_open:
            self.stats['circuit_open'] += 1
            self.stats['fail_open'] += 1
            reason = self.circuit_reason or 'circuit_open'
            self._emit_event(
                action='circuit_open',
                item=item,
                lang=lang,
                content_hash=c_hash,
                cache_hit=False,
                reason=reason,
                circuit_tripped=True,
            )
            return PreGateVerdict(
                skip=False,
                action='circuit_open',
                reason=reason,
                content_hash=c_hash,
                circuit_tripped=True,
            )

        if self.config is None:
            reason = self.config_error or 'missing_credentials'
            self._trip_circuit(reason)
            self.stats['fail_open'] += 1
            self._emit_event(
                action='fail_open',
                item=item,
                lang=lang,
                content_hash=c_hash,
                cache_hit=False,
                reason=reason,
                circuit_tripped=True,
            )
            return PreGateVerdict(
                skip=False,
                action='fail_open',
                reason=reason,
                content_hash=c_hash,
                circuit_tripped=True,
            )

        started = self._monotonic()
        self.stats['gateway_calls'] += 1
        try:
            answers, usage = self._post_fn(
                self.config,
                input_text=input_text,
                questions=DECISION_QUESTIONS,
                timeout=self.timeout,
            )
        except urllib.error.HTTPError as exc:
            elapsed_ms = int((self._monotonic() - started) * 1000)
            fb = classify_gateway_http_error(exc)
            tripped = False
            if fb.http_status == 429 or fb.error_code == 'GATEWAY_BUDGET_EXCEEDED':
                self._trip_circuit(fb.reason)
                tripped = True
            elif fb.http_status is not None and 500 <= fb.http_status <= 599:
                self.consecutive_errors += 1
                if self.consecutive_errors >= CIRCUIT_CONSECUTIVE_ERROR_THRESHOLD:
                    self._trip_circuit('consecutive_errors')
                    tripped = True
            self.stats['fail_open'] += 1
            self._emit_event(
                action='fail_open',
                item=item,
                lang=lang,
                content_hash=c_hash,
                cache_hit=False,
                reason=fb.reason,
                http_status=fb.http_status,
                error_code=fb.error_code,
                circuit_tripped=tripped,
                elapsed_ms=elapsed_ms,
            )
            return PreGateVerdict(
                skip=False,
                action='fail_open',
                reason=fb.reason,
                content_hash=c_hash,
                circuit_tripped=tripped,
            )
        except GatewayRedirectError:
            elapsed_ms = int((self._monotonic() - started) * 1000)
            self.consecutive_errors += 1
            tripped = False
            if self.consecutive_errors >= CIRCUIT_CONSECUTIVE_ERROR_THRESHOLD:
                self._trip_circuit('consecutive_errors')
                tripped = True
            self.stats['fail_open'] += 1
            self._emit_event(
                action='fail_open',
                item=item,
                lang=lang,
                content_hash=c_hash,
                cache_hit=False,
                reason='redirect_forbidden',
                circuit_tripped=tripped,
                elapsed_ms=elapsed_ms,
            )
            return PreGateVerdict(
                skip=False,
                action='fail_open',
                reason='redirect_forbidden',
                content_hash=c_hash,
                circuit_tripped=tripped,
            )
        except (TimeoutError, socket.timeout, urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            elapsed_ms = int((self._monotonic() - started) * 1000)
            fb = classify_gateway_transport_error(exc)
            self.consecutive_errors += 1
            tripped = False
            if self.consecutive_errors >= CIRCUIT_CONSECUTIVE_ERROR_THRESHOLD:
                self._trip_circuit('consecutive_errors')
                tripped = True
            self.stats['fail_open'] += 1
            self._emit_event(
                action='fail_open',
                item=item,
                lang=lang,
                content_hash=c_hash,
                cache_hit=False,
                reason=fb.reason,
                circuit_tripped=tripped,
                elapsed_ms=elapsed_ms,
            )
            return PreGateVerdict(
                skip=False,
                action='fail_open',
                reason=fb.reason,
                content_hash=c_hash,
                circuit_tripped=tripped,
            )
        except GatewayConfigError as exc:
            elapsed_ms = int((self._monotonic() - started) * 1000)
            self._trip_circuit(exc.code)
            self.stats['fail_open'] += 1
            self._emit_event(
                action='fail_open',
                item=item,
                lang=lang,
                content_hash=c_hash,
                cache_hit=False,
                reason=exc.code,
                circuit_tripped=True,
                elapsed_ms=elapsed_ms,
            )
            return PreGateVerdict(
                skip=False,
                action='fail_open',
                reason=exc.code,
                content_hash=c_hash,
                circuit_tripped=True,
            )
        except (ValueError, TypeError, RecursionError) as exc:
            elapsed_ms = int((self._monotonic() - started) * 1000)
            reason = 'response_too_large' if 'response_too_large' in str(exc) else 'malformed_response'
            self.stats['fail_open'] += 1
            self._emit_event(
                action='fail_open',
                item=item,
                lang=lang,
                content_hash=c_hash,
                cache_hit=False,
                reason=reason,
                elapsed_ms=elapsed_ms,
            )
            return PreGateVerdict(
                skip=False,
                action='fail_open',
                reason=reason,
                content_hash=c_hash,
            )

        elapsed_ms = int((self._monotonic() - started) * 1000)
        try:
            noul, choice, is_noise = parse_decision_answers(answers)
        except ValueError:
            self.stats['fail_open'] += 1
            self._emit_event(
                action='fail_open',
                item=item,
                lang=lang,
                content_hash=c_hash,
                cache_hit=False,
                reason='malformed_response',
                usage=usage,
                elapsed_ms=elapsed_ms,
            )
            return PreGateVerdict(
                skip=False,
                action='fail_open',
                reason='malformed_response',
                content_hash=c_hash,
            )

        self.consecutive_errors = 0
        self.cache.put(
            c_hash,
            noul=noul,
            noise_category=choice,
            is_noise=is_noise,
            model=self.config.model,
        )
        skip = self.mode == 'enforce' and is_noise
        action = 'skip' if skip else ('shadow_noise' if is_noise else 'pass')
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

    def save(self) -> None:
        self.cache.save()
