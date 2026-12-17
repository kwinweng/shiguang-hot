"""Red-team synthetic regression tests for item:692 Wave 2 PR-3A (on-demand data/orig/*.json)."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import html
from importlib import import_module
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
from xml.etree import ElementTree

import pytest

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import _block_texts, article_blocks_binding, orig_text_payload
from rebang.site import builder
from tests.rebang_site_testdata import NOW, envelope, hotsearch, img, news, site_items

ROOT = Path(__file__).resolve().parents[1]
NEWS_SYNC = ROOT / 'deploy' / 'news-sync.sh'
HEX32_RE = re.compile(r'^[0-9a-f]{32}$')
FORBIDDEN_ORIG_KEYS = frozenset({
    'img', 'src', 'href', 'alt', 'table', 'html',
    'built_at', 'publication_id', 'fetched_at', 'blocks_source',
})
LEAD = 'The published synthetic report describes several verifiable details about the release. ' * 4


def _translated_news(source_id, channel, n, *, title=None, summary=None, body=None, blocks=None,
                     tr_title='合成中文报道标题', tr_summary='合成中文报道摘要。',
                     tr_body='合成中文完整正文说明了背景、经过与多条核实事实。',
                     tr_blocks=None, image=None, url=None, published_at=None, **extra):
    src_title = title if title is not None else f'English news headline {n}'
    src_summary = summary if summary is not None else f'English news summary {n}.'
    if blocks is not None:
        src_body = body if body is not None else blocks_text(blocks)
    else:
        src_body = body if body is not None else f'English full article body {n}. {LEAD}'
    item = news(
        source_id, channel, n,
        title=src_title,
        summary=src_summary,
        body=src_body,
        image=image,
        lang='en',
        url=url or f'https://example.test/{source_id}/{n}',
        published_at=published_at or (NOW - timedelta(minutes=n)).isoformat(),
        web_body_source='article',
        **extra,
    )
    if blocks is not None:
        item['blocks'] = deepcopy(blocks)
    tr = {
        'title': tr_title,
        'summary': tr_summary,
        'summary_source': src_summary,
        'body': tr_body,
        'engine': 'synthetic',
        'label': '机器翻译',
    }
    if tr_blocks is not None:
        tr['blocks'] = deepcopy(tr_blocks)
        binding = article_blocks_binding(item, tr_blocks)
        if binding is not None:
            tr['blocks_source'] = binding
    item.update(translated=True, translation=tr)
    return item


def _x_post(n, *, title='', summary=None, body=None, translated=True, tr=None, **extra):
    base = deepcopy(site_items()[-1])
    src_summary = summary if summary is not None else f'English X post summary {n}.'
    src_body = body if body is not None else f'English X post body {n} with additional verified details.'
    base.update(
        id=f'x-simonw:{n}',
        source_id='x-simonw',
        url=f'https://x.com/simonw/status/{n}',
        title=title,
        summary=src_summary,
        body=src_body,
        lang='en',
        image=None,
        published_at=(NOW - timedelta(minutes=n)).isoformat(),
        translated=translated,
    )
    base.update(extra)
    if translated:
        base['translation'] = tr if tr is not None else {
            'title': '合成推特中文标题' if title else '',
            'summary': f'合成推特中文摘要 {n}。',
            'body': f'合成推特中文正文 {n}，补充了核心细节与背景说明。',
            'engine': 'synthetic',
            'label': '机器翻译',
        }
    else:
        base.pop('translation', None)
    return base


def _tg_post(n, *, title='English Telegram headline', summary='English Telegram summary.',
             body='English Telegram body with extra details.', translated=True, tr=None, **extra):
    item = {
        'id': f'reorx_share:{n}',
        'kind': 'post',
        'channel': None,
        'source_id': 'reorx_share',
        'source_name': 'Reorx’s Forge',
        'title': title,
        'summary': summary,
        'body': body,
        'url': f'https://t.me/reorx_share/{n}',
        'image': None,
        'published_at': (NOW - timedelta(minutes=n)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'translated': translated,
        'blogger': {
            'platform': 'telegram',
            'handle': 'reorx_share',
            'display_name': 'Reorx’s Forge',
            'avatar': None,
        },
        **extra,
    }
    if translated:
        item['translation'] = tr if tr is not None else {
            'title': f'合成电报中文标题 {n}',
            'summary': f'合成电报中文摘要 {n}。',
            'body': f'合成电报中文正文 {n}，详细交代了技术实践与结论。',
            'engine': 'synthetic',
            'label': '机器翻译',
        }
    return item


def _build_site(tmp_path, monkeypatch, items, *, now=NOW, hot=None, public_base='https://news.example.test/'):
    archive_mod = import_module('rebang.archive.build')
    archive_dir = tmp_path / 'private-archive'
    monkeypatch.setattr(archive_mod, 'DEFAULT_ARCHIVE_DIR', archive_dir)
    in_dir = tmp_path / 'in'
    out_dir = tmp_path / 'site'
    in_dir.mkdir(parents=True, exist_ok=True)
    (in_dir / 'items.json').write_text(json.dumps(envelope(items), ensure_ascii=False), encoding='utf-8')
    if hot is not None:
        (in_dir / 'hot.json').write_text(json.dumps(hot, ensure_ascii=False), encoding='utf-8')
    builder.build(
        out_dir, in_dir, now=now, web_dir=None, hot_archive_dir=None,
        brief_archive_dir=None, public_base=public_base,
    )
    return out_dir, archive_dir


def _collect_keys(obj):
    keys = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(k)
            keys.update(_collect_keys(v))
    elif isinstance(obj, list):
        for v in obj:
            keys.update(_collect_keys(v))
    return keys


def _read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _site_name_ok(rel_posix):
    """Mirror deploy/news-sync.sh site_name() security rules."""
    parts = PurePosixPath(rel_posix).parts
    return not any(
        p.startswith(('.env', 'id_')) or 'htpasswd' in p or p == '.git'
        or p in ('secrets.json', 'master.key') or p.endswith(('.db', '.sqlite', '.sqlite3', '.key'))
        or '.db-' in p or '.sqlite-' in p
        for p in parts
    )


# 1. id_index 唯一来源：精确覆盖多页频道、横幅（meta.json channels[*].banner[*]）、博主（X/电报），原生中文与未译不产文件
def test_redteam_1_orig_files_match_id_index_across_pages_banners_and_bloggers(tmp_path, monkeypatch):
    # 1 banner (with valid image) + 32 feed items in current -> forces page-1.json (30) + page-2.json (2)
    banner_news = _translated_news('bbc-world', 'current', 1, image=img(1),
                                   title='Banner English Headline', summary='Banner English summary.')
    page_news = [
        _translated_news('bbc-world', 'current', i, image=None)
        for i in range(2, 34)
    ]
    # Native Chinese news with spoofed input orig_ref -> must NOT keep orig_ref or emit orig file
    native_news = news('cna-world', 'current', 90, title='原生中文报道标题', summary='原生中文摘要。',
                       body='原生中文正文。', lang='zh', image=img(90))
    native_news['orig_ref'] = 'deadbeef' * 4
    # Untranslated English news -> blocked
    untranslated = news('bbc-world', 'current', 91, title='Blocked English Title', summary='Blocked summary',
                        body='Blocked English body.', lang='en', web_body_source='article')
    # Translated X post (untitled) + Translated Telegram post + Native Chinese Telegram post
    tr_x = _x_post(101, title='')
    tr_tg = _tg_post(102)
    native_tg = _tg_post(103, title='原生电报中文标题', summary='原生电报中文摘要。',
                         body='原生电报中文正文。', translated=False, lang='zh')

    all_items = [banner_news, *page_news, native_news, untranslated, tr_x, tr_tg, native_tg]
    out, _ = _build_site(tmp_path, monkeypatch, all_items)
    data = out / 'data'
    id_index = _read_json(data / 'id-index.json')

    expected_orig_ids = {banner_news['id'], *(it['id'] for it in page_news), tr_x['id'], tr_tg['id']}
    assert id_index[banner_news['id']] == 'meta.json'
    assert 'channel/current/page-2.json' in set(id_index.values())
    assert native_news['id'] in id_index and native_tg['id'] in id_index
    assert untranslated['id'] not in id_index

    orig_files = sorted((data / 'orig').glob('*.json'))
    orig_by_id = {}
    for path in orig_files:
        assert HEX32_RE.fullmatch(path.stem), path.name
        doc = _read_json(path)
        orig_by_id[doc['id']] = (path.stem, doc)

    # Exact 1:1 file set equality with eligible translated non-preview id_index entries
    assert set(orig_by_id) == expected_orig_ids
    assert len(orig_files) == len(expected_orig_ids)

    # Verify banner item in meta.json carries matching orig_ref; native banner has no orig_ref
    meta = _read_json(data / 'meta.json')
    current_ch = next(ch for ch in meta['channels'] if ch['slug'] == 'current')
    banners_by_id = {row['id']: row for row in current_ch['banner']}
    assert banners_by_id[banner_news['id']]['orig_ref'] == orig_by_id[banner_news['id']][0]
    assert 'orig_ref' not in banners_by_id[native_news['id']]

    # Verify page-1 and page-2 items carry matching orig_ref
    p1_items = {row['id']: row for row in _read_json(data / 'channel/current/page-1.json')['items']}
    p2_items = {row['id']: row for row in _read_json(data / 'channel/current/page-2.json')['items']}
    assert p1_items and p2_items
    for ident, row in {**p1_items, **p2_items}.items():
        if ident in expected_orig_ids:
            assert row['orig_ref'] == orig_by_id[ident][0]
        else:
            assert 'orig_ref' not in row

    # Verify bloggers.json and blogger pagination files carry matching orig_ref consistently
    bloggers_doc = _read_json(data / 'bloggers.json')
    bl_by_id = {row['id']: row for row in bloggers_doc['items']}
    assert bl_by_id[tr_x['id']]['orig_ref'] == orig_by_id[tr_x['id']][0]
    assert bl_by_id[tr_tg['id']]['orig_ref'] == orig_by_id[tr_tg['id']][0]
    assert 'orig_ref' not in bl_by_id[native_tg['id']]
    for rel in ('blogger/x/all/page-1.json', 'blogger/telegram/all/page-1.json'):
        for row in _read_json(data / rel)['items']:
            if row['id'] in expected_orig_ids:
                assert row['orig_ref'] == orig_by_id[row['id']][0]
            else:
                assert 'orig_ref' not in row


# 2. 折叠进 merged.json 的外文新闻同样拥有 data/orig/<orig_ref>.json 与 orig_ref，但主条 merged[] 紧凑引用不带 orig_ref
def test_redteam_2_folded_merged_foreign_news_has_orig_file_and_ref(tmp_path, monkeypatch):
    shared_url = 'https://example.test/shared-breaking-story'
    shared_title = 'Shared Breaking English Headline'
    primary = _translated_news(
        'bbc-world', 'current', 1, url=shared_url, title=shared_title,
        summary='BBC English summary.', body='BBC full English article body with unique phrasing.',
        published_at=(NOW - timedelta(hours=2)).isoformat(),
    )
    folded = _translated_news(
        'guardian-world', 'current', 2, url=shared_url, title=shared_title,
        summary='Guardian English summary.', body='Guardian full English article body with other phrasing.',
        published_at=(NOW - timedelta(hours=1)).isoformat(),
    )
    out, _ = _build_site(tmp_path, monkeypatch, [primary, folded])
    data = out / 'data'
    id_index = _read_json(data / 'id-index.json')
    assert id_index[folded['id']] == 'channel/current/merged.json'

    merged_items = _read_json(data / 'channel/current/merged.json')['items']
    assert [row['id'] for row in merged_items] == [folded['id']]
    folded_ref = merged_items[0]['orig_ref']
    assert HEX32_RE.fullmatch(folded_ref)
    folded_orig = _read_json(data / 'orig' / f'{folded_ref}.json')
    assert folded_orig == {
        'v': 1,
        'id': folded['id'],
        'title': shared_title,
        'summary': 'Guardian English summary.',
        'body': 'Guardian full English article body with other phrasing.',
    }

    page_items = _read_json(data / id_index[primary['id']])['items']
    primary_pub = next(row for row in page_items if row['id'] == primary['id'])
    primary_ref = primary_pub['orig_ref']
    assert HEX32_RE.fullmatch(primary_ref)
    assert primary_ref != folded_ref
    assert (data / 'orig' / f'{primary_ref}.json').is_file()
    # Compact merged[] refs inside primary must not carry orig_ref
    assert primary_pub['merged'] and all('orig_ref' not in ref for ref in primary_pub['merged'])
    assert len(list((data / 'orig').glob('*.json'))) == 2


# 3. 严格排除：search-index.json、archive/data、meta.json（非 banner 元信息及全文件零英文）、RSS/sitemap/hotsearch/health 均不含 orig_ref 与英文正文
def test_redteam_3_strict_exclusion_from_search_archive_meta_and_rss(tmp_path, monkeypatch):
    banner_news = _translated_news(
        'bbc-world', 'current', 1, image=img(1),
        title='UNIQUE_EN_BANNER_TITLE',
        summary='UNIQUE_EN_BANNER_SUMMARY',
        body='UNIQUE_EN_BANNER_BODY_SECRET',
    )
    feed_news = _translated_news(
        'guardian-world', 'current', 2, image=None,
        title='UNIQUE_EN_FEED_TITLE',
        summary='UNIQUE_EN_FEED_SUMMARY',
        body='UNIQUE_EN_FEED_BODY_SECRET',
    )
    tr_x = _x_post(3, title='', summary='UNIQUE_EN_X_SUMMARY', body='UNIQUE_EN_X_BODY_SECRET')
    out, archive_dir = _build_site(tmp_path, monkeypatch, [banner_news, feed_news, tr_x], hot=hotsearch())
    data = out / 'data'

    # 3a: search-index.json -> zero orig_ref, zero English originals
    search_raw = (data / 'search-index.json').read_text(encoding='utf-8')
    search_doc = json.loads(search_raw)
    assert 'orig_ref' not in _collect_keys(search_doc)
    assert all(e['original_title'] == '' and e['original_summary'] == '' for e in search_doc['entries'])
    for marker in ('UNIQUE_EN_BANNER_', 'UNIQUE_EN_FEED_', 'UNIQUE_EN_X_'):
        assert marker not in search_raw

    # 3b: private archive files -> zero orig_ref
    archive_files = list(archive_dir.glob('*.json'))
    assert archive_files
    for path in archive_files:
        assert 'orig_ref' not in _collect_keys(_read_json(path))

    # 3c: meta.json -> zero English original anywhere; zero orig_ref outside channels[*].banner[*]
    meta_raw = (data / 'meta.json').read_text(encoding='utf-8')
    meta_doc = json.loads(meta_raw)
    for marker in ('UNIQUE_EN_BANNER_', 'UNIQUE_EN_FEED_', 'UNIQUE_EN_X_'):
        assert marker not in meta_raw
    meta_without_banners = deepcopy(meta_doc)
    for ch in meta_without_banners['channels']:
        ch.pop('banner', None)
    assert 'orig_ref' not in _collect_keys(meta_without_banners)
    # Banner item itself has orig_ref (sole primary location for banner items)
    current_ch = next(ch for ch in meta_doc['channels'] if ch['slug'] == 'current')
    assert current_ch['banner'][0]['id'] == banner_news['id']
    assert HEX32_RE.fullmatch(current_ch['banner'][0]['orig_ref'])

    # 3d: RSS, sitemap, hotsearch, health, id-index -> zero orig_ref & zero English original
    for path in (out / 'rss.xml', out / 'sitemap.xml', data / 'hotsearch.json', data / 'health.json', data / 'id-index.json'):
        raw = path.read_text(encoding='utf-8')
        assert 'orig_ref' not in raw
        for marker in ('UNIQUE_EN_BANNER_', 'UNIQUE_EN_FEED_', 'UNIQUE_EN_X_'):
            assert marker not in raw
    rss = ElementTree.parse(out / 'rss.xml')
    assert len(rss.findall('./channel/item')) == 3


# 4. 逐字段对等红队：仅标题+摘要译过、中文正文为空/待译/held 时绝不在 data/orig/ 泄露英文正文；无实质对等字段不产文件
def test_redteam_4_field_parity_never_leaks_untranslated_or_empty_body(tmp_path, monkeypatch):
    # 4a: End-to-end build with held title+summary-only items -> zero orig file, zero leak anywhere
    held_news = news(
        'bbc-world', 'current', 1, lang='en', web_body_source='article',
        title='English held headline', summary='English held summary.',
        body='SECRET_HELD_NEWS_BODY_NEVER_LEAK',
        translated=True,
        translation={'title': '仅标题译文', 'summary': '仅摘要译文。',
                     'summary_source': 'English held summary.', 'engine': 'synthetic', 'label': '机器翻译'},
    )
    pending_x = _x_post(
        2, title='English pending X title', summary='English pending X summary.',
        body='SECRET_PENDING_X_BODY_NEVER_LEAK',
        tr={'title': '仅标题译文', 'summary': '仅摘要译文。', 'body_pending': True,
            'engine': 'synthetic', 'label': '机器翻译'},
        web_body_pending=True,
    )
    # Telegram bare blogger forward (source title='', summary='', body='') -> zero aligned fields -> zero orig file
    bare_fwd_tg = _tg_post(
        3, title='', summary='', body='',
        translated=False,
        blogger={
            'platform': 'telegram',
            'handle': 'reorx_share',
            'display_name': 'Reorx’s Forge',
            'avatar': None,
            'quote': {
                'kind': 'forward',
                'handle': 'src',
                'url': 'https://t.me/src/1',
                'text': 'SECRET_BARE_FORWARD_QUOTE_TEXT',
                'text_zh': '已译转发引用正文内容。',
            },
        },
    )
    out, _ = _build_site(tmp_path, monkeypatch, [held_news, pending_x, bare_fwd_tg])
    assert set(_read_json(out / 'data/id-index.json')) == {bare_fwd_tg['id']}
    assert not (out / 'data' / 'orig').exists()
    bl_item = _read_json(out / 'data/bloggers.json')['items'][0]
    assert 'orig_ref' not in bl_item
    for p in (out / 'data').rglob('*.json'):
        raw = p.read_text(encoding='utf-8')
        assert 'SECRET_HELD_NEWS_BODY_NEVER_LEAK' not in raw
        assert 'SECRET_PENDING_X_BODY_NEVER_LEAK' not in raw
        assert 'SECRET_BARE_FORWARD_QUOTE_TEXT' not in raw

    # 4b: Direct parity verification: even if a non-preview public record has empty/pending body, body & texts MUST be omitted
    src = {
        'id': 'bbc-world:401', 'kind': 'news', 'source_id': 'bbc-world', 'lang': 'en',
        'web_body_source': 'article',
        'title': 'English Parity Title',
        'summary': 'English Parity Summary.',
        'body': 'SECRET_ENGLISH_BODY_MUST_NOT_APPEAR',
        'blocks': [{'type': 'p', 'text': 'SECRET_ENGLISH_BLOCK_MUST_NOT_APPEAR'}],
    }
    pub_empty_body = {
        'id': 'bbc-world:401', 'kind': 'news', 'source_id': 'bbc-world', 'translated': True,
        'title': '中文标题', 'summary': '中文摘要。', 'body': '', 'blocks': [],
    }
    payload = orig_text_payload(src, pub_empty_body)
    assert payload == {'v': 1, 'id': 'bbc-world:401', 'title': 'English Parity Title', 'summary': 'English Parity Summary.'}
    assert 'body' not in payload and 'texts' not in payload

    pub_pending_flag = {**pub_empty_body, 'body': '假正文', 'web_body_pending': True}
    payload_pending = orig_text_payload(src, pub_pending_flag)
    assert 'body' not in payload_pending and 'texts' not in payload_pending

    pub_no_summary = {**pub_empty_body, 'summary': '', 'body': '已译中文正文。'}
    payload_no_summary = orig_text_payload(src, pub_no_summary)
    assert 'summary' not in payload_no_summary
    assert payload_no_summary['body'] == 'SECRET_ENGLISH_BODY_MUST_NOT_APPEAR'

    # Misaligned block count -> must NOT output misaligned texts
    pub_misaligned = {
        'id': 'bbc-world:401', 'kind': 'news', 'source_id': 'bbc-world', 'translated': True,
        'title': '中文标题', 'summary': '', 'body': '第一段\n第二段',
        'blocks': [{'type': 'p', 'text': '第一段'}, {'type': 'p', 'text': '第二段'}],
    }
    payload_misaligned = orig_text_payload(src, pub_misaligned)
    assert payload_misaligned == {'v': 1, 'id': 'bbc-world:401', 'title': 'English Parity Title'}
    assert 'texts' not in payload_misaligned and 'body' not in payload_misaligned

    # All public fields empty -> returns None (no orig file)
    pub_all_empty = {'id': 'bbc-world:401', 'kind': 'news', 'source_id': 'bbc-world', 'translated': True,
                     'title': '', 'summary': '', 'body': '', 'blocks': []}
    assert orig_text_payload(src, pub_all_empty) is None


# 5. 预览类一刀切红队：blog、youtube 与带 preview_policy 条目 100% 不产 data/orig/ 也不挂 orig_ref
def test_redteam_5_preview_posts_never_emit_orig_file_or_ref(tmp_path, monkeypatch):
    blog_post = _x_post(
        501,
        id='blog-karpathy:501', source_id='blog-karpathy',
        url='https://karpathy.bearblog.dev/501/',
        title='Karpathy English Blog Title',
        summary='Karpathy English blog summary.',
        body='SECRET_BLOG_PREVIEW_BODY with full essay text.',
        blogger={'platform': 'blog', 'handle': 'karpathy', 'display_name': 'Andrej Karpathy', 'avatar': None},
        tr={'title': '卡帕西博客中文标题', 'summary': '卡帕西博客中文摘要。',
            'body': '即使博客带了完整中文正文译文，预览类仍必须一刀切不产原文文件。',
            'engine': 'synthetic', 'label': '机器翻译'},
    )
    yt_post = _x_post(
        502,
        id='youtube-UCBJycsmduvYEL83R_U4JriQ:502', source_id='youtube-UCBJycsmduvYEL83R_U4JriQ',
        url='https://www.youtube.com/watch?v=vid502',
        title='YouTube English Video Title',
        summary='YouTube English video summary.',
        body='SECRET_YT_PREVIEW_BODY with transcript.',
        blogger={'platform': 'youtube', 'handle': 'UCBJycsmduvYEL83R_U4JriQ', 'display_name': 'MKBHD', 'avatar': None},
        tr={'title': '视频中文标题', 'summary': '视频中文摘要。',
            'engine': 'synthetic', 'label': '机器翻译'},
    )
    policy_post = _x_post(
        503,
        id='blog-interconnects:503', source_id='blog-interconnects',
        url='https://www.interconnects.ai/p/503',
        title='Interconnects Policy Preview Title',
        summary='Interconnects English summary.',
        body='',
        blogger={'platform': 'blog', 'handle': 'interconnects', 'display_name': 'Interconnects', 'avatar': None},
        tr={'title': '订阅预览中文标题', 'summary': '订阅预览中文摘要。',
            'engine': 'synthetic', 'label': '机器翻译'},
    )
    out, _ = _build_site(tmp_path, monkeypatch, [blog_post, yt_post, policy_post])
    assert set(_read_json(out / 'data/id-index.json')) == {blog_post['id'], yt_post['id'], policy_post['id']}
    assert not (out / 'data' / 'orig').exists()
    for row in _read_json(out / 'data/bloggers.json')['items']:
        assert 'orig_ref' not in row

    # Also verify a non-blog/non-youtube post marked with preview_policy is excluded
    x_with_policy = _x_post(504, title='X Policy Title')
    pub_x = {'id': x_with_policy['id'], 'kind': 'post', 'translated': True,
             'title': '中文标题', 'summary': '中文摘要。', 'body': '中文正文。', 'blocks': [],
             'blogger': x_with_policy['blogger']}
    assert orig_text_payload(x_with_policy, pub_x, preview_policies={('x', 'simonw'): 'low_priority'}) is None
    assert orig_text_payload({**x_with_policy, 'preview_policy': 'low_priority'}, pub_x) is None


# 6. 安全与命名红队：纯文本槽（零 img/src/href/alt/table/html/易变字段）、texts 槽数精确对齐、32 位十六进制哈希命名、site_name 合规、确定性与变更换键
def test_redteam_6_plain_text_safety_slot_alignment_hash_stability_and_rotation(tmp_path, monkeypatch):
    source_blocks = [
        {'type': 'h', 'level': 2, 'text': 'Section Heading'},
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'img', 'src': 'https://cdn.example.test/chart.png', 'alt': 'SECRET_IMG_ALT_TEXT'},
        {'type': 'quote', 'text': 'Quoted English observation.'},
        {'type': 'ul', 'items': ['First bullet item', 'Second bullet item']},
        {'type': 'ol', 'items': ['Step one', 'Step two']},
    ]
    translated_blocks = [
        {'type': 'h', 'level': 2, 'text': '章节小标题'},
        {'type': 'p', 'text': '正文首段交代了可供核查的多条合成事实。'},
        {'type': 'img', 'src': 'https://cdn.example.test/chart.png', 'alt': 'SECRET_IMG_ALT_TEXT'},
        {'type': 'quote', 'text': '引用的中文观察内容。'},
        {'type': 'ul', 'items': ['第一条要点', '第二条要点']},
        {'type': 'ol', 'items': ['步骤一', '步骤二']},
    ]
    rich_item = _translated_news(
        'bbc-world', 'current', 601,
        title='Rich Structured English Headline',
        summary='Rich Structured English Summary.',
        blocks=source_blocks,
        tr_title='结构化中文标题',
        tr_summary='结构化中文摘要。',
        tr_body='整篇不同措辞译文，验证优先保块后的原文槽对齐。',
        tr_blocks=translated_blocks,
    )
    table_blocks = [
        {'type': 'p', 'text': LEAD.strip()},
        {'type': 'p', 'text': 'Metric | Value\nGrowth | 12%',
         'table': {'headers': ['Metric', 'Value'], 'rows': [['Growth', '12%']]}},
    ]
    table_item = _translated_news(
        'bbc-world', 'current', 602,
        title='Table Fallback Headline',
        summary='Table Fallback Summary.',
        blocks=table_blocks,
        tr_title='含表格降级标题',
        tr_summary='含表格降级摘要。',
        tr_body='含表格外文稿件平滑回退整篇中文正文。',
    )

    out1, _ = _build_site(tmp_path / 'run1', monkeypatch, [rich_item, table_item], now=NOW)
    # Second build at a DIFFERENT clock with identical content -> orig_ref & file bytes MUST be identical
    out2, _ = _build_site(tmp_path / 'run2', monkeypatch, [rich_item, table_item], now=NOW + timedelta(hours=3))

    p1 = {row['id']: row for row in _read_json(out1 / 'data/channel/current/page-1.json')['items']}
    p2 = {row['id']: row for row in _read_json(out2 / 'data/channel/current/page-1.json')['items']}

    for ident in (rich_item['id'], table_item['id']):
        ref1 = p1[ident]['orig_ref']
        ref2 = p2[ident]['orig_ref']
        assert HEX32_RE.fullmatch(ref1)
        assert ref1 == ref2
        rel_posix = f'data/orig/{ref1}.json'
        assert _site_name_ok(rel_posix)
        raw1 = (out1 / rel_posix).read_text(encoding='utf-8')
        raw2 = (out2 / rel_posix).read_text(encoding='utf-8')
        assert raw1 == raw2
        doc = json.loads(raw1)
        # Verify exact canonical SHA-256[:32] formula
        canonical = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        assert raw1 == canonical
        assert ref1 == hashlib.sha256(f'{ident}\0{canonical}'.encode('utf-8')).hexdigest()[:32]
        # Verify strict plain-text key whitelist (no URL/HTML/volatile keys)
        assert set(doc) <= {'v', 'id', 'title', 'summary', 'texts', 'body'}
        assert _collect_keys(doc).isdisjoint(FORBIDDEN_ORIG_KEYS)
        assert 'SECRET_IMG_ALT_TEXT' not in raw1
        assert 'cdn.example.test' not in raw1

    # Verify rich_item texts slots match published blocks text slots 1-to-1
    rich_orig = _read_json(out1 / 'data/orig' / f'{p1[rich_item["id"]]["orig_ref"]}.json')
    pub_rich_slots = list(_block_texts(p1[rich_item['id']]['blocks']))
    assert rich_orig['texts'] == [
        'Section Heading',
        LEAD.strip(),
        'Quoted English observation.',
        'First bullet item',
        'Second bullet item',
        'Step one',
        'Step two',
    ]
    assert len(rich_orig['texts']) == len(pub_rich_slots)
    assert 'body' not in rich_orig

    # Verify table_item falls back to plain body without table metadata
    table_orig = _read_json(out1 / 'data/orig' / f'{p1[table_item["id"]]["orig_ref"]}.json')
    assert 'body' in table_orig and 'texts' not in table_orig and 'table' not in table_orig

    # Content mutation rotates orig_ref cleanly and leaves zero stale file in rebuilt output
    mutated = deepcopy(rich_item)
    mutated['title'] = 'Updated Rich Structured English Headline'
    out3, _ = _build_site(tmp_path / 'run3', monkeypatch, [mutated, table_item], now=NOW + timedelta(hours=4))
    p3 = {row['id']: row for row in _read_json(out3 / 'data/channel/current/page-1.json')['items']}
    old_ref = p1[rich_item['id']]['orig_ref']
    new_ref = p3[rich_item['id']]['orig_ref']
    assert new_ref != old_ref
    assert HEX32_RE.fullmatch(new_ref)
    assert not (out3 / 'data/orig' / f'{old_ref}.json').exists()
    assert (out3 / 'data/orig' / f'{new_ref}.json').is_file()
    assert len(list((out3 / 'data/orig').glob('*.json'))) == 2


# 7. 隔离合成 news-sync.sh --dry-run 演练：含真实 data/orig/*.json 的候选包通过安全校验与文件数守卫，零触碰生产路径
def test_redteam_7_isolated_news_sync_dry_run_accepts_candidate_with_orig_files(tmp_path, monkeypatch):
    items = [
        _translated_news('bbc-world', 'current', 1, image=img(1),
                         title='Sync Banner Headline', summary='Sync banner summary.'),
        _translated_news('guardian-world', 'current', 2, url='https://example.test/sync-dup',
                         title='Sync Folded Headline', summary='Sync folded summary A.',
                         published_at=(NOW - timedelta(hours=2)).isoformat()),
        _translated_news('bbc-world', 'current', 3, url='https://example.test/sync-dup',
                         title='Sync Folded Headline', summary='Sync folded summary B.',
                         published_at=(NOW - timedelta(hours=1)).isoformat()),
        _x_post(4, title=''),
        _tg_post(5),
        news('cna-world', 'current', 6, title='原生中文同步样本', summary='原生中文摘要。',
             body='原生中文正文。', lang='zh'),
    ]
    built_rebang, _ = _build_site(tmp_path / 'rebang-build', monkeypatch, items)
    orig_paths = sorted((built_rebang / 'data' / 'orig').glob('*.json'))
    assert len(orig_paths) == 5

    # Assemble synthetic public candidate & baseline target trees (mirrors deploy/news-sync.sh contract)
    root = tmp_path / 'sync-sandbox'
    target = root / 'live'
    candidate = root / 'candidate'
    stamp = datetime.now(timezone.utc)
    day = stamp.astimezone(timezone(timedelta(hours=8))).date().isoformat()

    for tree in (target, candidate):
        (tree / 'archive/data').mkdir(parents=True)
        (tree / 'data').mkdir()
        (tree / 'index.html').write_text('<body data-bookmark-scope="public">site</body>', encoding='utf-8')
        saved = html.escape(json.dumps({'id': 'existing-news', 'source': 'World'}), quote=True)
        records = [{
            'uid': 'existing-news',
            'source': 'world',
            'day': day,
            'html': f'<article data-source="world"><a href="../../world/index.html">Story</a>'
                    f'<button data-bookmark="{saved}">Save</button></article>',
        }]
        payload = json.dumps({'schema': 3, 'scope': 'public', 'day': day, 'items': records}).encode('utf-8')
        (tree / f'archive/data/{day}.json').write_bytes(payload)
        (tree / 'archive/manifest.json').write_text(
            json.dumps({'schema': 3, 'scope': 'public',
                        'days': {day: {'version': hashlib.sha256(payload).hexdigest()}}}),
            encoding='utf-8',
        )
        markup = ''.join(r['html'].replace('../../world/', '../world/') for r in records)
        (tree / f'archive/{day}.html').write_text(
            f'<body data-bookmark-scope="public"><div id="news-fallback">{markup}</div></body>',
            encoding='utf-8',
        )
        (tree / 'data/live.json').write_text(
            json.dumps({'updated': stamp.isoformat(), 'sample': False,
                        'messages': [{'id': 'existing-news', 'source': 'world'}]}),
            encoding='utf-8',
        )
        for idx in range(95):
            (tree / f'asset-{idx}.css').write_text('/* synthetic asset */', encoding='utf-8')

    # Mount the real built rebang site (including data/orig/*.json) into candidate/rebang/
    shutil.copytree(built_rebang, candidate / 'rebang')
    assert len(list((candidate / 'rebang/data/orig').glob('*.json'))) == 5

    env = {'PATH': os.environ['PATH'], 'HOME': str(root), 'TMPDIR': str(root)}
    result = subprocess.run(
        ['bash', str(NEWS_SYNC), '--source', str(candidate), '--target', str(target),
         '--dry-run', '--work-dir', str(root)],
        text=True, capture_output=True, timeout=30, cwd=root, env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'validation=passed' in result.stdout
    assert 'dry_run=true target_unchanged=true' in result.stdout
    # Confirm dry-run never modified target
    assert not (target / 'rebang').exists()
