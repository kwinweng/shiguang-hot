"""按北京日期增量归档，并写出站点搜索索引。

2026-11-15 21:26 阿欢定：底栏「历史」改成「热搜」，按日期翻新闻的历史页去掉，所以不再写 data/history/。
归档本身（var/rebang/archive/）照旧保留，供 8:30 私聊稿补漏。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from rebang.contract import canonical_channel
from rebang.chinese_news import chinese_text, has_text, is_web_news, site_item
from rebang.translate import Cache, LABEL as TRANSLATE_LABEL

TIMEZONE = 'Asia/Shanghai'
BEIJING = ZoneInfo(TIMEZONE)
ARCHIVE_DAY_SCHEMA = 'rebang.archive-day/1'
ARCHIVE_INDEX_SCHEMA = 'rebang.archive-index/1'
HISTORY_INDEX_SCHEMA = 'rebang.history-index/1'
HISTORY_DAY_SCHEMA = 'rebang.history-day/1'
SEARCH_INDEX_SCHEMA = 'rebang.search-index/1'
EMPTY_MESSAGE = '这天没有内容'
DAY_NAME = re.compile(r'^\d{4}-\d{2}-\d{2}\.json$')

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ARCHIVE_DIR = REPO_ROOT / 'var' / 'rebang' / 'archive'


def beijing_date(value) -> str:
    """把带时区的时间落到 Asia/Shanghai 的日历日（YYYY-MM-DD）。"""
    if isinstance(value, datetime):
        moment = value
    else:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if moment.tzinfo is None:
        raise ValueError('published_at 必须带时区')
    return moment.astimezone(BEIJING).date().isoformat()


def empty_day_payload(date: str) -> dict:
    return {
        'schema': HISTORY_DAY_SCHEMA,
        'date': date,
        'timezone': TIMEZONE,
        'count': 0,
        'empty': True,
        'message': EMPTY_MESSAGE,
        'items': [],
    }


def _now_iso(generated_at=None) -> str:
    if generated_at is None:
        return datetime.now(BEIJING).isoformat(timespec='seconds')
    if isinstance(generated_at, datetime):
        moment = generated_at
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=BEIJING)
        return moment.astimezone(BEIJING).isoformat(timespec='seconds')
    return str(generated_at)


def _items_from(items) -> list:
    if items is None:
        return []
    if isinstance(items, dict):
        return list(items.get('items') or [])
    return list(items)


def _write_json(path: Path, payload) -> bool:
    """原子写入；内容相同则不改文件，返回是否写了新内容。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=1) + '\n'
    if path.is_file() and path.read_text(encoding='utf-8') == text:
        return False
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(text, encoding='utf-8')
    tmp.replace(path)
    return True


def _load_json(path: Path, default=None):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding='utf-8'))


def _public_item_ids(items) -> set[str]:
    if not isinstance(items, list):
        return set()
    return {item['id'] for item in items if isinstance(item, dict) and isinstance(item.get('id'), str)}


def _public_target_ids(data_dir: Path, target: str, meta: dict) -> set[str]:
    if target == 'meta.json':
        channels = meta.get('channels')
        ids = set()
        if isinstance(channels, list):
            for channel in channels:
                if isinstance(channel, dict):
                    ids.update(_public_item_ids(channel.get('banner')))
        return ids

    # The current detail resolver deliberately ignores the retired World channel.
    if target.startswith('channel/world/'):
        return set()
    if target == 'bloggers.json' or re.fullmatch(r'blogger/[\w-]+/[\w-]+/page-\d+\.json', target):
        version_fields = ('built_at', 'blogger_revision')
    elif re.fullmatch(r'channel/[\w-]+/(?:page-\d+|merged)\.json', target):
        version_fields = ('publication_id',)
    else:
        return set()

    path = data_dir / target
    try:
        if not path.resolve().is_relative_to(data_dir):
            return set()
        page = _load_json(path)
    except (OSError, RuntimeError, ValueError):
        return set()
    if not isinstance(page, dict) or any(not meta.get(key) or page.get(key) != meta[key] for key in version_fields):
        return set()
    return _public_item_ids(page.get('items'))


def _day_path(archive_dir: Path, date: str) -> Path:
    return archive_dir / f'{date}.json'


def _load_id_index(archive_dir: Path) -> dict:
    payload = _load_json(archive_dir / 'index.json') or {}
    ids = payload.get('ids') if isinstance(payload, dict) else None
    if isinstance(ids, dict):
        return dict(ids)
    # 旧文件或缺失时，从现有日文件重建，避免把已有历史丢掉。
    rebuilt = {}
    for path in _day_files(archive_dir):
        day = _load_json(path) or {}
        date = day.get('date') or path.stem
        for record in day.get('items') or []:
            ident = record.get('id')
            if ident:
                rebuilt[ident] = date
    return rebuilt


def _day_files(archive_dir: Path) -> list[Path]:
    if not archive_dir.is_dir():
        return []
    return sorted(path for path in archive_dir.iterdir() if path.is_file() and DAY_NAME.match(path.name))


def _load_day(archive_dir: Path, date: str, cache: dict) -> dict:
    if date not in cache:
        payload = _load_json(_day_path(archive_dir, date))
        if not payload:
            payload = {'schema': ARCHIVE_DAY_SCHEMA, 'date': date, 'timezone': TIMEZONE, 'items': []}
        records = {}
        for record in payload.get('items') or []:
            ident = record.get('id')
            if not ident:
                continue
            first = record.get('first') or record.get('latest') or record
            latest = record.get('latest') or first
            records[ident] = {'id': ident, 'first': first, 'latest': latest}
        cache[date] = records
    return cache[date]


def _news_content(item):
    """用于比较归档版本；采集时刻和旧角标不是报道内容，阅读数、译文等仍是。"""
    content = {k: v for k, v in item.items() if k not in ('fetched_at', 'highlight', 'highlight_date')}
    if isinstance(content.get('tg'), dict):
        content['tg'] = {k: v for k, v in content['tg'].items() if k != 'fetched_at'}
    return content


def _latest_snapshot(previous, incoming):
    if (incoming.get('kind') == 'news' and previous.get('highlight') is True
            and 'highlight' not in incoming and 'highlight_date' not in incoming
            and _news_content(previous) == _news_content(incoming)):
        return previous
    return incoming


def _search_entry(item: dict) -> dict:
    translation = item.get('translation') if item.get('translated') else None
    entry = {
        'id': item['id'],
        'kind': item.get('kind'),
        'channel': canonical_channel(item.get('channel')),
        'source_id': item.get('source_id'),
        'source_name': item.get('source_name') or '',
        'title': item.get('title') or '',
        'summary': item.get('summary') or '',
        'published_at': item.get('published_at'),
        'lang': item.get('lang'),
        'translated': bool(item.get('translated')),
    }
    if item.get('image') and isinstance(item['image'], dict) and item['image'].get('url'):
        entry['image'] = {'url': item['image']['url']}
        if isinstance(item['image'].get('width'), int):
            entry['image']['width'] = item['image']['width']
        if isinstance(item['image'].get('height'), int):
            entry['image']['height'] = item['image']['height']
    else:
        entry['image'] = None
    if translation and isinstance(translation, dict):
        # 译文优先展示，原文单独保留供搜索命中；不写任何 AI 摘要字段。
        entry['display_title'] = translation.get('title') or entry['title'] or entry['summary']
        entry['display_summary'] = translation.get('summary') if translation.get('summary') is not None else entry['summary']
        entry['translation_title'] = translation.get('title') or ''
        entry['translation_summary'] = translation.get('summary') or ''
        if 'summary_source' in translation:
            entry['summary_source'] = translation['summary_source']
        entry['original_title'] = entry['title']
        entry['original_summary'] = entry['summary']
    else:
        entry['display_title'] = entry['title'] or entry['summary']
        entry['display_summary'] = entry['summary']
        entry['translation_title'] = ''
        entry['translation_summary'] = ''
        entry['original_title'] = ''
        entry['original_summary'] = ''
    return entry


def _cache_lookup(tr_cache: Cache, text: str, src_lang: str = 'en'):
    for lang in (src_lang, f'{src_lang}-x-web-repair'):
        hit = tr_cache.get(text, lang)
        if hit and chinese_text(hit['zh']):
            return hit
    return None


def _recover_from_cache(raw: dict, tr_cache: Cache | None):
    """只读查精确字段译文缓存，让滑出采集窗口的旧归档条目能回到搜索索引；绝不改归档或排待译。"""
    if tr_cache is None or not tr_cache.entries or not is_web_news(raw):
        return None
    existing = raw.get('translation') if raw.get('translated') is True and isinstance(raw.get('translation'), dict) else {}
    tr = dict(existing)
    engines = []
    changed = False
    title = raw.get('title')
    if has_text(title) and not chinese_text(tr.get('title')):
        hit = _cache_lookup(tr_cache, title)
        if hit:
            tr['title'] = hit['zh']
            engines.append(hit.get('engine') or 'cache')
            changed = True
    summary = raw.get('summary')
    if has_text(summary) and (not chinese_text(tr.get('summary')) or tr.get('summary_source') != summary):
        hit = _cache_lookup(tr_cache, summary)
        if hit:
            tr['summary'] = hit['zh']
            tr['summary_source'] = summary
            engines.append(hit.get('engine') or 'cache')
            changed = True
    body = raw.get('body')
    if has_text(body) and not chinese_text(tr.get('body')):
        hit = _cache_lookup(tr_cache, body)
        if hit:
            tr['body'] = hit['zh']
            tr.pop('body_pending', None)
            raw = {key: value for key, value in raw.items() if key != 'web_body_pending'}
            engines.append(hit.get('engine') or 'cache')
            changed = True
    if not changed:
        return None
    tr.setdefault('engine', '+'.join(sorted(set(engines))))
    tr.setdefault('label', TRANSLATE_LABEL)
    return site_item({**raw, 'translated': True, 'translation': tr})


def _history_item(record: dict) -> dict:
    item = dict(record['latest'])
    first = record.get('first') or item
    item['first_published_at'] = first.get('published_at')
    return item


def build(items, out_dir, archive_dir=None, generated_at=None, *, summarize_history=True):
    """把已上站条目按北京日期合并进归档，并写出 search-index（历史页已去掉，不写 data/history）。

    items: 条目列表，或 rebang.items/1 信封。
    out_dir: 站点根目录（写出 data/search-index.json）。
    archive_dir: 默认为仓库 var/rebang/archive/；测试请显式传入。
    summarize_history: 站点构建已有 publication_id 且不使用归档报告时可传 False；
    此时跳过仅为报告而做的历史扫描并返回 None，不影响索引重建和归档增量更新。
    只增量改动有新条目的日期文件，已有历史全部保留。
    同一 id 保留首次与最新版本。
    """
    archive_dir = Path(archive_dir) if archive_dir is not None else DEFAULT_ARCHIVE_DIR
    out_dir = Path(out_dir)
    incoming = _items_from(items)
    generated = _now_iso(generated_at)
    archive_dir.mkdir(parents=True, exist_ok=True)

    id_index = _load_id_index(archive_dir)
    cache = {}
    dirty = set()
    incoming_ids = set()

    for item in incoming:
        if not isinstance(item, dict) or not item.get('id') or not item.get('published_at'):
            continue
        ident = item['id']
        try:
            date = beijing_date(item['published_at'])
        except (ValueError, TypeError):
            continue
        incoming_ids.add(ident)
        old_date = id_index.get(ident)
        if old_date and old_date != date:
            old_records = _load_day(archive_dir, old_date, cache)
            previous = old_records.pop(ident, None)
            dirty.add(old_date)
            first = previous['first'] if previous else item
            records = _load_day(archive_dir, date, cache)
            records[ident] = {'id': ident, 'first': first, 'latest': item}
        else:
            records = _load_day(archive_dir, date, cache)
            if ident in records:
                records[ident]['latest'] = _latest_snapshot(records[ident]['latest'], item)
            else:
                records[ident] = {'id': ident, 'first': item, 'latest': item}
        id_index[ident] = date
        dirty.add(date)

    written_archive = []
    for date in sorted(dirty):
        records = cache.get(date) or _load_day(archive_dir, date, cache)
        path = _day_path(archive_dir, date)
        if not records:
            if path.is_file():
                path.unlink()
                written_archive.append(date)
            for ident, mapped in list(id_index.items()):
                if mapped == date:
                    del id_index[ident]
            continue
        payload = {
            'schema': ARCHIVE_DAY_SCHEMA,
            'date': date,
            'timezone': TIMEZONE,
            'items': [records[ident] for ident in sorted(records)],
        }
        if _write_json(path, payload):
            written_archive.append(date)

    _write_json(archive_dir / 'index.json', {
        'schema': ARCHIVE_INDEX_SCHEMA,
        'timezone': TIMEZONE,
        'ids': {ident: id_index[ident] for ident in sorted(id_index)},
    })

    dates = []
    # Site builds stage the public catalog before updating the private archive.
    # Standalone archive callers retain their historical index.
    data_dir = (out_dir / 'data').resolve()
    meta = _load_json(data_dir / 'meta.json') or {}
    publication = meta.get('publication_id')
    searchable = []
    if publication:
        public_ids = _load_json(data_dir / 'id-index.json')
        if isinstance(public_ids, dict):
            target_ids = {}
            for item in incoming:
                ident = item.get('id')
                target = public_ids.get(ident)
                if not isinstance(target, str):
                    continue
                if target not in target_ids:
                    target_ids[target] = _public_target_ids(data_dir, target, meta)
                if ident in target_ids[target]:
                    searchable.append(site_item(item))
    # Without a publication, the same scan supplies the standalone search index.
    scan_history = summarize_history or not publication
    tr_cache = None
    tr_cache_loaded = False
    for path in (_day_files(archive_dir) if scan_history else ()):
        day = _load_json(path)
        if not day:
            continue
        date = day.get('date') or path.stem
        records = []
        for record in day.get('items') or []:
            ident = record.get('id')
            latest = record.get('latest') or record.get('first')
            if not ident or not latest:
                continue
            records.append({'id': ident, 'first': record.get('first') or latest, 'latest': latest})
        if not records:
            continue
        items_out = sorted((_history_item(r) for r in records),
                           key=lambda it: it.get('published_at') or '', reverse=True)
        dates.append({'date': date, 'count': len(items_out)})
        for raw in (() if publication else items_out):
            item = site_item(raw)
            if item is None and raw.get('id') not in incoming_ids and is_web_news(raw):
                if not tr_cache_loaded:
                    tr_cache = Cache()
                    tr_cache_loaded = True
                item = _recover_from_cache(raw, tr_cache)
            searchable.append(item)

    search_entries = []
    for item in searchable:
        if item is None:
            continue
        entry = _search_entry(item)
        url = ((entry.get('image') or {}).get('url') or '')
        if url and not url.startswith(('http://', 'https://', '//', 'data:')) and not (out_dir / url).is_file():
            entry['image'] = None
        search_entries.append(entry)

    if scan_history:
        dates.sort(key=lambda row: row['date'], reverse=True)
    search_entries.sort(key=lambda row: row.get('published_at') or '', reverse=True)
    _write_json(out_dir / 'data' / 'search-index.json', {
        'schema': SEARCH_INDEX_SCHEMA,
        **({'publication_id': publication} if publication else {}),
        'timezone': TIMEZONE,
        'generated_at': generated,
        'entries': search_entries,
    })
    if not scan_history:
        return None
    return {
        'archive_dir': str(archive_dir),
        'out_dir': str(out_dir),
        'dates': dates,
        'updated_dates': written_archive,
        'item_count': sum(row['count'] for row in dates),
        'search_entries': len(search_entries),
        'generated_at': generated,
    }
