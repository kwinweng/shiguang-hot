"""编排：按 bloggers.json 逐平台、逐账号抓取 → items 信封 + platforms 状态；失败账号沿用上次成功内容。"""
import json
import os
import sys
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from rebang.contract.schema import ITEMS_SCHEMA, MT_LABEL, load_bloggers, validate_items_envelope
from rebang.health_time import observation_time

from . import X_STALE_HOURS
from . import jike as jike_mod
from . import weibo as weibo_mod
from . import youtube as yt_mod
from . import weread as weread_mod
from . import x as x_mod
from .x_inbox import read_inbox
from .common import (apply_translation, comment_translation_input, dedupe_wechat_items, iso,
                     normalize_overlong_title, parse_time, resolve_cached_quote_translation,
                     summary_of, translate_comments, translate_quote)
from .feed import FeedError, feed_posts
from .subscriptions import policies, policy_for, translate_preview

PRODUCER = 'bloggers'
ALL_PLATFORMS = ('blog', 'x', 'jike', 'weibo', 'wechat', 'youtube')
YOUTUBE_CACHE = Path(__file__).resolve().parents[2] / 'var' / 'rebang' / 'cache' / 'youtube-watch.json'

REASONS = {
    'jike_rsshub_unset': '即刻的公共 RSSHub 地址未配置',
    'jike_mirrors_down': '公共 RSSHub 实例这次都没取到即刻',
    'weibo_cookie_unset': '微博登录尚未配置',
    'weibo_cookie_expired': '微博 Cookie 已失效（接口不再返回 ok=1 或跳到登录页），站上保留上次内容；需重新登录副号换 Cookie',
    'weibo_fetch_failed': '微博接口这次没取到（网络或接口错误），站上保留上次内容',
    'wechat_weread_qr': '需要微信读书扫码登录，已准备好、等扫码',
    'wechat_weread_expired': '微信读书登录已失效，待重新扫码',
    'wechat_book_not_found': '微信读书里没搜到这个公众号',
    'wechat_api_error': '微信读书接口返回异常，站上保留上次内容',
    'wechat_fetch_failed': '微信读书本轮采集失败，站上保留上次内容',
    'x_dump_missing': '这次没有收到 X 博主的原始数据',
    'x_dump_stale': '公开 X 读取数据超过 36 小时未更新',
    'x_dump_error': 'X 导出响应报告错误',
    'x_dump_time_invalid': 'X 导出时间无效或缺失',
    'x_inbox_invalid': 'X 本地收件包无效或不可读',
    'x_handle_pending_sync': '该 X 博主已加入名单，待上游采集盒同步',
    'no_accounts': '本期名单为空',
    'youtube_pending_confirm': '频道名单待确认，确认前不抓',
    'youtube_unreachable': 'YouTube 订阅和频道页这次都没取到',
}


def default_http():
    from shiguang.ingest.http import FetchFailure, check, request
    from datetime import datetime, timezone

    def fetch(url):
        try:
            response = request(url, {'Accept': 'application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5'})
            check(response, datetime.now(timezone.utc))
        except FetchFailure as exc:
            raise FeedError(exc.code) from None
        return response.body
    return fetch


class Options:
    def __init__(self, x_dump=None, jike_rsshub=None, weibo_cookie_file=None, weibo_output=None,
                 limit=10, pause=1.0, translator=None, x_inbox=None):
        self.x_dump = x_dump
        self.x_inbox = x_inbox
        self.jike_rsshub = (jike_rsshub or '').rstrip('/') or None
        self.weibo_cookie_file = weibo_cookie_file
        self.weibo_output = weibo_output
        self.limit = limit
        self.pause = pause
        self.translator = translator


def _account(platform, account, status, items=(), error=None):
    row = {'handle': account['handle'], 'name': account['name'], 'status': status, 'count': len(items)}
    if error:
        row['error'] = error
        if error in REASONS:
            row['reason'] = REASONS[error]
    return row, list(items)


TRANSIENT_FEED_ERRORS = ('network', 'timeout')
RETRY_FEED_BACKOFF_SECONDS = 0.5


def _classify_weread_error(code):
    """按 WereadError 真实错误码分类，不把网络/超时/HTTP 鉴权或接口错误吞并为 parse。"""
    text = str(code or '').strip()
    if text == 'network':
        return 'network'
    if text in ('timeout', 'network_timeout'):
        return 'timeout'
    if text in ('http_401', 'http_403', 'redirect_blocked', 'blocked'):
        return 'blocked'
    if text in ('http_429', 'rate_limited'):
        return 'rate_limited'
    if text == 'http_5xx' or (text.startswith('http_5') and len(text) == 8 and text[5:].isdigit()):
        return 'http_5xx'
    if text == 'http_unknown' or (text.startswith('http_') and text[5:].isdigit()):
        return 'http_status'
    if text in ('cover_missing', 'content_time_missing', 'bad_encoding', 'no_headers') or text.endswith(('_not_json', '_not_object')):
        return 'parse'
    if text == 'api_error' or text.startswith('api_'):
        return 'wechat_api_error'
    return 'wechat_fetch_failed'


def _fetch_feeds(platform, accounts, http, fetched_at, opts, url_of, sleep):
    rows, items = [], []
    for index, account in enumerate(accounts):
        url = url_of(account)
        if index:
            sleep(opts.pause)
        try:
            try:
                raw = http(url)
            except (FeedError, TimeoutError, ConnectionError) as exc:
                code = exc.code if isinstance(exc, FeedError) else ('timeout' if isinstance(exc, TimeoutError) else 'network')
                retryable = (*TRANSIENT_FEED_ERRORS, 'http_5xx') if account.get('retry_feed') else TRANSIENT_FEED_ERRORS
                if code not in retryable:
                    raise
                backoff = max(opts.pause, 1) if account.get('retry_feed') else RETRY_FEED_BACKOFF_SECONDS
                sleep(backoff)
                raw = http(url)
            posts = feed_posts(raw, platform, account, fetched_at, opts.limit)
        except FeedError as exc:
            row, got = _account(platform, account, 'login_expired' if exc.code == 'blocked' and platform.get('login') else 'error',
                                error=exc.code)
        except TimeoutError:
            row, got = _account(platform, account, 'error', error='timeout')
        except ConnectionError:
            row, got = _account(platform, account, 'error', error='network')
        except Exception:  # 解析器意外：记为 error，不中断其它账号
            row, got = _account(platform, account, 'error', error='parse')
        else:
            row, got = _account(platform, account, 'ok' if posts else 'empty', posts)
        rows.append(row)
        items += got
    return rows, items


def _platform_blog(platform, http, fetched_at, opts, sleep):
    return _fetch_feeds(platform, platform['accounts'], http, fetched_at, opts, lambda a: a['feed'], sleep)


def _platform_jike(platform, http, fetched_at, opts, sleep):
    roots = jike_mod.roots_of(opts.jike_rsshub, platform)
    if not roots:
        return [_account(platform, a, 'not_configured', error='jike_rsshub_unset')[0] for a in platform['accounts']], []
    rows, items = [], []
    for index, account in enumerate(platform['accounts']):
        if index:
            sleep(opts.pause)
        try:
            body, root = jike_mod.fetch_account(http, roots, account, start=index)   # 账号错开起点，分摊到各实例
            posts = jike_mod.jike_posts(body, platform, account, fetched_at, opts.limit)
        except FeedError as exc:
            row, got = _account(platform, account, 'error', error='jike_mirrors_down')
            row['detail'] = exc.code
        except Exception:  # 解析器意外：记为 error，不中断其它账号
            row, got = _account(platform, account, 'error', error='parse')
        else:
            row, got = _account(platform, account, 'ok' if posts else 'empty', posts)
            row['via'] = root.split('://', 1)[-1]
        rows.append(row)
        items += got
    return rows, items


def _platform_wechat(platform, http, fetched_at, opts, sleep, prev_items=None):
    public = [a for a in platform['accounts'] if a.get('feed') and a.get('login') is False]
    rows, items = _fetch_feeds(platform, public, http, fetched_at, opts, lambda a: a['feed'], sleep)
    session_path = getattr(opts, 'weread_session', None)
    session = None
    if session_path:
        try:
            session = weread_mod.load_session(session_path)
        except Exception:   # 不在、目录不可进入、不安全或内容不对（含 `[]`/`null`）：当未配置，不能让整轮停掉
            session = None
    renew = None
    if session is not None:
        # 采集前续期一次（锁内重读、成功原子回写）；失败照旧用原会话，到期照旧标 login_expired，不让整轮失败
        try:
            get_for_verify = getattr(opts, 'weread_get', None) or weread_mod.http_json
            renewed, renew = weread_mod.refresh_session(
                session_path, session=session, renew=getattr(opts, 'weread_renew', None),
                verify=lambda s: weread_mod.confirm_user(s, get=get_for_verify))
            session = renewed or session
        except Exception:
            renew = 'renew_failed'
    books = weread_mod.load_books(getattr(opts, 'weread_books', None) or weread_mod.BOOKS_CACHE) if session else {}
    get = getattr(opts, 'weread_get', None) or weread_mod.http_json
    expired = False
    for account in platform['accounts']:
        if account in public:
            continue
        if session is None:
            rows.append(_account(platform, account, 'not_configured', error='wechat_weread_qr')[0])
            continue
        if expired:
            row = _account(platform, account, 'login_expired', error='wechat_weread_expired')[0]
            row['renew'] = renew
            rows.append(row)
            continue
        sleep(max(opts.pause, 2.0))   # 微信读书有频率限制，号与号之间至少隔 2 秒
        try:
            sid = f'{platform["id"]}-{account["handle"]}'
            posts, via = weread_mod.wechat_posts(
                account, platform, fetched_at, session, get=get,
                get_text=getattr(opts, 'weread_get_text', None), limit=opts.limit, cache=books,
                previous_items=(prev_items or {}).get(sid),
                content_budget=getattr(opts, 'weread_content_budget', weread_mod.CONTENT_BACKFILL_LIMIT),
                pause=max(opts.pause, weread_mod.CONTENT_BACKFILL_PAUSE),
                sleep=sleep,
            )
        except weread_mod.WereadError as exc:
            if exc.code == 'login_expired':
                expired = True
                row = _account(platform, account, 'login_expired', error='wechat_weread_expired')[0]
                row['renew'] = renew     # 只有短状态码（no_rt / renew_<码>），便于看为什么没续上
                rows.append(row)
            elif exc.code == 'book_not_found':
                rows.append(_account(platform, account, 'error', error='wechat_book_not_found')[0])
            else:
                error_code = _classify_weread_error(exc.code)
                row = _account(platform, account, 'error', error=error_code)[0]
                row['detail'] = exc.code
                rows.append(row)
            continue
        except Exception:
            rows.append(_account(platform, account, 'error', error='parse')[0])
            continue
        row, got = _account(platform, account, 'ok' if posts else 'empty', posts)
        row['via'] = via
        row['renew'] = renew
        rows.append(row)
        items += got
    if session is not None:
        weread_mod.save_books(books, getattr(opts, 'weread_books', None) or weread_mod.BOOKS_CACHE)
    order = [a['handle'] for a in platform['accounts']]
    rows.sort(key=lambda r: order.index(r['handle']))
    return rows, items


def _platform_weibo(platform, http, fetched_at, opts, sleep, now=None):
    """weibo.com ajax + 副号 Cookie。仅 mymblog 可判全平台 login_expired；失效时自动降级公共 RSSHub 镜像兜底并保持 login_expired 状态。"""
    if not weibo_mod.cookie_configured(opts.weibo_cookie_file):
        return [_account(platform, a, 'not_configured', error='weibo_cookie_unset')[0] for a in platform['accounts']], []
    try:
        cookie = weibo_mod.read_cookie(opts.weibo_cookie_file)
    except weibo_mod.WeiboError:
        return [_account(platform, a, 'not_configured', error='weibo_cookie_unset')[0] for a in platform['accounts']], []
    get = getattr(opts, 'weibo_get', None) or weibo_mod.http_json
    rsshub_http = getattr(opts, 'weibo_rsshub_http', None) or http
    rsshub_override = getattr(opts, 'weibo_rsshub', None)
    if rsshub_override is None and 'REBANG_WEIBO_RSSHUB' in os.environ:
        rsshub_override = os.environ.get('REBANG_WEIBO_RSSHUB')
    roots = weibo_mod.rsshub_roots(rsshub_override, platform)
    out_dir = Path(opts.weibo_output) if opts.weibo_output else None
    cache_path = out_dir / weibo_mod.CACHE_NAME if out_dir else None
    cache = weibo_mod.load_cache(cache_path) if cache_path else {}
    comments_cache_path = out_dir / weibo_mod.COMMENTS_CACHE_NAME if out_dir else None
    comments_cache = weibo_mod.load_comments_cache(comments_cache_path) if comments_cache_path else {}
    pause = max(opts.pause, weibo_mod.PAUSE)
    quote_budget = weibo_mod.QuoteLongtextBudget()
    comments_budget = weibo_mod.CommentsBudget()
    rows, items, expired = [], [], False

    def fallback_row(account, idx):
        row = _account(platform, account, 'login_expired', error='weibo_cookie_expired')[0]
        if not roots:
            return row, []
        try:
            body, root = weibo_mod.fetch_rsshub_account(rsshub_http, roots, account, start=idx)
            fb_posts = weibo_mod.rsshub_posts(body, platform, account, fetched_at, opts.limit)
        except (FeedError, weibo_mod.WeiboError, TimeoutError, ConnectionError, OSError, ValueError):
            return row, []
        if not fb_posts:
            return row, []
        row['count'] = len(fb_posts)
        row['run_count'] = len(fb_posts)
        row['fallback'] = 'rsshub'
        row['via'] = root.split('://', 1)[-1]
        row['reason'] = '微博 Cookie 已失效，已降级公共 RSSHub 镜像兜底（待重新登录副号恢复热评与完整采集）'
        return row, fb_posts

    for index, account in enumerate(platform['accounts']):
        if expired:
            if opts.pause:
                sleep(opts.pause)
            row, got = fallback_row(account, index)
            rows.append(row)
            items += got
            continue
        if index:
            sleep(pause)
        try:
            posts, cache = weibo_mod.fetch_account(account, cookie, get=get, sleep=sleep, cache=cache,
                                                   limit=opts.limit, raw_dir=out_dir, pause=pause,
                                                   quote_budget=quote_budget, now=now)
            weibo_mod.fetch_comments(posts, account, cookie, get=get, sleep=sleep, cache=comments_cache,
                                     budget=comments_budget, limit=opts.limit, pause=pause, now=now)
            got = weibo_mod.map_posts(posts, platform, account, fetched_at, cache, opts.limit, comments=comments_cache)
        except weibo_mod.WeiboError as exc:
            if exc.code == 'login_expired':
                expired = True
                print('weibo cookie expired: 微博 Cookie 已失效，尝试公共 RSSHub 镜像兜底，健康状态仍保持 login_expired', file=sys.stderr)
                row, fb_got = fallback_row(account, index)
                rows.append(row)
                items += fb_got
            else:
                row = _account(platform, account, 'error', error='weibo_fetch_failed')[0]
                row['detail'] = exc.code
                rows.append(row)
            continue
        except Exception:  # 解析器意外：记为 error，不中断其它账号
            rows.append(_account(platform, account, 'error', error='parse')[0])
            continue
        row, got = _account(platform, account, 'ok' if got else 'empty', got)
        rows.append(row)
        items += got
    if cache_path:
        try:
            weibo_mod.save_cache(cache_path, cache)
        except OSError:
            pass
    if comments_cache_path and (comments_cache or comments_cache_path.exists()):
        try:
            weibo_mod.save_comments_cache(comments_cache_path, comments_cache)
        except OSError:
            pass
    return rows, items


def _platform_youtube(platform, http, fetched_at, opts, sleep):
    cache_path = getattr(opts, 'youtube_cache', None) or YOUTUBE_CACHE
    cache = yt_mod.load_cache(cache_path)
    rss_retry = yt_mod.RssRetry()
    rows, items = [], []
    for index, account in enumerate(platform['accounts']):
        if index:
            sleep(opts.pause)
        if not yt_mod.valid_channel_id(account.get('handle')):
            rows.append(_account(platform, account, 'error', error='parse')[0])
            continue
        try:
            posts, via = yt_mod.channel_posts(
                http, platform, account, fetched_at, opts.limit, cache=cache, sleep=sleep, rss_retry=rss_retry,
            )
        except FeedError as exc:
            row, got = _account(platform, account, 'error', error='youtube_unreachable')
            row['detail'] = exc.code
        except Exception:
            row, got = _account(platform, account, 'error', error='parse')
        else:
            row, got = _account(platform, account, 'ok' if posts else 'empty', posts)
            row['via'] = via
        rows.append(row)
        items += got
    if platform['accounts']:
        yt_mod.save_cache(cache_path, cache)
    return rows, items


def _platform_x_inbox(platform, fetched_at, opts, now, prev_items):
    cached = (item for a in platform['accounts'] for item in prev_items.get(f'x-{a["handle"]}', ()))
    made, checked, successes, posts, error = read_inbox(opts.x_inbox, platform, now, fetched_at, opts.limit, cached)
    rows, items = [], []
    for account in platform['accounts']:
        handle = account['handle']
        got = posts.get(handle, [])
        if error:
            code = error
            status = 'not_configured' if code == 'x_dump_missing' else 'error'
            row, _ = _account(platform, account, status, error=code)
        elif handle not in checked:
            row, _ = _account(platform, account, 'not_configured', error='x_handle_pending_sync')
        elif not checked[handle]:
            row, _ = _account(platform, account, 'error', error='x_dump_error')
        else:
            row, _ = _account(platform, account, 'ok' if got else 'empty', got)
        if made is not None:
            row['dump_at'] = iso(made)
        if handle in successes:
            row['last_ok_at'] = iso(successes[handle])
        rows.append(row)
        items.extend(got)
    return rows, items


def _platform_x(platform, http, fetched_at, opts, sleep, now):
    dump = None
    if opts.x_dump:
        path = Path(opts.x_dump)
        dump = path if path.is_file() or (path.is_dir() and x_mod.dump_files(path)) else x_mod.latest_dump(path)
    if dump is None:
        return [_account(platform, a, 'not_configured', error='x_dump_missing')[0] for a in platform['accounts']], []
    made = observation_time(x_mod.dump_time(dump), now)
    accounts = platform['accounts']
    if made is None:
        return [_account(platform, a, 'error', error='x_dump_time_invalid')[0] for a in accounts], []
    if now - made > timedelta(hours=X_STALE_HOURS):
        rows = [_account(platform, a, 'error', error='x_dump_stale')[0] for a in accounts]
        for row in rows:
            row['dump_at'] = iso(made)
        return rows, []
    handles = [a['handle'] for a in accounts]
    failures = {}
    try:
        data, failures = x_mod.read_export(dump, handles)
        by_handle = x_mod.x_posts(data, platform, fetched_at, opts.limit)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, OverflowError):
        failures = {handle: failures.get(handle, 'parse') for handle in handles}
        by_handle = {}
    # 同目录下其它已写完、未过期的旧 dump 也读进来补：例程每 2 小时只搜最近 24 小时，旧 dump 里还有一天前的帖
    root = dump.parent if opts.x_dump and Path(opts.x_dump).is_dir() and dump != Path(opts.x_dump) else None
    for older in sorted(root.iterdir()) if root else []:
        if older == dump or not older.is_dir() or not (older / '_dump.json').exists():
            continue
        made_old = observation_time(x_mod.dump_time(older), now)
        if made_old is None or now - made_old > timedelta(hours=X_STALE_HOURS):
            continue
        try:
            data, old_failures = x_mod.read_export(older, handles)
            extra = x_mod.x_posts(data, platform, fetched_at, opts.limit)
        except (ValueError, OSError, KeyError, TypeError, AttributeError, OverflowError):
            continue
        for handle, posts in extra.items():
            if handle in old_failures:
                continue
            have = {i['id'] for i in by_handle.get(handle, [])}
            by_handle[handle] = by_handle.get(handle, []) + [i for i in posts if i['id'] not in have]
    for handle, posts in by_handle.items():
        by_handle[handle] = sorted(posts, key=lambda i: i.get('published_at') or '', reverse=True)[:opts.limit]
    rows, items = [], []
    for account in accounts:
        handle = account['handle']
        error = failures.get(handle)
        if error:
            row, got = _account(platform, account, 'error', error=error)
        else:
            got = by_handle.get(handle, [])
            row, got = _account(platform, account, 'ok' if got else 'empty', got)
        row['dump_at'] = iso(made)
        rows.append(row)
        items += got
    return rows, items


def _canonical_item_url(url, pid=None):
    """规范化帖子 URL 用于跨模式（如微博 RSSHub 降级 ↔ Cookie 正常模式）去重；空或非法返回空串。"""
    if not isinstance(url, str):
        return ''
    raw = url.strip()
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
    path = parts.path.rstrip('/') or '/'
    if pid == 'weibo' and host in ('weibo.com', 'www.weibo.com'):
        # 微博单帖唯一标识为 /<uid>/<mblogid>，忽略 http/https、www、追踪 query 与 fragment 差异
        return f'https://weibo.com{path}'
    default_port = 443 if scheme == 'https' else 80
    netloc = host if port in (None, default_port) else f'{host}:{port}'
    query = f'?{parts.query}' if parts.query else ''
    return f'{scheme}://{netloc}{path}{query}'


def _keep_recent(pid, rows, got, prev_items, limit):
    """X / YouTube / 微博 / 公众号：把上次的帖子并回来（同 id 或同规范化 url 优先保留本轮新抓的富数据版本，
    公众号额外按同账号规范化标题 + 24h 时间窗去重并优先保留含全文 blocks 的版本，按发布时间取最新 limit 条），
    有帖子就是 ok，`new` 记这次抓到的新帖数。只对正常读到的行做（status ok/empty）；stale/错误行由通用逻辑处理。"""
    fresh = {}
    for item in got:
        fresh.setdefault(item['source_id'], []).append(item)
    out = []
    for row in rows:
        sid = f'{pid}-{row["handle"]}'
        mine = [normalize_overlong_title(item) for item in fresh.get(sid, [])]
        if row['status'] in ('ok', 'empty'):
            ids = {i['id'] for i in mine}
            seen_urls = {u for i in mine if (u := _canonical_item_url(i.get('url'), pid))}
            old = []
            for item in prev_items.get(sid, []):
                if item['id'] in ids:
                    continue
                u = _canonical_item_url(item.get('url'), pid)
                if u and u in seen_urls:
                    continue
                if u:
                    seen_urls.add(u)
                old.append(normalize_overlong_title(item))
            combined = mine + old
            if pid == 'wechat':
                combined = dedupe_wechat_items(combined)
            merged = sorted(combined, key=lambda i: i.get('published_at') or '', reverse=True)[:limit]
            row['new'] = len(mine)
            row['count'] = len(merged)
            row['status'] = 'ok' if merged else 'empty'
            mine = merged
        out += mine
    return out


def _merge_x_observation(row, previous, items, now, fetched_at):
    """Update health independently of the already-selected inbox/cache cards."""
    old_at = observation_time(parse_time(previous.get('dump_at')), now)
    new_at = observation_time(parse_time(row.get('dump_at')), now)
    if old_at is not None and (new_at is None or old_at > new_at):
        row['dump_at'] = iso(old_at)
        code = row.get('error') or 'x_inbox_invalid'
        if code in ('x_dump_missing', 'x_dump_stale'):
            code = 'x_dump_stale' if now - old_at > timedelta(hours=X_STALE_HOURS) else 'x_dump_missing'
        row.update(status='error', error=code, reason=REASONS[code])
    row['last_ok_at'] = max(filter(None, (row.get('last_ok_at'), previous.get('last_ok_at'))), default=None)

    row['count'] = len(items)
    if row['status'] in ('ok', 'empty'):
        row['status'] = 'ok' if items else 'empty'
        row['new'] = sum(item['fetched_at'] == fetched_at for item in items)
    elif items:
        row['stale'] = True


def _aggregate(rows):
    statuses = {r['status'] for r in rows}
    if not rows:
        return 'empty'
    if 'ok' in statuses:
        return 'ok'
    if statuses == {'not_configured'}:
        return 'not_configured'
    if 'login_expired' in statuses:
        return 'login_expired'
    if 'error' in statuses:
        return 'error'
    if statuses <= {'empty', 'not_configured'}:
        return 'empty'
    return 'error'


def _backfill_cached_translation(item, cache):
    """Read completed body, summary and comment translations without scheduling work."""
    lang = item['lang']
    blogger = item['blogger']
    translation = dict(item.get('translation') or {})
    if not lang.startswith('zh'):
        title = item.get('title')
        body = item.get('body')
        summary = item.get('summary')
        title_hit = (cache.get(title, lang)
                     if title and (not translation.get('title') or translation.get('title') == title) else None)
        body_hit = cache.get(body, lang) if body and not translation.get('body') else None
        summary_hit = None
        if summary and not translation.get('summary'):
            if body_hit and summary == summary_of(body):
                translation['summary'] = summary_of(body_hit['zh'])
            else:
                summary_hit = cache.get(summary, lang)
                if summary_hit:
                    translation['summary'] = summary_hit['zh']
        if title_hit:
            translation['title'] = title_hit['zh']
        if body_hit:
            translation['body'] = body_hit['zh']
            translation.pop('body_pending', None)
        elif summary_hit and body and not translation.get('body'):
            translation['body_pending'] = True
        hit = title_hit or body_hit or summary_hit
        if hit:
            translation.setdefault('title', item.get('title') or '')
            translation.setdefault('summary', '')
            translation.setdefault('engine', hit['engine'])
            translation.setdefault('label', MT_LABEL)
            item = dict(item, translated=True, translation=translation)

    for key in ('quote', 'reply_to'):
        quote = blogger.get(key)
        state, payload = resolve_cached_quote_translation(quote, cache)
        if state == 'ready':
            updated_quote = dict(quote, text_zh=payload)
            updated_quote.pop('translation_status', None)
            blogger = dict(blogger, **{key: updated_quote})
            item = dict(item, blogger=blogger)
        elif state == 'retry_exhausted':
            updated_quote = dict(quote, translation_status='retry_exhausted')
            updated_quote.pop('text_zh', None)
            blogger = dict(blogger, **{key: updated_quote})
            item = dict(item, blogger=blogger)

    comments = blogger.get('comments') or []
    updated = None
    for index, comment in enumerate(comments):
        c_text, c_lang = comment_translation_input(comment)
        if not c_text:
            continue
        hit = cache.get(c_text, c_lang)
        if hit:
            if updated is None:
                updated = list(comments)
            updated[index] = dict(comment, text_zh=hit['zh'].strip())
    if updated is not None:
        item = dict(item, blogger=dict(blogger, comments=updated))
    return item


def run(platform_ids=ALL_PLATFORMS, http=None, now=None, previous=None, opts=None, sleep=time.sleep):
    from .common import now_bjt
    now = now or now_bjt()
    opts = opts or Options()
    http = http or default_http()
    fetched_at = iso(now)
    config = load_bloggers()
    prev_items = {}
    prev_accounts = {}
    for item in (previous or {}).get('items') or []:
        prev_items.setdefault(item['source_id'], []).append(item)
    for p in (previous or {}).get('platforms') or []:
        for a in p.get('accounts') or []:
            prev_accounts[(p['id'], a['handle'])] = a
    platforms, items = [], []
    weibo_attempted = False
    for platform in config['platforms']:
        pid = platform['id']
        if pid not in platform_ids:
            # 未选的平台：原样沿用上次结果（若有），保证 --platform 局部刷新不清空其它平台
            for prev in (previous or {}).get('platforms') or []:
                if prev['id'] == pid:
                    platforms.append(prev)
                    for a in prev.get('accounts') or []:
                        items += prev_items.get(f'{pid}-{a["handle"]}', [])
            continue
        if not platform['accounts']:
            platforms.append({'id': pid, 'name': platform['name'], 'status': 'empty', 'last_ok_at': None,
                              'reason': REASONS.get(platform.get('empty_reason'), REASONS['no_accounts']), 'accounts': []})
            continue
        handler = {'blog': _platform_blog, 'jike': _platform_jike, 'wechat': _platform_wechat,
                   'weibo': _platform_weibo, 'youtube': _platform_youtube}.get(pid)
        if pid == 'x':
            if opts.x_inbox:
                rows, got = _platform_x_inbox(platform, fetched_at, opts, now, prev_items)
            else:
                rows, got = _platform_x(platform, http, fetched_at, opts, sleep, now)
                got = _keep_recent(pid, rows, got, prev_items, opts.limit)
        elif pid == 'weibo':
            rows, got = _platform_weibo(platform, http, fetched_at, opts, sleep, now=now)
            weibo_attempted = any(row['status'] != 'not_configured' for row in rows)
            got = _keep_recent(pid, rows, got, prev_items, opts.limit)
        elif pid == 'wechat':
            rows, got = _platform_wechat(platform, http, fetched_at, opts, sleep, prev_items=prev_items)
            got = _keep_recent(pid, rows, got, prev_items, opts.limit)
        else:
            rows, got = handler(platform, http, fetched_at, opts, sleep)
            if pid == 'youtube':   # YouTube 公开页一轮只补得出几条：上次的留着
                got = _keep_recent(pid, rows, got, prev_items, opts.limit)
        got_by_source = {}
        for item in got:
            got_by_source.setdefault(item['source_id'], []).append(item)
        for row in rows:
            sid = f'{pid}-{row["handle"]}'
            prev = prev_accounts.get((pid, row['handle'])) or {}
            if pid == 'x' and opts.x_inbox:
                _merge_x_observation(row, prev, got_by_source.get(sid, []), now, fetched_at)
            elif row['status'] in ('ok', 'empty'):
                row['last_ok_at'] = fetched_at
            else:
                row['last_ok_at'] = prev.get('last_ok_at')
                fresh_fb = got_by_source.get(sid, []) if row.get('fallback') == 'rsshub' else []
                keep = row['status'] in ('error', 'login_expired') or row.get('error') in ('x_dump_missing', 'weibo_cookie_unset', 'wechat_weread_qr')
                kept = prev_items.get(sid, []) if keep else []
                if fresh_fb:
                    by_url = {u: i for i in kept if (u := _canonical_item_url(i.get('url'), pid))}
                    fresh_ids = {i['id'] for i in fresh_fb}
                    merged, used_urls = [], set()
                    for item in fresh_fb:
                        u = _canonical_item_url(item.get('url'), pid)
                        existing = by_url.get(u) if u else None
                        if existing is not None and existing['id'] not in fresh_ids:
                            merged.append(existing)
                        else:
                            merged.append(item)
                        if u:
                            used_urls.add(u)
                    for item in kept:
                        u = _canonical_item_url(item.get('url'), pid)
                        if item['id'] in fresh_ids or (u and u in used_urls):
                            continue
                        merged.append(item)
                    merged.sort(key=lambda i: i.get('published_at') or '', reverse=True)
                    merged = merged[:opts.limit]
                    row['count'] = len(merged)
                    got_by_source[sid] = merged
                elif kept:
                    kept = [normalize_overlong_title(item) for item in kept]
                    if pid == 'wechat':
                        kept = dedupe_wechat_items(kept)
                    row['stale'] = True  # 站上保留上次成功内容，并按 last_ok_at 标日期
                    row['count'] = len(kept)
                    got_by_source[sid] = kept
        for row in rows:
            items += got_by_source.get(f'{pid}-{row["handle"]}', [])
        status = _aggregate(rows)
        oks = [r['last_ok_at'] for r in rows if r.get('last_ok_at')]
        entry = {'id': pid, 'name': platform['name'], 'status': status,
                 'last_ok_at': max(oks) if oks else None, 'accounts': rows}
        reasons = sorted({r['error'] for r in rows if r.get('error') in REASONS})
        if reasons and status != 'ok':
            entry['reason'] = '；'.join(REASONS[r] for r in reasons)
            if any(r.get('fallback') == 'rsshub' for r in rows):
                entry['reason'] += '（已降级公共 RSSHub 镜像兜底）'
        platforms.append(entry)
    if 'wechat' in platform_ids and getattr(opts, 'localize_media', False):
        from . import media as media_mod
        fresh = [i for i in items if i.get('fetched_at') == fetched_at]
        opts.media_stats = media_mod.localize(fresh, getattr(opts, 'media_dir', None) or media_mod.MEDIA_DIR,
                                              **({'get': opts.media_get} if getattr(opts, 'media_get', None) else {}))
        media_mod.prune(items, getattr(opts, 'media_dir', None) or media_mod.MEDIA_DIR)
    if weibo_attempted and getattr(opts, 'localize_media', False):
        from . import media as media_mod
        weibo_items = [i for i in items if i['blogger']['platform'] == 'weibo']
        if weibo_items:   # 一条都没有（如 Cookie 没配）就不动已有文件
            mdir = getattr(opts, 'media_dir', None) or media_mod.MEDIA_DIR
            opts.weibo_media_stats = media_mod.localize_weibo(
                weibo_items, mdir, **({'get': opts.weibo_media_get} if getattr(opts, 'weibo_media_get', None) else {}))
            media_mod.prune(weibo_items, mdir, platform='weibo')
    translator = opts.translator
    cache = getattr(translator, 'cache', None) if getattr(translator, 'engine', None) != 'none' else None
    # Inbox normalization can shallow-copy an old card. Its blogger object stays shared
    # with the previous snapshot, including when both runs have the same fetched_at.
    previous_bloggers = {id(item['blogger']) for cards in prev_items.values() for item in cards}
    fresh = False
    queue_dirty = False
    preview_policies = policies(config)
    full_translate_accounts = {
        (p['id'], a['handle'])
        for p in config['platforms']
        for a in p['accounts']
        if a.get('full_translate') is True
    }
    from rebang.translate import text_key as translate_text_key
    from rebang.translate.pregate import is_translation_disabled, pregate_for_translator
    translation_disabled = is_translation_disabled(translator)
    pregate = getattr(opts, 'pregate', None)
    if pregate is None and not translation_disabled:
        pregate = pregate_for_translator(translator)
    enforce_active = (
        not translation_disabled
        and pregate is not None
        and pregate.mode == 'enforce'
        and not pregate.circuit_open
        and pregate.config is not None
    )
    for index, item in enumerate(items):
        blogger = item['blogger']
        pid = blogger['platform']
        if pid not in platform_ids:
            continue
        is_fresh = id(blogger) not in previous_bloggers and item.get('fetched_at') == fetched_at
        preview = policy_for(item, preview_policies)
        if preview:
            items[index] = translate_preview(item, preview, translator if is_fresh else None, cache, pregate=pregate)
            fresh |= is_fresh
        elif is_fresh:
            fresh = True
            orig_lang = str(item.get('lang') or '')
            from rebang.chinese_news import requires_chinese_release
            if item.get('lang', '').startswith('zh') and requires_chinese_release(item):
                item['lang'] = 'mul'
            full_blog = (
                pid == 'blog'
                and (pid, blogger.get('handle')) in full_translate_accounts
                and item.get('subscription_preview') is not True
            )
            # Blogs with explicit full_translate=true translate full body into 精读;
            # other blog/YouTube cards keep title+summary preview policy.
            fields = ('title', 'summary') if (pid == 'youtube' or (pid == 'blog' and not full_blog)) else ('title', 'summary', 'body')
            apply_translation(item, translator, fields, pregate=pregate, source_lang=orig_lang)
            enforced_skip = bool(
                not translation_disabled
                and pregate is not None
                and pregate.mode == 'enforce'
                and item.get('translation_skipped_reason')
            )
            if not enforced_skip:
                item.pop('translation_skipped_reason', None)
                translate_quote(item, translator)
                translate_comments(item, translator)
        elif cache is not None:
            updated_item = _backfill_cached_translation(item, cache)
            enforce_now = (
                enforce_active
                and pregate is not None
                and not pregate.circuit_open
                and pregate.config is not None
            )
            if not enforce_now and 'translation_skipped_reason' in updated_item:
                updated_item = {k: v for k, v in updated_item.items() if k != 'translation_skipped_reason'}
            items[index] = updated_item
            enforced_skip = bool(enforce_now and updated_item.get('translation_skipped_reason'))
            if getattr(translator, 'engine', None) == 'cache' and not enforced_skip:
                updated_blogger = updated_item['blogger']
                for key in ('quote', 'reply_to'):
                    state, payload = resolve_cached_quote_translation(updated_blogger.get(key), cache)
                    if state in ('needs_primary', 'needs_repair'):
                        q_text, q_lang = payload
                        if translate_text_key(q_text, q_lang) not in cache.pending:
                            cache.want(q_text, q_lang, kind='quote')
                            queue_dirty = True
        elif not enforce_active and 'translation_skipped_reason' in item:
            items[index] = {k: v for k, v in item.items() if k != 'translation_skipped_reason'}
    if pregate is not None and pregate.dirty:
        pregate.save()
    if translator is not None and (fresh or queue_dirty):
        translator.save()
    seen, unique = set(), []
    for item in items:
        if item['id'] not in seen:
            seen.add(item['id'])
            unique.append(normalize_overlong_title(item))
    unique = dedupe_wechat_items(unique)
    envelope = {'schema': ITEMS_SCHEMA, 'producer': PRODUCER, 'generated_at': fetched_at,
                'platforms': platforms, 'items': unique}
    return envelope


def write_atomic(path, envelope):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(envelope, ensure_ascii=False, indent=1), encoding='utf-8')
    os.replace(tmp, path)


def load_previous(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if not validate_items_envelope(data) else None
