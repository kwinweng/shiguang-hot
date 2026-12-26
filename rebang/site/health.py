"""Project collection snapshots into public, allowlisted diagnostics."""
import json
import re
import stat
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from rebang.bloggers import X_STALE_HOURS
from rebang.contract import HEALTH_SCHEMA, load_bloggers, load_channels, source_adapter
from rebang.health_time import observation_time
from rebang.site import telegram

STALE_HOURS = 48
WEIBO_FALLBACK_WINDOW = timedelta(hours=24)
WEIBO_FALLBACK_REASON = 'Cookie 已过期 · 当前由公开源兜底，无热评'
SUCCESS = ('ok', 'empty', 'cached')
UNCONFIGURED = (None, 'not_configured', 'not_fetched')
PRIORITY = ('login_expired', 'failed', 'stale', 'empty', 'not_configured', 'unknown', 'disabled', 'ok')
PLATFORM_ISSUE_STATUSES = frozenset(('login_expired', 'failed', 'stale', 'not_configured', 'unknown'))
DISPLAY_WINDOW = timedelta(days=14)
DISPLAY_WINDOW_EXEMPT_ADAPTERS = frozenset(('cookbook_registry',))
REASONS = {
    'blocked': '来源拒绝访问',
    'network': '网络连接失败',
    'timeout': '网络请求超时',
    'OSError': '网络或本地缓存不可用',
    'http_5xx': '来源服务暂时不可用',
    'http_status': '来源返回异常状态',
    'invalid_content': '来源内容无法解析',
    'parse': '来源内容无法解析',
    'rate_limited': '来源限制了请求频率',
    'jike_rsshub_unset': '即刻订阅尚未配置',
    'jike_mirrors_down': '即刻订阅服务暂时不可用',
    'weibo_cookie_unset': '微博登录尚未配置',
    'weibo_cookie_expired': '微博需要重新登录',
    'weibo_fetch_failed': '微博本轮采集失败',
    'wechat_weread_qr': '微信读书尚未扫码登录',
    'wechat_weread_expired': '微信读书需要重新登录',
    'wechat_book_not_found': '微信读书未找到此公众号',
    'wechat_api_error': '微信读书接口返回异常',
    'wechat_fetch_failed': '微信读书本轮采集失败',
    'x_dump_missing': '未收到 X 导出数据',
    'x_dump_error': 'X 导出响应报告错误',
    'x_dump_time_invalid': 'X 导出时间无效或缺失',
    'x_handle_pending_sync': '待上游采集盒同步名单',
    'youtube_unreachable': 'YouTube 订阅和频道页均不可用',
}


def _time(value, now):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return observation_time(moment, now)
    except (ValueError, OverflowError):
        return None


def _rank_time(value):
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (ValueError, OverflowError):
        return None
    return moment if moment.tzinfo is not None else None


def telegram_collection_failed(row):
    # Telegram 的 status 可反映保留条目，而不是本轮采集结果。
    return row.get('collection_ok') is False or bool(row.get('error'))


def _source_tie_break(row, kind):
    # 同一批内没有时间依据判定恢复，保留明确故障；同类状态再按内容稳定取舍。
    failed = row['status'] in ('error', 'login_expired') or (
        (kind or row.get('type')) == 'telegram' and telegram_collection_failed(row)
    )
    return failed, json.dumps(row, sort_keys=True)


def latest_rows(envelopes, key):
    """同一有效 ID 只取最新状态。没有有效 ID 的状态行各自保留。"""
    best, loose = {}, []
    kinds = ({s['id']: s['type'] for c in load_channels()['channels'] for s in c['sources']}
             | {sid: 'telegram' for sid in telegram.sources()}) if key == 'sources' else {}
    for order, (filename, envelope) in enumerate(envelopes):
        rows = envelope.get(key) if isinstance(envelope, dict) else None
        if not isinstance(rows, list):
            continue
        batch = _rank_time(envelope.get('generated_at'))
        # 抓取时间相同可能是两批共用同一份缓存。先比较信封时间；完全相同时按文件名稳定取舍。
        tie_break = (batch is not None, batch, filename) if key == 'sources' else (order,)
        for row in rows:
            if not isinstance(row, dict):
                continue
            status = row.get('status')
            if key == 'sources' and (not isinstance(status, str) or not status.strip()):
                continue
            when = _rank_time(row.get('fetched_at')) or batch
            rank = (when is not None, when, *tie_break)
            rid = row.get('id')
            if not isinstance(rid, str) or not rid.strip():
                loose.append((rank, None, row))
                continue
            previous = best.get(rid)
            if previous is None or rank > previous[0] or (
                rank == previous[0] and (
                    key != 'sources' or _source_tie_break(row, kinds.get(rid)) > _source_tie_break(previous[2], kinds.get(rid))
                )
            ):
                best[rid] = (rank, rid, row)
    return [(rid, row) for _, rid, row in sorted(list(best.values()) + loose, key=lambda t: t[0])]


def _iso(moment):
    return moment.isoformat(timespec='seconds') if moment else None


def _count(value, fallback=None):
    return value if type(value) is int and value >= 0 else fallback


def _sort(row):
    return (PRIORITY.index(row['status']), row['issue_since'] is None, row['issue_since'] or '')


def _weibo_has_recent_posts(items, now):
    if now is None:
        return False
    cutoff = now - WEIBO_FALLBACK_WINDOW
    for item in items or ():
        if not isinstance(item, dict):
            continue
        blogger = item.get('blogger')
        if not (isinstance(blogger, dict) and blogger.get('platform') == 'weibo'):
            continue
        published = _time(item.get('published_at'), now)
        if published is not None and published >= cutoff:
            return True
    return False


def weibo_recent_fallback_active(observed, items, now):
    """True when weibo is in login_expired state while RSSHub fallback produced posts within 24h."""
    if not isinstance(observed, dict) or now is None:
        return False
    accounts = [a for a in observed.get('accounts') or () if isinstance(a, dict)]
    has_rsshub_expired = (
        (observed.get('status') == 'login_expired' and observed.get('fallback') == 'rsshub')
        or any(a.get('status') == 'login_expired' and a.get('fallback') == 'rsshub' for a in accounts)
    )
    return has_rsshub_expired and _weibo_has_recent_posts(items, now)


def _row(source, observed, group, now, visible_count, *, kind, fallback_reason=None):
    if source.get('enabled') is False:
        return {'id': source['id'], 'name': source['name'], 'group': group, 'status': 'disabled',
                'last_ok_at': None, 'count': 0, 'run_count': None, 'reason': None, 'issue_since': None}
    raw = observed.get('status')
    code = observed.get('error')
    reason = REASONS.get(code) if isinstance(code, str) else None
    is_tg = kind == 'telegram'
    is_news = kind != 'blogger' and kind != 'x'
    tg_failed = is_tg and telegram_collection_failed(observed)
    last_value = observed.get('last_ok_at')
    last_ok = _time(last_value, now)
    fetched_value = observed.get('fetched_at') if is_news and not tg_failed else None
    fetched_at = _time(fetched_value, now)
    if last_value is None:
        # Ingest feeds use fetched_at for the cache timestamp even on network failure.
        last_ok = fetched_at
    dump_value = observed.get('dump_at') if kind == 'x' else None
    dump_at = _time(dump_value, now)
    invalid_time = ((last_value is not None and last_ok is None)
                    or (fetched_value is not None and fetched_at is None)
                    or (dump_value is not None and dump_at is None))
    freshness_at = dump_at if kind == 'x' else last_ok
    max_age = X_STALE_HOURS if kind == 'x' else STALE_HOURS
    count = _count(observed.get('count'), visible_count)
    run_count = None
    if not is_tg:
        inferred = _count(observed.get('new'), count) if raw in ('ok', 'empty') else None
        if raw in ('error', 'login_expired'):
            inferred = 0
        run_count = _count(observed.get('run_count', inferred))
    overdue = freshness_at is not None and now - freshness_at > timedelta(hours=max_age)
    if raw == 'login_expired':
        status, reason = 'login_expired', fallback_reason or reason or '登录已失效，需要重新登录'
    elif kind == 'x' and code == 'x_dump_stale':
        status, reason = ('stale', 'X 导出数据超过 36 小时未更新') if overdue else ('failed', REASONS['x_dump_time_invalid'])
    elif tg_failed or raw == 'error' or (kind == 'x' and code == 'x_dump_missing' and last_ok):
        status, reason = 'failed', reason or ('电报本轮采集失败' if is_tg else '本轮采集失败')
    elif raw in SUCCESS and invalid_time:
        status, reason = 'failed', '采集时间无效'
    elif raw in SUCCESS and overdue:
        status, reason = 'stale', f'超过 {max_age} 小时未更新采集数据'
    elif raw in SUCCESS and last_ok:
        status = 'empty' if is_news and visible_count == 0 else 'ok'
        if status == 'empty':
            count = 0
        reason = '本轮数据已采集，缓存写入失败' if observed.get('cache_warning') == 'write_failed' else None
    elif raw in SUCCESS or raw in UNCONFIGURED:
        status, reason = 'not_configured', reason or '尚无采集记录'
    else:
        status, reason = 'unknown', '采集状态无法识别'
    issue_since = freshness_at if status == 'stale' else last_ok if status in ('failed', 'login_expired', 'unknown') else None
    return {'id': source['id'], 'name': source['name'], 'group': group, 'status': status,
            'last_ok_at': _iso(last_ok), 'count': count, 'run_count': run_count, 'reason': reason,
            'issue_since': _iso(issue_since)}


def _group(platform_id, name, accounts):
    accounts.sort(key=_sort)
    real_issues = [a for a in accounts if a['status'] in PLATFORM_ISSUE_STATUSES]
    enabled = [a for a in accounts if a['status'] != 'disabled']
    if not accounts:
        status, affected, reason = 'not_configured', [], '尚未配置账号'
    elif real_issues:
        status = real_issues[0]['status']
        affected = real_issues
        reasons = {a['reason'] for a in affected}
        reason = f'{len(affected)} 个账号待检查' if len(reasons) > 1 else next(iter(reasons), None)
    elif not enabled:
        status, affected, reason = 'disabled', [], None
    elif all(a['status'] == 'empty' for a in enabled):
        status = 'empty'
        affected = enabled
        reasons = {a['reason'] for a in affected if a['reason']}
        reason = f'{len(affected)} 个账号待检查' if len(reasons) > 1 else next(iter(reasons), None)
    else:
        status, affected, reason = 'ok', [], None
    run_counts = [a['run_count'] for a in accounts if a['run_count'] is not None]
    return {'id': platform_id, 'name': name, 'group': '博主', 'accounts': accounts,
            'status': status,
            'last_ok_at': max((a['last_ok_at'] for a in accounts if a['last_ok_at']), default=None),
            'issue_since': min((a['issue_since'] for a in affected if a['issue_since']), default=None),
            'count': sum(a['count'] for a in accounts), 'run_count': sum(run_counts) if run_counts else None,
            'reason': reason}


def _platform(config, observed, now, counts, *, source_obs=None, window_counts=None, weibo_recent_24h=False):
    platform_id = config['id']
    records = {a['handle']: a for a in observed.get('accounts') or [] if isinstance(a, dict) and isinstance(a.get('handle'), str)}
    accounts = []
    if platform_id == 'telegram':
        source_obs = source_obs or {}
        window_counts = window_counts if window_counts is not None else {}
        for account in config['accounts']:
            handle = account['handle']
            source = {'id': handle, 'name': account['name']}
            obs = source_obs.get(handle) or records.get(handle, {})
            accounts.append(_row(source, obs, config['name'], now, window_counts.get(handle, 0), kind='telegram'))
        return _group(platform_id, config['name'], accounts)
    weibo_fallback = (
        platform_id == 'weibo'
        and weibo_recent_24h
        and any(rec.get('status') == 'login_expired' and rec.get('fallback') == 'rsshub' for rec in records.values())
    )
    for account in config['accounts']:
        handle = account['handle']
        source = {'id': f'{platform_id}-{handle}', 'name': account['name']}
        rec = records.get(handle, {})
        fb_reason = (
            WEIBO_FALLBACK_REASON
            if weibo_fallback and rec.get('status') == 'login_expired' and rec.get('fallback') == 'rsshub'
            else None
        )
        accounts.append(_row(source, rec, config['name'], now, counts[source['id']],
                             kind='x' if platform_id == 'x' else 'blogger', fallback_reason=fb_reason))
    grouped = _group(platform_id, config['name'], accounts)
    if weibo_fallback and grouped['status'] == 'login_expired':
        grouped['reason'] = WEIBO_FALLBACK_REASON
    return grouped


_TRANSLATE_LOG_TAIL_BYTES = 65536
_STORE_UNAVAILABLE_TEXT = 'private request store unavailable'
_HTTP_402_RE = re.compile(r'\bhttp(?:\s+error)?\s*[:=]?\s*402\b', re.I)
_TRANSLATE_EXIT_RE = re.compile(
    r'(?:\b(?:exit(?:\s+code|\s+status)?|rc|status|returned|exited(?:\s+with(?:\s+code|\s+status)?)?)\s*[:= ]\s*(\d+)'
    r'|退出码\s*[:：=]?\s*(\d+))',
    re.I,
)


def _pos_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _extract_json_object(line):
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
        obj = json.loads(candidate)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None


def _is_regular_file(path):
    if not path:
        return False
    try:
        return stat.S_ISREG(Path(path).lstat().st_mode)
    except OSError:
        return False


def _read_log_tail(path, max_bytes=_TRANSLATE_LOG_TAIL_BYTES):
    if not path:
        return False, ''
    try:
        target = Path(path)
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode):
            return False, ''
        with target.open('rb') as handle:
            start = max(0, info.st_size - max_bytes)
            if start:
                handle.seek(start)
            raw = handle.read(max_bytes)
        if start:
            _, _, raw = raw.partition(b'\n')
        return True, raw.decode('utf-8', errors='replace')
    except OSError:
        return False, ''


def check_translation_health(store_path=None, log_path=None, *, consecutive_threshold=2):
    """Read-only silent-failure check for translate request store and translate.log.

    Never creates, opens, or repairs the SQLite store, and emits only allowlisted
    fields without paths, URLs, or raw log lines.
    """
    request_store_present = _is_regular_file(store_path) if store_path is not None else None
    log_present, log_text = _read_log_tail(log_path) if log_path is not None else (False, '')
    consecutive_exit_2 = 0
    store_unavailable_count = 0
    http_402_count = 0
    last_event = None
    last_json_had_402 = False
    for raw_line in log_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        obj = _extract_json_object(line)
        if obj is not None:
            if 'error' in obj:
                err = str(obj.get('error') or '').lower()
                if _STORE_UNAVAILABLE_TEXT in err:
                    consecutive_exit_2 += 1
                    store_unavailable_count += 1
                    last_event = 'json_exit2'
                    last_json_had_402 = False
                elif _HTTP_402_RE.search(err):
                    consecutive_exit_2 += 1
                    http_402_count += 1
                    last_event = 'json_exit2'
                    last_json_had_402 = True
                else:
                    last_event = None
                    last_json_had_402 = False
                continue
            if 'done' in obj and any(key in obj for key in ('selected', 'failed', 'errors', 'stopped')):
                errors_map = obj.get('errors') if isinstance(obj.get('errors'), dict) else {}
                has_store_err = any(_STORE_UNAVAILABLE_TEXT in str(k).lower() for k in errors_map)
                has_http_402 = any(_HTTP_402_RE.search(str(k)) for k in errors_map)
                done = obj.get('done')
                selected = obj.get('selected')
                failed = obj.get('failed')
                stopped = obj.get('stopped')
                is_exit_2 = (
                    has_store_err
                    or has_http_402
                    or stopped == 'consecutive failures'
                    or (done == 0 and (_pos_int(selected) or _pos_int(failed)))
                )
                if is_exit_2:
                    consecutive_exit_2 += 1
                    if has_store_err:
                        store_unavailable_count += 1
                    if has_http_402:
                        http_402_count += 1
                    last_event = 'json_exit2'
                    last_json_had_402 = has_http_402
                elif _pos_int(done):
                    consecutive_exit_2 = 0
                    store_unavailable_count = 0
                    http_402_count = 0
                    last_event = 'ok'
                    last_json_had_402 = False
                else:
                    last_event = 'json_noop'
                    last_json_had_402 = False
                continue
        has_store_err = _STORE_UNAVAILABLE_TEXT in line.lower()
        has_http_402 = bool(_HTTP_402_RE.search(line))
        exit_match = _TRANSLATE_EXIT_RE.search(line)
        exit_code = int(exit_match.group(1) or exit_match.group(2)) if exit_match else None
        if exit_code == 0 and not has_store_err and not has_http_402:
            if last_event == 'json_noop':
                last_event = None
            else:
                consecutive_exit_2 = 0
                store_unavailable_count = 0
                http_402_count = 0
                last_event = 'ok'
            last_json_had_402 = False
        elif has_store_err:
            consecutive_exit_2 += 1
            store_unavailable_count += 1
            last_event = 'other_exit2'
            last_json_had_402 = False
        elif has_http_402:
            if last_event == 'json_exit2':
                if not last_json_had_402:
                    http_402_count += 1
                last_event = 'other_exit2'
            else:
                consecutive_exit_2 += 1
                http_402_count += 1
                last_event = 'other_exit2'
            last_json_had_402 = False
        elif exit_code == 2:
            if last_event == 'json_exit2':
                # Paired wrapper exit line for the immediately preceding JSON error/summary run.
                last_event = 'other_exit2'
            else:
                consecutive_exit_2 += 1
                last_event = 'other_exit2'
            last_json_had_402 = False
        else:
            last_event = None
            last_json_had_402 = False

    alerts = []
    reasons = []
    if request_store_present is False:
        alerts.append('request_store_missing')
        reasons.append('翻译私有请求库文件缺失')
    if store_unavailable_count > 0:
        alerts.append('private_request_store_unavailable')
        reasons.append(
            f'翻译日志连续出现私有请求库不可用（{store_unavailable_count} 次）'
            if store_unavailable_count > 1 else '翻译日志出现私有请求库不可用'
        )
    if consecutive_exit_2 >= consecutive_threshold:
        alerts.append('consecutive_exit_2')
        reasons.append(f'翻译连续退出码 2（{consecutive_exit_2} 次）')
    if http_402_count >= consecutive_threshold:
        alerts.append('upstream_402')
        reasons.append(f'翻译接口连续返回 402（{http_402_count} 次）')
    return {
        'status': 'alert' if alerts else 'ok',
        'alert': bool(alerts),
        'alerts': alerts,
        'reason': '；'.join(reasons) if reasons else None,
        'request_store_present': request_store_present,
        'log_present': log_present,
        'consecutive_exit_2': consecutive_exit_2,
        'store_unavailable_count': store_unavailable_count,
    }


def build_health(envelopes, items, now, *, translate_store_path=None, translate_log_path=None,
                 longform_points_dir=None):
    observations = {'sources': {}, 'platforms': {}}
    for key, rows in observations.items():
        for rid, observed in latest_rows(envelopes, key):
            if rid is not None:
                rows[rid] = observed
    counts = Counter(i['source_id'] for i in items)
    cutoff = now - DISPLAY_WINDOW
    tg_ids = set(telegram.sources())
    channels = load_channels()['channels']
    exempt_window_ids = {
        source['id']
        for channel in channels
        for source in channel['sources']
        if source_adapter(source) in DISPLAY_WINDOW_EXEMPT_ADAPTERS
    }
    window_counts = Counter(item['source_id'] for item in items
                            if (item['kind'] == 'news' or item['source_id'] in tg_ids
                                or (isinstance(item.get('blogger'), dict) and item['blogger'].get('platform') == 'telegram'))
                            and (published := _time(item.get('published_at'), now)) is not None
                            and (published >= cutoff or item['source_id'] in exempt_window_ids))
    weibo_recent_24h = _weibo_has_recent_posts(items, now)
    news = [_row(source, observations['sources'].get(source['id'], {}), channel['name'], now, window_counts[source['id']],
                 kind=source['type'])
            for channel in channels for source in channel['sources']]
    platforms = [_platform(platform, observations['platforms'].get(platform['id'], {}), now, counts,
                           source_obs=observations['sources'], window_counts=window_counts,
                           weibo_recent_24h=weibo_recent_24h)
                 for platform in load_bloggers()['platforms']]
    payload = {'schema': HEALTH_SCHEMA, 'generated_at': _iso(now), 'sources': sorted(news + platforms, key=_sort)}
    if translate_store_path is not None or translate_log_path is not None:
        payload['translation'] = check_translation_health(
            store_path=translate_store_path,
            log_path=translate_log_path,
        )
    if longform_points_dir is not None:
        try:
            from pathlib import Path
            from rebang.longform_points.ledger import STATUS_FILENAME, compute_zero_output_health

            lp_path = Path(longform_points_dir)
            lp_health = compute_zero_output_health(lp_path, now=now)
            if (
                lp_health.get('enabled')
                or lp_health.get('zero_output_streak_days', 0) > 0
                or _is_regular_file(lp_path / STATUS_FILENAME)
            ):
                payload['longform_points'] = lp_health
        except Exception:  # noqa: BLE001
            pass
    return payload
