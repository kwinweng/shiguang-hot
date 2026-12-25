"""collect(now, fetch=…) → rebang.items/1 信封。各来源互不影响：一家失败只把自己标 error。"""
import contextlib
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from rebang.bloggers.common import blocks_text, unwrap_image_url
from rebang.cache import save_cache
from rebang.chinese_news import (article_blocks_binding, blocks_gate_text, blocks_public_ok, chinese_text,
                                 has_effective_article_blocks, has_text, has_untranslated_english,
                                 is_english_dominant, is_proper_list, is_proper_title_echo, is_short_proper_title,
                                 is_web_news, native_body, native_summary, native_title, needs_translation, public_text,
                                 summary_only_sources, usable_article_translation, web_language, zh_hint_sources)
from rebang.contract import ITEMS_SCHEMA, load_channels, source_adapter, telegram_accounts
from rebang.contract.schema import _is_url, is_aware_iso, sanitize_http_url, valid_body_blocks
from rebang.health_time import observation_time
from rebang.ingest.adapters import (
    BudgetExhausted,
    FirstSeenStore,
    SKIP_EXTRACTION_KEY,
    apply_discovery_baseline,
    apply_self_bodied_blocks,
    collect_cookbook_registry,
    collect_html_list,
    collect_qwen_api,
    collect_sitemap,
    extract_article_published_at,
    extract_article_title,
    is_self_bodied_item,
    parse_timestamp,
)
from shiguang.ingest.web import strip_wordpress_rss_footer

ROOT = Path(__file__).resolve().parents[2]
BEIJING = ZoneInfo('Asia/Shanghai')
DEFAULT_CACHE = ROOT / 'var' / 'rebang' / 'cache' / 'ingest'
MEDIA_DAYS = 14          # 与 shiguang/ingest/telegram.py MEDIA_DAYS 一致：图片按条目时间保留 14 天
RSS_BACKFILL_WINDOW_DAYS = 14  # 低频 RSS 首次回填窗：仅允许在 since 前 14 天（且不早于 floor）内补足 initial_backfill_limit 条
SUMMARY_CHARS = 300
PRODUCER = 'ingest'
FEED_LANG = 'en'         # 官方订阅都是英文
MT = '机器翻译'


# ---------- 小工具 ----------

def _aware(moment):
    return moment if moment.tzinfo else moment.replace(tzinfo=BEIJING)


def _iso(moment):
    return _aware(moment).astimezone(BEIJING).isoformat(timespec='seconds')


def _parse_when(value):
    try:
        return _aware(datetime.fromisoformat(str(value or '').strip().replace('Z', '+00:00'))).astimezone(BEIJING)
    except (ValueError, OverflowError):
        return None


def _plain(text, cap=None):
    text = re.sub(r'\s+', ' ', str(text or '')).strip()
    return text[:cap].rstrip() + '…' if cap and len(text) > cap else text


def _sha(value):
    return hashlib.sha1(value.encode('utf-8')).hexdigest()[:16]


def _http_url(url):
    return sanitize_http_url(url)


def _valid_http(url, schemes=('http', 'https')):
    """与契约 schema._is_url 严格同一口径（含反斜杠/空白/控制符/端口与主机名检查）。"""
    if not _is_url(url, allow_empty=False):
        return False
    return urlsplit(url).scheme in schemes


def _image_size(path):
    try:
        from PIL import Image
        with Image.open(path) as im:
            return im.size
    except Exception:
        return None


def _local_image(path, published, now, root=None):
    """仓库/盒子本地图片（TG media 缓存、成品期刊目录图）。契约 image 只收 http(s)，本地图放 image_local。"""
    if published < now - timedelta(days=MEDIA_DAYS) or not path or not os.path.isfile(path):
        return None
    size = _image_size(path)
    if not size:
        return None
    out = {'path': str(path), 'width': size[0], 'height': size[1]}
    if root:
        out['rel'] = os.path.relpath(path, root)
    return out


def source_table():
    """来源 id → (频道 slug, 来源配置)，顺序同 channels.json。"""
    table = {}
    for channel in sorted(load_channels()['channels'], key=lambda c: c['order']):
        for source in channel['sources']:
            table[source['id']] = (channel['slug'], source)
    return table


def telegram_sources():
    """返回 [(None, 来源配置)]，覆盖 bloggers.json 中电报平台全部 19 个频道。"""
    return [
        (None, {
            'id': account['handle'],
            'handle': account['handle'],
            'name': account['name'],
            'type': 'telegram',
            'home': account.get('home') or f'https://t.me/{account["handle"]}',
        })
        for account in telegram_accounts()
    ]


def _is_tg_post(item):
    return item.get('kind') == 'post' and isinstance(item.get('blogger'), dict) and item['blogger'].get('platform') == 'telegram'


def _detect_tg_lang(title, summary, body, quote=None, blocks=None):
    """判定 TG 帖语言：中文原生返回 zh，外文返回 en，中英混排待译返回 mul。"""
    body_parts = []
    if blocks:
        for block in blocks:
            if not isinstance(block, dict):
                continue
            btype = block.get('type')
            if btype in ('p', 'h', 'quote'):
                body_parts.append(block.get('text') or '')
            elif btype in ('ul', 'ol'):
                body_parts.extend(block.get('items') or ())
    elif body:
        body_parts.append(body)
    elif isinstance(quote, dict) and quote.get('kind') == 'forward' and quote.get('text'):
        body_parts.append(quote['text'])
    prose_parts = [p for p in (summary or '', *body_parts) if p]
    all_parts = [p for p in (title or '', *prose_parts) if p]
    combined = '\n'.join(all_parts)
    prose_combined = '\n'.join(prose_parts)
    if any(has_untranslated_english(p) for p in all_parts):
        return 'mul' if _CJK.search(combined) else 'en'
    if is_english_dominant(combined):
        return 'en'
    if has_text(title) and not _CJK.search(_BARE_URL.sub('', title)) and re.search(r'[A-Za-z]', _BARE_URL.sub('', title)):
        if not prose_combined or not _CJK.search(_BARE_URL.sub('', prose_combined)):
            return 'en'
        if is_short_proper_title(title) or is_proper_list(title):
            return 'zh'
        return 'mul'
    return 'zh'


_LEADING_URLS = re.compile(r'^(?:\s*https?://\S+)+\s*')
_CJK = re.compile(r'[\u3400-\u9fff]')


def strip_leading_urls(text):
    """卡片摘要开头常是裸链接（TG 把原文链接放第一行）：入库时去掉，正文 body 保留原样。"""
    return _LEADING_URLS.sub('', str(text or ''))


def guess_lang(*texts):
    return 'zh' if _CJK.search(' '.join(t or '' for t in texts)) else 'en'


_BARE_URL = re.compile(r'https?://[^\s《》「」“”‘’，。、；：！？（）【】<>]+')
_QUOTED = re.compile(r'《[^》]*》|「[^」]*」|“[^”]*”')


def mostly_chinese(title):
    """英文订阅按条判断，只看标题：先去掉《》「」“”里的内容（引用的中文作品名/原话），
    再去掉裸链接（遇中文标点或括号停止），剩下的只要有汉字就是 zh，否则 en。摘要不参与。"""
    rest = _BARE_URL.sub('', _QUOTED.sub('', str(title or '')))
    return bool(_CJK.search(rest))


def _news(source, channel, native_id, title, summary, url, published, now, lang='zh', body=None, image=None,
          image_local=None):
    summary = strip_leading_urls(summary)
    item = {'id': f"{source['id']}:{native_id}", 'kind': 'news', 'channel': channel, 'source_id': source['id'],
            'source_name': source['name'], 'title': title, 'summary': summary, 'url': _http_url(url),
            'image': image, 'published_at': _iso(published), 'fetched_at': _iso(now), 'lang': lang,
            'translated': False, 'body_status': 'unknown'}
    if body:
        item['body'] = body
    if image_local:
        item['image_local'] = image_local
    return item


def _tg_post(source, native_id, title, summary, url, published, now, lang='zh', body=None, image=None,
             image_local=None, profile=None):
    summary = strip_leading_urls(summary)
    handle = source.get('handle') or source['id']
    info = profile if isinstance(profile, dict) else {}
    avatar = sanitize_http_url(info.get('avatar')) or None
    blogger = {
        'platform': 'telegram',
        'handle': handle,
        'display_name': source['name'],
        'avatar': avatar,
    }
    avatar_local = info.get('avatar_local')
    if isinstance(avatar_local, dict) and isinstance(avatar_local.get('path'), str) and avatar_local['path']:
        blogger['avatar_local'] = dict(avatar_local)
    item = {
        'id': f"{source['id']}:{native_id}",
        'kind': 'post',
        'channel': None,
        'source_id': source['id'],
        'source_name': source['name'],
        'title': title,
        'summary': summary,
        'url': _http_url(url),
        'image': image,
        'published_at': _iso(published),
        'fetched_at': _iso(now),
        'lang': lang,
        'translated': False,
        'blogger': blogger,
    }
    if body:
        item['body'] = body
    if image_local:
        item['image_local'] = image_local
    return item


def _status(source, channel, status, count=0, error=None, fetched_at=None):
    out = {'id': source['id'], 'name': source['name'], 'type': source['type'], 'channel': channel,
           'status': status, 'count': count}
    if error:
        out['error'] = error
    if fetched_at:
        out['fetched_at'] = fetched_at
    return out


# ---------- Telegram（只读 tg.db） ----------

_SENTENCE = re.compile(r'[。！？!?]')


def split_tg_text(text):
    """TG 消息没有标题：【…】开头取括号内；否则取首行（过长截到首句或 60 字）。摘要是剩余原文，不编。"""
    text = str(text or '').strip()
    m = re.match(r'^[【\[]([^】\]\n]{2,80})[】\]]\s*(.*)$', text, re.S)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    first, _, rest = text.partition('\n')
    first = first.strip()
    if len(first) <= 60:
        return first, rest.strip()
    gap = re.search(r'\s{2,}', first[8:61])   # 频道常把「标题  正文」用两个空格连在一行
    if gap:
        cut = 8 + gap.start()
        return first[:cut].strip(), (first[cut:] + '\n' + rest).strip()
    stop = _SENTENCE.search(first, 8, 61)
    if stop:
        return first[:stop.end()], (first[stop.end():] + '\n' + rest).strip()
    return first[:60] + '…', text


QUOTE_CHARS = 1500
_NYT_HANDLE = 'shuangyunews_rss'
_NYT_LABEL = '纽约时报双语版'
# 采集器先把 <br> 改成 LF，再序列化正文节点；粗体仍在。
_NYT_HEADER = re.compile(rf'(?:<div\s[^>]*>|<div>)?<b(?:\s[^>]*)?>{_NYT_LABEL}</b>(?:<br\s*/?>|\n)')
_NYT_URL = re.compile(r'https?://[^\s|｜，。；、！？<>]+', re.IGNORECASE)
_NYT_LINK_SEPARATORS = re.compile(r'[\s|｜,，;；、·•。！？]*')


def _nyt_template_parts(raw_html):
    """None = 非模板；空标题 = 已确认模板但无合法标题。"""
    header = _NYT_HEADER.match(raw_html or '')
    if not header:
        return None
    from bs4 import BeautifulSoup

    tail = BeautifulSoup('<div>' + raw_html[header.end():] + '</div>', 'html.parser')
    for br in tail.find_all('br'):
        br.replace_with('\n')
    lines = tail.get_text().split('\n')
    for link in tail.find_all('a', href=True):
        # Remove link labels without shifting any subsequent line numbers.
        link.replace_with('\n' * link.get_text().count('\n'))
    for index, candidate in enumerate(tail.get_text().split('\n')):
        if _NYT_LINK_SEPARATORS.fullmatch(_NYT_URL.sub('', candidate)):
            continue
        title = lines[index].strip()
        if title != _NYT_LABEL:
            return title, '\n'.join(lines[index + 1:]).strip()
        break
    return '', ''


def _tg_clean(handle, text):
    """与旧采集同一套频道文案清理（freechinese 去引流尾巴/广告）；旧模块不在时原样返回。"""
    try:
        from shiguang.ingest.telegram import channel_text
    except Exception:  # pragma: no cover - 旧模块缺依赖时
        return text
    out = channel_text(handle, text)
    return text if out is None else out


def _tg_parts(handle, text, meta):
    """tg.db 原文 + tgmeta → (标题, 摘要原文, 正文, quote, tg)。
    tg.db 遇到回复/引用消息存的是被引用的原文，这里改用公开页面上频道自己写的话；
    转发消息频道自己没写话：正文留空，原帖放进 quote（kind=forward），标题取自原帖，前端标「转发」。"""
    from rebang.tgmeta import merge_meta
    extra = merge_meta(meta)
    quote = extra.get('quote')
    if quote:
        quote = dict(quote, text=_plain(quote['text'], QUOTE_CHARS) if len(quote['text']) > QUOTE_CHARS else quote['text'])
    own = _tg_clean(handle, extra.get('own_text') or '').strip() if extra else ''
    if quote and quote['kind'] == 'forward':
        title, _ = split_tg_text(quote['text'] or text)
        return title, '', '', quote, extra.get('tg')
    if own:
        title, rest = split_tg_text(own)
        return title, rest, own, quote, extra.get('tg')
    if quote:   # 回复但自己只发了图：标题取被引用原文，正文空
        title, _ = split_tg_text(quote['text'])
        return title, '', '', quote, extra.get('tg')
    title, rest = split_tg_text(text)
    return title, rest, str(text).strip(), None, extra.get('tg')


def _telegraph_link(raw):
    """tg.db links（消息正文里的链接，JSON 数组）里第一个 Telegraph 文章链接。"""
    from rebang.extract import is_telegraph_url
    try:
        links = json.loads(raw) if raw else []
    except ValueError:
        return None
    return next((u for u in links if isinstance(u, str) and is_telegraph_url(u)), None)


def telegram_items(db_path, media_root, sources, now, floor, tgmeta=None, tgmeta_channels=None):
    """sources: [(channel, cfg)]。只读打开，不迁移、不写。tgmeta：rebang.tgmeta 缓存里的 messages（<频道>/<消息号> → meta）。"""
    items, statuses = [], []
    db_path = Path(db_path)
    media_root = Path(media_root) if media_root else db_path.resolve().parent
    tgmeta_channels = tgmeta_channels if isinstance(tgmeta_channels, dict) else {}
    if not db_path.is_file():
        return [], [_status(cfg, ch, 'error', error='tg.db 不存在') for ch, cfg in sources]
    con = sqlite3.connect(f'file:{db_path.resolve()}?mode=ro', uri=True)
    try:
        con.execute('pragma query_only=on')
        msg_cols = [r[1] for r in con.execute('pragma table_info(msg)')]
        has_images = 'images' in msg_cols
        last_status = {}
        if con.execute("select 1 from sqlite_master where type='table' and name='status'").fetchone():
            last_status = {r[0]: (r[1], r[2], r[3]) for r in con.execute('select ch,ok,err,at from status')}
        for channel, cfg in sources:
            handle = cfg.get('handle') or cfg['id']
            profile = tgmeta_channels.get(handle) if isinstance(tgmeta_channels.get(handle), dict) else {}
            has_template_html = handle == _NYT_HANDLE and 'html' in msg_cols
            cols = ('id,ts,text' + (',images' if has_images else '') + (',links' if 'links' in msg_cols else '')
                    + (',html' if has_template_html else ''))
            links_index = 3 + has_images
            count = 0
            for row in con.execute(f'select {cols} from msg where ch=? order by id desc', (handle,)):
                msg_id, ts, text = row[0], row[1], row[2]
                published = _parse_when(ts)
                if published is None or published < floor:
                    continue
                title, rest, body, quote, tg = _tg_parts(handle, text, (tgmeta or {}).get(f'{handle}/{msg_id}'))
                template = _nyt_template_parts(row[-1]) if has_template_html else None
                if template is not None:
                    title, rest = template
                    if not title:
                        continue
                media = (tg or {}).get('media', [])
                has_video = (tg or {}).get('video_unavailable') or any(m['type'] == 'video' for m in media)
                if template is None and has_video and title in ('', '[图片]'):
                    title, body = '[视频]', ''
                if not title:
                    continue
                image_local = None
                for rel in (json.loads(row[3]) if has_images and row[3] else []):
                    image_local = _local_image(media_root / rel, published, now, media_root)
                    if image_local:
                        break
                poster = next((m.get('preview_url') or m['url'] for m in media
                               if m.get('preview_url') or m['type'] == 'image'), None)
                poster_url = sanitize_http_url(poster) if poster else ''
                plain_sum = _plain(rest, SUMMARY_CHARS)
                lang = _detect_tg_lang(title, plain_sum, body, quote=quote)
                item = _tg_post(cfg, str(msg_id), title, plain_sum,
                                f'https://t.me/{handle}/{msg_id}', published, now, lang=lang, body=body,
                                image={'url': poster_url} if poster_url and not image_local else None,
                                image_local=image_local, profile=profile)
                if quote:
                    item['quote'] = quote
                if tg:
                    item['tg'] = tg
                article = _telegraph_link(row[links_index] if 'links' in msg_cols else None)
                if article and not quote:
                    item['extract_url'] = article   # 即时预览文章：交给 rebang.extract 抓正文
                items.append(item)
                count += 1
            ok, err, at = last_status.get(handle, (None, None, None))
            status = 'ok' if count else 'empty'
            status_row = _status(cfg, channel, status, count,
                                 error=(f'上次采集：{err}' if ok == 0 and err else None), fetched_at=at)
            if ok in (0, 1):
                status_row['collection_ok'] = bool(ok)
            profile_avatar = sanitize_http_url(profile.get('avatar'))
            if profile_avatar:
                status_row['avatar'] = profile_avatar
            if isinstance(profile.get('avatar_local'), dict) and profile['avatar_local'].get('path'):
                status_row['avatar_local'] = dict(profile['avatar_local'])
            if isinstance(profile.get('bio'), str) and profile['bio'].strip():
                status_row['bio'] = profile['bio'].strip()
            statuses.append(status_row)
    finally:
        con.close()
    return items, statuses


# ---------- 官方订阅 + GitHub Trending（联网可选，结果缓存） ----------

def default_http_get(url, now):
    from shiguang.ingest import http
    response = http.request(url)
    http.check(response, now)
    return response.body


def default_restricted_http_get(url, now, *, allowed_hosts=None, max_bytes=None, timeout=None,
                                deadline=None, monotonic=time.monotonic):
    from shiguang.ingest import http
    kwargs = {'allowed_hosts': allowed_hosts}
    if max_bytes is not None:
        kwargs['max_bytes'] = max_bytes
    if timeout is not None:
        kwargs['timeout'] = timeout
    if deadline is not None:
        kwargs['deadline'] = deadline
        kwargs['monotonic'] = monotonic
    response = http.request_restricted(url, **kwargs)
    http.check(response, now)
    return response.body


_XML_BASE = '{http://www.w3.org/XML/1998/namespace}base'
_ATOM = '{http://www.w3.org/2005/Atom}'


def _join(base, ref):
    try:
        return urljoin(base, ref) if base else ref
    except ValueError:
        return ref


def _atom_link_bases(xml, feed_url):
    """Atom 条目的链接基准地址（xml:base 逐层叠加：feed 地址 → <feed> → <entry> → <link>），
    按文档顺序返回 {(id 或 链接原文, 链接原文): 基准地址}。不是 Atom 或解析不了就返回空。"""
    try:
        root = ET.fromstring(xml)
    except (ET.ParseError, ValueError):
        return {}
    if root.tag != _ATOM + 'feed':
        return {}
    root_base = (root.get(_XML_BASE) or '').strip()
    feed_base = _join(feed_url, root_base) if root_base else feed_url
    out = {}
    for entry in root.findall(_ATOM + 'entry'):
        eb = (entry.get(_XML_BASE) or '').strip()
        entry_base = _join(feed_base, eb) if eb else feed_base
        link = next((l for l in entry.findall(_ATOM + 'link') if l.get('rel', 'alternate') == 'alternate'), None)
        if link is None:
            continue
        href = link.get('href') or ''
        lb = (link.get(_XML_BASE) or '').strip()
        base = _join(entry_base, lb) if lb else entry_base
        out.setdefault((entry.findtext(_ATOM + 'id') or href, href), base)
    return out


def _resolve_link(url, base, *, schemes=('http', 'https')):
    """条目/图片链接：绝对 http(s) 清洗后用（保留合法中文/含空白符路径的编码修复）；相对地址按基准补全；
    带非 http(s) 协议（javascript:/data:/mailto: 等）、含控制符/反斜杠、补全后仍不合格或无基准均置空。"""
    return sanitize_http_url(url, base or '', schemes=schemes)


def _extract_feed_blocks(raw_html, *, base_url=''):
    """Convert opt-in RSS/Atom raw HTML into cleaned, contract-valid blocks (B6).

    Returns ``(blocks, paid_preview)``. Only returns non-empty ``blocks`` when the content
    passes contract, paywall, login-gate, and ``MIN_BODY_CHARS`` checks; returns ``([], True)``
    for paywalled previews, or ``([], False)`` so callers fall back to regular page extraction.
    """
    if not isinstance(raw_html, str) or not raw_html.strip():
        return [], False
    from bs4 import BeautifulSoup
    from rebang.bloggers.common import html_blocks
    from rebang.extract import (
        MIN_BODY_CHARS,
        _PAYWALL_DOM_SEL,
        _clean_extracted_blocks,
        _has_paid_audience,
        _has_paid_cue,
        _looks_like_gate,
    )
    soup = BeautifulSoup(raw_html, 'html.parser')
    if _has_paid_audience(soup):
        return [], True
    probe = BeautifulSoup(str(soup), 'html.parser')
    for tag in probe.select('script, style, noscript, nav, footer, [role="navigation"], [role="contentinfo"], blockquote, q'):
        tag.decompose()
    if probe.select(_PAYWALL_DOM_SEL) or _has_paid_cue(probe.get_text(' ', strip=True)):
        return [], True
    for tag in soup.select('script, style, noscript, iframe, form, button, nav, footer'):
        tag.decompose()
    blocks = html_blocks(str(soup), base_url=base_url)
    blocks, _ = _clean_extracted_blocks(blocks)
    if not blocks or not valid_body_blocks(blocks):
        return [], False
    non_quote_body = blocks_text([b for b in blocks if b.get('type') != 'quote']).strip()
    if _has_paid_cue(non_quote_body):
        return [], True
    body = blocks_text(blocks).strip()
    if len(body) < MIN_BODY_CHARS:
        return [], False
    if _looks_like_gate(soup, body) or (len(body) > 400 and _looks_like_gate(soup, body[-400:])):
        return [], False
    return blocks, False


def _cap_feed_entries(entries, max_items):
    limit = max(0, int(max_items))
    if len(entries) <= limit:
        return entries
    epoch = datetime(1970, 1, 1, tzinfo=BEIJING)
    indexed = list(enumerate(entries))
    indexed.sort(
        key=lambda pair: (
            parse_timestamp(
                pair[1].get('ts') or pair[1].get('article_published_at') or pair[1].get('first_seen')
            ) or epoch,
            -pair[0],
        ),
        reverse=True,
    )
    return [entry for _, entry in indexed[:limit]]


def parse_feed(xml, feed_url=None, *, use_content_encoded=False, fallback_date=None,
               provides_blocks=False, since=None, max_items_per_run=None,
               initial_backfill_limit=None, backfill_floor=None):
    from shiguang.ingest import web
    bases = _atom_link_bases(xml, feed_url)
    raw_entries = web.parse(
        xml,
        with_publication=True,
        use_content_encoded=use_content_encoded,
        fallback_date=fallback_date,
        include_raw_html=bool(provides_blocks),
    )
    since_dt = parse_timestamp(since) if since else None
    if since_dt is not None:
        recent = [e for e in raw_entries if e['ts'] is None or e['ts'] >= since_dt]
        backfill_limit = (
            max(0, int(initial_backfill_limit))
            if initial_backfill_limit is not None and not isinstance(initial_backfill_limit, bool)
            else 0
        )
        if backfill_limit > 0 and len(recent) < backfill_limit:
            backfill_cutoff = since_dt - timedelta(days=RSS_BACKFILL_WINDOW_DAYS)
            if backfill_floor is not None:
                floor_dt = (
                    _aware(backfill_floor).astimezone(BEIJING)
                    if isinstance(backfill_floor, datetime)
                    else parse_timestamp(backfill_floor)
                )
                if floor_dt is not None:
                    backfill_cutoff = max(backfill_cutoff, floor_dt)
            needed = backfill_limit - len(recent)
            backfill = [
                e for e in raw_entries
                if e['ts'] is not None and backfill_cutoff <= e['ts'] < since_dt
            ][:needed]
            raw_entries = recent + backfill
        else:
            raw_entries = recent
    if max_items_per_run is not None:
        raw_entries = raw_entries[:max(0, int(max_items_per_run))]
    out = []
    for e in raw_entries:
        raw = e['url'] or ''
        base = bases.get((e['id'] or raw, raw), feed_url)
        ts = _iso(e['ts']) if e['ts'] is not None else None
        resolved_url = _resolve_link(raw, base)
        img_base = resolved_url or base
        image = next(
            (img for u in (e.get('images') or [])
             if (raw_img := _resolve_link(u, img_base, schemes=('https',)))
             and (img := _resolve_link(unwrap_image_url(raw_img), None, schemes=('https',)))),
            None,
        )
        entry = {'id': e['id'] or _sha(raw or e['title']), 'ts': ts, 'title': e['title'] or '',
                 'summary': e['body'] or '', 'url': resolved_url,
                 'image': image,
                 'published_at_verified': e.get('published_at_verified', False),
                 'feed_attribution': e.get('feed_attribution', True)}
        if e.get('needs_date_fallback'):
            entry['needs_date_fallback'] = True
        if provides_blocks:
            blocks_base = resolved_url or sanitize_http_url(base or '')
            blocks, paid_preview = _extract_feed_blocks(e.get('raw_html'), base_url=blocks_base)
            if paid_preview:
                entry['paid_preview'] = True
            elif blocks:
                entry['blocks'] = blocks
        out.append(entry)
    return out


def parse_trending(html, now):
    """github.com/trending 公开页：仓库名、简介、语言、今日星数。页面无时间，用抓取时间。"""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    out = []
    for art in soup.select('article.Box-row'):
        link = art.select_one('h2 a[href]')
        if not link:
            continue
        repo = re.sub(r'\s+', '', link['href']).strip('/')
        if repo.count('/') != 1:
            continue
        desc = art.select_one('p')
        lang = art.select_one('[itemprop=programmingLanguage]')
        today = art.select_one('span.d-inline-block.float-sm-right')
        meta = ' · '.join(x for x in (lang.get_text(strip=True) if lang else '',
                                       today.get_text(' ', strip=True) if today else '') if x)
        summary = desc.get_text(' ', strip=True) if desc else ''
        out.append({'id': repo, 'ts': _iso(now), 'title': repo, 'summary': summary, 'meta': meta,
                    'url': f'https://github.com/{repo}', 'image': None})
    if not out:
        raise ValueError('trending 页面结构变化：没有找到 article.Box-row')
    return out


def _trending_meta_zh(meta):
    language, sep, stars = meta.rpartition(' · ')
    count = re.fullmatch(r'([0-9,]+) stars? today', stars)
    if not count and sep:
        return meta
    if not count:
        language = stars
    return ' · '.join(part for part in (f'编程语言：{language}' if language else '',
                                        f'今日新增 {count[1]} 星' if count else '') if part)


def _cache_path(cache, sid):
    return Path(cache) / f'{sid}.json'


def _read_cache(cache, sid):
    try:
        return json.loads(_cache_path(cache, sid).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, path)


def _preserve_tg_success(rows, cache, now):
    # The legacy DB keeps a single attempt per channel. Keep the last observed success with the ingest cache.
    key = 'telegram-health'
    saved = _read_cache(cache, key)
    saved = saved if isinstance(saved, dict) else {}
    updated = {}
    for row in rows:
        source_id = row['id']
        previous = observation_time(_parse_when(saved.get(source_id)), now)
        reported = observation_time(_parse_when(row.get('fetched_at')), now) if row.get('collection_ok') else None
        last_ok = max(filter(None, (previous, reported)), default=None)
        row['last_ok_at'] = _iso(last_ok) if last_ok else None
        if last_ok:
            updated[source_id] = row['last_ok_at']
    if updated != saved:
        save_cache(_write_json, _cache_path(cache, key), updated)


RETRY_BACKOFF_SECONDS = 0.5
TRANSIENT_REMOTE_ERRORS = frozenset(('network', 'timeout'))


def _is_transient_remote_error(ex):
    """仅对瞬时网络连接失败/超时错误重试；严禁对 401/403/404、blocked、login_expired、parse 重试。"""
    code = getattr(ex, 'code', None)
    if isinstance(code, str):
        return code in TRANSIENT_REMOTE_ERRORS
    return isinstance(ex, (TimeoutError, ConnectionError))


def _fetch_remote_once_retry(http_get, url, now, sleep):
    try:
        return http_get(url, now)
    except Exception as ex:
        if not _is_transient_remote_error(ex):
            raise
        sleep(RETRY_BACKOFF_SECONDS)
        return http_get(url, now)


NEW_ADAPTER_BUDGET_SECONDS = 120.0
LEGACY_ADAPTERS = frozenset(('rss_atom', 'github_trending'))


def _fetch_restricted_once_retry(call, *, sleep, budget_check=None, deadline=None, monotonic=time.monotonic):
    """对受限 HTTPS 适配器瞬时网络/超时错误最多重试 1 次，严格遵守剩余预算与非瞬时错误不重试。"""
    try:
        return call()
    except BudgetExhausted:
        raise
    except Exception as ex:
        if not _is_transient_remote_error(ex):
            raise
        if deadline is not None:
            rem = float(deadline) - monotonic()
            if rem <= 0.0:
                raise BudgetExhausted() from None
            if rem <= RETRY_BACKOFF_SECONDS:
                raise
        elif budget_check is not None:
            rem = float(budget_check())
            if rem <= RETRY_BACKOFF_SECONDS:
                raise
        sleep(RETRY_BACKOFF_SECONDS)
        if budget_check is not None:
            budget_check()
        return call()


def _make_restricted_fetcher(http_get, restricted_http_get, now, *, sleep=time.sleep, budget_check=None,
                             deadline=None, monotonic=time.monotonic):
    from shiguang.ingest import http

    if restricted_http_get is not None:
        def _custom_restricted(url, *, allowed_hosts=None, max_bytes=http.DEFAULT_MAX_PAGE_BYTES):
            def _once():
                if budget_check is not None:
                    budget_check()
                return restricted_http_get(url, allowed_hosts=allowed_hosts, max_bytes=max_bytes)
            return _fetch_restricted_once_retry(
                _once, sleep=sleep, budget_check=budget_check, deadline=deadline, monotonic=monotonic,
            )
        return _custom_restricted
    if http_get is default_http_get:
        def _default_fetch(url, *, allowed_hosts=None, max_bytes=http.DEFAULT_MAX_PAGE_BYTES):
            def _once():
                timeout = http.DEFAULT_TIMEOUT_SECONDS
                if budget_check is not None:
                    rem = budget_check()
                    timeout = min(timeout, float(rem))
                return default_restricted_http_get(
                    url, now, allowed_hosts=allowed_hosts, max_bytes=max_bytes, timeout=timeout,
                    deadline=deadline, monotonic=monotonic,
                )
            return _fetch_restricted_once_retry(
                _once, sleep=sleep, budget_check=budget_check, deadline=deadline, monotonic=monotonic,
            )
        return _default_fetch

    def _wrapped_custom(url, *, allowed_hosts=None, max_bytes=http.DEFAULT_MAX_PAGE_BYTES):
        def _once():
            if budget_check is not None:
                budget_check()
            http.validate_public_https_url(url, allowed_hosts=allowed_hosts)
            raw = http_get(url, now)
            if isinstance(raw, (bytes, bytearray)) and len(raw) > max_bytes:
                raise http.FetchFailure('response_too_large')
            return raw
        return _fetch_restricted_once_retry(
            _once, sleep=sleep, budget_check=budget_check, deadline=deadline, monotonic=monotonic,
        )
    return _wrapped_custom


def _fetch_adapter_entries(cfg, adapter, now, *, http_get, sleep, restricted_fetch, first_seen_store,
                           budget_check=None, floor=None):
    opts = cfg.get('adapter_config') or {}
    if adapter == 'github_trending':
        raw = _fetch_remote_once_retry(http_get, cfg['url'], now, sleep)
        return parse_trending(raw.decode('utf-8', 'replace'), now)
    if adapter == 'rss_atom':
        raw = _fetch_remote_once_retry(http_get, cfg['url'], now, sleep)
        fallback_date = opts.get('fallback_date')
        since_opt = opts.get('since')
        max_items_opt = opts.get('max_items_per_run')
        parsed = parse_feed(
            raw,
            cfg['url'],
            use_content_encoded=bool(opts.get('use_content_encoded')),
            fallback_date=fallback_date,
            provides_blocks=bool(opts.get('provides_blocks')),
            since=None if fallback_date else since_opt,
            max_items_per_run=None if fallback_date else max_items_opt,
            initial_backfill_limit=None if fallback_date else opts.get('initial_backfill_limit'),
            backfill_floor=None if fallback_date else floor,
        )
        if fallback_date:
            parsed = apply_discovery_baseline(
                parsed,
                source_id=cfg['id'],
                since=since_opt,
                initial_backfill_limit=opts.get('initial_backfill_limit', 5),
                first_seen_store=first_seen_store,
                now=now,
            )
            if max_items_opt is not None:
                parsed = _cap_feed_entries(parsed, max_items_opt)
        return parsed
    if adapter == 'sitemap':
        return collect_sitemap(
            cfg, fetch_fn=restricted_fetch, now=now, first_seen_store=first_seen_store,
            budget_check=budget_check,
        )
    if adapter == 'html_list':
        return collect_html_list(cfg, fetch_fn=restricted_fetch, now=now, first_seen_store=first_seen_store)
    if adapter == 'cookbook_registry':
        return collect_cookbook_registry(cfg, fetch_fn=restricted_fetch, now=now)
    if adapter == 'qwen_api':
        return collect_qwen_api(cfg, fetch_fn=restricted_fetch, now=now, budget_check=budget_check)
    raise ValueError(f'unsupported adapter: {adapter}')


def remote_items(sources, now, floor, *, fetch, cache, http_get, sleep=time.sleep,
                 restricted_http_get=None, first_seen_store=None,
                 new_adapter_budget_seconds=NEW_ADAPTER_BUDGET_SECONDS, monotonic=time.monotonic):
    items, statuses = [], []
    store = first_seen_store
    owns_store = False
    if store is None and cache is not None:
        store = FirstSeenStore(Path(cache) / 'first_seen.json')
        owns_store = True
    budget_remaining = float(new_adapter_budget_seconds)
    for channel, cfg in sources:
        sid, entries, state, error, fetched_at = cfg['id'], None, None, None, None
        cache_warning = None
        budget_skipped = False
        adapter = source_adapter(cfg)
        opts = cfg.get('adapter_config') or {}
        is_new_adapter = adapter not in LEGACY_ADAPTERS
        if fetch:
            if is_new_adapter and budget_remaining <= 0.0:
                budget_skipped = True
                print(f'ingest: budget exhausted (0.0s/{new_adapter_budget_seconds:.1f}s), '
                      f'skipping {sid} ({adapter})', file=sys.stderr)
            else:
                t0 = monotonic() if is_new_adapter else 0.0
                source_deadline = (t0 + budget_remaining) if is_new_adapter else None

                def _check_budget():
                    rem = source_deadline - monotonic()
                    if rem <= 0.0:
                        raise BudgetExhausted()
                    return rem

                budget_check = _check_budget if is_new_adapter else None
                restricted_fetch = _make_restricted_fetcher(
                    http_get,
                    restricted_http_get,
                    now,
                    sleep=sleep,
                    budget_check=budget_check,
                    deadline=source_deadline,
                    monotonic=monotonic,
                )
                try:
                    parsed = _fetch_adapter_entries(
                        cfg, adapter, now,
                        http_get=http_get, sleep=sleep,
                        restricted_fetch=restricted_fetch,
                        first_seen_store=store,
                        budget_check=budget_check,
                        floor=floor,
                    )
                except BudgetExhausted:
                    budget_skipped = True
                    budget_remaining = 0.0
                    print(f'ingest: budget exhausted mid-source ({sid}/{adapter}), '
                          'falling back to cache', file=sys.stderr)
                except Exception as ex:  # 一家失败不影响其它家；错误只记代码，不带响应体
                    code = getattr(ex, 'code', None) or (
                        'timeout' if isinstance(ex, TimeoutError)
                        else 'network' if isinstance(ex, ConnectionError)
                        else 'invalid_content' if isinstance(ex, (ET.ParseError, ValueError))
                        else type(ex).__name__
                    )
                    state, error = 'error', str(code)
                else:
                    entries, fetched_at = parsed, _iso(now)
                    state = 'ok' if entries else 'empty'
                    if not save_cache(_write_json, _cache_path(cache, sid),
                                      {'fetched_at': fetched_at, 'url': cfg['url'], 'entries': entries}):
                        cache_warning = 'write_failed'
                finally:
                    if is_new_adapter and not budget_skipped:
                        budget_remaining = max(0.0, source_deadline - monotonic())
        if entries is None:
            cached = _read_cache(cache, sid)
            if cached:
                entries, fetched_at = cached.get('entries') or [], cached.get('fetched_at')
                state = state or 'cached'
            else:
                entries = []
                state = state or 'not_fetched'
        count = 0
        for e in entries:
            # 缓存里的链接不再补全（旧缓存没存基准地址）：不合格就置空，条目保留
            link = _resolve_link(e.get('url'), None)
            needs_date_fallback = bool(e.get('needs_date_fallback'))
            needs_title_fallback = bool(e.get('needs_title_fallback'))
            cached_meta = store.get_entry(sid, link) if (store is not None and link) else None
            timestamp = e.get('ts')
            published = _parse_when(timestamp) if timestamp else None
            verified = (adapter == 'rss_atom' and not needs_date_fallback
                        and e.get('published_at_verified') is True
                        and is_aware_iso(timestamp) and published is not None)
            date_still_pending = False
            if needs_date_fallback and published is None:
                article_pub = e.get('article_published_at') or (cached_meta.get('article_published_at') if cached_meta else None)
                if article_pub:
                    published = _parse_when(article_pub)
                    verified = bool(
                        e.get('article_published_at_verified')
                        if 'article_published_at_verified' in e
                        else (cached_meta.get('article_published_at_verified') if cached_meta else False)
                    )
                else:
                    first_seen_ts = e.get('first_seen') or (cached_meta.get('first_seen') if cached_meta else None)
                    if not first_seen_ts and store is not None and link:
                        first_seen_ts = store.record(sid, link, _iso(now), baseline_only=False)['first_seen']
                    published = _parse_when(first_seen_ts)
                    date_still_pending = opts.get('fallback_date') != 'first_seen'
            published = published or now
            if adapter not in ('github_trending', 'cookbook_registry') and published < floor:
                continue
            raw_title = e.get('title')
            if needs_title_fallback and cached_meta and cached_meta.get('article_title'):
                raw_title = cached_meta['article_title']
                needs_title_fallback = False
            title = _plain(raw_title)
            if not title:
                continue
            full = _plain(e.get('summary'))
            if adapter == 'rss_atom':
                full = strip_wordpress_rss_footer(full)
            meta = e.get('meta') or ''
            if adapter == 'github_trending':
                lang = guess_lang(full)  # Trending 的 title 是仓库名
                if not has_text(full) or chinese_text(full):
                    meta = _trending_meta_zh(meta)
            elif cfg.get('lang_hint') == 'zh':
                lang = 'zh'
            else:   # 先按标题判断，抽取正文后再检查是否混有待译文本
                lang = 'zh' if mostly_chinese(title) else FEED_LANG
            body = '\n'.join(filter(None, (full, meta)))
            if (adapter == 'rss_atom' and opts.get('provides_blocks') is True
                    and not e.get('blocks') and not e.get('paid_preview')):
                # Fallback when provides_blocks failed validation/cap: keep body at summary length
                # so regular page extraction can still run instead of getting stuck at >= HAVE_BODY_CHARS.
                body = _plain(full, SUMMARY_CHARS)
            # 图片地址坏了（缺主机名、控制符等）只丢图、条目保留；旧缓存里的坏图同样在这里挡掉
            fresh = published >= now - timedelta(days=MEDIA_DAYS)
            raw_img = _resolve_link(e.get('image'), None) if fresh else ''
            img_url = _resolve_link(unwrap_image_url(raw_img), None) if raw_img else ''
            image = {'url': img_url} if img_url else None
            native = e['id'] if adapter == 'github_trending' else str(e.get('id') or _sha(e.get('url') or title))
            item = _news(cfg, channel, native, title, _plain(full, SUMMARY_CHARS), link, published, now,
                         lang=lang, body=body, image=image)
            item['published_at_verified'] = verified
            if adapter == 'rss_atom':
                item['feed_attribution'] = e.get('feed_attribution') is not False  # 旧缓存未保留署名信息，不投票
            if fetched_at:
                item['fetched_at'] = fetched_at
            if opts.get('summary_only') is True:
                item['web_body_source'] = 'summary_only'
                item[SKIP_EXTRACTION_KEY] = True
            elif e.get('paid_preview') is True:
                item['web_body_source'] = 'paid_preview'
                item[SKIP_EXTRACTION_KEY] = True
            elif e.get('blocks') and valid_body_blocks(e['blocks']):
                apply_self_bodied_blocks(item, e['blocks'])
            if date_still_pending:
                item['_needs_date_fallback'] = True
            if needs_title_fallback:
                item['_needs_title_fallback'] = True
            items.append(item)
            count += 1
        run_count = (0 if state == 'error' else count) if (fetch and not budget_skipped) else None
        if state in ('ok', 'cached') and not count:
            state = 'empty'
        row = dict(_status(cfg, channel, state, count, error=error, fetched_at=fetched_at), run_count=run_count)
        if cache_warning:
            row['cache_warning'] = cache_warning
        if budget_skipped:
            row['budget_skipped'] = True
        statuses.append(row)
    if owns_store and store is not None:
        save_cache(store.save)
    return items, statuses


# ---------- 旧 #88 主条优先级（本地整理稿只参与折叠） ----------

def default_inbox_loader(source_id):
    from shiguang.ingest.feeds import load_issues

    sources = json.loads((ROOT / 'sources.json').read_text(encoding='utf-8'))['sources']
    source = next(s for s in sources if s['id'] == source_id)
    with contextlib.redirect_stdout(sys.stderr):
        return load_issues(source, local=True)


def _legacy_link(url):
    url = re.sub(r'^http://', 'https://', url.strip())
    url = re.sub(r'^https://t\.me/s/', 'https://t.me/', url)
    return url.split('#', 1)[0].rstrip('/')


def _remember_fold_preference(items, floor, loader):
    if not items:
        return
    try:
        issues = loader(load_channels()['highlights']['source_id'])
    except Exception:  # 与旧入口一样，整理稿不可用时仍能采集新闻
        return
    by_url = {}
    for item in items:
        if item['kind'] == 'news' and item['url']:
            by_url.setdefault(_legacy_link(item['url']), item)
    cut = floor.replace(hour=0, minute=0, second=0, microsecond=0)
    for feed, _ in issues:
        day = _parse_when(feed.get('date'))
        if day is None or day < cut:
            continue
        for section in feed.get('sections') or []:
            for entry in section.get('items') or []:
                url = _http_url(entry.get('link')) if isinstance(entry, dict) else ''
                target = by_url.get(_legacy_link(url)) if url else None
                if target is not None:
                    target['fold_preferred'] = True


# ---------- 翻译（rebang/translate 由 bloggers 分支提供；没有就留 translated=false） ----------

def default_translator():
    """共享 rebang.translate 的缓存（var/rebang/translate/cache.json + pending.json）。返回 (fn, engine, saver) 或 None。"""
    try:
        from rebang.translate import Translator
    except ImportError:
        return None
    translator = Translator()
    if translator.engine == 'none':
        return None
    return translator.translate_detailed, translator.engine, translator.save


def _call_translator(fn, texts, kinds=None):
    """兼容测试里只收 (texts, src) 的假翻译器。"""
    if not texts:
        return None
    try:
        got = fn(texts, 'en', kinds) if kinds is not None else fn(texts, 'en')
    except TypeError:
        got = fn(texts, 'en')
    if isinstance(got, tuple):
        out, engine = got
    elif got is None:
        return None
    else:
        out, engine = got, None
    if not (isinstance(out, list) and len(out) == len(texts)):
        return None
    return out, engine


def _translate_one(fn, texts, kinds=None):
    """一批一起翻；缺一段则逐段再试，这样标题/摘要不必等正文。返回 (译文或 None 的列表, engine) 或 None。"""
    if not texts:
        return None
    got = _call_translator(fn, texts, kinds)
    if got:
        return got
    out, engine, any_hit = [], None, False
    for i, text in enumerate(texts):
        if not (text or '').strip():
            out.append('')
            continue
        kind = [kinds[i]] if kinds and i < len(kinds) else None
        one = _call_translator(fn, [text], kind)
        if one:
            out.append(one[0][0])
            engine = one[1]
            any_hit = True
        else:
            out.append(None)
    return (out, engine) if any_hit else None


_BLOCK_URL = re.compile(r'https?://[^\s《》「」“”‘’，。、；：！？（）【】<>]+')
_BLOCK_LATIN = re.compile(r'[A-Za-zÀ-ÖØ-öø-ÿ]')


def _block_needs_translation(text):
    """Skip pure punctuation/digits/URLs/non-Latin blocks without mutating source blocks."""
    return isinstance(text, str) and bool(_BLOCK_LATIN.search(_BLOCK_URL.sub('', text)))


def _blocks_texts(blocks):
    """抽出 blocks 里待译文本，返回 (定位键, 文本列表)。定位键是 (下标, 'text' 或条目下标)。"""
    keys, texts = [], []
    for i, block in enumerate(blocks or []):
        if not isinstance(block, dict):
            continue
        btype = block.get('type')
        if btype in ('p', 'h', 'quote') and block.get('text'):
            if _block_needs_translation(block['text']):
                keys.append((i, 'text'))
                texts.append(block['text'])
        elif btype in ('ul', 'ol'):
            for j, line in enumerate(block.get('items') or []):
                if line and _block_needs_translation(line):
                    keys.append((i, j))
                    texts.append(line)
    return keys, texts


def _blocks_public_ok(blocks):
    """Single publication-aligned gate for translated blocks (blocks_public_ok over blocks_gate_text)."""
    return isinstance(blocks, list) and bool(blocks) and valid_body_blocks(blocks) and blocks_public_ok(blocks)


def _blocks_all_cached(fn, btexts):
    """Return True when fn is the cache-only Translator and every block text is already cached."""
    from rebang.translate import Translator
    if getattr(fn, '__func__', None) is not Translator.translate_detailed:
        return False
    tr_obj = getattr(fn, '__self__', None)
    if tr_obj is None or tr_obj.engine != 'cache' or tr_obj.cache is None:
        return False
    return all(tr_obj.cache.get(t, 'en') is not None for t in btexts)


def _texts_all_cached(fn, texts, src_lang='en'):
    """Return True when texts is empty or every text already hits Translator.cache."""
    if not texts:
        return True
    from rebang.translate import Translator
    if getattr(fn, '__func__', None) is not Translator.translate_detailed:
        return False
    tr_obj = getattr(fn, '__self__', None)
    if tr_obj is None or tr_obj.cache is None:
        return False
    return all(tr_obj.cache.get(t, src_lang) is not None for t in texts)


def _apply_block_texts(blocks, keys, texts):
    import copy
    out = copy.deepcopy(blocks)
    for (i, field), zh in zip(keys, texts):
        if field == 'text':
            out[i]['text'] = zh
        else:
            out[i]['items'][field] = zh
    return out


def _summary_from_body(body, limit=300):
    body = (body or '').strip()
    if len(body) <= limit:
        return body
    return body[:limit].rstrip()


def apply_translation(items, translator, cache=None, sources=None, *, pregate=None):
    """翻译非中文条目的待译字段（保留已有中文和 GitHub Trending 仓库名）。按条增量：
    已译过的条目（cache/translations.json，按 id+标题+摘要+正文）直接复用；新条目或新抽出的
    正文才调。默认翻译器只查 rebang.translate 缓存，缺的原文进 pending.json，等 Grok 补译后
    （python3 -m rebang.translate fill）下次生成即带上。

    标题和摘要一旦有译文就写入，不等待正文。正文稍后补上；在此之前详情页用中文摘要，并标明全文还在翻译。
    """
    # Reconcile the original language after extraction, even when there is no translator.
    orig_langs = [str(item.get('lang') or '') for item in items]
    for item in items:
        if _is_tg_post(item):
            item['lang'] = _detect_tg_lang(item.get('title'), item.get('summary'), item.get('body'),
                                           quote=item.get('quote'), blocks=item.get('blocks'))
        else:
            item['lang'] = web_language(item)
        if item['lang'].startswith('zh'):
            if item.get('translated'):
                item['translated'] = False
            item.pop('translation', None)
    if not translator:
        for item in items:
            item.pop('translation_skipped_reason', None)
        return 0
    fn, default_engine = translator[0], translator[1]
    from rebang.translate.pregate import is_chinese_lang, is_translation_disabled, pregate_for_translator
    translation_disabled = is_translation_disabled(translator)
    store_path = Path(cache) / 'translations.json' if cache else None
    try:
        store = json.loads(store_path.read_text(encoding='utf-8')) if store_path else {}
    except (OSError, ValueError):
        store = {}
    def key(i):
        base = i['id'] + '\n' + i['title'] + '\n' + i['summary'] + '\n' + (i.get('body') or '')
        qtext = ((i.get('quote') or {}).get('text') or '') if isinstance(i.get('quote'), dict) else ''
        return _sha(base + '\n' + qtext if qtext else base)
    done, changed = 0, False
    if pregate is None and not translation_disabled:
        pregate = pregate_for_translator(translator, cache_dir=cache)
    for item, orig_lang in zip(items, orig_langs):
        web = is_web_news(item)
        tg_post = _is_tg_post(item)
        strict_zh = web or tg_post
        zh_check = public_text if (not web or item.get('source_id') in zh_hint_sources()) else chinese_text
        if (item.get('web_body_source') in ('paid_preview', 'unverified_article') or item['lang'].startswith('zh')
                or (web and not needs_translation(item)) or (not web and item['lang'] == 'und')):
            item.pop('translation_skipped_reason', None)
            # 中文 TG 帖的英文评论仍尝试补译，避免详情评论楼丢失英文热评
            if tg_post and isinstance(item.get('tg'), dict):
                for comment in item['tg'].get('comments') or []:
                    ctext = comment.get('text') if isinstance(comment, dict) else None
                    if ctext and not comment.get('text_zh') and is_english_dominant(ctext):
                        res = _translate_one(fn, [ctext], ['comment'])
                        if res and isinstance(res[0][0], str) and public_text(res[0][0]):
                            comment['text_zh'] = res[0][0].strip()
            continue
        hit = store.get(key(item))
        body = (item.get('body') or '').strip()
        src_sum = item.get('summary') or ''
        quote_text = ((item.get('quote') or {}).get('text') or '').strip() if isinstance(item.get('quote'), dict) else ''
        keep_title = (native_title(item) if web else (
            public_text(item.get('title')) or (
                item.get('lang') == 'mul' and (is_short_proper_title(item.get('title')) or is_proper_list(item.get('title')))
            )
        )) if strict_zh else False
        keep_summary = (native_summary(item) if web else (not has_text(src_sum) or public_text(src_sum))) if strict_zh else False
        if strict_zh:
            if web:
                keep_body = native_body(item)
            elif item.get('blocks') and valid_body_blocks(item['blocks']):
                raw_btext = blocks_text(item['blocks'])
                keep_body = not has_text(raw_btext) or blocks_public_ok(item['blocks'])
            else:
                keep_body = not has_text(body) or public_text(body)
        else:
            keep_body = False
        keep_quote = not quote_text or not is_english_dominant(quote_text)
        article_source = web and item.get('web_body_source') == 'article'
        summary_only_source = web and item.get('web_body_source') == 'summary_only' and item.get('source_id') in summary_only_sources()
        effective_blocks = has_effective_article_blocks(item) if article_source else bool(item.get('blocks'))
        cached_summary = hit.get('summary') if isinstance(hit, dict) else None
        if keep_title or keep_summary:
            hit = dict(hit or {})
            hit.setdefault('engine', default_engine)
            if keep_title:
                hit['title'] = item['title']
            if keep_summary:
                hit['summary'] = src_sum
                hit.pop('summary_source', None)
        if strict_zh and isinstance(hit, dict):
            # 旧版可能把空摘要/英文回显写成命中。重新查字段缓存，不能永久跳过。
            hit = dict(hit)
            for field in ('title', 'summary', 'body'):
                candidate = hit.get(field)
                if field == 'body' and article_source:
                    usable = public_text(candidate) and usable_article_translation(item, candidate, hit.get('title'), cached_summary)
                elif field == 'title' and web and is_proper_title_echo(item.get('title'), candidate):
                    usable = True
                else:
                    usable = zh_check(candidate)
                if (field == 'title' and not keep_title or field == 'summary' and not keep_summary
                        or field == 'body' and body) and not usable:
                    hit.pop(field, None)
            if web and not keep_summary and hit.get('summary_source') != src_sum:
                hit.pop('summary', None)
            if hit.get('blocks'):
                blocks_ok = (_blocks_public_ok(hit['blocks'])
                             and (not article_source or (effective_blocks
                                  and usable_article_translation(item, blocks_gate_text(hit['blocks']), hit.get('title'), cached_summary))))
                if not blocks_ok:
                    hit.pop('blocks', None)
                    hit.pop('blocks_source', None)
            if hit.get('quote_text') and not zh_check(hit['quote_text']):
                hit.pop('quote_text', None)
        derive_summary = bool(body and src_sum and (src_sum == body or body.startswith(src_sum)))
        article_blocks_only = article_source and effective_blocks
        blocks_fallback = bool(article_blocks_only and isinstance(hit, dict)
                               and hit.get('blocks_fallback') and not hit.get('blocks'))
        has_hit_body = bool(hit and hit.get('body'))
        has_hit_blocks = bool(hit and hit.get('blocks'))
        missing_blocks = (not keep_body and not summary_only_source and effective_blocks
                          and not blocks_fallback and not has_hit_blocks)
        if missing_blocks and article_blocks_only and has_hit_body:
            # Legacy body-only hits: reuse zero-cost cached blocks when all are already present,
            # otherwise never enqueue new block translations.
            _, cached_btexts = _blocks_texts(item.get('blocks'))
            if cached_btexts and not _blocks_all_cached(fn, cached_btexts):
                missing_blocks = False
        if article_blocks_only:
            missing_body = (not keep_body and not summary_only_source and bool(body)
                            and not (has_hit_body or has_hit_blocks) and blocks_fallback)
        else:
            missing_body = not keep_body and not summary_only_source and bool(body) and not has_hit_body
        missing_quote = tg_post and not keep_quote and not (hit and hit.get('quote_text'))
        # 0) 文章级入译前初筛（decision-2）：仅对未命中翻译缓存的新增待译非中文文章调用
        is_orig_zh_source = is_chinese_lang(orig_lang) or item.get('source_id') in zh_hint_sources()
        if pregate is not None and pregate.enabled and not translation_disabled and not is_orig_zh_source:
            pending_texts = []
            if not hit or not hit.get('title') or hit.get('summary') is None:
                if not keep_title and not (hit and hit.get('title')):
                    pending_texts.append(item['title'])
                need_summary = not (hit and hit.get('summary') is not None)
                if need_summary and src_sum.strip() and (web or not derive_summary or not (hit and hit.get('body'))):
                    pending_texts.append(src_sum)
            if missing_body:
                pending_texts.append(body)
            if missing_quote:
                pending_texts.append(quote_text)
            if missing_blocks:
                _, pregate_btexts = _blocks_texts(item.get('blocks'))
                pending_texts.extend(pregate_btexts)
            if pending_texts and not _texts_all_cached(fn, pending_texts, 'en'):
                verdict = pregate.evaluate(item, source_lang=orig_lang)
                if verdict.skip:
                    item['translated'] = False
                    item.pop('translation', None)
                    item['translation_skipped_reason'] = verdict.noise_category
                    continue
                item.pop('translation_skipped_reason', None)
            else:
                item.pop('translation_skipped_reason', None)
        else:
            item.pop('translation_skipped_reason', None)
        # 1) 标题和摘要单独翻，不被长正文拖住
        if not hit or not hit.get('title') or hit.get('summary') is None:
            texts, slots, kinds = [], [], []
            if not keep_title and not (hit and hit.get('title')):
                texts.append(item['title']); slots.append('title'); kinds.append('title')
            need_summary = not (hit and hit.get('summary') is not None)
            if need_summary and src_sum.strip() and (web or not derive_summary or not (hit and hit.get('body'))):
                texts.append(src_sum); slots.append('summary'); kinds.append('summary')
            result = _translate_one(fn, texts, [f'web:{kind}' for kind in kinds] if web else kinds) if texts else None
            if result:
                out, engine = result
                mapped = {slot: zh for slot, zh in zip(slots, out)
                          if isinstance(zh, str) and zh.strip() and (
                              not strict_zh
                              or zh_check(zh)
                              or (web and slot == 'title' and is_proper_title_echo(item.get('title'), zh))
                          )}
                title = item['title'] if keep_title else mapped.get('title') or (hit or {}).get('title')
                summary = mapped.get('summary')
                if summary is None:
                    summary = (hit or {}).get('summary')
                if summary is None and not src_sum.strip():
                    summary = ''
                # 标题已译、摘要还在排队时先上标题，预览暂空，避免英文摘要出现在列表；下次仍会重试摘要
                summary_pending = False
                if summary is None and (title or '').strip():
                    summary, summary_pending = '', True
                if (title or '').strip() and summary is not None:
                    prev = dict(hit or {})
                    prev.update({
                        'title': title, 'summary': summary,
                        'engine': engine or prev.get('engine') or default_engine,
                    })
                    if web and 'summary' in mapped:
                        prev['summary_source'] = src_sum
                    if summary_pending:
                        prev['summary_pending'] = True
                    else:
                        prev.pop('summary_pending', None)
                    hit = store[key(item)] = prev
                    changed = True
        # 2) 正文、blocks 和 TG 引用原帖另一次，缺了也不撤掉已有的标题/摘要
        if hit and hit.get('title') and (missing_body or missing_blocks or missing_quote):
            texts, slots, kinds = [], [], []
            bkeys, btexts = ([], [])
            if missing_body:
                texts.append(body); slots.append('body'); kinds.append('article-body' if article_source else 'body')
            if missing_quote:
                texts.append(quote_text); slots.append('quote_text'); kinds.append('body')
            if missing_blocks:
                bkeys, btexts = _blocks_texts(item.get('blocks'))
                texts.extend(btexts)
                kinds.extend(['block'] * len(btexts))

            def article_body_check(text):
                return public_text(text) and usable_article_translation(item, text, hit.get('title'), hit.get('summary'), cached_summary)

            def make_article_body_fn():
                from rebang.translate import Translator
                if getattr(fn, '__func__', None) is Translator.translate_detailed:
                    # The retry slot uses current preview metadata, not an obsolete cached rendition.
                    return partial(fn, article_body_check=lambda text: usable_article_translation(
                        item, text, hit.get('title'), hit.get('summary')))
                return fn

            body_fn = make_article_body_fn() if (article_source and missing_body) else fn
            result = _translate_one(body_fn, texts, [f'web:{kind}' for kind in kinds] if web else kinds) if texts else None
            engine = None
            hit_changed = False
            block_out = []
            if result:
                out, engine = result
                usable = article_body_check if article_source else zh_check
                mapped = {slot: zh for slot, zh in zip(slots, out[:len(slots)])
                          if isinstance(zh, str) and zh.strip() and (not strict_zh or (usable(zh) if slot == 'body' else zh_check(zh)))}
                trans_body = mapped.get('body') or hit.get('body')
                if trans_body:
                    hit['body'] = trans_body
                    if derive_summary and not web:
                        hit['summary'] = _summary_from_body(trans_body)
                        hit.pop('summary_pending', None)
                if mapped.get('quote_text'):
                    hit['quote_text'] = mapped['quote_text']
                block_out = out[len(slots):] if bkeys else []
                hit_changed = True
            if missing_blocks:
                blocks_all_returned = (not bkeys) or (
                    result is not None and len(block_out) == len(bkeys)
                    and all(isinstance(x, str) and x.strip() for x in block_out)
                )
                if blocks_all_returned:
                    candidate_blocks = _apply_block_texts(item['blocks'], bkeys, block_out)
                    blocks_ok = (not strict_zh) or _blocks_public_ok(candidate_blocks)
                    if blocks_ok and article_source:
                        binding = article_blocks_binding(item, candidate_blocks)
                        if binding and article_body_check(blocks_gate_text(candidate_blocks)):
                            hit['blocks'] = candidate_blocks
                            hit['blocks_source'] = binding
                            hit.pop('blocks_fallback', None)
                            hit_changed = True
                        else:
                            blocks_ok = False
                    elif blocks_ok:
                        hit['blocks'] = candidate_blocks
                        hit_changed = True
                    if article_blocks_only and not blocks_ok:
                        hit.pop('blocks', None)
                        hit.pop('blocks_source', None)
                        hit['blocks_fallback'] = True
                        if body and not hit.get('body'):
                            fb_res = _translate_one(make_article_body_fn(), [body], ['web:article-body'])
                            if fb_res:
                                fb_out, fb_engine = fb_res
                                fb_body = fb_out[0]
                                if (isinstance(fb_body, str) and fb_body.strip()
                                        and (not strict_zh or article_body_check(fb_body))):
                                    hit['body'] = fb_body
                                engine = fb_engine or engine
                        hit_changed = True
            if hit_changed:
                hit['engine'] = engine or hit.get('engine') or default_engine
                store[key(item)] = hit
                changed = True
        if tg_post and isinstance(item.get('tg'), dict):
            for comment in item['tg'].get('comments') or []:
                ctext = comment.get('text') if isinstance(comment, dict) else None
                if ctext and not comment.get('text_zh') and is_english_dominant(ctext):
                    res = _translate_one(fn, [ctext], ['comment'])
                    if res and isinstance(res[0][0], str) and public_text(res[0][0]):
                        comment['text_zh'] = res[0][0].strip()
        if not hit or not hit.get('title') or (hit.get('summary') is None and not article_source):
            continue
        if keep_title and (keep_summary or not hit.get('summary')) and not (hit.get('body') or hit.get('blocks') or hit.get('quote_text')):
            continue
        item['translated'] = True
        trans = {'title': hit['title'], 'summary': hit.get('summary') or '',
                 'engine': hit.get('engine') or default_engine, 'label': MT}
        if web and 'summary_source' in hit and hit.get('summary'):
            trans['summary_source'] = hit['summary_source']
        if hit.get('body'):
            trans['body'] = hit['body']
        if hit.get('blocks'):
            trans['blocks'] = hit['blocks']
            if article_source and (binding := hit.get('blocks_source')):
                trans['blocks_source'] = binding
        if hit.get('quote_text'):
            trans['quote_text'] = hit['quote_text']
        if not keep_body and not summary_only_source and (body or effective_blocks) and not hit.get('body') and not hit.get('blocks'):
            trans['body_pending'] = True
        item['translation'] = trans
        done += 1
    for row in (sources or ()):
        if isinstance(row, dict) and row.get('type') == 'telegram':
            bio = row.get('bio')
            if isinstance(bio, str) and bio.strip() and is_english_dominant(bio) and not row.get('bio_zh'):
                res = _translate_one(fn, [bio], ['summary'])
                if res and isinstance(res[0][0], str) and public_text(res[0][0]):
                    row['bio_zh'] = res[0][0].strip()
    if changed and store_path:
        save_cache(_write_json, store_path, store)
    if pregate is not None and pregate.dirty:
        save_cache(pregate.save)
    if len(translator) > 2 and callable(translator[2]):
        save_cache(translator[2])
    return done



# ---------- 入口 ----------

def collect(now, *, fetch=False, db=None, media_root=None, cache=DEFAULT_CACHE, days=14, http_get=None,
            inbox_loader=None, translator='default', tgmeta=None, sleep=time.sleep,
            restricted_http_get=None, new_adapter_budget_seconds=NEW_ADAPTER_BUDGET_SECONDS,
            monotonic=time.monotonic):
    now = _aware(now).astimezone(BEIJING)
    floor = now - timedelta(days=days)
    table = source_table()
    by_type = {}
    for slug, cfg in table.values():
        if cfg.get('enabled', True):
            by_type.setdefault(cfg['type'], []).append((slug, cfg))
    items, statuses = [], []
    tgmeta_messages, tgmeta_channels = {}, {}
    if isinstance(tgmeta, (str, Path)):
        from rebang.tgmeta import load_store
        tgmeta_store = load_store(tgmeta)
        tgmeta_messages = tgmeta_store.get('messages', {})
        tgmeta_channels = tgmeta_store.get('channels', {})
    elif isinstance(tgmeta, dict):
        if tgmeta.get('schema') == 'rebang.tgmeta/1' or ('messages' in tgmeta and isinstance(tgmeta.get('messages'), dict)):
            tgmeta_messages = tgmeta.get('messages', {})
            tgmeta_channels = tgmeta.get('channels', {}) if isinstance(tgmeta.get('channels'), dict) else {}
        else:
            tgmeta_messages = tgmeta
    tg_sources = by_type.get('telegram', []) + telegram_sources()
    seen_tg = set()
    tg_list = []
    for ch, cfg in tg_sources:
        if cfg['id'] not in seen_tg:
            seen_tg.add(cfg['id'])
            tg_list.append((ch, cfg))
    got, st = telegram_items(db or ROOT / 'tg.db', media_root, tg_list, now, floor, tgmeta_messages, tgmeta_channels)
    _preserve_tg_success(st, cache, now)
    items += got; statuses += st
    first_seen_store = FirstSeenStore(Path(cache) / 'first_seen.json') if cache else None
    remote_sources = by_type.get('feed', []) + by_type.get('page', [])
    effective_http_get = http_get or default_http_get
    got, st = remote_items(
        remote_sources, now, floor,
        fetch=fetch, cache=cache, http_get=effective_http_get, sleep=sleep,
        restricted_http_get=restricted_http_get,
        first_seen_store=first_seen_store,
        new_adapter_budget_seconds=new_adapter_budget_seconds,
        monotonic=monotonic,
    )
    items += got; statuses += st
    _remember_fold_preference(items, floor, inbox_loader or default_inbox_loader)
    if translator == 'default':
        translator = default_translator()
    from rebang.extract import apply_extraction
    extract_cache = Path(cache) / 'extract' if cache else Path(DEFAULT_CACHE) / 'extract'
    # B4: 从 channels.json 的 adapter_config.require_full 读取全页核验名单（by_type 已排除停用来源）。
    require_full_sources = {
        cfg['id'] for _, cfg in remote_sources
        if (cfg.get('adapter_config') or {}).get('require_full') is True
    }
    fallback_by_url = {}
    for item in got:
        if (item.get('_needs_date_fallback') or item.get('_needs_title_fallback')) and item.get('url'):
            fallback_by_url.setdefault(item['url'], []).append(item)
    extract_http_get = effective_http_get
    if fetch and fallback_by_url:
        def _capturing_http_get(url, req_now):
            raw = effective_http_get(url, req_now)
            targets = fallback_by_url.get(url)
            if targets:
                html_text = raw.decode('utf-8', 'replace') if isinstance(raw, (bytes, bytearray)) else str(raw or '')
                meta_pub, meta_verified = extract_article_published_at(html_text)
                meta_title = extract_article_title(html_text)
                for target in targets:
                    if target.get('_needs_date_fallback') and meta_pub:
                        target['published_at'] = meta_pub
                        target['published_at_verified'] = meta_verified
                    if target.get('_needs_title_fallback') and meta_title:
                        target['title'] = _plain(meta_title)
                    if first_seen_store is not None:
                        first_seen_store.set_article_meta(
                            target['source_id'],
                            url,
                            published_at=meta_pub if target.get('_needs_date_fallback') else None,
                            published_at_verified=meta_verified if (target.get('_needs_date_fallback') and meta_pub) else None,
                            title=_plain(meta_title) if (target.get('_needs_title_fallback') and meta_title) else None,
                        )
            return raw
        extract_http_get = _capturing_http_get
    extract_targets = [i for i in items if not is_self_bodied_item(i)]
    extracted = apply_extraction(extract_targets, extract_cache, fetch=fetch, http_get=extract_http_get, now=now,
                                 require_full_sources=require_full_sources)
    if first_seen_store is not None:
        save_cache(first_seen_store.save)
    for item in items:
        item.pop('_needs_date_fallback', None)
        item.pop('_needs_title_fallback', None)
        item.pop(SKIP_EXTRACTION_KEY, None)
    for item in got:
        if item['source_id'] != 'github-trending' and item.get('web_body_source') is None:
            # Feed body is a preview in this pipeline; extraction supplies article blocks.
            item['web_body_source'] = 'article' if item.get('blocks') else 'summary' if item.get('body') else 'unknown'
    translated = apply_translation(items, translator, cache, sources=statuses)
    unique = {}
    for item in items:
        unique.setdefault(item['id'], item)
    ordered = sorted(unique.values(), key=lambda i: i['published_at'], reverse=True)
    return {'schema': ITEMS_SCHEMA, 'producer': PRODUCER, 'generated_at': _iso(now), 'items': ordered,
            'sources': statuses, 'translation': {'available': bool(translator), 'translated': translated,
                                              'untranslated': sum(1 for i in ordered if not i['lang'].startswith('zh') and i['lang'] != 'und'
                                                                 and (not i.get('translated') or (i.get('translation') or {}).get('body_pending')))},
            'extraction': extracted}


def write_envelope(envelope, out):
    _write_json(Path(out), envelope)
