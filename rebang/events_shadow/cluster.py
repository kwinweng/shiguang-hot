"""L4-Shadow 纯离线事件归并影子管线（仅标准库 + 复用仓内 ai_gateway / events 基线）。

安全与成本红线：
1. 输入零私密泄漏：site_data_dir 必须 resolve() 严格等于 <root>/site-v11/data（白名单锁死），
   仅读 channel/*/page-*.json 与 blogger/*/all/page-*.json 近 24h 条目，绝不读 var/rebang/in 或 tg.db。
2. 输出目录隔离：output_dir 必须 resolve() 严格落于 <root>/var/rebang/events-shadow 之下，
   严禁等于或落入 <root>/site-v11/data（包括 .shadow.lock 与 runs.jsonl），越界在任何写入前直接拒发。
3. 硬时间窗：仅北京时间每小时 :40–:55 允许发网关请求，窗外记录 skipped 并退出 0。
4. 降级预检熔断：发请求前只读 <root>/var/rebang/logs/brief.jsonl（缺失即 fail-closed）与默认翻译日志
   （deepseek-usage.jsonl / translate-usage.jsonl / var/rebang/logs/translate.log / ../log/translate.log，
   始终生效不可覆盖），近期存在网关降级/429/预算熔断即跳过并退出 0。
5. 网关复用与零 DeepSeek：直接复用 rebang/ai_gateway.py（锁定 https://ai-gw.kwinweng.com/v1/chat/completions、
   flash-lite、无代理、禁重定向、0 重试、响应 <=2MB、禁发 thinking、脱敏日志），显式禁用 DeepSeek 降级。
6. 账本硬顶：维护 <output_dir>/ledger.json，强制 window_days >= 3，3 天硬顶 max_runs <= 4、
   max_tokens <= 180000、单次上限 <= 42000 tokens，超限或账本损坏一律 fail-closed 拒发并退出 0。
7. 回滚策略：停跑留档，不删除历史产出文件。
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import tempfile
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rebang.ai_gateway import (
    DEFAULT_TRANSLATE_MODEL,
    GatewayConfig,
    GatewayConfigError,
    GatewayRedirectError,
    KNOWN_GATEWAY_ERROR_CODES,
    MAX_RESPONSE_BYTES,
    classify_gateway_http_error,
    classify_gateway_transport_error,
    opener_for_gateway,
    redact_secrets,
    resolve_gateway_config,
    sanitize_finish_reason,
    sanitize_usage,
    strip_deepseek_only_fields,
)
from rebang.contract import schema
from rebang.site.dedup import norm_title
from rebang.site.events import conflicts_with_report, event_key

ROOT = Path(__file__).resolve().parents[2]
BEIJING = timezone(timedelta(hours=8))

SHADOW_SCHEMA = 'rebang.events-shadow/1'
LEDGER_SCHEMA = 'rebang.events-shadow-ledger/1'
DEFAULT_SITE_DATA_DIR = ROOT / 'site-v11' / 'data'
DEFAULT_OUTPUT_DIR = ROOT / 'var' / 'rebang' / 'events-shadow'
DEFAULT_BRIEF_LOG_PATH = ROOT / 'var' / 'rebang' / 'logs' / 'brief.jsonl'

ENV_GATEWAY_SHADOW_MODEL = 'REBANG_AI_GATEWAY_SHADOW_MODEL'
SHADOW_MODEL = DEFAULT_TRANSLATE_MODEL  # 强制锁定 flash-lite
ALLOW_DEEPSEEK_FALLBACK = False

WINDOW_START_MINUTE = 40
WINDOW_END_MINUTE = 55
ITEM_LOOKBACK_HOURS = 24
PREFLIGHT_LOOKBACK_HOURS = 24

MIN_WINDOW_DAYS = 3
DEFAULT_WINDOW_DAYS = 3
DEFAULT_MAX_RUNS = 4
DEFAULT_MAX_TOKENS = 180_000
DEFAULT_MAX_TOKENS_PER_RUN = 42_000
DEFAULT_MAX_COMPLETION_TOKENS = 4096
DEFAULT_TIMEOUT = 45
MIN_TIMEOUT = 5
MAX_TIMEOUT = 120
MAX_MODEL_ITEMS = 120
MAX_SUMMARY_CHARS = 140
MAX_LOG_TAIL_BYTES = 64 * 1024
MAX_LOG_TAIL_LINES = 400

ROLES: tuple[str, ...] = ('official', 'media', 'blogger')
EXTRA_OFFICIAL_SOURCE_IDS = frozenset({
    'apple-newsroom',
    'github-blog',
    'meituan-tech',
    'cloudflare-ai',
    'nasa-earth',
    'mcp-blog',
})

_PAGE_NUM_RE = re.compile(r'^page-(\d+)\.json$')
_DEGRADED_TEXT_RE = re.compile(
    r'\bgateway_fallback\b|GATEWAY_BUDGET_EXCEEDED|RATE_LIMIT_EXCEEDED|'
    r'(?:http[_ :]*|status[=: ]*)429|\b429\s+too\s+many|deepseek-fallback|circuit_tripped',
    re.IGNORECASE,
)
_DEGRADED_REASON_RE = re.compile(
    r'429|budget|rate_limit|fallback|circuit|gateway|timeout|http_5\d\d|http 5\d\d',
    re.IGNORECASE,
)
_DEGRADED_ERROR_CODES = frozenset({
    'GATEWAY_BUDGET_EXCEEDED',
    'RATE_LIMIT_EXCEEDED',
    'UPSTREAM_UNAVAILABLE',
    'UPSTREAM_TIMEOUT',
    'BAD_GATEWAY',
    'SERVICE_UNAVAILABLE',
})
_JSON_FENCE_RE = re.compile(r'```(?:json)?\s*(\{.*\})\s*```', re.DOTALL | re.IGNORECASE)
_PRIVATE_DB_SUFFIXES = frozenset({'.db', '.sqlite', '.sqlite3'})

SYSTEM_PROMPT = (
    '你是拾光资讯离线影子实验的事件归并助手。用户会提供过去 24 小时已公开中文条目中、'
    '尚未被规则基线覆盖的条目列表（每条含 item_id、role、source、title、summary）。\n'
    '请将明确指向同一具体新闻事件或同一产品发布/政策动作的条目归并为事件，并给出简明中文标题与一句摘要。\n'
    '硬性约束：\n'
    '1. 只能输出严格合法 JSON 对象，不要输出任何额外说明或 Markdown。\n'
    '2. 每条 item_id 必须原样来自输入列表，严禁编造、改写或重复使用任何 item_id。\n'
    '3. 宁缺毋滥：无明确同事件关联的单条不要硬凑，直接不放入 events；不要按泛主题（如“AI动态”“宏观经济”）拼凑无关新闻。\n'
    '4. 仅使用输入提供的事实，不补充外部猜测。\n'
    '5. 输出格式：\n'
    '{"events":[{"title":"简明中文事件标题","summary":"一句中文摘要","item_ids":["id1","id2"]}]}'
)


class _ShadowInputError(ValueError):
    """输入/输出路径违反安全边界。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _LedgerCorruptedError(ValueError):
    """账本文件损坏或非法，必须 fail-closed 拒发请求。"""


class _ShadowGatewayError(RuntimeError):
    """网关调用受控失败（仅含脱敏常量错误码与可选状态码，不含密钥/URL/原文）。"""

    def __init__(
        self,
        reason: str,
        *,
        http_status: int | None = None,
        error_code: str | None = None,
        usage: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.http_status = http_status
        self.error_code = (
            error_code
            if isinstance(error_code, str) and error_code in KNOWN_GATEWAY_ERROR_CODES
            else None
        )
        self.usage = sanitize_usage(usage) if usage else {}


def _is_int(value: Any) -> bool:
    return type(value) is int


def _parse_iso_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        moment = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _normalize_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc).astimezone(BEIJING)
    if now.tzinfo is None:
        raise ValueError('now must be timezone-aware')
    return now.astimezone(BEIJING)


def _clean_text(value: Any, *, max_chars: int | None = None) -> str:
    if not isinstance(value, str):
        return ''
    cleaned = ' '.join(value.split())
    if max_chars is not None and len(cleaned) > max_chars:
        return cleaned[: max(1, max_chars - 1)].rstrip() + '…'
    return cleaned


def is_within_safe_window(now: datetime) -> bool:
    """仅北京时间每小时 :40–:55 允许发起影子网关请求。"""
    now_bj = _normalize_now(now)
    return WINDOW_START_MINUTE <= now_bj.minute <= WINDOW_END_MINUTE


def _official_source_ids() -> frozenset[str]:
    official = set(EXTRA_OFFICIAL_SOURCE_IDS)
    try:
        channels_cfg = schema.load_channels()
    except Exception:  # noqa: BLE001
        return frozenset(official)
    for channel in channels_cfg.get('channels') or ():
        for src in channel.get('sources') or ():
            if src.get('source_group') in ('official-blog', 'cookbook'):
                sid = src.get('id')
                if isinstance(sid, str) and sid:
                    official.add(sid)
    return frozenset(official)


def classify_item_role(
    item: Mapping[str, Any],
    *,
    official_sources: frozenset[str] | None = None,
) -> str:
    """将公开条目归类为 official / media / blogger。"""
    if item.get('kind') == 'post' or isinstance(item.get('blogger'), Mapping):
        return 'blogger'
    official_set = _official_source_ids() if official_sources is None else official_sources
    source_id = str(item.get('source_id') or '').strip()
    if source_id and source_id in official_set:
        return 'official'
    return 'media'


def _has_symlink_component(path: Path, *, stop_at: Path) -> bool:
    """检查从 path 上溯至 stop_at（不含 stop_at）的任一已存在目录/文件段是否为符号链接。"""
    cur = path
    visited = 0
    while visited < 64:
        visited += 1
        if cur.is_symlink():
            return True
        if cur == stop_at or cur.parent == cur:
            break
        cur = cur.parent
    return False


def _validate_output_dir(output_dir: Path | str, *, root: Path) -> Path:
    """输出目录强白名单：必须严格落于 <root>/var/rebang/events-shadow 之下，绝不等于或落入 site-v11/data。"""
    resolved_root = root.resolve()
    canonical_site_data = (resolved_root / 'site-v11' / 'data').resolve()
    canonical_output_root = (resolved_root / 'var' / 'rebang' / 'events-shadow').resolve()

    raw = Path(output_dir)
    if not raw.is_absolute():
        raw = resolved_root / raw
    if _has_symlink_component(raw, stop_at=resolved_root):
        raise _ShadowInputError('output_dir_symlink_forbidden')
    for fixed_part in (
        resolved_root / 'var',
        resolved_root / 'var' / 'rebang',
        resolved_root / 'var' / 'rebang' / 'events-shadow',
    ):
        if fixed_part.is_symlink():
            raise _ShadowInputError('output_dir_symlink_forbidden')

    resolved_out = raw.resolve()
    if resolved_out == canonical_site_data or resolved_out.is_relative_to(canonical_site_data):
        raise _ShadowInputError('output_dir_site_data_forbidden')
    if not resolved_out.is_relative_to(canonical_output_root):
        raise _ShadowInputError('output_dir_outside_allowed_root')
    return resolved_out


def _validate_site_data_dir(site_data_dir: Path | str, *, root: Path | None = None) -> Path:
    """输入目录强白名单：传入 root 时必须 resolve() 严格等于 <root>/site-v11/data。"""
    raw = Path(site_data_dir)
    if raw.is_symlink():
        raise _ShadowInputError('site_data_symlink_forbidden')
    if root is not None:
        resolved_root = root.resolve()
        if not raw.is_absolute():
            raw = resolved_root / raw
        if _has_symlink_component(raw, stop_at=resolved_root):
            raise _ShadowInputError('site_data_symlink_forbidden')
        for fixed_part in (resolved_root / 'site-v11', resolved_root / 'site-v11' / 'data'):
            if fixed_part.is_symlink():
                raise _ShadowInputError('site_data_symlink_forbidden')
        canonical_site_data = (resolved_root / 'site-v11' / 'data').resolve()
        resolved = raw.resolve()
        if resolved != canonical_site_data:
            raise _ShadowInputError('site_data_dir_not_canonical')
        if not resolved.is_dir():
            raise _ShadowInputError('site_data_dir_missing')
        return resolved

    # 独立调用 load_public_24h_items() 未传 root 时仍保留基础安全检查
    if raw.name == 'tg.db' or raw.suffix.lower() in _PRIVATE_DB_SUFFIXES:
        raise _ShadowInputError('private_db_input_forbidden')
    resolved = raw.resolve()
    parts_lower = tuple(part.lower() for part in resolved.parts)
    if resolved.name.lower() == 'tg.db' or resolved.suffix.lower() in _PRIVATE_DB_SUFFIXES:
        raise _ShadowInputError('private_db_input_forbidden')
    for idx in range(len(parts_lower) - 2):
        if parts_lower[idx : idx + 3] == ('var', 'rebang', 'in'):
            raise _ShadowInputError('private_in_dir_forbidden')
    if not resolved.is_dir():
        raise _ShadowInputError('site_data_dir_missing')
    return resolved


def _is_safe_child_file(path: Path, *, root: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        resolved = path.resolve()
        return resolved.is_relative_to(root)
    except OSError:
        return False


def _is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _page_sort_key(path: Path, root: Path) -> tuple[str, int, str]:
    rel_parent = path.parent.relative_to(root).as_posix()
    match = _PAGE_NUM_RE.match(path.name)
    page_num = int(match.group(1)) if match else 10**9
    return (rel_parent, page_num, path.name)


def _item_effective_time(item: Mapping[str, Any]) -> datetime | None:
    if item.get('published_at_verified') is False:
        return _parse_iso_time(item.get('fetched_at'))
    return _parse_iso_time(item.get('published_at'))


def _extract_public_record(
    raw: Mapping[str, Any],
    *,
    kind_hint: str,
    channel_hint: str | None,
    platform_hint: str | None,
    official_sources: frozenset[str],
    effective_time: datetime,
) -> dict[str, Any] | None:
    item_id = _clean_text(raw.get('id'))
    if not item_id:
        return None
    kind = 'post' if (kind_hint == 'post' or raw.get('kind') == 'post') else 'news'
    blogger = raw.get('blogger') if isinstance(raw.get('blogger'), Mapping) else {}
    raw_title = _clean_text(raw.get('title'))
    raw_summary = _clean_text(raw.get('summary'), max_chars=MAX_SUMMARY_CHARS)
    title = raw_title or _clean_text(raw.get('summary'), max_chars=96)
    if not title:
        return None

    source_id = _clean_text(raw.get('source_id'))
    source_name = _clean_text(raw.get('source_name')) or source_id
    if kind == 'post':
        platform = _clean_text(blogger.get('platform')) or (platform_hint or '')
        author = (
            _clean_text(blogger.get('display_name'))
            or _clean_text(blogger.get('handle'))
            or source_name
            or source_id
        )
        channel = None
    else:
        platform = None
        author = source_name or source_id
        channel = _clean_text(raw.get('channel')) or (channel_hint or '')

    role = classify_item_role(
        {'kind': kind, 'source_id': source_id, 'blogger': blogger if kind == 'post' else None},
        official_sources=official_sources,
    )
    return {
        'item_id': item_id,
        'kind': kind,
        'role': role,
        'channel': channel,
        'platform': platform,
        'source_id': source_id,
        'source_name': source_name or author,
        'author': author,
        'title': title,
        'summary': raw_summary,
        'published_at': effective_time.astimezone(BEIJING).isoformat(timespec='seconds'),
        'url': _clean_text(raw.get('url')),
    }


def load_public_24h_items(
    site_data_dir: Path | str,
    *,
    now: datetime,
    lookback_hours: int = ITEM_LOOKBACK_HOURS,
    root: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """只读已发布公开中文目录 site-v11/data/ 近 24h 条目，绝不触碰 var/rebang/in 或 tg.db。"""
    validated_root = _validate_site_data_dir(site_data_dir, root=root)
    now_utc = _normalize_now(now).astimezone(timezone.utc)
    floor_utc = now_utc - timedelta(hours=lookback_hours)
    official_sources = _official_source_ids()

    channel_files = sorted(
        (p for p in validated_root.glob('channel/*/page-*.json') if _is_safe_child_file(p, root=validated_root)),
        key=lambda p: _page_sort_key(p, validated_root),
    )
    blogger_files = sorted(
        (p for p in validated_root.glob('blogger/*/all/page-*.json') if _is_safe_child_file(p, root=validated_root)),
        key=lambda p: _page_sort_key(p, validated_root),
    )

    seen_ids: set[str] = set()
    records: list[dict[str, Any]] = []
    channel_count = 0
    blogger_count = 0
    skipped_old = 0
    files_read = 0

    def _consume(files: Sequence[Path], *, kind_hint: str) -> None:
        nonlocal channel_count, blogger_count, skipped_old, files_read
        for path in files:
            try:
                payload = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            raw_items = payload.get('items')
            if not isinstance(raw_items, list):
                continue
            files_read += 1
            channel_hint = path.parent.name if kind_hint == 'news' else None
            platform_hint = path.parent.parent.name if kind_hint == 'post' else None
            for raw in raw_items:
                if not isinstance(raw, Mapping):
                    continue
                eff_dt = _item_effective_time(raw)
                if eff_dt is None:
                    skipped_old += 1
                    continue
                eff_utc = eff_dt.astimezone(timezone.utc)
                if not (floor_utc <= eff_utc <= now_utc):
                    skipped_old += 1
                    continue
                rec = _extract_public_record(
                    raw,
                    kind_hint=kind_hint,
                    channel_hint=channel_hint,
                    platform_hint=platform_hint,
                    official_sources=official_sources,
                    effective_time=eff_utc,
                )
                if rec is None or rec['item_id'] in seen_ids:
                    continue
                seen_ids.add(rec['item_id'])
                records.append(rec)
                if rec['kind'] == 'news':
                    channel_count += 1
                else:
                    blogger_count += 1

    _consume(channel_files, kind_hint='news')
    _consume(blogger_files, kind_hint='post')

    records.sort(key=lambda r: (r['published_at'], r['item_id']), reverse=True)
    stats = {
        'files_read': files_read,
        'channel_items_24h': channel_count,
        'blogger_items_24h': blogger_count,
        'total_items_24h': len(records),
        'skipped_outside_24h': skipped_old,
    }
    return records, stats


def _role_summary(items: Sequence[Mapping[str, Any]]) -> tuple[list[str], dict[str, int]]:
    counts = {role: 0 for role in ROLES}
    for item in items:
        role = item.get('role')
        if role in counts:
            counts[role] += 1
    present = [role for role in ROLES if counts[role] > 0]
    return present, counts


def _public_item_ref(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        'item_id': item['item_id'],
        'role': item['role'],
        'source_name': item['source_name'],
        'author': item['author'],
        'platform': item['platform'],
        'channel': item['channel'],
        'title': item['title'],
        'published_at': item['published_at'],
        'url': item['url'],
    }


def _serialize_rule_key(key: tuple[Any, ...]) -> list[str]:
    return [str(part) for part in key]


def run_rule_baseline(
    items: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """复用 rebang/site/events.py 作规则基线对照组，仅将规则未覆盖部分留给模型。"""
    grouped: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    uncovered: list[dict[str, Any]] = []

    for item in items:
        rec = dict(item)
        headline = norm_title(rec.get('title') or '')
        key = event_key(headline) if headline else None
        if key is not None and not conflicts_with_report(key, rec.get('summary') or ''):
            grouped[key].append(rec)
        else:
            uncovered.append(rec)

    ordered_groups = sorted(
        grouped.items(),
        key=lambda kv: (-len(kv[1]), kv[1][0]['item_id']),
    )
    baseline_events: list[dict[str, Any]] = []
    for idx, (key, members) in enumerate(ordered_groups, 1):
        ordered_members = sorted(members, key=lambda r: (r['published_at'], r['item_id']), reverse=True)
        roles, role_counts = _role_summary(ordered_members)
        primary = ordered_members[0]
        baseline_events.append({
            'event_id': f'rule-{idx:03d}',
            'origin': 'rule_baseline',
            'rule_key': _serialize_rule_key(key),
            'title': primary['title'],
            'summary': primary['summary'] or primary['title'],
            'multi_item': len(ordered_members) >= 2,
            'roles': roles,
            'role_counts': role_counts,
            'item_ids': [m['item_id'] for m in ordered_members],
            'items': [_public_item_ref(m) for m in ordered_members],
        })
    return baseline_events, uncovered


def _read_log_tail_lines(path: Path) -> tuple[bool, list[str]]:
    if not _is_regular_file(path):
        return False, []
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return False, []
        size = info.st_size
        with path.open('rb') as handle:
            if size > MAX_LOG_TAIL_BYTES:
                handle.seek(size - MAX_LOG_TAIL_BYTES)
                raw = handle.read(MAX_LOG_TAIL_BYTES)
                newline_idx = raw.find(b'\n')
                if newline_idx != -1:
                    raw = raw[newline_idx + 1 :]
            else:
                raw = handle.read()
    except OSError:
        return False, []
    lines = raw.decode('utf-8', errors='replace').splitlines()
    return True, lines[-MAX_LOG_TAIL_LINES:]


def _extract_json_object_from_line(line: str) -> dict[str, Any] | None:
    """兼容纯 JSONL 行与带时间戳前缀的 JSON 日志行（与 rebang/site/health.py 口径一致）。"""
    if not line.endswith('}'):
        return None
    if line.startswith('{'):
        candidate = line
    else:
        brace = line.find('{')
        if brace <= 0:
            return None
        candidate = line[brace:]
    try:
        parsed = json.loads(candidate)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_record_timestamp(obj: Mapping[str, Any]) -> datetime | None:
    for key in ('at', 'timestamp', 'ts', 'generated_at'):
        dt = _parse_iso_time(obj.get(key))
        if dt is not None:
            return dt
    return None


def _detect_json_degradation(obj: Mapping[str, Any]) -> str | None:
    if obj.get('event') == 'gateway_fallback':
        return 'gateway_fallback_event'
    gw_fb = obj.get('gateway_fallback')
    if isinstance(gw_fb, Mapping) and gw_fb:
        return 'gateway_fallback_record'
    if obj.get('circuit_tripped') is True:
        return 'circuit_tripped'
    http_status = obj.get('http_status')
    if http_status == 429:
        return 'http_429'
    error_code = obj.get('error_code')
    if isinstance(error_code, str) and error_code in _DEGRADED_ERROR_CODES:
        return f'error_code:{error_code}'
    gw_fallbacks = obj.get('gateway_fallbacks')
    if _is_int(gw_fallbacks) and gw_fallbacks > 0:
        return 'translate_gateway_fallback'
    fb_reasons = obj.get('gateway_fallback_reasons')
    if isinstance(fb_reasons, Mapping) and len(fb_reasons) > 0:
        return 'translate_gateway_fallback'
    provider = str(obj.get('provider') or '')
    if 'deepseek-fallback' in provider:
        return 'deepseek_fallback_provider'
    if obj.get('status') == 'degraded':
        reason = str(obj.get('reason') or '')
        if _DEGRADED_REASON_RE.search(reason):
            return 'brief_degraded'
    errors = obj.get('errors')
    if isinstance(errors, Mapping):
        for err_key in errors:
            if _DEGRADED_REASON_RE.search(str(err_key)):
                return 'translate_errors_degraded'
    return None


def _default_translate_log_targets(
    *,
    root: Path | None,
    brief_log_path: Path,
    env: Mapping[str, str] | None,
) -> list[tuple[str, Path]]:
    """构造始终生效的默认翻译日志目标（覆盖 Mini 生产全部真实路径，不可被覆盖关闭）。"""
    logs_dir = brief_log_path.parent
    targets: list[tuple[str, Path]] = [
        ('deepseek_usage_log', logs_dir / 'deepseek-usage.jsonl'),
        ('translate_usage_log', logs_dir / 'translate-usage.jsonl'),
        ('translate_log', logs_dir / 'translate.log'),
    ]
    if root is not None:
        resolved_root = root.resolve()
        targets.append(('mini_sibling_translate_log', resolved_root.parent / 'log' / 'translate.log'))
    environ = os.environ if env is None else env
    env_log = (environ.get('REBANG_TRANSLATE_LOG') or '').strip()
    if env_log:
        targets.append(('env_translate_log', Path(env_log)))
    return targets


def check_preflight_logs(
    *,
    brief_log_path: Path | str | None = DEFAULT_BRIEF_LOG_PATH,
    translate_log_paths: Sequence[Path | str] | None = None,
    now: datetime,
    lookback_hours: int = PREFLIGHT_LOOKBACK_HOURS,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """发请求前只读核查 brief.jsonl（缺失即 fail-closed）与默认翻译日志（始终生效不可覆盖）。"""
    now_utc = _normalize_now(now).astimezone(timezone.utc)
    cutoff_utc = now_utc - timedelta(hours=lookback_hours)

    if brief_log_path is None:
        return {
            'ok': False,
            'reason': 'preflight_brief_log_missing',
            'checked_sources': [],
            'signals': [{'source': 'brief_log', 'signal': 'missing'}],
        }
    brief_path = Path(brief_log_path)
    brief_readable, brief_lines = _read_log_tail_lines(brief_path)
    if not brief_readable:
        return {
            'ok': False,
            'reason': 'preflight_brief_log_missing',
            'checked_sources': [],
            'signals': [{'source': 'brief_log', 'signal': 'missing_or_unreadable'}],
        }

    # 默认翻译日志始终检查；外部追加的 translate_log_paths 仅作增量补充，永不覆盖默认集合
    raw_targets: list[tuple[str, Path]] = [('brief_log', brief_path)]
    raw_targets.extend(_default_translate_log_targets(root=root, brief_log_path=brief_path, env=env))
    if translate_log_paths is not None:
        for idx, extra_path in enumerate(translate_log_paths, 1):
            raw_targets.append((f'extra_translate_log_{idx}', Path(extra_path)))

    seen_paths: set[Path] = set()
    targets: list[tuple[str, Path]] = []
    for label, path in raw_targets:
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen_paths:
            continue
        seen_paths.add(key)
        targets.append((label, path))

    signals: list[dict[str, str]] = []
    checked_sources: list[str] = []

    for label, path in targets:
        if label == 'brief_log':
            readable, lines = brief_readable, brief_lines
        else:
            readable, lines = _read_log_tail_lines(path)
        if not readable:
            continue
        checked_sources.append(label)
        for raw_line in lines:
            line = raw_line.strip()
            if not line:
                continue
            parsed = _extract_json_object_from_line(line)
            if parsed is not None:
                rec_dt = _extract_record_timestamp(parsed)
                if rec_dt is not None and rec_dt.astimezone(timezone.utc) < cutoff_utc:
                    continue
                sig = _detect_json_degradation(parsed)
                if sig is not None:
                    signals.append({'source': label, 'signal': sig})
            else:
                if _DEGRADED_TEXT_RE.search(line):
                    signals.append({'source': label, 'signal': 'log_text_degradation'})

    if signals:
        return {
            'ok': False,
            'reason': 'preflight_gateway_degraded',
            'checked_sources': checked_sources,
            'signals': signals[:10],
        }
    return {
        'ok': True,
        'reason': None,
        'checked_sources': checked_sources,
        'signals': [],
    }


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _write_json_atomic(path: Path, data: Any) -> None:
    _write_text_atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def _append_run_log(output_dir: Path, record: Mapping[str, Any]) -> None:
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        log_path = output_dir / 'runs.jsonl'
        if log_path.is_symlink():
            return
        with log_path.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(dict(record), ensure_ascii=False) + '\n')
    except OSError:
        pass


def _load_ledger(ledger_path: Path) -> dict[str, Any]:
    if not os.path.lexists(ledger_path):
        return {'schema': LEDGER_SCHEMA, 'entries': []}
    if ledger_path.is_symlink() or not ledger_path.is_file():
        raise _LedgerCorruptedError('ledger_not_regular_file')
    try:
        raw = json.loads(ledger_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        raise _LedgerCorruptedError('ledger_invalid_json') from None
    if not isinstance(raw, dict) or raw.get('schema') != LEDGER_SCHEMA:
        raise _LedgerCorruptedError('ledger_invalid_schema')
    entries = raw.get('entries')
    if not isinstance(entries, list):
        raise _LedgerCorruptedError('ledger_invalid_entries')
    for entry in entries:
        if not isinstance(entry, dict):
            raise _LedgerCorruptedError('ledger_invalid_entry')
        if _parse_iso_time(entry.get('at')) is None:
            raise _LedgerCorruptedError('ledger_invalid_entry_time')
        tokens = entry.get('total_tokens')
        if not _is_int(tokens) or tokens < 0:
            raise _LedgerCorruptedError('ledger_invalid_entry_tokens')
        if not isinstance(entry.get('counted', True), bool):
            raise _LedgerCorruptedError('ledger_invalid_entry_counted')
    return raw


def _summarize_ledger(
    ledger: Mapping[str, Any],
    *,
    now: datetime,
    window_days: int,
    max_runs: int,
    max_tokens: int,
    max_tokens_per_run: int,
) -> dict[str, Any]:
    now_utc = _normalize_now(now).astimezone(timezone.utc)
    cutoff_utc = now_utc - timedelta(days=window_days)
    active_runs = 0
    active_tokens = 0
    for entry in ledger.get('entries') or ():
        if not entry.get('counted', True):
            continue
        dt = _parse_iso_time(entry.get('at'))
        if dt is None:
            continue
        if dt.astimezone(timezone.utc) >= cutoff_utc:
            active_runs += 1
            active_tokens += int(entry.get('total_tokens', 0))
    return {
        'window_days': window_days,
        'max_runs': max_runs,
        'max_tokens': max_tokens,
        'max_tokens_per_run': max_tokens_per_run,
        'active_runs': active_runs,
        'active_tokens': active_tokens,
        'remaining_runs': max(0, max_runs - active_runs),
        'remaining_tokens': max(0, max_tokens - active_tokens),
    }


def _estimate_tokens(text: str) -> int:
    """保守估算中英混合文本 token 数（汉字按 ~1 token，ASCII 按 ~4 chars/token）。"""
    cjk = sum(1 for ch in text if '\u3400' <= ch <= '\u9fff' or '\uf900' <= ch <= '\ufaff')
    other = len(text) - cjk
    return max(1, cjk + (other + 3) // 4)


def _build_model_payload(uncovered_items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    compact_items = []
    for item in uncovered_items:
        compact_items.append({
            'item_id': item['item_id'],
            'role': item['role'],
            'source': item['source_name'],
            'title': item['title'],
            'summary': item['summary'],
        })
    return {'items': compact_items}


def _resolve_shadow_gateway_config(
    env: Mapping[str, str] | None,
    *,
    allow_loopback: bool,
) -> GatewayConfig | None:
    cfg = resolve_gateway_config(
        env,
        model_env=ENV_GATEWAY_SHADOW_MODEL,
        default_model=SHADOW_MODEL,
        allow_loopback=allow_loopback,
    )
    if cfg is None:
        return None
    if cfg.model != SHADOW_MODEL:
        raise GatewayConfigError('invalid_gateway_model', code='invalid_gateway_model')
    return cfg


def _extract_json_reply(content: Any) -> dict[str, Any]:
    if isinstance(content, dict):
        return content
    if not isinstance(content, str) or not content.strip():
        raise _ShadowGatewayError('empty_model_reply')
    text = content.strip()
    fence = _JSON_FENCE_RE.search(text)
    if fence:
        text = fence.group(1).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        start = text.find('{')
        end = text.rfind('}')
        if start == -1 or end <= start:
            raise _ShadowGatewayError('invalid_model_json') from None
        try:
            parsed = json.loads(text[start : end + 1])
        except ValueError:
            raise _ShadowGatewayError('invalid_model_json') from None
    if not isinstance(parsed, dict):
        raise _ShadowGatewayError('invalid_model_json')
    return parsed


def _parse_gateway_chat_response(reply: Any) -> tuple[dict[str, Any], dict[str, int]]:
    if not isinstance(reply, Mapping):
        raise _ShadowGatewayError('bad_gateway_reply')
    usage = sanitize_usage(reply.get('usage'))
    choices = reply.get('choices')
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise _ShadowGatewayError('bad_gateway_reply', usage=usage)
    choice = choices[0]
    finish = sanitize_finish_reason(choice.get('finish_reason'))
    if finish not in ('stop', 'length'):
        raise _ShadowGatewayError(f'finish_{finish}', usage=usage)
    message = choice.get('message')
    if not isinstance(message, Mapping):
        raise _ShadowGatewayError('bad_gateway_reply', usage=usage)
    parsed = _extract_json_reply(message.get('content'))
    if finish == 'length':
        raise _ShadowGatewayError('finish_length', usage=usage)
    return parsed, usage


def _call_gateway_shadow(
    payload: Mapping[str, Any],
    *,
    config: GatewayConfig,
    max_completion_tokens: int,
    timeout: int = DEFAULT_TIMEOUT,
    opener: Any = None,
) -> tuple[dict[str, Any], dict[str, int]]:
    """调用 DO Gemini 统一网关（锁定 flash-lite、无代理、禁重定向、0 重试、<=2MB、禁发 thinking、零 DeepSeek）。"""
    assert ALLOW_DEEPSEEK_FALLBACK is False
    bounded_timeout = max(MIN_TIMEOUT, min(MAX_TIMEOUT, int(timeout)))
    body = strip_deepseek_only_fields({
        'model': config.model,
        'messages': [
            {'role': 'system', 'content': SYSTEM_PROMPT},
            {'role': 'user', 'content': json.dumps(payload, ensure_ascii=False)},
        ],
        'response_format': {'type': 'json_object'},
        'temperature': 0.1,
        'max_tokens': max(256, int(max_completion_tokens)),
        'stream': False,
    })
    req = urllib.request.Request(
        config.url,
        data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + config.token,
        },
    )
    active_opener = opener if opener is not None else opener_for_gateway(config)
    try:
        with active_opener.open(req, timeout=bounded_timeout) as resp:
            raw_bytes = resp.read(MAX_RESPONSE_BYTES + 1)
    except GatewayRedirectError:
        raise _ShadowGatewayError('redirect_forbidden') from None
    except urllib.error.HTTPError as exc:
        decision = classify_gateway_http_error(exc)
        raise _ShadowGatewayError(
            decision.reason,
            http_status=decision.http_status,
            error_code=decision.error_code,
        ) from None
    except Exception as exc:  # noqa: BLE001
        decision = classify_gateway_transport_error(exc)
        raise _ShadowGatewayError(decision.reason) from None

    if len(raw_bytes) > MAX_RESPONSE_BYTES:
        raise _ShadowGatewayError('reply_too_large')
    try:
        reply = json.loads(raw_bytes.decode('utf-8'))
    except Exception:  # noqa: BLE001
        raise _ShadowGatewayError('bad_gateway_json') from None
    return _parse_gateway_chat_response(reply)


def validate_model_clusters(
    raw_reply: Any,
    sent_items: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """严格校验模型归并输出：过滤全部幻觉/越界/重复 item_id，按可信输入池回填角色与元数据。"""
    parsed = _extract_json_reply(raw_reply)
    raw_events = parsed.get('events')
    if not isinstance(raw_events, list):
        raise _ShadowGatewayError('invalid_events_list')

    pool_by_id = {item['item_id']: item for item in sent_items}
    seen_ids: set[str] = set()
    dropped_hallucinated_ids: list[str] = []
    dropped_duplicate_ids: list[str] = []
    dropped_events_count = 0
    model_events: list[dict[str, Any]] = []

    for entry in raw_events:
        if not isinstance(entry, Mapping):
            dropped_events_count += 1
            continue
        raw_ids = entry.get('item_ids')
        if not isinstance(raw_ids, list):
            dropped_events_count += 1
            continue

        valid_ids: list[str] = []
        for raw_id in raw_ids:
            if not isinstance(raw_id, str):
                dropped_hallucinated_ids.append(str(raw_id))
                continue
            cleaned_id = raw_id.strip()
            if cleaned_id not in pool_by_id:
                dropped_hallucinated_ids.append(cleaned_id)
                continue
            if cleaned_id in seen_ids:
                dropped_duplicate_ids.append(cleaned_id)
                continue
            seen_ids.add(cleaned_id)
            valid_ids.append(cleaned_id)

        if not valid_ids:
            dropped_events_count += 1
            continue

        members = [pool_by_id[iid] for iid in valid_ids]
        roles, role_counts = _role_summary(members)
        title = _clean_text(entry.get('title'), max_chars=96) or members[0]['title']
        summary = _clean_text(entry.get('summary'), max_chars=180) or members[0]['summary'] or title
        event_idx = len(model_events) + 1
        model_events.append({
            'event_id': f'model-{event_idx:03d}',
            'origin': 'model',
            'title': title,
            'summary': summary,
            'multi_item': len(members) >= 2,
            'roles': roles,
            'role_counts': role_counts,
            'item_ids': valid_ids,
            'items': [_public_item_ref(m) for m in members],
        })

    unclustered_item_ids = [item['item_id'] for item in sent_items if item['item_id'] not in seen_ids]
    return {
        'model_events': model_events,
        'dropped_hallucinated_ids': dropped_hallucinated_ids,
        'dropped_duplicate_ids': dropped_duplicate_ids,
        'dropped_events_count': dropped_events_count,
        'unclustered_item_ids': unclustered_item_ids,
    }


def _escape_md_cell(text: Any) -> str:
    return str(text or '').replace('|', '\\|').replace('\n', ' ').strip()


def render_review_markdown(run_doc: Mapping[str, Any]) -> str:
    """生成可供人工抽检核验的 Markdown 对照与抽检表（含 <5% 错归与 <15% 拆漏核验表）。"""
    stats = run_doc['input_stats']
    comp = run_doc['comparison']
    ledger = run_doc['ledger_snapshot']
    usage = run_doc.get('usage') or {}
    baseline_events = comp['rule_baseline']
    model_events = comp['model_clusters']
    all_events = run_doc['events']

    lines: list[str] = [
        f"# L4-Shadow 事件归并人工抽检表（{run_doc['run_id']}）",
        '',
        '## 1. 运行元数据与安全护栏核验',
        '',
        f"- **生成时间（北京时间）**：`{run_doc['generated_at']}`",
        f"- **模型与通道**：`{run_doc['provider']}` / `{run_doc['model'] or 'rule-only'}`",
        f"- **显式禁用 DeepSeek 降级**：`{run_doc['deepseek_fallback_disabled']}`",
        f"- **输入池（近 24h 公开中文目录）**：频道 `{stats['channel_items_24h']}` 条 + 博主 `{stats['blogger_items_24h']}` 条 = 共 `{stats['total_items_24h']}` 条",
        f"- **本次 Token 用量**：`total={usage.get('total_tokens', 0)}`（`prompt={usage.get('prompt_tokens', 0)}` / `completion={usage.get('completion_tokens', 0)}`）",
        f"- **3 天账本配额**：次数 `{ledger['active_runs']}/{ledger['max_runs']}`，Tokens `{ledger['active_tokens']}/{ledger['max_tokens']}`（单次硬顶 `{ledger['max_tokens_per_run']}`）",
        f"- **防幻觉 ID 校验**：`all_item_ids_in_input_pool={run_doc['all_item_ids_in_input_pool']}`，过滤幻觉 ID `{len(comp['dropped_hallucinated_ids'])}` 个，去重 ID `{len(comp['dropped_duplicate_ids'])}` 个",
        f"- **回滚策略**：{run_doc['rollback_note']}",
        '',
        '## 2. 规则基线 vs 模型归并对照',
        '',
        '| 维度 | 规则基线 (`rebang/site/events.py`) | 模型归并 (`flash-lite`) | 合计 |',
        '|---|---:|---:|---:|',
        f"| 产出事件数 | {len(baseline_events)} | {len(model_events)} | {len(all_events)} |",
        f"| 多条聚合事件数（≥2 条） | {sum(1 for e in baseline_events if e['multi_item'])} | {sum(1 for e in model_events if e['multi_item'])} | {sum(1 for e in all_events if e['multi_item'])} |",
        f"| 覆盖条目数 | {stats['rule_covered_items']} | {sum(len(e['item_ids']) for e in model_events)} | {stats['rule_covered_items'] + sum(len(e['item_ids']) for e in model_events)} |",
        f"| 未归并/未送模型条目数 | 规则未覆盖 {stats['uncovered_items']} | 未成簇 {len(comp['unclustered_item_ids'])}（截断 {stats['model_truncated_items']}） | - |",
        '',
    ]

    if comp['dropped_hallucinated_ids']:
        dropped_preview = ', '.join(f'`{x}`' for x in comp['dropped_hallucinated_ids'][:20])
        lines.extend([
            f"> 已拦截幻觉/越界 `item_id`（共 {len(comp['dropped_hallucinated_ids'])} 个）：{dropped_preview}",
            '',
        ])

    lines.extend([
        '## 3. 事件明细（含 official / media / blogger 角色标注）',
        '',
    ])

    if not all_events:
        lines.append('_本轮无产出事件。_')
        lines.append('')
    else:
        for ev in all_events:
            rc = ev['role_counts']
            role_desc = f"official:{rc['official']} / media:{rc['media']} / blogger:{rc['blogger']}"
            origin_label = '规则基线' if ev['origin'] == 'rule_baseline' else '模型归并'
            lines.append(f"### `{ev['event_id']}` [{origin_label}] {ev['title']}")
            lines.append('')
            lines.append(f"- **角色构成**：`{role_desc}`（角色列表：`{', '.join(ev['roles'])}`）")
            lines.append(f"- **摘要**：{ev['summary']}")
            lines.append('- **成员条目**：')
            for member in ev['items']:
                lines.append(
                    f"  - `[{member['role']}]` `{member['item_id']}` · "
                    f"{member['source_name']}（{member['author']}）— {member['title']}"
                )
            lines.append('')

    lines.extend([
        '## 4. 人工抽检与准确率核验表（上线讨论硬门槛）',
        '',
        '- **错归率（误合率）门槛**：`< 5%`（抽检 `≥ 60` 个事件时误合 `≤ 2` 个）',
        '- **拆漏率门槛**：`< 15%`（同一具体事件被错误拆成多个事件或漏归）',
        '- **判定说明**：每行核验时在「错归判定」填写 `正确` 或 `错归`，在「拆漏判定」填写 `完整` 或 `拆漏`。',
        '',
        '| # | 事件 ID | 来源 | 事件标题 | 角色 (`official/media/blogger`) | 条目数 | 错归判定 (`正确/错归`) | 拆漏判定 (`完整/拆漏`) | 备注 |',
        '|---:|---|---|---|---|---:|---|---|---|',
    ])

    for idx, ev in enumerate(all_events, 1):
        rc = ev['role_counts']
        role_cell = f"O:{rc['official']} / M:{rc['media']} / B:{rc['blogger']}"
        origin_cell = '规则' if ev['origin'] == 'rule_baseline' else '模型'
        lines.append(
            f"| {idx} | `{ev['event_id']}` | {origin_cell} | {_escape_md_cell(ev['title'])} | "
            f"{role_cell} | {len(ev['item_ids'])} | [ ] 正确 / [ ] 错归 | [ ] 完整 / [ ] 拆漏 | |"
        )

    lines.extend([
        '',
        '### 抽检汇总（人工填写）',
        '',
        '- 抽检事件总数：`N = ___`（3 天累计目标 `≥ 60`）',
        '- 错归数：`W = ___`，错归率 `W / N = ___%`（门槛 `< 5%`，`N=60` 时 `W ≤ 2`）',
        '- 拆漏数：`S = ___`，拆漏率 `S / N = ___%`（门槛 `< 15%`）',
        '- 结论：`[ ] 通过，具备下期 UI 讨论资格` / `[ ] 未通过，保持停跑留档`',
        '',
    ])
    return '\n'.join(lines)


def run_shadow(
    *,
    root: Path | str = ROOT,
    site_data_dir: Path | str | None = None,
    output_dir: Path | str | None = None,
    brief_log_path: Path | str | None = None,
    translate_log_paths: Sequence[Path | str] | None = None,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
    max_runs: int = DEFAULT_MAX_RUNS,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    max_tokens_per_run: int = DEFAULT_MAX_TOKENS_PER_RUN,
    max_model_items: int = MAX_MODEL_ITEMS,
    timeout: int = DEFAULT_TIMEOUT,
    dry_run: bool = False,
    allow_loopback: bool = False,
    opener: Any = None,
    caller: Callable[[dict[str, Any]], tuple[dict[str, Any], Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """执行一次 L4-Shadow 纯离线事件归并影子运行。始终返回脱敏结果 dict，绝不触发 DeepSeek。"""
    t0 = time.monotonic()
    now_bj = _normalize_now(now)
    date_str = now_bj.date().isoformat()
    ts_slug = now_bj.strftime('%Y%m%dT%H%M%S')
    run_id = f'run-{ts_slug}'

    resolved_root = Path(root).resolve()
    canonical_site_data = resolved_root / 'site-v11' / 'data'
    canonical_output_root = resolved_root / 'var' / 'rebang' / 'events-shadow'
    canonical_brief_log = resolved_root / 'var' / 'rebang' / 'logs' / 'brief.jsonl'

    effective_site_data = canonical_site_data if site_data_dir is None else site_data_dir
    effective_output_dir = canonical_output_root if output_dir is None else output_dir
    effective_brief_log = canonical_brief_log if brief_log_path is None else Path(brief_log_path)

    secrets: list[str] = []
    raw_tok = (os.environ if env is None else env).get('REBANG_AI_GATEWAY_TOKEN')
    if isinstance(raw_tok, str) and raw_tok.strip():
        secrets.append(raw_tok.strip())

    def _build_result(status: str, reason: str | None = None, **extra: Any) -> dict[str, Any]:
        safe_reason = redact_secrets(reason, secrets) if isinstance(reason, str) else None
        return {
            'schema': SHADOW_SCHEMA,
            'run_id': run_id,
            'date': date_str,
            'at': now_bj.isoformat(timespec='seconds'),
            'status': status,
            'reason': safe_reason,
            'model': extra.pop('model', SHADOW_MODEL),
            'deepseek_fallback_disabled': True,
            'elapsed_ms': int((time.monotonic() - t0) * 1000),
            **extra,
        }

    # 0. 最先校验 output_dir 白名单：未通过前严禁创建目录、锁文件或 runs.jsonl（杜绝任何写入 site-v11/data）
    try:
        out_root = _validate_output_dir(effective_output_dir, root=resolved_root)
    except _ShadowInputError as exc:
        return _build_result('skipped', exc.code)

    # 1. 强硬预算与滚动窗口不变量（window_days >= 3，且不可突破 4 次 / 180K / 42K 硬顶）
    if not _is_int(window_days) or window_days < MIN_WINDOW_DAYS:
        return _build_result('skipped', 'invalid_window_days')
    if (
        not _is_int(max_runs)
        or not (1 <= max_runs <= DEFAULT_MAX_RUNS)
        or not _is_int(max_tokens)
        or not (1 <= max_tokens <= DEFAULT_MAX_TOKENS)
        or not _is_int(max_tokens_per_run)
        or not (1 <= max_tokens_per_run <= DEFAULT_MAX_TOKENS_PER_RUN)
    ):
        return _build_result('skipped', 'invalid_budget_config')

    def finish(status: str, reason: str | None = None, **extra: Any) -> dict[str, Any]:
        result = _build_result(status, reason, **extra)
        if not dry_run:
            _append_run_log(out_root, result)
        return result

    lock_file = None
    if not dry_run:
        out_root.mkdir(parents=True, exist_ok=True)
        lock_path = out_root / '.shadow.lock'
        if lock_path.is_symlink():
            return finish('skipped', 'lock_path_symlink_forbidden')
        lock_file = lock_path.open('a', encoding='utf-8')
    ledger_path = out_root / 'ledger.json'
    try:
        if lock_file is not None:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return finish('skipped', 'lock_busy')

        # 2. 强白名单校验 site_data_dir（必须 resolve() 严格等于 <root>/site-v11/data）
        try:
            validated_site_dir = _validate_site_data_dir(effective_site_data, root=resolved_root)
        except _ShadowInputError as exc:
            return finish('skipped', exc.code)

        # 3. 强白名单校验 brief_log_path（必须指向 <root>/var/rebang/logs/brief.jsonl 且无符号链接段）
        if effective_brief_log.is_symlink() or _has_symlink_component(effective_brief_log, stop_at=resolved_root):
            return finish('skipped', 'preflight_brief_log_missing')
        if effective_brief_log.resolve() != canonical_brief_log.resolve():
            return finish('skipped', 'brief_log_not_canonical')

        # 4. 硬时间窗：仅北京时间每小时 :40–:55 允许执行
        if not is_within_safe_window(now_bj):
            return finish('skipped', 'outside_time_window', minute_bj=now_bj.minute)

        # 5. 降级预检熔断：brief.jsonl 缺失即 fail-closed，默认翻译日志始终检查不可覆盖
        preflight = check_preflight_logs(
            brief_log_path=effective_brief_log,
            translate_log_paths=translate_log_paths,
            now=now_bj,
            root=resolved_root,
            env=env,
        )
        if not preflight['ok']:
            return finish('skipped', preflight['reason'], preflight=preflight)

        # 6. 账本硬顶预检（>=3 天 max_runs<=4 / max_tokens<=180000，损坏即 fail-closed）
        try:
            ledger = _load_ledger(ledger_path)
        except _LedgerCorruptedError:
            return finish('skipped', 'ledger_corrupted')

        ledger_summary = _summarize_ledger(
            ledger,
            now=now_bj,
            window_days=window_days,
            max_runs=max_runs,
            max_tokens=max_tokens,
            max_tokens_per_run=max_tokens_per_run,
        )
        if ledger_summary['active_runs'] >= max_runs:
            return finish('skipped', 'ledger_max_runs_exceeded', ledger=ledger_summary)
        if ledger_summary['active_tokens'] >= max_tokens:
            return finish('skipped', 'ledger_max_tokens_exceeded', ledger=ledger_summary)

        # 7. 只读加载近 24h 公开中文目录条目
        items, input_stats = load_public_24h_items(validated_site_dir, now=now_bj, root=resolved_root)
        if not items:
            return finish('skipped', 'no_public_items', input_stats=input_stats, ledger=ledger_summary)

        # 8. 规则基线对照（rebang/site/events.py）
        baseline_events, uncovered_items = run_rule_baseline(items)
        sent_items = uncovered_items[: max(0, min(int(max_model_items), MAX_MODEL_ITEMS))]
        truncated_count = max(0, len(uncovered_items) - len(sent_items))
        input_stats = {
            **input_stats,
            'rule_covered_items': len(items) - len(uncovered_items),
            'uncovered_items': len(uncovered_items),
            'model_sent_items': len(sent_items),
            'model_truncated_items': truncated_count,
        }

        usage: dict[str, int] = {}
        provider = 'rule-only'
        used_model: str | None = None
        validation: dict[str, Any] = {
            'model_events': [],
            'dropped_hallucinated_ids': [],
            'dropped_duplicate_ids': [],
            'dropped_events_count': 0,
            'unclustered_item_ids': [],
        }

        # 9. 仅将规则未覆盖部分送模型归并命名（零 DeepSeek 降级）
        if sent_items:
            payload = _build_model_payload(sent_items)
            prompt_text = SYSTEM_PROMPT + '\n' + json.dumps(payload, ensure_ascii=False)
            estimated_prompt_tokens = _estimate_tokens(prompt_text)
            remaining_tokens = max(0, max_tokens - ledger_summary['active_tokens'])
            single_run_budget = min(max_tokens_per_run, remaining_tokens)

            if estimated_prompt_tokens >= max_tokens_per_run:
                return finish(
                    'skipped',
                    'single_run_token_cap_exceeded',
                    estimated_prompt_tokens=estimated_prompt_tokens,
                    ledger=ledger_summary,
                )
            if estimated_prompt_tokens >= remaining_tokens:
                return finish(
                    'skipped',
                    'ledger_remaining_budget_insufficient',
                    estimated_prompt_tokens=estimated_prompt_tokens,
                    ledger=ledger_summary,
                )

            completion_cap = min(DEFAULT_MAX_COMPLETION_TOKENS, single_run_budget - estimated_prompt_tokens)
            if completion_cap < 256:
                cap_reason = (
                    'single_run_token_cap_exceeded'
                    if max_tokens_per_run <= remaining_tokens
                    else 'ledger_remaining_budget_insufficient'
                )
                return finish(
                    'skipped',
                    cap_reason,
                    estimated_prompt_tokens=estimated_prompt_tokens,
                    ledger=ledger_summary,
                )

            gw_config: GatewayConfig | None = None
            if caller is None:
                try:
                    gw_config = _resolve_shadow_gateway_config(env, allow_loopback=allow_loopback)
                except GatewayConfigError as exc:
                    return finish('error', exc.code, input_stats=input_stats, ledger=ledger_summary)

            if dry_run:
                return finish(
                    'dry_run',
                    None,
                    model=SHADOW_MODEL,
                    provider='ai-gateway' if gw_config is not None else 'unconfigured',
                    gateway_configured=gw_config is not None,
                    estimated_prompt_tokens=estimated_prompt_tokens,
                    baseline_event_count=len(baseline_events),
                    input_stats=input_stats,
                    ledger=ledger_summary,
                    preflight=preflight,
                )

            if caller is None and gw_config is None:
                return finish(
                    'skipped',
                    'gateway_not_configured',
                    input_stats=input_stats,
                    ledger=ledger_summary,
                )

            provider = 'ai-gateway'
            used_model = gw_config.model if gw_config is not None else SHADOW_MODEL

            def _record_ledger_entry(
                entry_status: str,
                entry_usage: Mapping[str, int],
                *,
                fallback_tokens: int,
            ) -> dict[str, Any]:
                prompt_t = int(entry_usage.get('prompt_tokens', 0))
                completion_t = int(entry_usage.get('completion_tokens', 0))
                total_t = int(entry_usage.get('total_tokens', 0))
                if total_t <= 0 and (prompt_t > 0 or completion_t > 0):
                    total_t = prompt_t + completion_t
                if total_t <= 0 and fallback_tokens > 0:
                    total_t = fallback_tokens
                ledger['entries'].append({
                    'run_id': run_id,
                    'date': date_str,
                    'at': now_bj.isoformat(timespec='seconds'),
                    'status': entry_status,
                    'model': used_model or SHADOW_MODEL,
                    'counted': True,
                    'prompt_tokens': prompt_t,
                    'completion_tokens': completion_t,
                    'total_tokens': total_t,
                })
                _write_json_atomic(ledger_path, ledger)
                return _summarize_ledger(
                    ledger,
                    now=now_bj,
                    window_days=window_days,
                    max_runs=max_runs,
                    max_tokens=max_tokens,
                    max_tokens_per_run=max_tokens_per_run,
                )

            try:
                if caller is not None:
                    raw_reply, raw_usage = caller(payload)
                    usage = sanitize_usage(raw_usage)
                else:
                    assert gw_config is not None
                    raw_reply, usage = _call_gateway_shadow(
                        payload,
                        config=gw_config,
                        max_completion_tokens=completion_cap,
                        timeout=timeout,
                        opener=opener,
                    )
                validation = validate_model_clusters(raw_reply, sent_items)
            except _ShadowGatewayError as exc:
                err_usage = exc.usage or usage
                updated_ledger = _record_ledger_entry('error', err_usage, fallback_tokens=0)
                return finish(
                    'error',
                    exc.reason,
                    model=used_model,
                    provider=provider,
                    http_status=exc.http_status,
                    error_code=exc.error_code,
                    usage=err_usage,
                    input_stats=input_stats,
                    ledger=updated_ledger,
                )
            except Exception as exc:  # noqa: BLE001
                updated_ledger = _record_ledger_entry('error', usage, fallback_tokens=0)
                return finish(
                    'error',
                    f'unexpected_error:{type(exc).__name__}',
                    model=used_model,
                    provider=provider,
                    usage=usage,
                    input_stats=input_stats,
                    ledger=updated_ledger,
                )

            ledger_summary = _record_ledger_entry(
                'ok',
                usage,
                fallback_tokens=estimated_prompt_tokens,
            )
        elif dry_run:
            return finish(
                'dry_run',
                None,
                model=None,
                provider='rule-only',
                gateway_configured=False,
                estimated_prompt_tokens=0,
                baseline_event_count=len(baseline_events),
                input_stats=input_stats,
                ledger=ledger_summary,
                preflight=preflight,
            )

        # 10. 终态防幻觉不变量断言 + 落盘 run-<ts>.json 与 review-<ts>.md（不删任何历史文件）
        input_id_set = {item['item_id'] for item in items}
        all_events = [*baseline_events, *validation['model_events']]
        all_verified = all(
            iid in input_id_set
            for ev in all_events
            for iid in ev['item_ids']
        )
        if not all_verified:
            return finish('error', 'invariant_hallucinated_id_leaked', model=used_model, provider=provider)

        run_doc = {
            'schema': SHADOW_SCHEMA,
            'run_id': run_id,
            'date': date_str,
            'generated_at': now_bj.isoformat(timespec='seconds'),
            'timezone': 'Asia/Shanghai',
            'status': 'ok',
            'provider': provider,
            'model': used_model,
            'deepseek_fallback_disabled': True,
            'all_item_ids_in_input_pool': True,
            'input_stats': input_stats,
            'usage': usage,
            'ledger_snapshot': ledger_summary,
            'comparison': {
                'rule_baseline': baseline_events,
                'model_clusters': validation['model_events'],
                'dropped_hallucinated_ids': validation['dropped_hallucinated_ids'],
                'dropped_duplicate_ids': validation['dropped_duplicate_ids'],
                'dropped_events_count': validation['dropped_events_count'],
                'unclustered_item_ids': validation['unclustered_item_ids'],
            },
            'events': all_events,
            'verification_thresholds': {
                'max_wrong_merge_rate': 0.05,
                'max_missed_split_rate': 0.15,
                'min_sample_events': 60,
                'max_wrong_merges_at_60': 2,
            },
            'rollback_note': '停跑留档，不删除历史 run-*.json / review-*.md / ledger.json',
        }

        day_dir = out_root / date_str
        run_json_path = day_dir / f'{run_id}.json'
        review_md_path = day_dir / f'review-{ts_slug}.md'
        _write_json_atomic(run_json_path, run_doc)
        _write_text_atomic(review_md_path, render_review_markdown(run_doc))

        return finish(
            'ok',
            None,
            model=used_model,
            provider=provider,
            usage=usage,
            input_stats=input_stats,
            ledger=ledger_summary,
            baseline_event_count=len(baseline_events),
            model_event_count=len(validation['model_events']),
            dropped_hallucinated_count=len(validation['dropped_hallucinated_ids']),
            run_json=str(run_json_path),
            review_md=str(review_md_path),
        )
    finally:
        if lock_file is not None:
            lock_file.close()
