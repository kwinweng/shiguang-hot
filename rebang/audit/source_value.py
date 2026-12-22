"""0-Token、零外网、100% 只读月度源价值审计核心实现（L4-Audit）。"""
from __future__ import annotations

import calendar
import json
import os
import re
import secrets
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TIMEZONE = 'Asia/Shanghai'
BEIJING = ZoneInfo(TIMEZONE)
AUDIT_SCHEMA = 'rebang.source-audit/1'

WINDOW_DAYS = 30
STALE_DAYS_THRESHOLD = 7
T3_LOW_OUTPUT_MAX_ITEMS = 3

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CHANNELS_PATH = REPO_ROOT / 'rebang' / 'contract' / 'channels.json'
DEFAULT_BLOGGERS_PATH = REPO_ROOT / 'rebang' / 'contract' / 'bloggers.json'
DEFAULT_HEALTH_PATH = REPO_ROOT / 'site-v11' / 'data' / 'health.json'
DEFAULT_ARCHIVE_DIR = REPO_ROOT / 'var' / 'rebang' / 'archive'
DEFAULT_EVENTS_SHADOW_DIR = REPO_ROOT / 'var' / 'rebang' / 'events-shadow'
DEFAULT_OUT_DIR = REPO_ROOT / 'var' / 'rebang' / 'reports'

MONTH_RE = re.compile(r'^(?P<year>\d{4})-(?P<month>0[1-9]|1[0-2])$')
DATE_RE = re.compile(r'^(?P<year>\d{4})-(?P<month>0[1-9]|1[0-2])-(?P<day>0[1-9]|[12]\d|3[01])$')
ARCHIVE_DAY_RE = re.compile(r'^(?P<day>\d{4}-\d{2}-\d{2})\.json$')
EMBEDDED_DATE_RE = re.compile(r'(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)')

TIERS = ('T1', 'T2', 'T3')
TIER_LABELS = {
    'T1': '公开直连（RSS/Atom/官方页/YouTube/博客，免登录）',
    'T2': '中继链路（Telegram/X 收件箱/即刻 RSSHub/公共中继）',
    'T3': '登录/Cookie/扫码链路（微博/微信读书公众号）',
}
_TIER_SORT_ORDER = {'T1': 0, 'T2': 1, 'T3': 2}
_TIER_ALERT_ORDER = {'T3': 0, 'T2': 1, 'T1': 2}
_PRIORITY_ORDER = {'high': 0, 'medium': 1}


def validate_month(month: str) -> tuple[int, int]:
    """严格校验 YYYY-MM 格式，拒绝路径穿越或非法月份。"""
    if not isinstance(month, str):
        raise ValueError(f'无效月份参数（期望 YYYY-MM）：{month!r}')
    match = MONTH_RE.fullmatch(month.strip())
    if not match:
        raise ValueError(f'无效月份格式（期望 YYYY-MM）：{month!r}')
    return int(match.group('year')), int(match.group('month'))


def parse_iso_date(value: str | date | datetime) -> date:
    """将 YYYY-MM-DD、date 或 datetime 解析为北京日历日。"""
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=BEIJING)
        return moment.astimezone(BEIJING).date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValueError(f'无效日期参数：{value!r}')
    text = value.strip()
    if not DATE_RE.fullmatch(text):
        raise ValueError(f'无效日期格式（期望 YYYY-MM-DD）：{value!r}')
    return date.fromisoformat(text)


def _parse_beijing_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=BEIJING)
        return moment.astimezone(BEIJING)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if DATE_RE.fullmatch(text):
        try:
            d = date.fromisoformat(text)
            return datetime(d.year, d.month, d.day, tzinfo=BEIJING)
        except ValueError:
            return None
    try:
        moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=BEIJING)
    return moment.astimezone(BEIJING)


def classify_source_tier(
    *,
    kind: str,
    platform: str | None = None,
    method: str | None = None,
    login: bool = False,
    source_type: str | None = None,
    adapter: str | None = None,
) -> tuple[str, str]:
    """按硬分级规则将源分类为 T1 / T2 / T3，返回 (tier, tier_reason)。

    - T1：公开 RSS/Atom/官方页/YouTube/博客（免登录）
    - T2：中继链路（Telegram/X 收件箱/即刻 RSSHub/公共中继）
    - T3：登录/Cookie/扫码链路（微博/微信读书公众号）
    """
    method_norm = (method or '').strip().lower()
    platform_norm = (platform or '').strip().lower()
    source_type_norm = (source_type or '').strip().lower()
    adapter_norm = (adapter or '').strip().lower()

    is_t3_method = any(
        token in method_norm for token in ('cookie', 'weread', '-qr', '_qr')
    )
    if login is True or is_t3_method:
        if platform_norm == 'weibo':
            return 'T3', '登录/Cookie 链路（微博）'
        if platform_norm == 'wechat':
            return 'T3', '登录/扫码链路（微信读书公众号）'
        return 'T3', f'登录/Cookie/扫码链路（{method or platform or "login"}）'

    if kind == 'channel':
        if source_type_norm == 'telegram' or adapter_norm == 'telegram':
            return 'T2', '中继链路（Telegram）'
        if any(tok in adapter_norm for tok in ('rsshub', 'inbox', 'relay')):
            return 'T2', f'中继链路（{adapter}）'
        label = adapter or source_type or 'feed'
        return 'T1', f'公开直连新闻源（{label}）'

    # Blogger platforms (effective login is False)
    if platform_norm == 'blog' or method_norm == 'official-feed':
        return 'T1', '公开直连博客（RSS/Atom）'
    if platform_norm == 'youtube' or method_norm == 'public-channel-feed':
        return 'T1', '公开直连频道（YouTube 官方订阅）'
    if platform_norm == 'telegram' or 'telegram' in method_norm:
        return 'T2', '中继链路（Telegram）'
    if platform_norm == 'x' or 'inbox' in method_norm or method_norm == 'existing-public-reader':
        return 'T2', '中继链路（X 收件箱）'
    if platform_norm == 'jike' or 'rsshub' in method_norm:
        return 'T2', '中继链路（即刻 RSSHub）'
    if 'wechat2rss' in method_norm or 'relay' in method_norm:
        return 'T2', '中继链路（公众号公共 RSS 中继）'
    if any(tok in method_norm for tok in ('feed', 'rss', 'atom')):
        return 'T1', f'公开订阅（{method}）'
    return 'T2', f'中继链路（{platform or method or "blogger"}）'


def _load_json_readonly(path: Path, warnings: list[str], label: str) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        warnings.append(f'读取 {label} 失败（已降级忽略）：{exc.__class__.__name__}')
        return None


def _build_source_catalog(
    channels_data: dict[str, Any] | None,
    bloggers_data: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, str], dict[tuple[str, str], str]]:
    """从 channels.json 与 bloggers.json 构建只读源清单及 ID 索引。

    返回 (catalog_entries, alias_to_source_id, blogger_key_to_source_id)。
    """
    catalog: list[dict[str, Any]] = []
    alias_to_id: dict[str, str] = {}
    blogger_key_to_id: dict[tuple[str, str], str] = {}
    seen_ids: set[str] = set()

    if isinstance(channels_data, dict):
        for channel in channels_data.get('channels') or []:
            if not isinstance(channel, dict):
                continue
            ch_slug = str(channel.get('slug') or '').strip()
            ch_name = str(channel.get('name') or ch_slug or '频道').strip()
            for source in channel.get('sources') or []:
                if not isinstance(source, dict):
                    continue
                sid = str(source.get('id') or '').strip()
                if not sid or sid in seen_ids:
                    continue
                seen_ids.add(sid)
                source_type = str(source.get('type') or 'feed').strip()
                adapter = str(source.get('adapter') or '').strip() or None
                login = bool(source.get('login', False))
                tier, tier_reason = classify_source_tier(
                    kind='channel',
                    method=adapter or source_type,
                    login=login,
                    source_type=source_type,
                    adapter=adapter,
                )
                entry = {
                    'source_id': sid,
                    'name': str(source.get('name') or sid),
                    'tier': tier,
                    'tier_reason': tier_reason,
                    'kind': 'channel',
                    'group': ch_name,
                    'channel': ch_slug or None,
                    'platform': None,
                    'handle': None,
                    'method': adapter or source_type,
                    'login': login,
                    'enabled': source.get('enabled') is not False,
                }
                catalog.append(entry)
                alias_to_id[sid] = sid

    if isinstance(bloggers_data, dict):
        for platform in bloggers_data.get('platforms') or []:
            if not isinstance(platform, dict):
                continue
            pid = str(platform.get('id') or '').strip()
            pname = str(platform.get('name') or pid or '博主').strip()
            platform_method = str(platform.get('method') or '').strip()
            platform_login = bool(platform.get('login', False))
            for account in platform.get('accounts') or []:
                if not isinstance(account, dict):
                    continue
                handle = str(account.get('handle') or '').strip()
                if not pid or not handle:
                    continue
                # Telegram 在归档与 health.json 中的规范 source_id 为 handle 本身，其余平台为 "{platform}-{handle}"
                sid = handle if pid == 'telegram' else f'{pid}-{handle}'
                if sid in seen_ids:
                    continue
                seen_ids.add(sid)
                eff_method = str(account.get('method') or platform_method).strip()
                if 'login' in account:
                    eff_login = bool(account['login'])
                else:
                    eff_login = platform_login
                tier, tier_reason = classify_source_tier(
                    kind='blogger',
                    platform=pid,
                    method=eff_method,
                    login=eff_login,
                )
                entry = {
                    'source_id': sid,
                    'name': str(account.get('name') or handle),
                    'tier': tier,
                    'tier_reason': tier_reason,
                    'kind': 'blogger',
                    'group': pname,
                    'channel': None,
                    'platform': pid,
                    'handle': handle,
                    'method': eff_method or pid,
                    'login': eff_login,
                    'enabled': account.get('enabled') is not False and platform.get('enabled') is not False,
                }
                catalog.append(entry)
                alias_to_id[sid] = sid
                alias_to_id[f'{pid}-{handle}'] = sid
                if pid == 'telegram':
                    alias_to_id[handle] = sid
                blogger_key_to_id[(pid, handle)] = sid
                blogger_key_to_id[(pid, handle.lower())] = sid

    return catalog, alias_to_id, blogger_key_to_id


def _index_health(health_data: Any) -> tuple[bool, str | None, dict[str, dict[str, Any]]]:
    if not isinstance(health_data, dict):
        return False, None, {}
    generated_at = health_data.get('generated_at')
    gen_str = str(generated_at) if isinstance(generated_at, str) and generated_at.strip() else None
    rows: dict[str, dict[str, Any]] = {}
    for entry in health_data.get('sources') or []:
        if not isinstance(entry, dict):
            continue
        accounts = entry.get('accounts')
        if isinstance(accounts, list):
            for acc in accounts:
                if isinstance(acc, dict) and isinstance(acc.get('id'), str) and acc['id'].strip():
                    rows[acc['id'].strip()] = acc
        elif isinstance(entry.get('id'), str) and entry['id'].strip():
            rows[entry['id'].strip()] = entry
    return True, gen_str, rows


def _resolve_window_end(
    month: str,
    *,
    as_of: date | datetime | str | None,
    health_generated_at: str | None,
    archive_dir: Path | None,
    now: datetime | None,
) -> date:
    year, mon = validate_month(month)
    month_start = date(year, mon, 1)
    month_end = date(year, mon, calendar.monthrange(year, mon)[1])

    if as_of is not None:
        return parse_iso_date(as_of)

    if health_generated_at:
        health_dt = _parse_beijing_datetime(health_generated_at)
        if health_dt is not None and month_start <= health_dt.date() <= month_end:
            return health_dt.date()

    today_dt = _parse_beijing_datetime(now) if now is not None else datetime.now(BEIJING)
    today = today_dt.date() if today_dt is not None else datetime.now(BEIJING).date()

    if today < month_start or today > month_end:
        return month_end

    # 当月运行且未提供 as_of/health 时间：取今天与归档在当月最新日期的较大值（不超过月末）
    latest = today
    if archive_dir is not None and archive_dir.is_dir():
        for child in archive_dir.iterdir():
            if not child.is_file():
                continue
            m = ARCHIVE_DAY_RE.fullmatch(child.name)
            if not m:
                continue
            try:
                day = date.fromisoformat(m.group('day'))
            except ValueError:
                continue
            if month_start <= day <= month_end and day > latest:
                latest = day
    return min(latest, month_end)


def _match_source_id(
    item: dict[str, Any],
    alias_to_id: dict[str, str],
    blogger_key_to_id: dict[tuple[str, str], str],
) -> str | None:
    raw_sid = item.get('source_id')
    if isinstance(raw_sid, str) and raw_sid.strip():
        sid = raw_sid.strip()
        if sid in alias_to_id:
            return alias_to_id[sid]
    blogger = item.get('blogger')
    if isinstance(blogger, dict):
        plat = str(blogger.get('platform') or '').strip().lower()
        handle = str(blogger.get('handle') or '').strip()
        if plat and handle:
            matched = blogger_key_to_id.get((plat, handle)) or blogger_key_to_id.get((plat, handle.lower()))
            if matched:
                return matched
    return None


def _scan_archive_window(
    archive_dir: Path | None,
    window_start: date,
    window_end: date,
    alias_to_id: dict[str, str],
    blogger_key_to_id: dict[tuple[str, str], str],
    warnings: list[str],
) -> tuple[bool, int, int, dict[str, dict[str, Any]], dict[str, str]]:
    """只读扫描近 N 天归档日文件，返回：
    (archive_available, days_scanned, items_scanned, stats_by_source, item_id_to_source_id)
    """
    if archive_dir is None or not archive_dir.is_dir():
        return False, 0, 0, {}, {}

    day_files: list[tuple[date, Path]] = []
    for child in sorted(archive_dir.iterdir()):
        if not child.is_file():
            continue
        match = ARCHIVE_DAY_RE.fullmatch(child.name)
        if not match:
            continue
        try:
            day = date.fromisoformat(match.group('day'))
        except ValueError:
            continue
        if window_start <= day <= window_end:
            day_files.append((day, child))

    if not day_files:
        return False, 0, 0, {}, {}

    # 按 item id 去重，防止跨天重复计数；无 id 时按 (day, index) 计
    seen_items: dict[str, tuple[str, date, datetime | None, bool]] = {}
    item_id_to_source: dict[str, str] = {}
    days_scanned = 0
    anon_seq = 0

    for file_day, path in day_files:
        payload = _load_json_readonly(path, warnings, f'归档文件 {path.name}')
        if not isinstance(payload, dict):
            continue
        raw_items = payload.get('items')
        if not isinstance(raw_items, list):
            warnings.append(f'归档文件 {path.name} 缺少 items 列表（已跳过）')
            continue
        days_scanned += 1
        for record in raw_items:
            if not isinstance(record, dict):
                continue
            item = record.get('latest') or record.get('first') or record
            if not isinstance(item, dict):
                continue
            sid = _match_source_id(item, alias_to_id, blogger_key_to_id)
            raw_id = record.get('id') or item.get('id')
            item_id = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else None
            if sid is None:
                continue
            if item_id:
                item_id_to_source[item_id] = sid

            pub_dt = _parse_beijing_datetime(item.get('published_at'))
            item_day = pub_dt.date() if pub_dt is not None else file_day
            if item_day < window_start or item_day > window_end:
                # 归档按北京日分片；若 published_at 跨出窗口，回落到有效窗口内再过滤
                if not (window_start <= file_day <= window_end):
                    continue
                item_day = file_day

            highlighted = bool(item.get('highlight') is True)
            if item_id is None:
                anon_seq += 1
                dedup_key = f'__anon__:{file_day.isoformat()}:{anon_seq}'
            else:
                dedup_key = item_id

            prev = seen_items.get(dedup_key)
            if prev is None:
                seen_items[dedup_key] = (sid, item_day, pub_dt, highlighted)
            else:
                prev_sid, prev_day, prev_dt, prev_hl = prev
                keep_dt = pub_dt if (pub_dt is not None and (prev_dt is None or pub_dt >= prev_dt)) else prev_dt
                keep_day = max(prev_day, item_day)
                seen_items[dedup_key] = (prev_sid, keep_day, keep_dt, prev_hl or highlighted)

    stats: dict[str, dict[str, Any]] = {}
    for sid, item_day, pub_dt, highlighted in seen_items.values():
        bucket = stats.setdefault(sid, {
            'items_30d': 0,
            'active_days': set(),
            'highlights_30d': 0,
            'last_item_date': None,
            'last_published_dt': None,
        })
        bucket['items_30d'] += 1
        bucket['active_days'].add(item_day)
        if highlighted:
            bucket['highlights_30d'] += 1
        if bucket['last_item_date'] is None or item_day > bucket['last_item_date']:
            bucket['last_item_date'] = item_day
        if pub_dt is not None and (bucket['last_published_dt'] is None or pub_dt > bucket['last_published_dt']):
            bucket['last_published_dt'] = pub_dt

    return days_scanned > 0, days_scanned, len(seen_items), stats, item_id_to_source


def _resolve_ref_token(
    token: Any,
    alias_to_id: dict[str, str],
    blogger_key_to_id: dict[tuple[str, str], str],
    item_id_to_source: dict[str, str],
) -> str | None:
    if isinstance(token, dict):
        matched = _match_source_id(token, alias_to_id, blogger_key_to_id)
        if matched:
            return matched
        for key in ('item_id', 'id'):
            val = token.get(key)
            if isinstance(val, str) and val.strip():
                resolved = _resolve_ref_token(val.strip(), alias_to_id, blogger_key_to_id, item_id_to_source)
                if resolved:
                    return resolved
        return None
    if isinstance(token, str):
        text = token.strip()
        if not text:
            return None
        if text in item_id_to_source:
            return item_id_to_source[text]
        if text in alias_to_id:
            return alias_to_id[text]
        if ':' in text:
            prefix = text.split(':', 1)[0].strip()
            if prefix in alias_to_id:
                return alias_to_id[prefix]
    return None


def _event_in_window(event: dict[str, Any], window_start: date, window_end: date) -> bool:
    for key in ('date', 'event_date', 'published_at', 'updated_at', 'generated_at', 'created_at'):
        val = event.get(key)
        if val is None:
            continue
        dt = _parse_beijing_datetime(val)
        if dt is not None:
            return window_start <= dt.date() <= window_end
    return True


def _extract_event_sources(
    event: dict[str, Any],
    alias_to_id: dict[str, str],
    blogger_key_to_id: dict[tuple[str, str], str],
    item_id_to_source: dict[str, str],
) -> set[str]:
    found: set[str] = set()
    for list_key in ('source_ids', 'sources', 'items', 'members', 'articles', 'refs', 'evidence', 'item_ids'):
        entries = event.get(list_key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            resolved = _resolve_ref_token(entry, alias_to_id, blogger_key_to_id, item_id_to_source)
            if resolved:
                found.add(resolved)
    single = _match_source_id(event, alias_to_id, blogger_key_to_id)
    if single:
        found.add(single)
    return found


def _consume_shadow_payload(
    payload: Any,
    window_start: date,
    window_end: date,
    alias_to_id: dict[str, str],
    blogger_key_to_id: dict[tuple[str, str], str],
    item_id_to_source: dict[str, str],
    ref_counts: Counter[str],
    seen_event_keys: set[tuple[str, str]],
) -> None:
    if isinstance(payload, list):
        for entry in payload:
            _consume_shadow_payload(
                entry, window_start, window_end, alias_to_id, blogger_key_to_id,
                item_id_to_source, ref_counts, seen_event_keys,
            )
        return
    if not isinstance(payload, dict):
        return

    # 支持聚合计数字典形式：{"source_counts": {"bbc-world": 3}} 或 {"source_refs": {...}}
    for map_key in ('source_counts', 'source_refs'):
        mapping = payload.get(map_key)
        if isinstance(mapping, dict) and _event_in_window(payload, window_start, window_end):
            for raw_sid, raw_count in mapping.items():
                if not isinstance(raw_count, int) or isinstance(raw_count, bool) or raw_count <= 0:
                    continue
                resolved = _resolve_ref_token(raw_sid, alias_to_id, blogger_key_to_id, item_id_to_source)
                if resolved:
                    ref_counts[resolved] += raw_count

    # 支持事件列表信封：{"events": [...]} / {"clusters": [...]}
    has_envelope_list = False
    for list_key in ('events', 'clusters'):
        entries = payload.get(list_key)
        if isinstance(entries, list):
            has_envelope_list = True
            for ev in entries:
                if not isinstance(ev, dict):
                    continue
                if not _event_in_window(ev, window_start, window_end):
                    continue
                ev_id = ev.get('id') or ev.get('event_id') or ev.get('cluster_id')
                ev_id_str = str(ev_id).strip() if isinstance(ev_id, str) and ev_id.strip() else None
                for sid in _extract_event_sources(ev, alias_to_id, blogger_key_to_id, item_id_to_source):
                    if ev_id_str is not None:
                        pair = (ev_id_str, sid)
                        if pair in seen_event_keys:
                            continue
                        seen_event_keys.add(pair)
                    ref_counts[sid] += 1

    if not has_envelope_list and any(
        k in payload for k in ('source_ids', 'sources', 'items', 'members', 'articles', 'refs', 'evidence', 'item_ids')
    ):
        if _event_in_window(payload, window_start, window_end):
            ev_id = payload.get('id') or payload.get('event_id') or payload.get('cluster_id')
            ev_id_str = str(ev_id).strip() if isinstance(ev_id, str) and ev_id.strip() else None
            for sid in _extract_event_sources(payload, alias_to_id, blogger_key_to_id, item_id_to_source):
                if ev_id_str is not None:
                    pair = (ev_id_str, sid)
                    if pair in seen_event_keys:
                        continue
                    seen_event_keys.add(pair)
                ref_counts[sid] += 1


def _scan_events_shadow(
    events_shadow_dir: Path | None,
    window_start: date,
    window_end: date,
    alias_to_id: dict[str, str],
    blogger_key_to_id: dict[tuple[str, str], str],
    item_id_to_source: dict[str, str],
    warnings: list[str],
) -> tuple[bool, int, Counter[str]]:
    """可选只读扫描 var/rebang/events-shadow/ 引用计数；目录缺省或为空时优雅降级为 0。"""
    if events_shadow_dir is None or not events_shadow_dir.is_dir():
        return False, 0, Counter()

    candidates = sorted(
        p for p in events_shadow_dir.iterdir()
        if p.is_file() and p.suffix.lower() in ('.json', '.jsonl') and not p.name.startswith('.')
    )
    if not candidates:
        return False, 0, Counter()

    ref_counts: Counter[str] = Counter()
    seen_event_keys: set[tuple[str, str]] = set()
    files_scanned = 0

    for path in candidates:
        date_match = EMBEDDED_DATE_RE.search(path.stem)
        if date_match:
            try:
                file_day = date.fromisoformat(date_match.group(1))
            except ValueError:
                file_day = None
            if file_day is not None and not (window_start <= file_day <= window_end):
                continue

        if path.suffix.lower() == '.jsonl':
            try:
                text = path.read_text(encoding='utf-8')
            except OSError as exc:
                warnings.append(f'读取事件影子文件 {path.name} 失败：{exc.__class__.__name__}')
                continue
            file_ok = False
            for line_no, raw_line in enumerate(text.splitlines(), start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    warnings.append(f'事件影子文件 {path.name}:{line_no} JSON 无法解析（已跳过）')
                    continue
                file_ok = True
                _consume_shadow_payload(
                    obj, window_start, window_end, alias_to_id, blogger_key_to_id,
                    item_id_to_source, ref_counts, seen_event_keys,
                )
            if file_ok:
                files_scanned += 1
        else:
            payload = _load_json_readonly(path, warnings, f'事件影子文件 {path.name}')
            if payload is None:
                continue
            files_scanned += 1
            _consume_shadow_payload(
                payload, window_start, window_end, alias_to_id, blogger_key_to_id,
                item_id_to_source, ref_counts, seen_event_keys,
            )

    return files_scanned > 0, files_scanned, ref_counts


def audit_sources(
    *,
    month: str,
    channels_path: Path | str = DEFAULT_CHANNELS_PATH,
    bloggers_path: Path | str = DEFAULT_BLOGGERS_PATH,
    health_path: Path | str | None = DEFAULT_HEALTH_PATH,
    archive_dir: Path | str | None = DEFAULT_ARCHIVE_DIR,
    events_shadow_dir: Path | str | None = DEFAULT_EVENTS_SHADOW_DIR,
    as_of: date | datetime | str | None = None,
    now: datetime | None = None,
    window_days: int = WINDOW_DAYS,
    stale_days_threshold: int = STALE_DAYS_THRESHOLD,
    t3_low_output_max_items: int = T3_LOW_OUTPUT_MAX_ITEMS,
) -> dict[str, Any]:
    """执行 0-Token、零外网、100% 只读的月度源价值审计并返回结构化报告字典。"""
    validate_month(month)
    if window_days < 1:
        raise ValueError(f'window_days 必须 >= 1，收到 {window_days}')
    if stale_days_threshold < 1:
        raise ValueError(f'stale_days_threshold 必须 >= 1，收到 {stale_days_threshold}')
    if t3_low_output_max_items < 0:
        raise ValueError(f't3_low_output_max_items 必须 >= 0，收到 {t3_low_output_max_items}')

    warnings: list[str] = []
    channels_p = Path(channels_path)
    bloggers_p = Path(bloggers_path)
    health_p = Path(health_path) if health_path is not None else None
    archive_p = Path(archive_dir) if archive_dir is not None else None
    shadow_p = Path(events_shadow_dir) if events_shadow_dir is not None else None

    channels_data = _load_json_readonly(channels_p, warnings, 'channels.json')
    bloggers_data = _load_json_readonly(bloggers_p, warnings, 'bloggers.json')
    health_data = _load_json_readonly(health_p, warnings, 'health.json') if health_p is not None else None

    health_available, health_generated_at, health_index = _index_health(health_data)

    window_end = _resolve_window_end(
        month,
        as_of=as_of,
        health_generated_at=health_generated_at,
        archive_dir=archive_p,
        now=now,
    )
    window_start = window_end - timedelta(days=window_days - 1)

    catalog, alias_to_id, blogger_key_to_id = _build_source_catalog(channels_data, bloggers_data)

    archive_available, archive_days_scanned, archive_items_scanned, archive_stats, item_id_to_source = (
        _scan_archive_window(archive_p, window_start, window_end, alias_to_id, blogger_key_to_id, warnings)
    )
    events_shadow_available, events_shadow_files_scanned, shadow_ref_counts = _scan_events_shadow(
        shadow_p, window_start, window_end, alias_to_id, blogger_key_to_id, item_id_to_source, warnings
    )

    has_any_observation = archive_available or health_available or events_shadow_available

    source_rows: list[dict[str, Any]] = []
    stale_rows: list[dict[str, Any]] = []
    t3_candidates: list[dict[str, Any]] = []

    for entry in catalog:
        sid = entry['source_id']
        stat = archive_stats.get(sid) or {}
        items_30d = int(stat.get('items_30d', 0))
        active_days_30d = len(stat.get('active_days') or ())
        highlights_30d = int(stat.get('highlights_30d', 0))
        last_item_date: date | None = stat.get('last_item_date')
        last_pub_dt: datetime | None = stat.get('last_published_dt')
        last_published_at = (
            last_pub_dt.isoformat(timespec='seconds')
            if last_pub_dt is not None
            else (last_item_date.isoformat() if last_item_date is not None else None)
        )

        health_row = health_index.get(sid) or {}
        health_status = (
            str(health_row['status'])
            if isinstance(health_row.get('status'), str) and health_row['status'].strip()
            else ('disabled' if not entry['enabled'] else 'unknown')
        )
        health_last_ok_at = (
            str(health_row['last_ok_at'])
            if isinstance(health_row.get('last_ok_at'), str) and health_row['last_ok_at'].strip()
            else None
        )
        health_reason = (
            str(health_row['reason'])
            if isinstance(health_row.get('reason'), str) and health_row['reason'].strip()
            else None
        )
        health_last_ok_dt = _parse_beijing_datetime(health_last_ok_at)

        days_since_last_item: int | None = (
            max(0, (window_end - last_item_date).days) if last_item_date is not None else None
        )

        # 断更 >7 天判定（仅针对启用源）
        stale_over_7d = False
        stale_reason: str | None = None
        if entry['enabled']:
            if days_since_last_item is not None:
                if days_since_last_item > stale_days_threshold:
                    stale_over_7d = True
                    stale_reason = f'距最近产出已 {days_since_last_item} 天（>{stale_days_threshold} 天）'
            elif archive_available:
                stale_over_7d = True
                stale_reason = f'近 {window_days} 天归档无产出（断更 ≥{window_days} 天）'
            elif health_available and health_last_ok_dt is not None:
                health_gap = (window_end - health_last_ok_dt.date()).days
                if health_gap > stale_days_threshold:
                    stale_over_7d = True
                    stale_reason = f'健康快照显示距上次成功采集已 {health_gap} 天（>{stale_days_threshold} 天）'
            elif health_available and health_status in ('login_expired', 'stale', 'failed'):
                issue_dt = _parse_beijing_datetime(health_row.get('issue_since'))
                if issue_dt is not None and (window_end - issue_dt.date()).days > stale_days_threshold:
                    gap = (window_end - issue_dt.date()).days
                    stale_over_7d = True
                    stale_reason = f'健康快照异常已持续 {gap} 天（{health_status}）'

        shadow_refs = int(shadow_ref_counts.get(sid, 0))

        # T3 低产出 / 零引用下架建议（只给建议，绝不自动改配置）
        t3_drop_candidate = False
        if entry['enabled'] and entry['tier'] == 'T3' and has_any_observation:
            reason_codes: list[str] = []
            reasons: list[str] = []

            if archive_available and items_30d == 0:
                reason_codes.append('t3_zero_output')
                reasons.append(f'近 {window_days} 天无产出（0 条）')
            elif archive_available and items_30d <= t3_low_output_max_items:
                reason_codes.append('t3_low_output')
                reasons.append(f'近 {window_days} 天低产出（{items_30d} 条 ≤ {t3_low_output_max_items} 条）')

            if events_shadow_available and shadow_refs == 0 and highlights_30d == 0:
                reason_codes.append('t3_zero_shadow_refs')
                reasons.append(f'事件影子零引用（0 次，产出 {items_30d} 条）')
            elif not events_shadow_available and reason_codes:
                reasons.append('事件影子目录未启用（已降级为 0，按产出与健康状态评估）')

            if health_status == 'login_expired':
                reason_codes.append('t3_login_expired')
                detail = f'（{health_reason}）' if health_reason else ''
                reasons.append(f'登录/Cookie 已失效{detail}')
            elif stale_over_7d and (shadow_refs == 0):
                reason_codes.append('t3_stale_over_7d')
                if stale_reason:
                    reasons.append(stale_reason)

            # 判定是否进入下架建议清单：
            # 1) 零产出或低产出且零引用；
            # 2) 事件影子可用且零引用（且无重点互证）；
            # 3) 登录已失效或断更 >7 天且零引用。
            should_suggest = (
                ('t3_zero_output' in reason_codes and shadow_refs == 0)
                or ('t3_low_output' in reason_codes and shadow_refs == 0)
                or ('t3_zero_shadow_refs' in reason_codes)
                or ('t3_login_expired' in reason_codes and shadow_refs == 0)
                or ('t3_stale_over_7d' in reason_codes and shadow_refs == 0)
            )
            if should_suggest:
                t3_drop_candidate = True
                priority = (
                    'high'
                    if (
                        't3_zero_output' in reason_codes
                        or 't3_login_expired' in reason_codes
                        or (items_30d <= t3_low_output_max_items and shadow_refs == 0 and stale_over_7d)
                    )
                    else 'medium'
                )
                t3_candidates.append({
                    'source_id': sid,
                    'name': entry['name'],
                    'tier': entry['tier'],
                    'kind': entry['kind'],
                    'group': entry['group'],
                    'platform': entry['platform'],
                    'method': entry['method'],
                    'priority': priority,
                    'items_30d': items_30d,
                    'active_days_30d': active_days_30d,
                    'highlights_30d': highlights_30d,
                    'shadow_refs': shadow_refs,
                    'last_published_at': last_published_at,
                    'last_item_date': last_item_date.isoformat() if last_item_date else None,
                    'days_since_last_item': days_since_last_item,
                    'health_status': health_status,
                    'health_reason': health_reason,
                    'reason_codes': reason_codes,
                    'reasons': reasons,
                    'suggested_action': '建议阿欢确认后停用或移出 bloggers.json（本脚本不自动改配置）',
                })

        row = {
            **entry,
            'items_30d': items_30d,
            'active_days_30d': active_days_30d,
            'highlights_30d': highlights_30d,
            'shadow_refs': shadow_refs,
            'last_published_at': last_published_at,
            'last_item_date': last_item_date.isoformat() if last_item_date else None,
            'days_since_last_item': days_since_last_item,
            'stale_over_7d': stale_over_7d,
            'stale_reason': stale_reason,
            'health_status': health_status,
            'health_last_ok_at': health_last_ok_at,
            'health_reason': health_reason,
            't3_drop_candidate': t3_drop_candidate,
        }
        source_rows.append(row)

        if stale_over_7d:
            stale_rows.append({
                'source_id': sid,
                'name': entry['name'],
                'tier': entry['tier'],
                'kind': entry['kind'],
                'group': entry['group'],
                'items_30d': items_30d,
                'shadow_refs': shadow_refs,
                'last_published_at': last_published_at,
                'last_item_date': last_item_date.isoformat() if last_item_date else None,
                'days_since_last_item': days_since_last_item,
                'health_status': health_status,
                'health_reason': health_reason,
                'stale_reason': stale_reason,
            })

    source_rows.sort(
        key=lambda r: (
            _TIER_SORT_ORDER[r['tier']],
            0 if r['kind'] == 'channel' else 1,
            r['group'],
            r['source_id'],
        )
    )
    stale_rows.sort(
        key=lambda r: (
            _TIER_ALERT_ORDER[r['tier']],
            0 if r['days_since_last_item'] is None else 1,
            -(r['days_since_last_item'] or 0),
            r['source_id'],
        )
    )
    t3_candidates.sort(
        key=lambda r: (
            _PRIORITY_ORDER[r['priority']],
            r['items_30d'],
            r['shadow_refs'],
            r['source_id'],
        )
    )

    by_tier: dict[str, dict[str, Any]] = {}
    for tier in TIERS:
        rows_t = [r for r in source_rows if r['tier'] == tier]
        by_tier[tier] = {
            'label': TIER_LABELS[tier],
            'sources': len(rows_t),
            'enabled': sum(1 for r in rows_t if r['enabled']),
            'disabled': sum(1 for r in rows_t if not r['enabled']),
            'active_30d': sum(1 for r in rows_t if r['items_30d'] > 0),
            'items_30d': sum(r['items_30d'] for r in rows_t),
            'shadow_refs': sum(r['shadow_refs'] for r in rows_t),
            'stale_over_7d': sum(1 for r in rows_t if r['stale_over_7d']),
        }

    generated_dt = _parse_beijing_datetime(now) if now is not None else datetime.now(BEIJING)
    generated_at = (generated_dt or datetime.now(BEIJING)).isoformat(timespec='seconds')

    return {
        'schema': AUDIT_SCHEMA,
        'month': month,
        'generated_at': generated_at,
        'timezone': TIMEZONE,
        'read_only': True,
        'config_modified': False,
        'window': {
            'days': window_days,
            'start_date': window_start.isoformat(),
            'end_date': window_end.isoformat(),
            'stale_days_threshold': stale_days_threshold,
            't3_low_output_max_items': t3_low_output_max_items,
        },
        'inputs': {
            'channels_loaded': isinstance(channels_data, dict),
            'bloggers_loaded': isinstance(bloggers_data, dict),
            'health_available': health_available,
            'health_generated_at': health_generated_at,
            'archive_available': archive_available,
            'archive_days_scanned': archive_days_scanned,
            'archive_items_scanned': archive_items_scanned,
            'events_shadow_available': events_shadow_available,
            'events_shadow_files_scanned': events_shadow_files_scanned,
            'events_shadow_refs_total': sum(shadow_ref_counts.values()),
        },
        'warnings': warnings,
        'summary': {
            'total_sources': len(source_rows),
            'enabled_sources': sum(1 for r in source_rows if r['enabled']),
            'disabled_sources': sum(1 for r in source_rows if not r['enabled']),
            'total_items_30d': sum(r['items_30d'] for r in source_rows),
            'total_shadow_refs': sum(r['shadow_refs'] for r in source_rows),
            'stale_over_7d_count': len(stale_rows),
            't3_drop_candidate_count': len(t3_candidates),
            'by_tier': by_tier,
        },
        't3_drop_candidates': t3_candidates,
        'stale_over_7d': stale_rows,
        'sources': source_rows,
    }


def _md_cell(value: Any) -> str:
    if value is None or value == '':
        return '—'
    text = str(value).replace('\r\n', ' ').replace('\n', ' ').replace('|', '\\|')
    return text.strip() or '—'


def render_markdown(report: dict[str, Any]) -> str:
    """将审计报告渲染为清晰可读的阿欢月度决策卡 Markdown。"""
    month = report['month']
    win = report['window']
    inp = report['inputs']
    summary = report['summary']
    by_tier = summary['by_tier']

    archive_desc = (
        f'{inp["archive_days_scanned"]} 天 / {inp["archive_items_scanned"]} 条'
        if inp['archive_available']
        else '缺省或空目录（降级为 0）'
    )
    health_desc = (
        inp['health_generated_at'] or '可用'
        if inp['health_available']
        else '缺省（降级为 unknown）'
    )
    shadow_desc = (
        f'{inp["events_shadow_files_scanned"]} 文件 / {inp["events_shadow_refs_total"]} 次引用'
        if inp['events_shadow_available']
        else '未启用或目录缺省（优雅降级为 0）'
    )

    lines: list[str] = [
        f'# 拾光资讯月度源价值审计决策卡（{month}）',
        '',
        f'- **统计窗口**：`{win["start_date"]}` ~ `{win["end_date"]}`（近 {win["days"]} 天，{report["timezone"]}）',
        f'- **生成时间**：`{report["generated_at"]}`',
        '- **运行模式**：0-Token · 零外网 · 100% 只读（未自动改写任何配置文件）',
        f'- **输入快照**：公开归档 {archive_desc} ｜ 健康快照 {health_desc} ｜ 事件影子 {shadow_desc}',
    ]

    if report.get('warnings'):
        lines.append(f'- **输入告警**：{"；".join(_md_cell(w) for w in report["warnings"])}')

    lines.extend([
        '',
        '## 一、摘要统计（T1 / T2 / T3 硬分级）',
        '',
        (
            f'共审计 **{summary["total_sources"]}** 个源（启用 {summary["enabled_sources"]} / 停用 {summary["disabled_sources"]}），'
            f'近 {win["days"]} 天累计产出 **{summary["total_items_30d"]}** 条，'
            f'事件影子引用 **{summary["total_shadow_refs"]}** 次；'
            f'断更 >{win["stale_days_threshold"]} 天 **{summary["stale_over_7d_count"]}** 个，'
            f'T3 下架建议 **{summary["t3_drop_candidate_count"]}** 个。'
        ),
        '',
        '| 分级 | 链路定义 | 源总数（启用/停用） | 近30天有产出 | 近30天条目数 | 事件影子引用 | 断更>7天 |',
        '|---|---|---:|---:|---:|---:|---:|',
    ])

    for tier in TIERS:
        t = by_tier[tier]
        lines.append(
            f'| **{tier}** | {_md_cell(t["label"])} | {t["sources"]}（{t["enabled"]}/{t["disabled"]}） '
            f'| {t["active_30d"]} | {t["items_30d"]} | {t["shadow_refs"]} | {t["stale_over_7d"]} |'
        )
    lines.append(
        f'| **合计** | 全部配置源 | {summary["total_sources"]}（{summary["enabled_sources"]}/{summary["disabled_sources"]}） '
        f'| {sum(by_tier[t]["active_30d"] for t in TIERS)} | {summary["total_items_30d"]} '
        f'| {summary["total_shadow_refs"]} | {summary["stale_over_7d_count"]} |'
    )

    lines.extend([
        '',
        '## 二、T3 低产出 / 零引用下架建议（需阿欢拍板）',
        '',
        '> 仅输出建议，绝不自动修改 `channels.json` 或 `bloggers.json`。确认删源/停用后再由阿欢拍板单独立项变更。',
        '',
    ])
    candidates = report.get('t3_drop_candidates') or []
    if not candidates:
        if not (inp['archive_available'] or inp['health_available'] or inp['events_shadow_available']):
            lines.append('_当前缺少归档、健康快照与事件影子观测数据，暂不生成 T3 下架建议。_')
        else:
            lines.append('_本月无满足下架建议阈值的 T3 登录/Cookie/扫码源。_')
    else:
        lines.extend([
            '| 优先级 | 平台 | 来源 | ID | 近30天产出 | 事件引用 | 最近产出日 | 健康状态 | 建议理由 |',
            '|---|---|---|---|---:|---:|---|---|---|',
        ])
        for c in candidates:
            prio = '高（优先）' if c['priority'] == 'high' else '中（观察）'
            reason_text = '；'.join(c['reasons'])
            lines.append(
                f'| {prio} | {_md_cell(c["group"])} | {_md_cell(c["name"])} | `{_md_cell(c["source_id"])}` '
                f'| {c["items_30d"]} | {c["shadow_refs"]} | {_md_cell(c["last_item_date"])} '
                f'| {_md_cell(c["health_status"])} | {_md_cell(reason_text)} |'
            )

    lines.extend([
        '',
        f'## 三、断更 >{win["stale_days_threshold"]} 天清单',
        '',
    ])
    stale_rows = report.get('stale_over_7d') or []
    if not stale_rows:
        if not (inp['archive_available'] or inp['health_available']):
            lines.append('_当前缺少归档与健康快照观测数据，暂未检出断更源。_')
        else:
            lines.append(f'_无启用源断更超过 {win["stale_days_threshold"]} 天。_')
    else:
        lines.extend([
            '| 分级 | 分组 | 来源 | ID | 近30天产出 | 最近产出日 | 断更天数 | 健康状态 | 说明 |',
            '|---|---|---|---|---:|---|---:|---|---|',
        ])
        for s in stale_rows:
            gap = f'{s["days_since_last_item"]}' if s['days_since_last_item'] is not None else f'≥{win["days"]}'
            lines.append(
                f'| **{s["tier"]}** | {_md_cell(s["group"])} | {_md_cell(s["name"])} | `{_md_cell(s["source_id"])}` '
                f'| {s["items_30d"]} | {_md_cell(s["last_item_date"])} | {gap} '
                f'| {_md_cell(s["health_status"])} | {_md_cell(s["stale_reason"])} |'
            )

    lines.extend([
        '',
        '## 四、分级全表（T1 / T2 / T3）',
        '',
    ])
    for tier in TIERS:
        tier_rows = [r for r in report.get('sources') or [] if r['tier'] == tier]
        lines.extend([
            f'### {tier} · {TIER_LABELS[tier]}（{len(tier_rows)} 个）',
            '',
        ])
        if not tier_rows:
            lines.extend(['_无配置源。_', ''])
            continue
        lines.extend([
            '| 分组 | 来源 | ID | 链路方式 | 状态 | 近30天产出 | 活跃天数 | 事件引用 | 最近产出日 | 断更>7天 | 健康状态 |',
            '|---|---|---|---|---|---:|---:|---:|---|---|---|',
        ])
        for r in tier_rows:
            enabled_str = '启用' if r['enabled'] else '已停用'
            stale_str = '是' if r['stale_over_7d'] else '否'
            lines.append(
                f'| {_md_cell(r["group"])} | {_md_cell(r["name"])} | `{_md_cell(r["source_id"])}` '
                f'| {_md_cell(r["method"])} | {enabled_str} | {r["items_30d"]} | {r["active_days_30d"]} '
                f'| {r["shadow_refs"]} | {_md_cell(r["last_item_date"])} | {stale_str} '
                f'| {_md_cell(r["health_status"])} |'
            )
        lines.append('')

    return '\n'.join(lines).rstrip() + '\n'


def _atomic_write_text(path: Path, text: str) -> None:
    """在目标目录内创建临时文件、落盘并原子替换，避免半写入产物。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp')
    try:
        with tmp.open('w', encoding='utf-8', newline='\n') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def write_audit_reports(report: dict[str, Any], out_dir: Path | str) -> tuple[Path, Path]:
    """原子写出 source-audit-YYYY-MM.md 与 source-audit-YYYY-MM.json，返回 (md_path, json_path)。"""
    month = report['month']
    validate_month(month)
    target_dir = Path(out_dir)
    md_path = target_dir / f'source-audit-{month}.md'
    json_path = target_dir / f'source-audit-{month}.json'

    md_text = render_markdown(report)
    json_text = json.dumps(report, ensure_ascii=False, indent=2) + '\n'

    _atomic_write_text(json_path, json_text)
    _atomic_write_text(md_path, md_text)
    return md_path, json_path
