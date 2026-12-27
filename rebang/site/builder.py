"""新版静态站构建。只用标准库。

输入（契约 rebang.items/1 与 rebang.hotsearch/1，见 docs/rebang-v1/CONTRACT.md）：
  var/rebang/in/*.json；该目录没有可用文件时改读 tests/fixtures/rebang/contract/。
输出（site-v11/）：
  index.html + 前端静态文件（拷自 web-v11/）
  data/meta.json、data/channel/<slug>/page-<n>.json（每页 30）、data/hotsearch.json（当前热搜）、
  data/hotsearch/index.json + data/hotsearch/<北京日期>.json（底栏「热搜」页按日期回看，每天最后一次成功抓取）、
  data/bloggers.json（平台/名单 + 每平台、每人最新几条）、data/blogger/<平台>/<all|h-xxxx>/page-<n>.json（「查看更多」全量分页）、
  data/x-handles.json（X 博主公网单点真源名单，供上游采集盒只读同步，零私密字段）、
  data/channel/<slug>/merged.json（频道内跨来源合并后被折叠的条目，深链/搜索仍能打开，见 rebang/site/dedup.py）、
  data/id-index.json，以及 rebang.archive.build(items, out_dir) 产出的 search-index。
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import inspect
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from itertools import chain
from pathlib import Path
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree as ET

from rebang.bloggers.common import dedupe_wechat_items, normalize_overlong_title
from rebang.bloggers.subscriptions import policies, policy_for
from rebang.chinese_news import is_full_translate_blog, orig_text_payload, public_bio, site_item
from rebang.contract import schema
from rebang.contract.finance_table import without_invalid_table_metadata
from rebang.site import telegram
from rebang.site.cross_mentions import build_cross_mentions
from rebang.site.dedup import fold
from rebang.site.health import (
    WEIBO_FALLBACK_REASON, _is_regular_file, build_health, latest_rows,
    telegram_collection_failed, weibo_recent_fallback_active,
)
from rebang.site.highlights import corroborated_ids
from rebang.site.legacy_bbc import resolution as legacy_bbc_resolution

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_IN = ROOT / 'var' / 'rebang' / 'in'
FIXTURE_DIR = ROOT / 'tests' / 'fixtures' / 'rebang' / 'contract'
WEB_DIR = ROOT / 'web-v11'
BEIJING = timezone(timedelta(hours=8))
PAGE_SIZE = 30
LEGACY_CHANNEL_KEYS = frozenset(schema.LEGACY_CHANNELS)
# 2026-12-19 item:841-B：google-blog 与 openai-blog 从 tech-ai 迁入 tools；
# 过渡期旧采集快照或归档里的旧 channel 统一重写为新频道，避免校验丢条。
SOURCE_CHANNEL_MIGRATIONS = {
    'google-blog': 'tools',
    'openai-blog': 'tools',
}
BANNER_MAX = 5
BANNER_WINDOW = timedelta(hours=36)  # 「当天最新」：只从本频道最新一条往前 36 小时内挑大图
BLOGGER_PREVIEW = 10   # 博主页每个平台 / 每个人先放几条，其余进「查看更多」
READ_PLATFORMS = frozenset(('wechat', 'blog'))
READ_LONG_POST_THRESHOLD = 800
X_HANDLES_SCHEMA = 'rebang.x-handles/1'
_X_HANDLE_RE = re.compile(r'^[A-Za-z0-9_]{1,15}$')
HOT_ARCHIVE_DIR = ROOT / 'var' / 'rebang' / 'hotsearch-archive'
BRIEF_ARCHIVE_DIR = ROOT / 'var' / 'rebang' / 'brief-archive'
LONGFORM_POINTS_ARCHIVE_DIR = ROOT / 'var' / 'rebang' / 'longform-points'
LEARN_MAP_LATEST_PATH = ROOT / 'var' / 'rebang' / 'learn-map' / 'issues' / 'latest.json'
LEARN_MAP_ENABLED_PATH = ROOT / 'var' / 'rebang' / 'learn-map' / 'ENABLED'
CHANNEL_DESC = {
    'current': '国内外正在发生的事',
    'finance': '市场、公司与宏观经济',
    'tech-ai': '科技公司与人工智能动态',
    'digital': '手机、电脑和消费电子',
    'tools': '大模型官博、Cookbook 与开源工具',
}
SOURCE_GROUP_NAMES = {
    'official-blog': '模型官方',
    'cookbook': 'Cookbook',
    'oss-tools': '开源工具',
}


def parse_time(value):
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def _sort_key(item):
    return parse_time(item.get('published_at')) or datetime.min.replace(tzinfo=timezone.utc)


_NEWS_OFFSET = re.compile(r'(?:Z|[+-](?:[01][0-9]|2[0-3])(?::?[0-5][0-9])?)\Z')


def _past_time(value, now):
    # fromisoformat silently normalizes offsets such as +07:60.
    if not isinstance(value, str) or not _NEWS_OFFSET.search(value):
        return None
    moment = parse_time(value)
    return moment if moment is not None and moment <= now else None


def _news_time_kind(item, now):
    """Derive public time_kind from original input before stripping published_at_verified.

    Strictly binary: 'published' only when published_at_verified is True and published_at
    is a valid non-future aware timestamp; otherwise 'first_seen'.
    """
    if item.get('published_at_verified') is True and _past_time(item.get('published_at'), now) is not None:
        return 'published'
    return 'first_seen'


def _news_order(item, now):
    published = _past_time(item.get('published_at'), now)
    fetched = _past_time(item.get('fetched_at'), now)
    if item.get('published_at_verified') is False:
        # Unverified articles must never use a fresher fetched_at to jump ahead of verified headlines.
        if published is not None and fetched is not None:
            moment = min(published, fetched)
        else:
            moment = published or fetched
    else:
        moment = published or fetched
    return (moment is not None, moment, item['id'])


def _shape_channel_pages(feed, *, page_size=PAGE_SIZE, source_cap=schema.DEFAULT_PAGE1_SOURCE_CAP,
                         curated_sources=frozenset(), curated_window_days=schema.DEFAULT_CURATED_WINDOW_DAYS,
                         now=None, order_keys=None):
    """Apply page-1 single-source cap and 14-day curated guarantee without dropping items."""
    if not feed:
        return paginate([], page_size)
    distinct_sources = {item.get('source_id') for item in feed}
    if len(distinct_sources) <= 1 or source_cap >= page_size:
        return paginate(feed, page_size)

    window = timedelta(days=curated_window_days)
    guaranteed = []
    seen_curated = set()
    if curated_sources and now is not None:
        for item in feed:
            sid = item.get('source_id')
            if sid not in curated_sources or sid in seen_curated:
                continue
            moment = (order_keys[item['id']][1] if order_keys and item['id'] in order_keys
                      else _past_time(item.get('published_at'), now))
            if moment is not None and now - moment <= window:
                guaranteed.append(item)
                seen_curated.add(sid)
                if len(guaranteed) >= page_size:
                    break

    reserved_ids = {item['id'] for item in guaranteed}
    counts = Counter(item.get('source_id') for item in guaranteed)
    remaining_slots = page_size - len(guaranteed)
    regular_pick = []
    for item in feed:
        if len(regular_pick) >= remaining_slots:
            break
        if item['id'] in reserved_ids:
            continue
        sid = item.get('source_id')
        if counts[sid] >= source_cap:
            continue
        regular_pick.append(item)
        counts[sid] += 1

    page1_ids = reserved_ids | {item['id'] for item in regular_pick}
    page1 = [item for item in feed if item['id'] in page1_ids]
    rest = [item for item in feed if item['id'] not in page1_ids]

    chunks = [page1]
    if rest:
        chunks.extend(rest[i:i + page_size] for i in range(0, len(rest), page_size))
    total = len(feed)
    return [
        {'page': n, 'pages': len(chunks), 'total': total, 'has_more': n < len(chunks), 'items': chunk}
        for n, chunk in enumerate(chunks, 1)
    ]


def _block_plain_text(block):
    if not isinstance(block, dict):
        return ''
    btype = block.get('type')
    if btype in ('p', 'h', 'quote', 'pre'):
        return str(block.get('text') or '')
    if btype in ('ul', 'ol'):
        items = block.get('items')
        return ''.join(str(x or '') for x in items) if isinstance(items, list) else ''
    return ''


def blogger_rhythm(item):
    """Single-source-of-truth rhythm classification matching web-v11/lib.js bloggerRhythmOf()."""
    if not isinstance(item, dict):
        return 'quick'
    blogger = item.get('blogger') or {}
    platform = str(blogger.get('platform') or '').lower()
    if platform == 'youtube':
        return 'video'
    if platform in READ_PLATFORMS:
        return 'read'
    translated = item.get('translated') is True and isinstance(item.get('translation'), dict)
    tr = item['translation'] if translated else {}
    title = str((tr.get('title') if translated else None) or item.get('title') or '')
    blocks = (tr.get('blocks') if translated else None) or item.get('blocks') or []
    if isinstance(blocks, list) and blocks:
        raw = ''.join(_block_plain_text(b) for b in blocks)
    else:
        body = (tr.get('body') if translated else None) or item.get('body')
        summary = (tr.get('summary') if translated else None) or item.get('summary')
        raw = str(body or summary or '')
    return 'read' if len(title.strip() + raw.strip()) > READ_LONG_POST_THRESHOLD else 'quick'


def is_good_image(image):
    """合格大图：有 http(s) 地址、已知宽高、短边 ≥240、宽高比 0.6–2.4（SPEC v0.10 §6.5）。"""
    if not isinstance(image, dict) or not image.get('url'):
        return False
    width, height = image.get('width'), image.get('height')
    if not (isinstance(width, int) and isinstance(height, int) and width > 0 and height > 0):
        return False
    if min(width, height) < 240:
        return False
    return 0.6 <= width / height <= 2.4


def select_banners(items, limit=BANNER_MAX, window=BANNER_WINDOW):
    """items 已按时间倒序。从最新一条往前 window 内挑带合格大图的，同图不重复，不够就少。"""
    if not items:
        return []
    newest = _sort_key(items[0])
    out, seen = [], set()
    for item in items:
        if len(out) >= limit:
            break
        if newest - _sort_key(item) > window:
            break
        image = item.get('image')
        if not is_good_image(image) or image['url'] in seen:
            continue
        seen.add(image['url'])
        out.append(item)
    return out


def paginate(items, size=PAGE_SIZE):
    """返回页列表；没有条目也有第 1 页（空列表、has_more=false）。"""
    chunks = [items[i:i + size] for i in range(0, len(items), size)] or [[]]
    total = len(items)
    return [{'page': n, 'pages': len(chunks), 'total': total, 'has_more': n < len(chunks), 'items': chunk}
            for n, chunk in enumerate(chunks, 1)]


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        return {'_error': f'{type(error).__name__}: {error}'}


def load_inputs(in_dir, use_fixture=False):
    """读输入目录里所有 json，按 schema 分成条目与热搜；目录没有可用条目时退回契约 fixture。"""
    report = {'dir': None, 'fallback_fixture': False, 'files': []}
    envelopes, hotsearch = [], None
    candidates = []
    if not use_fixture and in_dir and Path(in_dir).is_dir():
        candidates = sorted(Path(in_dir).glob('*.json'))
    usable = []
    for path in candidates:
        data = _read_json(path)
        if isinstance(data, dict) and data.get('schema') in (schema.ITEMS_SCHEMA, schema.HOTSEARCH_SCHEMA):
            usable.append((path, data))
        else:
            report['files'].append({'file': path.name, 'used': False,
                                    'error': data.get('_error') if isinstance(data, dict) else 'not an object'})
    if not any(d.get('schema') == schema.ITEMS_SCHEMA for _, d in usable):
        report['fallback_fixture'] = True
        usable = [(p, _read_json(p)) for p in sorted(FIXTURE_DIR.glob('*.json'))]
        report['dir'] = str(FIXTURE_DIR.relative_to(ROOT))
    else:
        report['dir'] = str(in_dir)
    for path, data in usable:
        if data.get('schema') == schema.ITEMS_SCHEMA:
            envelopes.append((path.name, data))
        elif data.get('schema') == schema.HOTSEARCH_SCHEMA:
            hotsearch = (path.name, data)
    return envelopes, hotsearch, report


def _source_content(item):
    # A previous translation is applicable only to an otherwise identical snapshot.
    return {key: value for key, value in item.items() if key not in ('fetched_at', 'translated', 'translation')}


def merge_items(envelopes, report, *, disputed_news=None, unverified_news=None, public_by_id=None, now=None):
    """校验 + 合并去重。同 id 取 fetched_at 较新的。
    新闻：同链接的不同 id 全部保留（交给 rebang/site/dedup.fold 在频道内折叠，id-index、搜索都能找到每个 id）；
    旧「今日重点」新闻同频道同 url 已有对应条目时仍去重，兼容旧输入的 id-index 行为。
    帖子（博主）：同 url 只留一条，规则不变。"""
    by_id = {}
    earlier = defaultdict(list)
    unverified_candidates = set()
    converted = []
    feed_sources = {
        s['id'] for channel in schema.load_channels()['channels']
        for s in channel['sources']
        if s['type'] == 'feed' or schema.source_adapter(s) in schema.DISCOVERY_ADAPTERS
    }
    tg_sources = telegram.sources()
    for name, envelope in envelopes:
        entry = {'file': name, 'producer': envelope.get('producer'), 'generated_at': envelope.get('generated_at'),
                 'items': 0, 'dropped': 0, 'errors': []}
        report['files'].append(entry)
        for index, item in enumerate(envelope.get('items') or []):
            if isinstance(item, dict):
                if item.get('kind') == 'news' and item.get('source_id') in tg_sources:
                    item = telegram.as_post(item, tg_sources[item['source_id']])
                    converted.append(item)
                else:
                    channel = item.get('channel')
                    source_id = item.get('source_id')
                    migrated_channel = (
                        SOURCE_CHANNEL_MIGRATIONS.get(source_id)
                        if item.get('kind') == 'news' and isinstance(source_id, str)
                        else None
                    )
                    legacy = isinstance(channel, str) and channel in LEGACY_CHANNEL_KEYS
                    source_migrated = migrated_channel is not None and channel != migrated_channel
                    internal_status = item.get('kind') == 'news' and 'body_status' in item
                    if legacy or source_migrated or internal_status:
                        item = item.copy()
                        if internal_status:
                            item.pop('body_status')  # 不参与公开校验、版本取舍或归档
                        if legacy:
                            item['channel'] = schema.canonical_channel(channel)
                        if source_migrated:
                            item['channel'] = migrated_channel
                        converted.append(item)  # 保持副本存活，避免未核实项的 id(item) 被复用
                blocks = item.get('blocks')
                clean_blocks = without_invalid_table_metadata(blocks)
                if clean_blocks is not blocks:
                    item = {**item, 'blocks': clean_blocks}
                    converted.append(item)
                normalized_post = normalize_overlong_title(item)
                if normalized_post is not item:
                    item = normalized_post
                    converted.append(item)
            errors = schema.validate_item(item, f'{name}#{index}')
            if errors:
                entry['dropped'] += 1
                if len(entry['errors']) < 5:
                    entry['errors'] += errors[:2]
                continue
            entry['items'] += 1
            if (unverified_news is not None and envelope.get('producer') == 'ingest'
                    and item['source_id'] in feed_sources and item.get('published_at_verified') is not True):
                unverified_candidates.add(id(item))
            old = by_id.get(item['id'])
            if old is None:
                by_id[item['id']] = item
                continue
            version = parse_time(item.get('fetched_at')) or _sort_key(item)
            previous = parse_time(old.get('fetched_at')) or _sort_key(old)
            if version == previous and item['kind'] == old['kind'] == 'news':
                # 同一条、同一版本时间但内容冲突，固定取舍，不能用输入顺序作互证。
                if item != old:
                    if disputed_news is not None:
                        disputed_news.add(item['id'])
                    if json.dumps(item, sort_keys=True) > json.dumps(old, sort_keys=True):
                        by_id[item['id']] = item
            elif version >= previous:
                by_id[item['id']] = item
                if disputed_news is not None:
                    disputed_news.discard(item['id'])
            earlier[item['id']].append(old if by_id[item['id']] is item else item)
    if unverified_news is not None:
        unverified_news.update(i['id'] for i in by_id.values() if id(i) in unverified_candidates)
    # 同发布时间按 id 升序决胜。
    items = sorted(sorted(by_id.values(), key=lambda i: str(i.get('id') or '')), key=_sort_key, reverse=True)
    highlight_src = schema.load_channels()['highlights']['source_id']
    by_url, out = {}, []
    preview_policies = policies()
    # Only validated renditions take part in public URL deduplication.
    for item in [i for i in items if i['source_id'] != highlight_src] + [i for i in items if i['source_id'] == highlight_src]:
        public = site_item(item, now=now)
        if public is None and item['id'] in earlier:
            same_source = _source_content(item)
            previous = sorted(earlier[item['id']],
                              key=lambda row: parse_time(row.get('fetched_at')) or _sort_key(row), reverse=True)
            for old in previous:
                if old.get('translated') is not True or _source_content(old) != same_source:
                    continue
                public = site_item({**item, 'translated': True, 'translation': old['translation']}, now=now)
                if public is not None:
                    break
        preview = policy_for(item, preview_policies)
        if public is not None and preview and not public.get('url'):
            public = None
        key = (item['kind'], item.get('channel'), item.get('url'))
        if preview:
            key += (item['source_id'],)
        folds_by_url = item['kind'] != 'news' or item['source_id'] == highlight_src
        if item.get('url') and public is not None:
            if key in by_url and folds_by_url:
                kept = by_url[key]
                if item.get('highlight'):
                    kept['highlight'] = True
                    kept.setdefault('highlight_date', item.get('highlight_date'))
                continue
            by_url.setdefault(key, public)
        if public is not None and public_by_id is not None:
            public_by_id[item['id']] = public
        out.append(item)
    # Historical WeChat snapshots (WeChat2RSS __biz=... + WeRead MP_WXS_...) deduplicate by
    # same account + normalized title + 24h window, preferring the copy carrying full blocks.
    publishable_wechat = [
        item for item in out
        if item.get('kind') == 'post'
        and (item.get('blogger') or {}).get('platform') == 'wechat'
        and (public_by_id is None or item['id'] in public_by_id)
    ]
    if len(publishable_wechat) > 1:
        kept_wechat_ids = {item['id'] for item in dedupe_wechat_items(publishable_wechat)}
        dropped_wechat_ids = {item['id'] for item in publishable_wechat} - kept_wechat_ids
        if dropped_wechat_ids:
            out = [item for item in out if item['id'] not in dropped_wechat_ids]
            if public_by_id is not None:
                for ident in dropped_wechat_ids:
                    public_by_id.pop(ident, None)
    return sorted(sorted(out, key=lambda i: str(i.get('id') or '')), key=_sort_key, reverse=True)


def build_hotsearch(hotsearch, report):
    config = schema.load_hotsearch()
    enabled = sorted([p for p in config['providers'] if p.get('enabled', True)], key=lambda p: p.get('order', 99))
    payload, errors, name = None, [], None
    if hotsearch:
        name, payload = hotsearch
        payload, errors = schema.check_hotsearch(payload)
    report['hotsearch'] = {'file': name, 'errors': errors[:5]}
    providers_in = {p['id']: p for p in payload['providers']} if payload is not None else {}
    invalid_envelope = bool(errors) and payload is None
    providers = []
    for provider in enabled:
        got = providers_in.get(provider['id'])
        if got is None:
            providers.append({'id': provider['id'], 'name': provider['name'], 'status': 'error' if invalid_envelope else 'empty',
                              'fetched_at': None, 'items': [], **({'error': 'invalid_input'} if invalid_envelope else {})})
        else:
            items = [public for row in got['items']
                     if (public := site_item({**row, 'kind': 'hotsearch'})) is not None]
            status = 'empty' if got['status'] == 'ok' and not items else got['status']
            public = {'id': provider['id'], 'name': provider['name'], 'status': status,
                      'fetched_at': got.get('fetched_at'), 'items': items}
            if got.get('error'):
                public['error'] = got['error'] if re.fullmatch(r'[a-z][a-z0-9_]{0,39}', got['error']) else 'collect_error'
            providers.append(public)
    return {'schema': schema.HOTSEARCH_SCHEMA, 'channel': config.get('channel', 'current'),
            'generated_at': (payload or {}).get('generated_at'),
            'providers': providers}


def blogger_key(handle):
    """博主分页目录名：handle 里有中文、UUID 等，统一成 h-<sha1 前 10 位>；平台全部用 all。"""
    return 'h-' + hashlib.sha1(str(handle).encode('utf-8')).hexdigest()[:10]


def _telegram_profiles(envelopes, posts, site):
    """提取电报 19 频道的头像（本地化 webp 优先）与中文安全简介，供个人主页流使用。"""
    tg_sources = telegram.sources()
    profiles = {}
    copied = 0
    for sid, row in latest_rows(envelopes, 'sources'):
        if sid not in tg_sources:
            continue
        prof = {}
        rel, n = _copy_local(row.get('avatar_local'), site)
        if rel:
            copied += n
            prof['avatar'] = rel
        elif isinstance(row.get('avatar'), str) and row['avatar']:
            prof['avatar'] = row['avatar']
        bio = public_bio(row.get('bio'), row.get('bio_zh'))
        if bio:
            prof['bio'] = bio
        if prof:
            profiles[sid] = prof
    for post in posts:
        b = post.get('blogger')
        if not isinstance(b, dict) or b.get('platform') != 'telegram':
            continue
        handle = b.get('handle')
        if handle in tg_sources and b.get('avatar') and not (profiles.get(handle) or {}).get('avatar'):
            profiles.setdefault(handle, {})['avatar'] = b['avatar']
    return profiles, copied


def _telegram_platform_status(envelopes):
    tg_sources = telegram.sources()
    if not tg_sources:
        return None
    obs = {sid: row for sid, row in latest_rows(envelopes, 'sources') if sid in tg_sources}
    if not obs:
        return None
    accounts = []
    for handle, cfg in tg_sources.items():
        row = obs.get(handle)
        if not row:
            continue
        status = row.get('status')
        if telegram_collection_failed(row):
            status = 'login_expired' if status == 'login_expired' else 'error'
        acc = {'handle': handle, 'name': cfg['name'], 'status': status}
        for key in ('count', 'last_ok_at'):
            if key in row and row[key] is not None:
                acc[key] = row[key]
        if status == 'error':
            acc['reason'] = '电报本轮采集失败'
        accounts.append(acc)
    if not accounts:
        return None
    oks = [a['last_ok_at'] for a in accounts if a.get('last_ok_at')]
    statuses = {a['status'] for a in accounts}
    overall = 'ok' if 'ok' in statuses else ('error' if 'error' in statuses else next(iter(statuses), None))
    return {'id': 'telegram', 'name': '电报', 'status': overall, 'last_ok_at': max(oks) if oks else None,
            'accounts': accounts}


def build_bloggers(posts, status=None, preview=BLOGGER_PREVIEW, *, telegram_profiles=None, now=None):
    """status：bloggers 生产者信封里的 platforms[]（每平台/每人 status、reason），有就并进来给前端显示真实空状态。
    返回 (bloggers.json 内容, 分页 {(平台, key): [帖子…]})。
    v4 L2a：bloggers.json 清空冗余内联 items（置为 []），在 platforms[].accounts[] 保留全平台账号的
    avatar/display_name/bio/total/key/status 元信息，所有帖子通过独立平台分页按需加载。"""
    status = {p.get('id'): p for p in (status or []) if isinstance(p, dict)}
    telegram_profiles = telegram_profiles or {}
    platforms, pages = [], {}
    for platform in schema.load_bloggers()['platforms']:
        mine = [p for p in posts if p['blogger']['platform'] == platform['id']]
        got = status.get(platform['id'], {})
        acc_status = {a.get('handle'): a for a in got.get('accounts') or [] if isinstance(a, dict)}
        weibo_fb = platform['id'] == 'weibo' and weibo_recent_fallback_active(got, mine, now)
        pages[(platform['id'], 'all')] = mine
        accounts = []
        for a in platform.get('accounts', []):
            theirs = [p for p in mine if p['blogger']['handle'] == a['handle']]
            key = blogger_key(a['handle'])
            pages[(platform['id'], key)] = theirs
            extra = {}
            if platform['id'] == 'telegram':
                prof = telegram_profiles.get(a['handle']) or {}
                if prof.get('avatar'):
                    extra['avatar'] = prof['avatar']
                if prof.get('bio'):
                    extra['bio'] = prof['bio']
            for p in theirs:
                b = p.get('blogger') or {}
                if not extra.get('avatar') and isinstance(b.get('avatar'), str) and b['avatar'].strip():
                    extra['avatar'] = b['avatar'].strip()
                if not extra.get('display_name') and isinstance(b.get('display_name'), str) and b['display_name'].strip():
                    extra['display_name'] = b['display_name'].strip()
                if not extra.get('bio'):
                    clean_bio = public_bio(b.get('bio'))
                    if clean_bio:
                        extra['bio'] = clean_bio
                if extra.get('avatar') and extra.get('display_name') and extra.get('bio'):
                    break
            if not extra.get('display_name'):
                fallback_name = a.get('name') or a.get('handle')
                if isinstance(fallback_name, str) and fallback_name.strip():
                    extra['display_name'] = fallback_name.strip()
            acc_obs = acc_status.get(a['handle'], {})
            acc_entry = {**{k: a[k] for k in ('handle', 'name', 'home') if k in a}, 'key': key, 'total': len(theirs),
                         **extra,
                         **{k: acc_obs[k] for k in ('status', 'count', 'error', 'reason', 'last_ok_at')
                            if k in acc_obs}}
            if weibo_fb and acc_obs.get('status') == 'login_expired' and acc_obs.get('fallback') == 'rsshub':
                acc_entry['reason'] = WEIBO_FALLBACK_REASON
                acc_entry['fallback'] = 'rsshub'
            accounts.append(acc_entry)
        plat_entry = {
            'id': platform['id'], 'name': platform['name'], 'login': bool(platform.get('login')),
            'icon': f'icons/{platform["id"]}.svg',
            'connected': bool(mine), 'count': len(mine), 'status': got.get('status') or ('ok' if mine else None),
            'reason': WEIBO_FALLBACK_REASON if weibo_fb else got.get('reason'),
            # When RSSHub fallback has delivered posts within 24h, omit stale cookie last_ok_at on
            # the public blogger chip payload so the UI does not show contradictory 「停更于 MM-DD」
            # while health.json retains status='login_expired' + issue_since for BI alerting.
            'last_ok_at': None if weibo_fb else got.get('last_ok_at'),
            'accounts': accounts,
        }
        if weibo_fb:
            plat_entry['fallback'] = 'rsshub'
        platforms.append(plat_entry)
    return ({'schema': 'rebang.site-bloggers/1', 'preview': 0, 'platforms': platforms, 'items': []}, pages)


def build_hot_archive(current, hot_in, data, report, archive_dir, today):
    """把这次的热搜快照按北京日期入档，再写出 data/hotsearch/index.json 与每天一份。"""
    from rebang.hotsearch import archive as hot_archive
    saved = hot_archive.save_snapshot(hot_in[1], archive_dir) if (hot_in and archive_dir) else None
    days = hot_archive.load_days(archive_dir, today=today) if archive_dir else []
    index = []
    for day, payload in days:
        shown = build_hotsearch(('archive', payload), {})
        _write(data / 'hotsearch' / f'{day}.json', {**shown, 'date': day})
        index.append({'date': day, 'generated_at': shown['generated_at'],
                      'providers': [{'id': p['id'], 'name': p['name'], 'status': p['status'], 'count': len(p['items'])}
                                    for p in shown['providers']]})
    _write(data / 'hotsearch' / 'index.json', {'schema': 'rebang.hotsearch-index/1', 'timezone': 'Asia/Shanghai',
                                               'today': today, 'current_at': current.get('generated_at'),
                                               'dates': index})
    report['hotsearch_archive'] = {'saved': saved, 'days': [d for d, _ in days]}


def build_brief_archive(data, report, archive_dir, today):
    """写出 data/brief/index.json 与近 7 天通过校验的每日简报；异常时安全降级不阻塞建站。"""
    try:
        from rebang.brief import write_brief_site_data
        summary = write_brief_site_data(data, archive_dir, today=today)
    except Exception as error:  # noqa: BLE001
        summary = {'days': [], 'latest_date': None, 'degraded': False, 'error': type(error).__name__}
    report['brief_archive'] = summary


def build_longform_points_archive(data, report, archive_dir, current_public, *, stamp, publication, today):
    """用当前公开正文逐条重验并重新序列化 data/longform-points.json；异常安全降级绝不阻断建站。"""
    try:
        from rebang.longform_points import write_longform_points_site_data
        summary = write_longform_points_site_data(
            data,
            archive_dir,
            current_public,
            stamp=stamp,
            publication=publication,
            today=today,
        )
    except Exception as error:  # noqa: BLE001
        summary = {
            'loaded': 0,
            'published': 0,
            'dropped_corrupt': 0,
            'dropped_stale': 0,
            'dropped_invalid': 0,
            'item_ids': [],
            'error': type(error).__name__,
        }
        _write(data / 'longform-points.json', {
            'schema': 'rebang.longform-points/1',
            'built_at': stamp.get('built_at'),
            'publication_id': publication.get('publication_id'),
            'items': {},
        })
    report['longform_points'] = summary
    return summary.get('item_ids') or []


def _round_effective_time_kind(item, now):
    if item.get('kind') == 'news':
        tk = item.get('time_kind')
        return tk if tk in ('published', 'first_seen') else 'first_seen'
    return 'published' if _past_time(item.get('published_at'), now) is not None else 'first_seen'


def _round_item_ts(item):
    return parse_time(item.get('published_at')) or parse_time(item.get('fetched_at')) or datetime.min.replace(tzinfo=timezone.utc)


def _round_author_key(item):
    b = item.get('blogger') or {}
    return f'{str(b.get("platform") or "").strip().lower()}:{str(b.get("handle") or "").strip().lower()}'


def _round_entry(item, *, slot, channel_names, now):
    is_post = item.get('kind') == 'post'
    b = item.get('blogger') or {}
    title = ''
    for key in ('title', 'summary', 'body'):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            line = val.strip().splitlines()[0].strip()
            title = line[:120] + ('…' if len(line) > 120 else '')
            break
    summary = (item.get('summary') or '').strip()
    source = (b.get('display_name') or b.get('handle') or item.get('source_name') or '') if is_post else (item.get('source_name') or item.get('source_id') or '')
    ch = None if is_post else item.get('channel')
    return {
        'id': item['id'],
        'kind': item.get('kind'),
        'slot': slot,
        'title': title or item['id'],
        'summary': summary[:180] + ('…' if len(summary) > 180 else ''),
        'source': str(source).strip(),
        'source_id': str(item.get('source_id') or '').strip(),
        'channel': ch,
        'channel_name': channel_names.get(ch) if ch else None,
        'platform': b.get('platform') if is_post else None,
        'author_key': _round_author_key(item) if is_post else None,
        'published_at': item.get('published_at') or item.get('fetched_at') or None,
        'time_kind': _round_effective_time_kind(item, now),
        'url': item.get('url') or None,
    }


def _load_today_brief_doc(data_dir, today):
    idx_path = data_dir / 'brief' / 'index.json'
    if not idx_path.is_file():
        return None
    try:
        idx = json.loads(idx_path.read_text(encoding='utf-8'))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(idx, dict) or idx.get('schema') != 'rebang.brief-index/1':
        return None
    if idx.get('degraded') is True or idx.get('latest_date') != today:
        return None
    doc_path = data_dir / 'brief' / f'{today}.json'
    if not doc_path.is_file():
        return None
    try:
        doc = json.loads(doc_path.read_text(encoding='utf-8'))
    except Exception:  # noqa: BLE001
        return None
    return doc if isinstance(doc, dict) and doc.get('schema') == 'rebang.brief/1' else None


def build_round(news_items, post_items, *, data_dir, today, now, channel_names, id_index, stamp, publication):
    """v4.0 L3：构建期单点确定性生成 data/round.json（≤5 条均衡导读）。

    规则：
    - 优先从当日在架简报选取；缺席或降级时按时间与来源确定性轮取。
    - 目标组成：2 不同频道（且不同 source_id）+ 2 不同作者且尽量不同平台博主 + 1 简报后新增/新鲜 time_kind=="published" 补位。
    - 某侧缺席如实少放，绝不拿同源或重复条目凑数。
    """
    news_by_id = {it['id']: it for it in news_items if it.get('id') in id_index}
    posts_by_id = {it['id']: it for it in post_items if it.get('id') in id_index}

    brief_doc = _load_today_brief_doc(data_dir, today)
    brief_generated_at = parse_time(brief_doc.get('generated_at')) if brief_doc else None
    brief_news = []
    brief_posts = []
    if brief_doc:
        seen_bn = set()
        for row in brief_doc.get('channels') or ():
            iid = row.get('item_id') if isinstance(row, dict) else None
            if iid in news_by_id and iid not in seen_bn:
                seen_bn.add(iid)
                brief_news.append(news_by_id[iid])
        seen_bp = set()
        for grp in brief_doc.get('groups') or ():
            if not isinstance(grp, dict):
                continue
            for row in grp.get('items') or ():
                iid = row.get('item_id') if isinstance(row, dict) else None
                if iid in posts_by_id and iid not in seen_bp:
                    seen_bp.add(iid)
                    brief_posts.append(posts_by_id[iid])

    def _fresh_sort(pool):
        # Deterministic sort: published before first_seen, newest timestamp first, id ascending tie-break.
        ordered = sorted(pool, key=lambda x: x['id'])
        ordered.sort(key=_round_item_ts, reverse=True)
        ordered.sort(key=lambda x: 0 if _round_effective_time_kind(x, now) == 'published' else 1)
        return ordered

    brief_news_ids = {x['id'] for x in brief_news}
    brief_post_ids = {x['id'] for x in brief_posts}
    news_pool = brief_news + _fresh_sort([it for it in news_by_id.values() if it['id'] not in brief_news_ids])
    post_pool = brief_posts + _fresh_sort([it for it in posts_by_id.values() if it['id'] not in brief_post_ids])

    picked = []
    used_ids = set()
    used_channels = set()
    used_news_sources = set()
    used_authors = set()
    used_platforms = set()
    used_brief = False

    # 1) Up to 2 distinct channels (and distinct source_id)
    for item in news_pool:
        if len(picked) >= 2:
            break
        iid = item['id']
        ch_slug = item.get('channel')
        src = str(item.get('source_id') or '')
        if iid in used_ids or not ch_slug or ch_slug in used_channels or (src and src in used_news_sources):
            continue
        used_ids.add(iid)
        used_channels.add(ch_slug)
        if src:
            used_news_sources.add(src)
        if iid in brief_news_ids:
            used_brief = True
        picked.append((item, 'channel'))

    # 2) Up to 2 distinct authors, preferring distinct platforms
    blogger_picked = 0
    for require_new_platform in (True, False):
        if blogger_picked >= 2:
            break
        for item in post_pool:
            if blogger_picked >= 2:
                break
            iid = item['id']
            akey = _round_author_key(item)
            plat = str((item.get('blogger') or {}).get('platform') or '')
            if iid in used_ids or akey in used_authors:
                continue
            if require_new_platform and blogger_picked > 0 and plat in used_platforms:
                continue
            used_ids.add(iid)
            used_authors.add(akey)
            if plat:
                used_platforms.add(plat)
            if iid in brief_post_ids:
                used_brief = True
            picked.append((item, 'blogger'))
            blogger_picked += 1

    # 3) 1 fill slot: post-brief / fresh time_kind=="published" from an unused source/author
    if len(picked) < 5:
        fill_candidates = []
        for item in chain(news_by_id.values(), posts_by_id.values()):
            iid = item['id']
            if iid in used_ids:
                continue
            if _round_effective_time_kind(item, now) != 'published':
                continue
            if item.get('kind') == 'news':
                src = str(item.get('source_id') or '')
                if src and src in used_news_sources:
                    continue
            else:
                if _round_author_key(item) in used_authors:
                    continue
            fill_candidates.append(item)

        if fill_candidates:
            # Stable multi-key deterministic sort: post-brief > unused channel/platform > newer ts > id asc.
            ranked = sorted(fill_candidates, key=lambda x: x['id'])
            ranked.sort(key=_round_item_ts, reverse=True)
            ranked.sort(key=lambda x: (
                0 if (brief_generated_at is not None and _round_item_ts(x) > brief_generated_at) else 1,
                0 if (
                    (x.get('kind') == 'news' and x.get('channel') not in used_channels)
                    or (x.get('kind') == 'post' and (x.get('blogger') or {}).get('platform') not in used_platforms)
                ) else 1,
            ))
            best = ranked[0]
            used_ids.add(best['id'])
            picked.append((best, 'fill'))

    return {
        'schema': 'rebang.round/1',
        **publication,
        **stamp,
        'source': 'brief' if used_brief else 'fallback',
        'brief_date': brief_doc.get('date') if (brief_doc and used_brief) else None,
        'done_label': '本轮已看完',
        'items': [_round_entry(item, slot=slot, channel_names=channel_names, now=now) for item, slot in picked],
    }


def _resolve_local_path(local):
    """相对 path 按仓库根目录或当前目录解析，避免在别的 worktree 建站时把图丢掉。"""
    raw = Path(str((local or {}).get('path') or ''))
    rel = str((local or {}).get('rel') or '').replace('\\', '/').lstrip('/')
    candidates = [raw]
    if not raw.is_absolute():
        roots = [Path.cwd(), Path(__file__).resolve().parents[2]]
        candidates += [root / raw for root in roots]
        if rel and '..' not in rel.split('/'):
            candidates += [root / rel for root in roots]
    for cand in candidates:
        if cand.is_file():
            return cand
    return raw


def _copy_local(local, site):
    """bloggers 给的本地副本 {path, rel} → 复制进 site/media/<rel>，返回 (站内相对地址, 是否新复制)；不合法/文件不在返回 (None, 0)。"""
    if not isinstance(local, dict):
        return None, 0
    src = _resolve_local_path(local)
    rel = str(local.get('rel') or '').replace('\\', '/').lstrip('/')
    if not (src.is_file() and rel and '..' not in rel.split('/')):
        return None, 0
    rel = rel if rel.startswith('media/') else 'media/' + rel
    dest = site / rel
    if dest.exists():
        return rel, 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    return rel, 1


def _localize_media_entries(media_list, site):
    copied = 0
    for m in media_list or []:
        if not isinstance(m, dict):
            continue
        for key, field in (('local', 'url'), ('preview_local', 'preview_url')):
            local = m.pop(key, None)
            rel, n = _copy_local(local, site)
            if rel:
                copied += n
                if field == 'url':
                    m['orig_url'] = m.get('url')
                m[field] = rel
                for dim in ('width', 'height'):
                    if field == 'url' and isinstance(local.get(dim), int) and local[dim] > 0:
                        m[dim] = local[dim]
    return copied


def _localize_blogger_media(blogger, site):
    """微博：media[i].local（图）/ preview_local（视频封面）/ avatar_local（头像）及 quote.avatar_local / quote.media[*] → 站内副本。
    没有本地副本的保持原地址（微博 quote 头像若未本地化且指向 sinaimg.cn 则剥离，交前端降级首字圆标防 403）。返回复制张数。"""
    if not isinstance(blogger, dict):
        return 0
    copied = _localize_media_entries(blogger.get('media'), site)
    rel, n = _copy_local(blogger.pop('avatar_local', None), site)
    if rel:
        copied += n
        blogger['avatar'] = rel
    quote = blogger.get('quote')
    if isinstance(quote, dict):
        if isinstance(quote.get('media'), list):
            copied += _localize_media_entries(quote['media'], site)
        q_rel, q_n = _copy_local(quote.pop('avatar_local', None), site)
        if q_rel:
            copied += q_n
            quote['avatar'] = q_rel
        elif blogger.get('platform') == 'weibo' and 'sinaimg.cn' in str(quote.get('avatar') or ''):
            quote.pop('avatar', None)
    return copied


def localize_images(items, site):
    """ingest 给的本地图（image_local{path, rel?, width, height}）复制进 site/media/，改写成站内相对地址 image。
    已有网络图 image.url 的不动；文件不在就当无图（不编图）。返回复制张数。"""
    copied = 0
    for item in items:
        for block in item.get('blocks') or []:
            if block.get('type') != 'img':
                continue
            local = block.pop('local', None)
            src = _resolve_local_path(local)
            rel = str((local or {}).get('rel') or '').replace('\\', '/').lstrip('/')
            if local and src.is_file() and rel and '..' not in rel.split('/'):
                rel = rel if rel.startswith('media/') else 'media/' + rel
                dest = site / rel
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dest)
                    copied += 1
                block['src'] = rel
                for dim in ('width', 'height'):
                    if isinstance(local.get(dim), int) and local[dim] > 0:
                        block[dim] = local[dim]
            elif 'mmbiz.qpic.cn' in str(block.get('src')):
                block['missing'] = True     # 公众号图床拒绝外站引用，没存下本地副本就如实说没有
        copied += _localize_blogger_media(item.get('blogger'), site)
        local = item.pop('image_local', None)
        if item.get('image') or not isinstance(local, dict):
            continue
        src = _resolve_local_path(local)
        if not src.is_file():
            continue
        rel = str(local.get('rel') or '').replace('\\', '/').lstrip('/')
        if not rel or '..' in rel.split('/'):
            rel = f'media/x/{hashlib.sha1(str(src).encode()).hexdigest()[:16]}{src.suffix.lower()}'
        if not rel.startswith('media/'):
            rel = 'media/' + rel
        dest = site / rel
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
            copied += 1
        image = {'url': rel}
        for dim in ('width', 'height'):
            if isinstance(local.get(dim), int) and local[dim] > 0:
                image[dim] = local[dim]
        if local.get('alt'):
            image['alt'] = str(local['alt'])
        item['image'] = image
    return copied


def source_status(envelopes):
    """按频道列出最新状态中取不到的来源，供公开频道列表使用。"""
    out = {}
    channels = set(schema.channel_slugs())
    tg_sources = telegram.sources()
    configured = {s['id']: s for c in schema.load_channels()['channels'] for s in c['sources']}
    for sid, source in latest_rows(envelopes, 'sources'):
        if sid in tg_sources or source.get('type') == 'telegram':
            continue
        config = configured.get(sid, {})
        status = source['status']
        if config.get('enabled') is False or status in ('ok', 'empty'):
            continue
        raw_channel = source.get('channel')
        channel = SOURCE_CHANNEL_MIGRATIONS.get(sid) or (
            schema.canonical_channel(raw_channel) if isinstance(raw_channel, str) else None
        )
        if channel not in channels:
            channel = schema.source_channel(sid)
        name = source.get('name')
        name = name if isinstance(name, str) and name.strip() else sid
        if channel is None or name is None:
            continue
        row = {'id': sid, 'name': name, 'status': status}
        fetched_at = source.get('fetched_at')
        if isinstance(fetched_at, str) and parse_time(fetched_at) is not None:
            row['fetched_at'] = fetched_at
        out.setdefault(channel, []).append(row)
    return out


def _build_orig_projections(id_index, source_by_id, public_by_id, preview_policies=None):
    """Build per-item plain-text original files exclusively for eligible translated items in id_index."""
    orig_refs = {}
    orig_files = {}
    for ident in sorted(id_index):
        payload = orig_text_payload(
            source_by_id.get(ident),
            public_by_id.get(ident),
            preview_policies=preview_policies,
        )
        if payload is None:
            continue
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        orig_ref = hashlib.sha256(f'{ident}\0{canonical}'.encode('utf-8')).hexdigest()[:32]
        orig_refs[ident] = orig_ref
        orig_files[orig_ref] = canonical
    return orig_refs, orig_files


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')


def _asset_url(site, name):
    version = hashlib.sha256((site / name).read_bytes()).hexdigest()[:12]
    return f'{name}?v={version}'


def _inject_static_assets(site):
    """从暂存目录中的文件字节生成 index.html 的 CSS 和 JS 版本。"""
    index = site / 'index.html'
    if not index.exists():
        return
    html = index.read_text(encoding='utf-8')
    for attr, name in (('href', 'app.css'), ('src', 'lib.js'), ('src', 'health.js'), ('src', 'app.js')):
        reference = f'{attr}="{name}"'
        if reference in html:
            html = html.replace(reference, f'{attr}="{_asset_url(site, name)}"')
    if '<!--FEATURES-->' in html:
        features = sorted(path for path in (site / 'features').glob('*.js') if path.is_file())
        tags = '\n'.join(f'<script src="{_asset_url(site, path.relative_to(site).as_posix())}"></script>'
                         for path in features)
        html = html.replace('<!--FEATURES-->', tags)
    index.write_text(html, encoding='utf-8')


def _run_archive(items, out_dir, report, *, telegram_posts=None):
    try:
        import importlib
        archive = importlib.import_module('rebang.archive')  # history 分支提供
    except ImportError:
        report['archive'] = 'skipped: rebang.archive 未合入'
        return
    builder = getattr(archive, 'build', None)
    if not callable(builder):
        report['archive'] = 'skipped: rebang.archive.build 不存在'
        return
    options = {'public_telegram': telegram_posts} if telegram_posts else {}
    builder(items, out_dir, summarize_history=False, **options)
    report['archive'] = 'ok'


def _archive_item(item):
    private = ('fold_preferred', 'published_at_verified', 'feed_attribution')
    if any(key in item for key in private):
        return {key: value for key, value in item.items() if key not in private}
    return item


def _public_news(item, marked, day, *, time_kind=None):
    public = {key: value for key, value in _archive_item(item).items()
              if key not in ('highlight', 'highlight_date')}
    if time_kind is not None:
        public['time_kind'] = time_kind
    if public.get('merged'):
        # Only this build has verified the full records; a legacy ref carries title, not summary.
        public['merged'] = [{**ref, 'chinese_release': True} for ref in public['merged']]
    if item['id'] in marked:
        public.update(highlight=True, highlight_date=day)
    return public


_NON_XML_TEXT = re.compile(r'[^\x09\x0a\x0d\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]')


def _public_home(value):
    message = 'public_base must be an absolute HTTP(S) URL without credentials, query, or fragment'
    if not isinstance(value, str) or any(ch.isspace() or ord(ch) < 32 or ch in '\\?#\x7f' for ch in value):
        raise ValueError(message)
    try:
        base = urlsplit(value)
        host = (base.hostname or '').encode('idna').decode('ascii')
        port = base.port
    except (ValueError, UnicodeError):
        raise ValueError(message) from None
    if (base.scheme not in ('http', 'https') or not host or port == 0 or base.username is not None
            or (not base.netloc.startswith('[') and not all(
                re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?', label)
                for label in host.removesuffix('.').split('.')))):
        raise ValueError(message)
    return base.geturl().rstrip('/') + '/'


def _write_exports(out, items, public_base):
    if not public_base:
        return
    home = _public_home(public_base)
    rss = ET.Element('rss', version='2.0')
    channel = ET.SubElement(rss, 'channel')
    for field, value in (('title', '拾光资讯'), ('link', home), ('description', '拾光资讯最新公开条目')):
        ET.SubElement(channel, field).text = value
    for item in sorted(items, key=_sort_key, reverse=True)[:50]:
        entry = ET.SubElement(channel, 'item')
        link = home + '#/item/' + quote(item['id'], safe=':')
        title = item['title'] or item['summary'] or item['body'].split('\n', 1)[0]
        for field, value in (('title', title), ('link', link), ('guid', link),
                             ('description', item['summary']), ('pubDate', format_datetime(parse_time(item['published_at'])))):
            ET.SubElement(entry, field).text = _NON_XML_TEXT.sub(' ', value)
    ET.ElementTree(rss).write(out / 'rss.xml', encoding='utf-8', xml_declaration=True)
    # Routes are fragments of one document, not crawlable Sitemap URLs.
    sitemap = ET.Element('urlset', xmlns='http://www.sitemaps.org/schemas/sitemap/0.9')
    ET.SubElement(ET.SubElement(sitemap, 'url'), 'loc').text = home
    ET.ElementTree(sitemap).write(out / 'sitemap.xml', encoding='utf-8', xml_declaration=True)


def _resolve_translate_log_path(in_dir, translate_log_path, *, fallback_fixture, root=ROOT):
    """Resolve translate.log read-only: explicit arg > REBANG_TRANSLATE_LOG > var/logs > sibling ../log."""
    if translate_log_path is not None:
        return Path(translate_log_path)
    if fallback_fixture:
        return None
    env_log = (os.environ.get('REBANG_TRANSLATE_LOG') or '').strip()
    if env_log:
        return Path(env_log)
    in_path = Path(in_dir).resolve()
    var_dir = in_path.parent
    primary = var_dir / 'logs' / 'translate.log'
    candidates = [primary]
    if var_dir.name == 'rebang' and var_dir.parent.name == 'var':
        candidates.append(var_dir.parent.parent.parent / 'log' / 'translate.log')
    resolved_root = Path(root).resolve()
    if in_path.is_relative_to(resolved_root):
        parent_log = resolved_root.parent / 'log' / 'translate.log'
        if parent_log not in candidates:
            candidates.append(parent_log)
    for candidate in candidates:
        if _is_regular_file(candidate):
            return candidate
    return primary


def _web_copy_ignore(web_root):
    """排除仅离线制图用的顶层 brand/ 与 icons/src/ 原图目录，保留其余所有运行时静态资源。"""
    root = Path(web_root).resolve()
    icons_dir = root / 'icons'
    base_ignore = shutil.ignore_patterns('*.test.js', '__pycache__')

    def _ignore(directory, names):
        ignored = set(base_ignore(directory, names))
        current = Path(directory).resolve()
        if current == root and 'brand' in names:
            ignored.add('brand')
        elif current == icons_dir and 'src' in names:
            ignored.add('src')
        return ignored

    return _ignore


def build_x_handles(now, config=None):
    """导出公网单点真源 X 名单（rebang.x-handles/1）：严格校验 handle 格式与唯一性，零私密字段。"""
    cfg = schema.load_bloggers() if config is None else config
    x_platform = next((p for p in (cfg.get('platforms') or ()) if p.get('id') == 'x'), None)
    handles, seen = [], set()
    for account in (x_platform.get('accounts') or ()) if isinstance(x_platform, dict) else ():
        handle = account.get('handle') if isinstance(account, dict) else None
        if not isinstance(handle, str) or not _X_HANDLE_RE.fullmatch(handle):
            raise schema.ContractError(f'x-handles 包含无效 handle：{handle!r}')
        low = handle.lower()
        if low in seen:
            raise schema.ContractError(f'x-handles 包含重复 handle：{handle!r}')
        seen.add(low)
        handles.append(handle)
    return {
        'schema': X_HANDLES_SCHEMA,
        'updated_at': now.astimezone(BEIJING).isoformat(timespec='seconds'),
        'count': len(handles),
        'handles': handles,
    }


def build(out, in_dir=DEFAULT_IN, *, now=None, use_fixture=False, note=None, web_dir=WEB_DIR, public_base=None,
          hot_archive_dir=HOT_ARCHIVE_DIR, brief_archive_dir=BRIEF_ARCHIVE_DIR,
          longform_points_archive_dir=LONGFORM_POINTS_ARCHIVE_DIR,
          learn_map_issue_path=LEARN_MAP_LATEST_PATH,
          learn_map_enabled_path=LEARN_MAP_ENABLED_PATH,
          translate_store_path=None, translate_log_path=None):
    """构建到 out（先写临时目录再替换）。返回构建报告 dict。"""
    out = Path(out).resolve()
    if now is not None and (now.tzinfo is None or now.utcoffset() is None):
        raise ValueError('now must be timezone-aware')
    now = (now or datetime.now(timezone.utc)).astimezone(BEIJING)
    if out.exists() and not (out / 'data' / 'meta.json').exists() and any(out.iterdir()):
        raise SystemExit(f'拒绝覆盖：{out} 已存在且不是 rebang.site 的构建产物')
    envelopes, hotsearch, report = load_inputs(in_dir, use_fixture)
    disputed_news, unverified_news = set(), set()
    public_by_id = {}
    items = merge_items(envelopes, report, disputed_news=disputed_news, unverified_news=unverified_news,
                        public_by_id=public_by_id, now=now)
    tmp = out.parent / f'{out.name}.tmp-{os.getpid()}'
    if tmp.exists():
        shutil.rmtree(tmp)
    if web_dir and Path(web_dir).is_dir():
        shutil.copytree(web_dir, tmp, ignore=_web_copy_ignore(web_dir))
    else:
        tmp.mkdir(parents=True)
    _inject_static_assets(tmp)
    data = tmp / 'data'
    public_items = [public_by_id[item['id']] for item in items if item['id'] in public_by_id]
    posts = [item for item in public_items if item['kind'] == 'post']
    news = [item for item in public_items if item['kind'] == 'news']
    report['news_waiting_for_translation'] = sum(i['kind'] == 'news' for i in items) - len(news)
    report['media_copied'] = localize_images(news + posts, tmp)
    bad_sources = source_status(envelopes)
    legacy_source = schema.load_channels()['highlights']['source_id']
    ineligible = disputed_news | unverified_news
    eligible_ids = {item['id'] for item in news}
    original_news = {item['id']: item for item in items if item['id'] in eligible_ids}
    # Internal corroboration still uses source text; only the projected news is published.
    candidates = (i for i in items if i['id'] in eligible_ids and i['source_id'] != legacy_source
                  and i['id'] not in ineligible)
    marked = corroborated_ids(candidates, now, parse_time)
    day = now.date().isoformat()
    news_by_channel = defaultdict(list)
    for item in news:
        # Only fold() may create public refs, from items that passed this build's gate.
        news_by_channel[item['channel']].append({k: v for k, v in item.items() if k != 'merged'}
                                                if 'merged' in item else item)
    channels_config = sorted(schema.load_channels()['channels'], key=lambda c: c['order'])
    web_sources = [
        s['id']
        for c in channels_config
        for s in c['sources']
        if s.get('enabled', True) and s.get('type') in ('feed', 'page')
    ]
    source_groups_map = {
        s['id']: s['source_group']
        for c in channels_config
        for s in c['sources']
        if s.get('source_group')
    }
    channels_meta, channel_files = [], {}
    id_index = {}  # 条目 id → 所在数据文件；给 #/item/<id> 深链（8:30 私聊稿）直接打开详情用
    for channel in channels_config:
        # Keep the old #88 tie-break, then replace the markers only on public copies.
        mine, folded = fold(news_by_channel[channel['slug']], title_key=lambda item: original_news[item['id']]['title'])
        order_keys = {item['id']: _news_order(original_news[item['id']], now) for item in mine}
        time_kinds = {item['id']: _news_time_kind(original_news[item['id']], now) for item in chain(mine, folded)}
        mine = [_public_news(item, marked, day, time_kind=time_kinds[item['id']]) for item in mine]
        folded = [_public_news(item, marked, day, time_kind=time_kinds[item['id']]) for item in folded]
        if folded:
            rel = f'channel/{channel["slug"]}/merged.json'
            channel_files[rel] = {'schema': 'rebang.merged/1', 'channel': channel['slug'], 'items': folded}
            for item in folded:
                id_index[item['id']] = rel
        banner = select_banners(mine)
        banner_ids = {i['id'] for i in banner}
        feed = [i for i in mine if i['id'] not in banner_ids]
        # Reorder only the public feed, after folding and banner selection.
        feed.sort(key=lambda item: order_keys[item['id']], reverse=True)
        source_cap = channel.get('page1_source_cap', schema.DEFAULT_PAGE1_SOURCE_CAP)
        curated_window_days = channel.get('curated_window_days', schema.DEFAULT_CURATED_WINDOW_DAYS)
        curated_sources = frozenset(
            s['id'] for s in channel['sources']
            if s.get('enabled', True) and s.get('curated') is True
        )
        pages = _shape_channel_pages(
            feed,
            page_size=PAGE_SIZE,
            source_cap=source_cap,
            curated_sources=curated_sources,
            curated_window_days=curated_window_days,
            now=now,
            order_keys=order_keys,
        )
        for item in banner:
            id_index[item['id']] = 'meta.json'
        for page in pages:
            for item in page['items']:
                id_index[item['id']] = f'channel/{channel["slug"]}/page-{page["page"]}.json'
            channel_files[f'channel/{channel["slug"]}/page-{page["page"]}.json'] = {
                'schema': 'rebang.page/1', 'channel': channel['slug'], **page}
        # 2026-12-19 item:841-C（D3）：仅对存在 >1 个 source_group 的频道输出独立分组分页 g-<group>/page-N.json
        ordered_groups = []
        channel_source_groups = {}
        for s in channel['sources']:
            gid = s.get('source_group')
            if gid:
                channel_source_groups[s['id']] = gid
                if s.get('enabled', True) and gid not in ordered_groups:
                    ordered_groups.append(gid)
        groups_meta = None
        if len(ordered_groups) > 1:
            all_ordered = sorted(mine, key=lambda item: order_keys[item['id']], reverse=True)
            groups_meta = []
            for gid in ordered_groups:
                group_items = [item for item in all_ordered if channel_source_groups.get(item['source_id']) == gid]
                group_pages = paginate(group_items)
                for page in group_pages:
                    channel_files[f'channel/{channel["slug"]}/g-{gid}/page-{page["page"]}.json'] = {
                        'schema': 'rebang.page/1', 'channel': channel['slug'], 'group': gid, **page}
                groups_meta.append({
                    'id': gid,
                    'name': SOURCE_GROUP_NAMES.get(gid, gid),
                    'count': len(group_items),
                    'pages': len(group_pages),
                })
        ch_meta_entry = {
            'slug': channel['slug'], 'name': channel['name'], 'order': channel['order'],
            'desc': CHANNEL_DESC.get(channel['slug'], ''),
            'sources': [s['name'] for s in channel['sources']],
            # 列表来源前的平台图标按配置的来源类型标，不从 id 猜
            'source_platforms': {s['id']: s['type'] for s in channel['sources']},
            'unavailable': bad_sources.get(channel['slug'], []),
            'total': len(mine), 'feed_total': len(feed), 'merged_total': len(folded), 'pages': len(pages),
            'banner': banner,
        }
        if groups_meta is not None:
            ch_meta_entry['groups'] = groups_meta
        channels_meta.append(ch_meta_entry)
    current_hot = build_hotsearch(hotsearch, report)
    build_hot_archive(current_hot, hotsearch, data, report,
                      None if use_fixture else hot_archive_dir, now.date().isoformat())
    effective_brief_dir = None if (use_fixture and brief_archive_dir == BRIEF_ARCHIVE_DIR) else brief_archive_dir
    build_brief_archive(data, report, effective_brief_dir, now.date().isoformat())
    blogger_status = [p for _, e in envelopes for p in (e.get('platforms') or [])]
    tg_status = _telegram_platform_status(envelopes)
    if tg_status and not any(p.get('id') == 'telegram' for p in blogger_status):
        blogger_status.append(tg_status)
    tg_profiles, tg_avatar_copied = _telegram_profiles(envelopes, posts, tmp)
    report['media_copied'] += tg_avatar_copied
    # merge_items 已排好全局顺序。只给公开博主副本加序号与单点 list_meta.rhythm，不改采集/归档条目。
    feed_posts = [
        dict(post, feed_order=i, list_meta={'rhythm': blogger_rhythm(post)})
        for i, post in enumerate(posts)
    ]
    bloggers, blogger_pages = build_bloggers(feed_posts, blogger_status, telegram_profiles=tg_profiles, now=now)
    rhythm_read_posts = [post for post in feed_posts if post['list_meta']['rhythm'] == 'read']
    rhythm_read_pages = paginate(rhythm_read_posts)
    bloggers['rhythm_read'] = {'total': len(rhythm_read_posts), 'pages': len(rhythm_read_pages)}
    blogger_page_entries = []
    for (platform_id, key), mine in blogger_pages.items():
        for page in paginate(mine):
            rel = f'blogger/{platform_id}/{key}/page-{page["page"]}.json'
            if key == 'all':
                for item in page['items']:
                    id_index.setdefault(item['id'], rel)
            blogger_page_entries.append((rel, platform_id, key, page))
    source_by_id = {item['id']: item for item in items}
    preview_policies = policies()
    orig_refs, orig_files = _build_orig_projections(id_index, source_by_id, public_by_id, preview_policies)
    if orig_refs:
        for payload in channel_files.values():
            for item in payload['items']:
                ref = orig_refs.get(item['id'])
                if ref:
                    item['orig_ref'] = ref
        for ch_meta in channels_meta:
            for item in ch_meta['banner']:
                ref = orig_refs.get(item['id'])
                if ref:
                    item['orig_ref'] = ref
        for item in feed_posts:
            ref = orig_refs.get(item['id'])
            if ref:
                item['orig_ref'] = ref
                if is_full_translate_blog(source_by_id.get(item['id']), item, preview_policies=preview_policies):
                    item['orig_eligible'] = True
    # 不只用秒级建站时间认版：同一秒重建、甚至只改深分页正文字段都要能分开。
    digest = hashlib.sha256()
    for part in chain(([PAGE_SIZE, bloggers],), feed_posts):
        digest.update(json.dumps(part, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        digest.update(b'\n')
    stamp = {'built_at': now.isoformat(timespec='seconds'), 'blogger_revision': digest.hexdigest()}
    # Identical public content at the same clock produces the same identity; private archive
    # or translation changes cannot affect the public identity.
    news_digest = hashlib.sha256()
    for part in chain(((stamp, channels_meta, current_hot),), channel_files.items()):
        news_digest.update(json.dumps(part, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        news_digest.update(b'\n')
    publication = {'publication_id': news_digest.hexdigest()}
    _write(data / 'hotsearch.json', {**current_hot, **publication})
    for rel, payload in channel_files.items():
        _write(data / rel, {**payload, **publication})
    for rel, platform_id, key, page in blogger_page_entries:
        _write(data / rel, {'schema': 'rebang.page/1', 'platform': platform_id, 'key': key, **stamp, **page})
    # 混合精读独立分页：绝不放进 blogger_pages，避免污染 id-index.json
    for page in rhythm_read_pages:
        rel = f'blogger/rhythm-read/all/page-{page["page"]}.json'
        _write(data / rel, {'schema': 'rebang.page/1', 'platform': 'rhythm-read', 'key': 'all', **stamp, **page})
    _write(data / 'bloggers.json', {**bloggers, **stamp})
    _write(data / 'x-handles.json', build_x_handles(now))
    for orig_ref, canonical in sorted(orig_files.items()):
        path = data / 'orig' / f'{orig_ref}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(canonical, encoding='utf-8')
    _write(data / 'id-index.json', id_index)
    # v4.0 L3：建站期单点生成 data/round.json（≤5 条均衡导读）与 data/cross-mentions.json（0-Token 字面「同样提到」）
    public_news_by_id = {}
    for ch_meta in channels_meta:
        for item in ch_meta['banner']:
            public_news_by_id.setdefault(item['id'], item)
    for rel, payload in channel_files.items():
        if rel.endswith('/merged.json'):
            continue
        for item in payload['items']:
            public_news_by_id.setdefault(item['id'], item)
    public_news_list = list(public_news_by_id.values())
    channel_names = {c['slug']: c['name'] for c in channels_config}
    round_payload = build_round(
        public_news_list,
        feed_posts,
        data_dir=data,
        today=now.date().isoformat(),
        now=now,
        channel_names=channel_names,
        id_index=id_index,
        stamp=stamp,
        publication=publication,
    )
    _write(data / 'round.json', round_payload)
    cross_mentions_payload = build_cross_mentions(
        public_news_list,
        feed_posts,
        stamp=stamp,
        publication=publication,
    )
    _write(data / 'cross-mentions.json', cross_mentions_payload)
    effective_lp_dir = (
        None
        if (use_fixture and longform_points_archive_dir == LONGFORM_POINTS_ARCHIVE_DIR)
        else longform_points_archive_dir
    )
    current_public_items = {**public_news_by_id, **{post['id']: post for post in feed_posts}}
    longform_point_ids = build_longform_points_archive(
        data,
        report,
        effective_lp_dir,
        current_public_items,
        stamp=stamp,
        publication=publication,
        today=now.date().isoformat(),
    )
    # item:1041 PR-3：仅接单一公共路径 latest.json 与 ENABLED，绝不扫父目录或碰私有目录；
    # use_fixture 或 fallback_fixture 为真且参数为默认时均置 None 绝不读宿主机归档；
    # data 位于新建临时树 tmp/data，随整站原子替换落盘（落实 PR #297 N6），写盘失败诚实抛错。
    merged_news_by_id = {}
    for rel, payload in channel_files.items():
        if rel.endswith('/merged.json'):
            for item in payload['items']:
                merged_news_by_id.setdefault(item['id'], item)
    current_public_items_with_merged = {
        **public_news_by_id,
        **merged_news_by_id,
        **{post['id']: post for post in feed_posts},
    }
    is_fixture_build = bool(use_fixture or report.get('fallback_fixture'))
    is_default_lm_issue = (
        learn_map_issue_path is not None
        and Path(learn_map_issue_path) == LEARN_MAP_LATEST_PATH
    )
    is_default_lm_enabled = (
        learn_map_enabled_path is not None
        and Path(learn_map_enabled_path) == LEARN_MAP_ENABLED_PATH
    )
    effective_lm_issue_path = None if (is_fixture_build and is_default_lm_issue) else learn_map_issue_path
    effective_lm_enabled_path = None if (is_fixture_build and is_default_lm_enabled) else learn_map_enabled_path
    from rebang.learn_map.generate import write_learn_map_site_data
    learn_map_summary = write_learn_map_site_data(
        data,
        effective_lm_issue_path,
        current_public_items_with_merged,
        enabled_path=effective_lm_enabled_path,
        stamp=stamp,
        publication=publication,
        now=now,
    )
    report['learn_map'] = learn_map_summary
    _write_exports(tmp, (public_by_id[ident] for ident in id_index), public_base)
    var_dir = Path(in_dir).resolve().parent
    effective_store = translate_store_path if translate_store_path is not None else (
        None if report['fallback_fixture'] else var_dir / 'translate-private' / 'requests.sqlite3'
    )
    effective_log = _resolve_translate_log_path(
        in_dir,
        translate_log_path,
        fallback_fixture=report['fallback_fixture'],
    )
    health = build_health(
        envelopes,
        items,
        now,
        translate_store_path=effective_store,
        translate_log_path=effective_log,
        longform_points_dir=effective_lp_dir,
    )
    _write(data / 'health.json', health)
    input_times = [parse_time(e.get('generated_at')) for _, e in envelopes]
    input_times.append(schema.hotsearch_beijing_time(current_hot['generated_at']))
    input_times = [t for t in input_times if t]
    meta = {
        'schema': 'rebang.site-meta/1',
        **publication,
        **stamp,
        'data_at': max(input_times).astimezone(BEIJING).isoformat(timespec='seconds') if input_times else None,
        'today': now.date().isoformat(),
        'page_size': PAGE_SIZE,
        'note': note,
        'public_base': public_base,
        'fixture': report['fallback_fixture'],
        'legacy_bbc': legacy_bbc_resolution(news, id_index, (data / 'id-index.json').read_bytes()),
        'counts': {'news': len(news), 'posts': len(posts)},
        'cross_mentions_count': len(cross_mentions_payload['by_id']),
        'longform_point_ids': longform_point_ids,
        'learn_map_issue_date': learn_map_summary['learn_map_issue_date'],
        'learn_map_digest': learn_map_summary['learn_map_digest'],
        'health_summary': {
            'total': len(health['sources']),
            'issues': sum(row['status'] not in ('ok', 'disabled') for row in health['sources']),
        },
        'web_sources': web_sources,
        'source_groups': source_groups_map,
        'channels': channels_meta,
    }
    _write(data / 'meta.json', meta)
    # Search reads the public detail files; the private archive retains the input rendition.
    tg_posts = {post['id']: post for post in posts if (post.get('blogger') or {}).get('platform') == 'telegram'}
    archive_items = [_archive_item(item) for item in items]
    if tg_posts and 'telegram_posts' in inspect.signature(_run_archive).parameters:
        _run_archive(archive_items, tmp, report, telegram_posts=tg_posts)
    else:
        _run_archive(archive_items, tmp, report)
    if out.exists():
        shutil.rmtree(out)
    tmp.rename(out)
    report.update({'out': str(out), 'news': len(news), 'posts': len(posts),
                   'channels': {c['slug']: {'total': c['total'], 'banner': len(c['banner']), 'pages': c['pages'],
                                            'merged': c['merged_total']}
                                for c in channels_meta}})
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python3 -m rebang.site', description='构建拾光资讯 v1 新版静态站')
    parser.add_argument('--out', default=str(ROOT / 'site-v11'))
    parser.add_argument('--in', dest='in_dir', default=str(DEFAULT_IN))
    parser.add_argument('--fixture', action='store_true', help='强制用契约 fixture')
    parser.add_argument('--note', default=None, help='页面顶部说明条（预览用）')
    parser.add_argument('--public-base', default=None, help='公开站地址（写进 meta.json，私聊稿深链用）')
    parser.add_argument('--now', default=None, help='构建时间（严格要求带时区 ISO8601，测试用）')
    parser.add_argument('--hot-archive', default=str(HOT_ARCHIVE_DIR), help='热搜按日归档目录（每天留最后一次成功抓取）')
    parser.add_argument('--brief-archive', default=str(BRIEF_ARCHIVE_DIR), help='每日简报近 7 天归档目录')
    parser.add_argument('--longform-points-archive', default=str(LONGFORM_POINTS_ARCHIVE_DIR), help='长文带段号导读旁路归档目录')
    parser.add_argument('--learn-map-issue', default=str(LEARN_MAP_LATEST_PATH), help='学习地图单一公共归档路径（issues/latest.json）')
    parser.add_argument('--learn-map-enabled', default=str(LEARN_MAP_ENABLED_PATH), help='学习地图启用开关路径（ENABLED）')
    parser.add_argument('--translate-store', default=None, help='只读检查的私有翻译请求库路径（默认取 --in 上级目录下的 translate-private/requests.sqlite3）')
    parser.add_argument('--translate-log', default=None, help='只读检查的翻译日志路径（优先环境变量 REBANG_TRANSLATE_LOG，否则依次探测 --in 上级 logs/translate.log 与父级 ../log/translate.log）')
    args = parser.parse_args(argv)
    now = None
    if args.now is not None:
        raw_now = str(args.now).strip()
        parsed_now = parse_time(raw_now) if _NEWS_OFFSET.search(raw_now) else None
        if parsed_now is None:
            parser.error('--now 必须为带时区的 ISO8601 时间（例如 2026-12-28T10:00:00+08:00 或 2026-12-28T02:00:00Z）')
        now = parsed_now
    report = build(args.out, args.in_dir, now=now, use_fixture=args.fixture, note=args.note,
                   public_base=args.public_base, hot_archive_dir=args.hot_archive,
                   brief_archive_dir=args.brief_archive,
                   longform_points_archive_dir=args.longform_points_archive,
                   learn_map_issue_path=args.learn_map_issue,
                   learn_map_enabled_path=args.learn_map_enabled,
                   translate_store_path=args.translate_store,
                   translate_log_path=args.translate_log)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
