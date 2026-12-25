"""按北京日期增量归档，并写出站点搜索索引。

2026-11-15 21:26 阿欢定：底栏「历史」改成「热搜」，按日期翻新闻的历史页去掉，所以不再写 data/history/。
归档本身（var/rebang/archive/）照旧保留，供 8:30 私聊稿补漏。
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from rebang.chinese_news import chinese_text, site_item
from rebang.contract import canonical_channel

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
        moment = datetime.fromisoformat(str(value))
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


def _public_items(items) -> dict:
    if not isinstance(items, list):
        return {}
    return {item['id']: item for item in items if isinstance(item, dict) and isinstance(item.get('id'), str)}


def _public_target_items(data_dir: Path, target: str, meta: dict) -> dict:
    if target == 'meta.json':
        channels = meta.get('channels')
        items = {}
        if isinstance(channels, list):
            for channel in channels:
                if isinstance(channel, dict):
                    items.update(_public_items(channel.get('banner')))
        return items

    # The current detail resolver deliberately ignores the retired World channel.
    if target.startswith('channel/world/'):
        return {}
    if target == 'bloggers.json' or re.fullmatch(r'blogger/[\w-]+/[\w-]+/page-\d+\.json', target):
        version_fields = ('built_at', 'blogger_revision')
    elif re.fullmatch(r'channel/[\w-]+/(?:page-\d+|merged)\.json', target):
        version_fields = ('publication_id',)
    else:
        return {}

    path = data_dir / target
    try:
        if not path.resolve().is_relative_to(data_dir):
            return {}
        page = _load_json(path)
    except (OSError, RuntimeError, ValueError):
        return {}
    if not isinstance(page, dict) or any(not meta.get(key) or page.get(key) != meta[key] for key in version_fields):
        return {}
    return _public_items(page.get('items'))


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
            if not isinstance(record, dict):
                continue
            ident = record.get('id')
            if isinstance(ident, str) and ident:
                rebuilt[ident] = date
    return rebuilt


def _day_files(archive_dir: Path) -> list[Path]:
    if not archive_dir.is_dir():
        return []
    return sorted(path for path in archive_dir.iterdir() if path.is_file() and DAY_NAME.match(path.name))


def _recover_missing_telegram_dates(archive_dir: Path, missing: set[str]) -> dict[str, str]:
    """A day can land before its index entry. Look on disk before treating a Telegram ID as new."""
    if not missing:
        return {}
    found = {}
    error = 'cannot resolve missing Telegram archive IDs'
    for path in _day_files(archive_dir):
        try:
            day = _load_json(path)
        except (OSError, ValueError) as exc:
            raise ValueError(f'{error}: cannot read {path.name}') from exc
        items = day.get('items') if isinstance(day, dict) else None
        if not isinstance(items, list) or (day.get('date') or path.stem) != path.stem:
            raise ValueError(f'{error}: invalid archive day {path.name}')
        for record in items:
            if not isinstance(record, dict):
                continue
            ident = record.get('id')
            if not isinstance(ident, str) or not ident:
                continue
            if ident in missing:
                if ident in found:
                    raise ValueError(f'{error}: duplicate archive record in {path.name}')
                found[ident] = path.stem
    return found


def _load_day(archive_dir: Path, date: str, cache: dict) -> dict:
    if date not in cache:
        payload = _load_json(_day_path(archive_dir, date))
        if not payload:
            payload = {'schema': ARCHIVE_DAY_SCHEMA, 'date': date, 'timezone': TIMEZONE, 'items': []}
        records = {}
        for record in payload.get('items') or []:
            if not isinstance(record, dict):
                continue
            ident = record.get('id')
            if not isinstance(ident, str) or not ident:
                continue
            first = record.get('first') or record.get('latest') or record
            latest = record.get('latest') or first
            entry = {'id': ident, 'first': first, 'latest': latest}
            if record.get('telegram_mutable') is True:
                entry['telegram_mutable'] = True
            records[ident] = entry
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
    if (incoming.get('kind') == 'post'
            and (incoming.get('blogger') or {}).get('platform') == 'telegram'
            and _news_content(previous) == _news_content(incoming)):
        return previous
    return incoming


_COUNT_SPACE_RE = re.compile(r'[\s\u0085]+')
_LEADING_SPACE_RE = re.compile(r'^[\s\u0085]+')
_NORM_TITLE_RE = re.compile(r'[【】\s\u0085]+')
_BRACKETED_HEAD_RE = re.compile(r'^【([^】]+)】')


def _visible_length(text) -> int:
    if not isinstance(text, str) or not text:
        return 0
    return len(_COUNT_SPACE_RE.sub('', text))


def _block_texts(blocks) -> list[str]:
    out: list[str] = []
    if not isinstance(blocks, list):
        return out
    for block in blocks:
        if not isinstance(block, dict):
            continue
        btype = block.get('type')
        if btype in ('ul', 'ol'):
            items = block.get('items')
            if isinstance(items, list):
                out.extend(x for x in items if isinstance(x, str))
        elif btype in ('p', 'h', 'quote', 'pre'):
            text = block.get('text')
            if isinstance(text, str):
                out.append(text)
    return out


def _article_length(title: str, parts: list) -> int:
    texts = [t for t in parts if isinstance(t, str) and _visible_length(t) > 0]
    if not texts:
        return 0
    norm_title = _NORM_TITLE_RE.sub('', title or '')
    first = _LEADING_SPACE_RE.sub('', texts[0])
    newline = first.find('\n')
    heading = first if newline < 0 else first[:newline]
    bracketed = _BRACKETED_HEAD_RE.match(first)
    if norm_title and norm_title == _NORM_TITLE_RE.sub('', heading):
        texts[0] = '' if newline < 0 else first[newline + 1:]
    elif bracketed and norm_title == _NORM_TITLE_RE.sub('', bracketed.group(1)):
        texts[0] = first[bracketed.end():]
    return _visible_length(title) + sum(_visible_length(t) for t in texts)


def _post_media(item: dict) -> list[dict]:
    if not isinstance(item, dict) or item.get('kind') != 'post':
        return []
    blogger = item.get('blogger')
    if not isinstance(blogger, dict):
        blogger = {}
    raw = (item.get('tg') or {}).get('media') if blogger.get('platform') == 'telegram' else blogger.get('media')
    return [m for m in raw if isinstance(m, dict)] if isinstance(raw, list) else []


def _is_video_post(item: dict) -> bool:
    if not isinstance(item, dict) or item.get('kind') != 'post':
        return False
    blogger = item.get('blogger')
    if isinstance(blogger, dict) and blogger.get('platform') == 'youtube':
        return True
    media = _post_media(item)
    return len(media) == 1 and media[0].get('type') in ('youtube', 'video')


def _video_duration_ms(item: dict) -> int | None:
    if not _is_video_post(item):
        return None
    for media in _post_media(item):
        val = media.get('duration_ms')
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0:
            ms = round(val)
            if ms > 0:
                return ms
    return None


def _is_bare_forward(item: dict) -> bool:
    quote = item.get('quote')
    return (
        isinstance(quote, dict)
        and quote.get('kind') == 'forward'
        and not str(item.get('summary') or '').strip()
        and not str(item.get('body') or '').strip()
    )


def _search_word_count(item: dict) -> int:
    """Compute public Chinese-gated character count matching web-v11/lib.js:readingStats()."""
    if _is_video_post(item):
        return 0
    if item.get('chinese_release') is True:
        title = item.get('title') if isinstance(item.get('title'), str) else ''
        blocks = item.get('blocks') if isinstance(item.get('blocks'), list) and item.get('blocks') else None
        body = item.get('body') if isinstance(item.get('body'), str) else ''
        summary = item.get('summary') if isinstance(item.get('summary'), str) else ''
        if _is_bare_forward(item) and not blocks:
            return _article_length('', [(item.get('quote') or {}).get('text') or ''])
        parts = _block_texts(blocks) if blocks else [body or summary]
        return _article_length(title, parts)

    translation = item.get('translation') if item.get('translated') else None
    if isinstance(translation, dict):
        tr_title = translation.get('title') if isinstance(translation.get('title'), str) else ''
        tr_blocks = translation.get('blocks') if isinstance(translation.get('blocks'), list) and translation.get('blocks') else None
        tr_body = translation.get('body') if isinstance(translation.get('body'), str) else ''
        tr_summary = translation.get('summary') if isinstance(translation.get('summary'), str) else ''
        has_body_tr = bool(tr_blocks or tr_body.strip())
        has_orig_body = bool(
            (isinstance(item.get('body'), str) and item.get('body').strip())
            or (isinstance(item.get('blocks'), list) and item.get('blocks'))
        )
        body_pending = bool((has_orig_body and not has_body_tr) or translation.get('body_pending'))
        if body_pending and not tr_blocks:
            parts = [tr_summary]
        elif tr_blocks:
            parts = _block_texts(tr_blocks)
        else:
            parts = [tr_body or tr_summary]
        return _article_length(tr_title, parts)

    # Untranslated item without explicit chinese_release flag: never count untranslated foreign prose.
    title = item.get('title') if isinstance(item.get('title'), str) else ''
    blocks = item.get('blocks') if isinstance(item.get('blocks'), list) and item.get('blocks') else None
    body = item.get('body') if isinstance(item.get('body'), str) else ''
    summary = item.get('summary') if isinstance(item.get('summary'), str) else ''
    lang = str(item.get('lang') or '').lower()
    if lang and not (lang.startswith('zh') or lang == 'mul'):
        candidates = [title, summary, body, *(_block_texts(blocks) if blocks else ())]
        if not any(chinese_text(c) for c in candidates if c):
            return 0
    if _is_bare_forward(item) and not blocks:
        return _article_length('', [(item.get('quote') or {}).get('text') or ''])
    parts = _block_texts(blocks) if blocks else [body or summary]
    return _article_length(title, parts)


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
        # 只索引公开译文，不写入英文原文或 AI 摘要。
        tr_title = translation.get('title') or ''
        tr_summary = translation.get('summary') or ''
        if item.get('chinese_release') is not True:
            entry['title'] = tr_title
            entry['summary'] = tr_summary
        entry['display_title'] = tr_title or entry['title'] or tr_summary or entry['summary']
        entry['display_summary'] = tr_summary if translation.get('summary') is not None else entry['summary']
        entry['translation_title'] = tr_title
        entry['translation_summary'] = tr_summary
        entry['original_title'] = ''
        entry['original_summary'] = ''
    else:
        entry['display_title'] = entry['title'] or entry['summary']
        entry['display_summary'] = entry['summary']
        entry['translation_title'] = ''
        entry['translation_summary'] = ''
        entry['original_title'] = ''
        entry['original_summary'] = ''
    entry['word_count'] = _search_word_count(item)
    duration_ms = _video_duration_ms(item)
    if duration_ms is not None:
        entry['duration_ms'] = duration_ms
    return entry


def _history_item(record: dict) -> dict:
    item = dict(record['latest'])
    first = record.get('first') or item
    item['first_published_at'] = first.get('published_at')
    return item


def build(items, out_dir, archive_dir=None, generated_at=None, *, summarize_history=True, public_telegram=None):
    """把已上站条目按北京日期合并进归档，并写出 search-index（历史页已去掉，不写 data/history）。

    items: 条目列表，或 rebang.items/1 信封。
    out_dir: 站点根目录（写出 data/search-index.json）。
    archive_dir: 默认为仓库 var/rebang/archive/；测试请显式传入。
    summarize_history: 站点构建已有 publication_id 且不使用归档报告时可传 False；
    此时跳过仅为报告而做的历史扫描并返回 None，不影响索引重建和归档增量更新。
    public_telegram: 迁入博主的电报公开副本（按原 ID）；旧新闻归档记录冻结，新入档记录可更新 latest 但不挪日期。
    只增量改动有新增或更新条目的日期文件，已有历史全部保留。
    同一 id 保留首次与最新版本。
    """
    archive_dir = Path(archive_dir) if archive_dir is not None else DEFAULT_ARCHIVE_DIR
    out_dir = Path(out_dir)
    incoming = _items_from(items)
    public_telegram = public_telegram or {}
    generated = _now_iso(generated_at)
    data_dir = (out_dir / 'data').resolve()
    meta = _load_json(data_dir / 'meta.json') or {}
    fixture = meta.get('fixture') is True
    archive_dir.mkdir(parents=True, exist_ok=True)

    id_index = _load_id_index(archive_dir)
    if not fixture and public_telegram:
        id_index.update(_recover_missing_telegram_dates(archive_dir, public_telegram.keys() - id_index.keys()))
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
        telegram = ident in public_telegram
        if telegram and fixture:
            continue
        if telegram:
            # 历史迁移前的旧新闻归档冻结；仅本路由新入档的电报条目允许原地更新 latest 且不挪日期。
            date = old_date or date
            record = _load_day(archive_dir, date, cache).get(ident)
            if (old_date or record is not None) and not (record and record.get('telegram_mutable') is True):
                continue
        if old_date and old_date != date:
            old_records = _load_day(archive_dir, old_date, cache)
            previous = old_records.pop(ident, None)
            dirty.add(old_date)
            first = previous['first'] if previous else item
            records = _load_day(archive_dir, date, cache)
            records[ident] = {**(previous or {}), 'id': ident, 'first': first, 'latest': item}
        else:
            records = _load_day(archive_dir, date, cache)
            if ident in records:
                records[ident]['latest'] = _latest_snapshot(records[ident]['latest'], item)
            else:
                records[ident] = {'id': ident, 'first': item, 'latest': item}
                if telegram:
                    records[ident]['telegram_mutable'] = True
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
    publication = meta.get('publication_id')
    searchable = []
    if publication:
        public_ids = _load_json(data_dir / 'id-index.json')
        if isinstance(public_ids, dict):
            targets = {}
            for ident, target in public_ids.items():
                if not isinstance(target, str):
                    continue
                if target not in targets:
                    targets[target] = _public_target_items(data_dir, target, meta)
                item = targets[target].get(ident)
                if item is not None:
                    # An older detail page was never cleared by the current publication gate.
                    public = item if item.get('chinese_release') is True else site_item(item)
                    if public is not None and isinstance(public.get('id'), str):
                        searchable.append(public)
    # Without a publication, the same scan supplies the standalone search index.
    scan_history = summarize_history or not publication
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
            searchable.append(site_item(raw))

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
