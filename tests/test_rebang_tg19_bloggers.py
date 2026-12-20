"""Item 92 回归测试：Telegram 19 频道全量迁入博主「电报」、头像本地化/简介仅放个人主页、每日简报联动、全渠道英文翻译红线与浏览器验收。"""
from __future__ import annotations

import io
import json
import mimetypes
import re
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

import pytest
from PIL import Image

from rebang.archive import build as build_archive
from rebang.brief import select_candidates
from rebang.chinese_news import (has_untranslated_english, is_english_dominant, is_proper_list,
                                 is_short_proper_title, public_bio, public_text, requires_chinese_release, site_item)
from rebang.contract import load_bloggers, load_channels, telegram_accounts, validate_items_envelope
from rebang.ingest import collect
from rebang.site import builder as site
from rebang.tgmeta import localize_avatars, parse_channel_info, refresh
from rebang.translate import Cache, Translator

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

BEIJING = ZoneInfo('Asia/Shanghai')
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=BEIJING)


def _png_bytes(color=(36, 129, 204), size=(96, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', size, color=color).save(buf, format='PNG')
    return buf.getvalue()


def _make_tg_db(path: Path, rows: list[tuple[str, int, str, str]]) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("create table msg(ch text, id int, ts text, text text, links text, html text, images text not null default '[]', primary key(ch, id))")
        con.execute('create table status(ch text primary key, ok int, err text, at text)')
        for ch, mid, ts, text in rows:
            con.execute("insert into msg(ch, id, ts, text, links, html, images) values (?, ?, ?, ?, '[]', '', '[]')",
                        (ch, mid, ts, text))
        for acc in telegram_accounts():
            con.execute('insert into status(ch, ok, err, at) values (?, 1, null, ?)', (acc['handle'], NOW.isoformat()))
        con.commit()
    finally:
        con.close()


def test_tgmeta_parse_and_localize_avatars_to_webp(tmp_path):
    html = """
    <html><head><meta property="og:image" content="https://cdn.example.test/og.jpg"></head>
    <body>
      <div class="tgme_channel_info_header">
        <i class="tgme_page_photo_image"><img src="https://cdn.example.test/avatar.png"></i>
      </div>
      <div class="tgme_channel_info_description">科技与工程独立分享频道<br>每日同步公开动态</div>
    </body></html>
    """
    info = parse_channel_info(html)
    assert info == {
        'avatar': 'https://cdn.example.test/avatar.png',
        'bio': '科技与工程独立分享频道\n每日同步公开动态',
    }
    store, _ = refresh(['reorx_share'], now=NOW, store={'schema': 'rebang.tgmeta/1', 'channels': {}, 'messages': {}},
                       get=lambda url: html if '?before=' not in url else '<html></html>', sleep=0)
    assert store['channels']['reorx_share']['avatar'] == 'https://cdn.example.test/avatar.png'
    assert '科技与工程独立分享频道' in store['channels']['reorx_share']['bio']

    png = _png_bytes()
    stats = localize_avatars(store, media_dir=tmp_path / 'media', get=lambda url: png)
    assert stats['saved'] == 1
    loc = store['channels']['reorx_share']['avatar_local']
    assert loc['rel'].startswith('telegram/') and loc['rel'].endswith('.webp')
    assert Path(loc['path']).is_file()
    with Image.open(loc['path']) as im:
        assert im.format == 'WEBP'


def test_public_bio_fail_closed_on_untranslated_english():
    assert public_bio('独立中文科技观察频道') == '独立中文科技观察频道'
    assert public_bio('Curated engineering links and AI essays for developers.') is None
    assert public_bio('Curated engineering links and AI essays for developers.',
                      '精选开发者工程文章与 AI 观察。') == '精选开发者工程文章与 AI 观察。'
    assert public_bio('Curated engineering links.', 'Still untranslated English bio.') is None


def test_all_channel_english_translation_gate_tg_reorx_x_blog_youtube(tmp_path, monkeypatch):
    # 1. Telegram (reorx_share + zaihuapd) 英文帖与英文裸转发：未译一律拦截，完整翻译后才上架，零未译正文/标题/引用/简介外露
    db = tmp_path / 'tg.db'
    _make_tg_db(db, [
        ('reorx_share', 1, (NOW - timedelta(hours=1)).isoformat(),
         'Open Source Local AI Stack\nThis post explains how local inference servers run fast on Apple Silicon.'),
        ('reorx_share', 2, (NOW - timedelta(hours=2)).isoformat(),
         'SQLite WAL mode scales cleanly for local apps.'),
        ('tnews365', 3, (NOW - timedelta(hours=1)).isoformat(),
         '中文快讯标题\n这是一条原创中文电报动态，包含完整的中文正文。'),
    ])
    png = _png_bytes()
    tgmeta_store = {
        'schema': 'rebang.tgmeta/1',
        'channels': {
            'reorx_share': {
                'avatar': 'https://cdn.example.test/reorx.png',
                'bio': 'Independent software engineering notes and AI tools.',
            },
            'tnews365': {
                'avatar': 'https://cdn.example.test/tnews.png',
                'bio': '中文公开资讯速递频道。',
            },
        },
        'messages': {
            'reorx_share/2': {
                'published_at': (NOW - timedelta(hours=2)).isoformat(),
                'text': 'SQLite WAL mode scales cleanly for local apps.',
                'forward': {
                    'name': 'SQLite Notes',
                    'url': 'https://t.me/sqlitenotes/42',
                },
                'views': 3200,
                'views_label': '3.2K',
                'reactions': [{'emoji': '🔥', 'count': 18, 'label': '18'}],
            },
        },
    }
    localize_avatars(tgmeta_store, media_dir=tmp_path / 'media', get=lambda url: png)

    # 第一轮：无翻译器 -> reorx_share 两条英文帖必须被闸门挡住，仅中文 tnews365:3 上架
    raw_env = collect(NOW, db=db, cache=tmp_path / 'cache1', tgmeta=tgmeta_store, translator=None, inbox_loader=lambda _: [])
    assert validate_items_envelope(raw_env) == []
    by_id = {it['id']: it for it in raw_env['items']}
    assert by_id['reorx_share:1']['lang'] == 'en'
    assert by_id['reorx_share:2']['lang'] == 'en'
    assert by_id['tnews365:3']['lang'] == 'zh'
    assert site_item(by_id['reorx_share:1']) is None
    assert site_item(by_id['reorx_share:2']) is None
    assert site_item(by_id['tnews365:3']) is not None

    # 第二轮：填入完整中文译文缓存 -> reorx_share 两条和英文简介全部通过闸门上架，且零未译英文泄露
    tr_cache = Cache(tmp_path / 'field-cache.json')
    translations = {
        'Open Source Local AI Stack': '开源本地人工智能技术栈',
        'This post explains how local inference servers run fast on Apple Silicon.': '本文介绍本地推理服务如何在苹果芯片上高效运行。',
        'Open Source Local AI Stack\nThis post explains how local inference servers run fast on Apple Silicon.':
            '开源本地人工智能技术栈：本文详细说明本地推理服务在苹果芯片上的高效运行实践。',
        'SQLite WAL mode scales cleanly for local apps.':
            '数据库预写日志模式在本地应用中能够稳定扩展。',
        'Independent software engineering notes and AI tools.':
            '独立软件工程笔记与人工智能工具分享。',
    }
    for src, zh in translations.items():
        tr_cache.put(src, 'en', zh, 'test-mt')
    tr = Translator(engine='cache', cache=tr_cache)
    env = collect(NOW, db=db, cache=tmp_path / 'cache2', tgmeta=tgmeta_store,
                  translator=(tr.translate_detailed, 'cache', tr.save), inbox_loader=lambda _: [])
    assert validate_items_envelope(env) == []

    # 混合 X / Blog / YouTube 未译英文帖 + 已译帖一起建站，验证全渠道同口径拦截
    x_untranslated = {
        'id': 'x-karpathy:1', 'kind': 'post', 'channel': None, 'source_id': 'x-karpathy', 'source_name': 'X',
        'title': '', 'summary': 'Building small language models from scratch teaches fundamentals.',
        'body': 'Building small language models from scratch teaches fundamentals.',
        'url': 'https://x.com/karpathy/status/1', 'published_at': (NOW - timedelta(hours=1)).isoformat(),
        'lang': 'en', 'translated': False,
        'blogger': {'platform': 'x', 'handle': 'karpathy', 'display_name': 'Andrej Karpathy', 'avatar': None},
    }
    x_pending = {
        **x_untranslated, 'id': 'x-karpathy:2', 'url': 'https://x.com/karpathy/status/2',
        'translated': True, 'translation': {'title': '合成译文', 'summary': '从零构建小模型能学到基础原理。',
                                            'body_pending': True, 'engine': 'test', 'label': '机器翻译'},
    }
    blog_untranslated = {
        'id': 'blog-simonw:1', 'kind': 'post', 'channel': None, 'source_id': 'blog-simonw', 'source_name': 'Simon Willison',
        'title': 'SQLite tips for static site generators',
        'summary': 'A practical walkthrough of building fast static search indexes.',
        'body': 'Detailed untranslated English blog paragraph that must never leak.',
        'url': 'https://simonwillison.net/2026/Dec/7/sqlite/', 'published_at': (NOW - timedelta(hours=1)).isoformat(),
        'lang': 'en', 'translated': False,
        'blogger': {'platform': 'blog', 'handle': 'simonw', 'display_name': 'Simon Willison', 'avatar': None},
    }
    yt_untranslated = {
        'id': 'youtube-UCbfYPyITQ-7l4upoX8nvctg:1', 'kind': 'post', 'channel': None,
        'source_id': 'youtube-UCbfYPyITQ-7l4upoX8nvctg', 'source_name': 'Two Minute Papers',
        'title': 'New Physics Simulator Runs Ten Times Faster',
        'summary': 'Researchers introduced a neural solver for real-time fluids.',
        'body': 'Untranslated YouTube description text.',
        'url': 'https://www.youtube.com/watch?v=synth000001', 'published_at': (NOW - timedelta(hours=1)).isoformat(),
        'lang': 'en', 'translated': False,
        'blogger': {'platform': 'youtube', 'handle': 'UCbfYPyITQ-7l4upoX8nvctg', 'display_name': 'Two Minute Papers', 'avatar': None},
    }

    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(env, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(),
        'items': [x_untranslated, x_pending, blog_untranslated, yt_untranslated],
    }, ensure_ascii=False), encoding='utf-8')

    out = tmp_path / 'site'
    archive_dir = tmp_path / 'archive'
    monkeypatch.setattr(site, '_run_archive',
                        lambda items, dest, report, *, telegram_posts=None: build_archive(
                            items, dest, archive_dir=archive_dir, generated_at=NOW, public_telegram=telegram_posts))
    site.build(out, in_dir, now=NOW, hot_archive_dir=tmp_path / 'hot', brief_archive_dir=tmp_path / 'brief')

    id_index = json.loads((out / 'data/id-index.json').read_text(encoding='utf-8'))
    assert set(id_index) == {'reorx_share:1', 'reorx_share:2', 'tnews365:3'}
    # 全部进入博主，5 个主题新闻频道保持 0 条 TG
    meta = json.loads((out / 'data/meta.json').read_text(encoding='utf-8'))
    assert all(ch['total'] == 0 for ch in meta['channels'])
    bloggers_data = json.loads((out / 'data/bloggers.json').read_text(encoding='utf-8'))
    tg_plat = next(p for p in bloggers_data['platforms'] if p['id'] == 'telegram')
    assert tg_plat['name'] == '电报'
    assert tg_plat['icon'] == 'icons/telegram.svg'
    assert len(tg_plat['accounts']) == 19
    reorx_acc = next(a for a in tg_plat['accounts'] if a['handle'] == 'reorx_share')
    assert reorx_acc['avatar'].startswith('media/telegram/') and reorx_acc['avatar'].endswith('.webp')
    assert (out / reorx_acc['avatar']).is_file()
    assert reorx_acc['bio'] == '独立软件工程笔记与人工智能工具分享。'

    # 除 data/orig/ 外公开 JSON 零未译英文外露；未译/预览项及英文简介连同 data/orig/ 全树零出现
    all_public_blob = '\n'.join(p.read_text(encoding='utf-8') for p in (out / 'data').rglob('*.json'))
    non_orig_blob = '\n'.join(
        p.read_text(encoding='utf-8') for p in (out / 'data').rglob('*.json')
        if not p.is_relative_to(out / 'data' / 'orig')
    )
    for leaked in (
        'Open Source Local AI Stack',
        'Apple Silicon',
        'SQLite WAL mode scales cleanly',
        'Building small language models',
        'Detailed untranslated English blog paragraph',
        'New Physics Simulator Runs Ten Times Faster',
        'Independent software engineering notes',
    ):
        assert leaked not in non_orig_blob
    for forbidden_everywhere in (
        'Building small language models',
        'Detailed untranslated English blog paragraph',
        'New Physics Simulator Runs Ten Times Faster',
        'Independent software engineering notes',
    ):
        assert forbidden_everywhere not in all_public_blob

    # 与每日简报 #/brief 联动：19 个 TG 频道（含 reorx_share）直接进入「订阅博主精选」，不进频道大事件
    brief_bloggers, brief_channels, _ = select_candidates(in_dir, now=NOW)
    assert brief_channels == []
    brief_ids = {c['item_id']: c for c in brief_bloggers}
    assert set(brief_ids) == {'reorx_share:1', 'reorx_share:2', 'tnews365:3'}
    assert all(c['source_type'] == 'blogger' and c['platform'] == '电报' and c['platform_id'] == 'telegram'
               for c in brief_bloggers)


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class TelegramBloggerBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        avatar_path = root / 'media/telegram/tnews.webp'
        avatar_path.parent.mkdir(parents=True)
        Image.new('RGB', (96, 96), color=(36, 129, 204)).save(avatar_path, format='WEBP')
        cover_path = root / 'media/tnews365/101.webp'
        cover_path.parent.mkdir(parents=True)
        Image.new('RGB', (800, 500), color=(64, 158, 255)).save(cover_path, format='WEBP')

        items = [
            {
                'id': 'tnews365:101', 'kind': 'post', 'channel': None, 'source_id': 'tnews365', 'source_name': '竹新社',
                'title': '竹新社普通图文呼吸卡片测试标题', 'summary': '这是一条普通电报快讯摘要，走呼吸卡片样式。',
                'body': '这是一条普通电报快讯完整正文，用于检验详情页表情回应、浏览数和评论楼。',
                'url': 'https://t.me/tnews365/101', 'image': None,
                'image_local': {'path': str(cover_path), 'rel': 'media/tnews365/101.webp', 'width': 800, 'height': 500},
                'published_at': (NOW - timedelta(minutes=15)).isoformat(), 'fetched_at': NOW.isoformat(),
                'lang': 'zh', 'translated': False,
                'blogger': {
                    'platform': 'telegram', 'handle': 'tnews365', 'display_name': '竹新社',
                    'avatar': 'https://cdn.example.test/tnews.png',
                    'avatar_local': {'path': str(avatar_path), 'rel': 'telegram/tnews.webp', 'width': 96, 'height': 96},
                },
                'tg': {
                    'views': 18500, 'views_label': '18.5K',
                    'reactions': [{'emoji': '👍', 'count': 68, 'label': '68'}, {'emoji': '🔥', 'count': 24, 'label': '24'}],
                    'comments_total': 2,
                    'comments': [
                        {'id': 1, 'display_name': '读者甲', 'text': '这条更新很有参考价值。', 'published_at': (NOW - timedelta(minutes=10)).isoformat()},
                        {'id': 2, 'display_name': '读者乙', 'reply_to': '读者甲', 'reply_text': '这条更新很有参考价值。',
                         'text': '同意，数据口径很清楚。', 'published_at': (NOW - timedelta(minutes=5)).isoformat()},
                    ],
                },
            },
            {
                'id': 'reorx_share:202', 'kind': 'post', 'channel': None, 'source_id': 'reorx_share', 'source_name': 'Reorx’s Forge',
                'title': '引用原帖的保护布局电报帖', 'summary': '带引用原帖的电报动态走保护布局。',
                'body': '带引用原帖的电报动态完整正文。',
                'url': 'https://t.me/reorx_share/202', 'image': None,
                'published_at': (NOW - timedelta(minutes=30)).isoformat(), 'fetched_at': NOW.isoformat(),
                'lang': 'zh', 'translated': False,
                'blogger': {'platform': 'telegram', 'handle': 'reorx_share', 'display_name': 'Reorx’s Forge', 'avatar': None},
                'quote': {'kind': 'reply', 'source_name': '工程观察', 'url': 'https://t.me/eng/1', 'text': '被引用的中文原帖正文内容。'},
                'tg': {'views': 4200, 'views_label': '4.2K', 'reactions': [{'emoji': '⚡', 'count': 15, 'label': '15'}]},
            },
            {
                'id': 'x-dotey:1', 'kind': 'post', 'channel': None, 'source_id': 'x-dotey', 'source_name': 'X',
                'title': '', 'summary': '合成推特帖子，验证平台胶囊混排纯中文标签。', 'body': '合成推特帖子，验证平台胶囊混排纯中文标签。',
                'url': 'https://x.com/dotey/status/1', 'published_at': (NOW - timedelta(minutes=45)).isoformat(),
                'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False,
                'blogger': {'platform': 'x', 'handle': 'dotey', 'display_name': '宝玉', 'avatar': None},
            },
        ]
        (in_dir / 'ingest.json').write_text(json.dumps({
            'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(),
            'sources': [
                {'id': 'tnews365', 'name': '竹新社', 'type': 'telegram', 'channel': None, 'status': 'ok', 'count': 1,
                 'avatar': 'https://cdn.example.test/tnews.png',
                 'avatar_local': {'path': str(avatar_path), 'rel': 'telegram/tnews.webp', 'width': 96, 'height': 96},
                 'bio': '竹新社公开快讯频道简介：仅在个人主页流展示。'},
                {'id': 'reorx_share', 'name': 'Reorx’s Forge', 'type': 'telegram', 'channel': None, 'status': 'ok', 'count': 1,
                 'bio': 'Independent English bio.', 'bio_zh': '工程工具与独立开发随笔。'},
            ],
            'items': items,
        }, ensure_ascii=False), encoding='utf-8')
        cls.out = root / 'site'
        with mock.patch.object(site, '_run_archive', lambda its, dest, rep, **kw: build_archive(
            its, dest, archive_dir=root / 'archive', generated_at=NOW, public_telegram=kw.get('telegram_posts'))):
            site.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _new_page(self, width=390, height=844):
        ctx = self.browser.new_context(viewport={'width': width, 'height': height}, locale='zh-CN')
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            if path.is_file():
                mime, _ = mimetypes.guess_type(str(path))
                return route.fulfill(status=200, body=path.read_bytes(), content_type=mime or 'application/octet-stream')
            return route.fulfill(status=404, body=b'missing')

        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('.tabbar button[data-view="blogger"]')
        return page

    def test_telegram_chip_dropdown_labels_profile_bio_and_detail(self):
        page = self._new_page(390, 844)
        page.locator('.tabbar button[data-view="blogger"]').click()
        page.wait_for_selector('#btnBlFilter')
        page.locator('#btnBlFilter').click()
        page.wait_for_selector('#actSheet.on [data-filter-plat="telegram"]')

        # 1. 筛选抽屉有「电报」+ 电报平台色块，且纯中文无英文（04-chinese-labels）
        tg_chip = page.locator('#actSheet [data-filter-plat="telegram"]')
        self.assertEqual(tg_chip.inner_text().strip(), '电报')
        self.assertEqual(tg_chip.locator('.pl.plat-ico').get_attribute('data-pl'), 'telegram')
        self.assertEqual(tg_chip.locator('.pl.plat-ico').get_attribute('aria-hidden'), 'true')

        labels = page.evaluate("() => Array.from(document.querySelectorAll('#actSheet [data-filter-plat] .bl-f-name, #blRows .bl-platform'), n => n.textContent.trim())")
        self.assertIn('电报', labels)
        self.assertTrue(all(not re.search(r'[A-Za-z]', label) for label in labels), labels)

        tg_chip.click()   # 通过平台筛选抽屉切电报单平台视图

        # 2. 卡片样式分流：普通帖走呼吸卡，引用帖走保护布局；简介不出现在列表卡片上
        ordinary = page.locator('#blRows article[data-id="tnews365:101"]')
        quoted = page.locator('#blRows article[data-id="reorx_share:202"]')
        ordinary.wait_for()
        self.assertIn('breathing-card', ordinary.get_attribute('class'))
        self.assertNotIn('breathing-card', quoted.get_attribute('class'))
        self.assertNotIn('仅在个人主页流展示', page.locator('#blRows').inner_text())
        self.assertTrue(ordinary.locator('img.bl-avatar').get_attribute('src').endswith('.webp'))

        # 3. 个人主页流显示频道简介
        ordinary.locator('.bl-name').click()
        page.wait_for_selector('#blProfile:not([hidden]) .bl-bio')
        self.assertIn('竹新社公开快讯频道简介', page.locator('#blProfile .bl-bio').inner_text())
        page.locator('#blProfile [data-bl-back]').click()

        # 4. v2.1 详情解耦：短电报帖原地展开完整展示表情回应、浏览数与公开评论楼；直链详情页仍保留 .tg-detail 与「返回电报」
        ordinary.locator('.b-title a').click()
        ordinary.locator('[data-inline-detail]').wait_for()
        inline_text = ordinary.locator('[data-inline-detail]').inner_text()
        self.assertIn('18.5K', inline_text)
        self.assertIn('👍', inline_text)
        self.assertIn('评论楼', inline_text)
        self.assertIn('读者甲', inline_text)
        self.assertIn('读者乙', inline_text)
        self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        ordinary.locator('[data-inline-collapse]').click()
        # 直链进入详情仍完整保留 .tg-detail 与「返回电报」
        page.evaluate("() => { location.hash = '#/item/tnews365%3A101'; }")
        page.wait_for_selector('#articleView.on .tg-detail')
        self.assertIn('返回电报', page.locator('#btnBack').inner_text())
        detail_text = page.locator('#articleBody').inner_text()
        self.assertIn('18.5K', detail_text)
        self.assertIn('👍', detail_text)
        self.assertIn('评论楼', detail_text)
        self.assertIn('读者甲', detail_text)
        self.assertIn('读者乙', detail_text)
        page.locator('#btnBack').click()

        quoted.locator('.b-title a').click()
        quoted.locator('[data-inline-detail]').wait_for()
        self.assertIn('被引用的中文原帖正文内容', quoted.locator('.quote').inner_text())
        page.evaluate("() => { location.hash = '#/item/reorx_share%3A202'; }")
        page.wait_for_selector('#articleView.on .tg-detail .quote')
        self.assertIn('被引用的中文原帖正文内容', page.locator('#articleBody .quote').inner_text())


def test_b1_mixed_chinese_with_untranslated_english_paragraph_blocked_across_tg_x_blog(tmp_path, monkeypatch):
    zh_lead = '这是一段大约七十个字的中文导语，用来介绍今天科技圈关注的端侧部署架构升级，社区开发者正在广泛测试它在笔记本上的实际吞吐量表现与内存占用情况。'
    en_para = 'This new local inference engine reduces memory footprint by forty percent while preserving full compatibility with existing tooling.'

    # 1. Telegram：中文 70 字夹一整段 129 字符英文 -> ingest 必判 mul，未译不得外露到 bloggers.json/分页/search-index/rss.xml
    db = tmp_path / 'tg.db'
    _make_tg_db(db, [
        ('zaihuapd', 10, (NOW - timedelta(minutes=20)).isoformat(), f'中文混排英文段测试\n{zh_lead}\n{en_para}'),
        ('zaihuapd', 11, (NOW - timedelta(minutes=15)).isoformat(), '纯中文对照帖\n这是一条包含短标签与链接的纯中文电报帖。\nhttps://example.test/p\n#AI #Apple\nvia Bloomberg'),
    ])
    env_untranslated = collect(NOW, db=db, cache=tmp_path / 'cache1', translator=None, inbox_loader=lambda _: [])
    by_id = {it['id']: it for it in env_untranslated['items']}
    assert by_id['zaihuapd:10']['lang'] == 'mul'
    assert by_id['zaihuapd:11']['lang'] == 'zh'
    assert requires_chinese_release(by_id['zaihuapd:10']) is True
    assert requires_chinese_release(by_id['zaihuapd:11']) is False

    # 2. X 与博客同类「中文 70 字 + 英文整段」即使被误标 zh，也必须被闸门拦下，且 bloggers.run 会升级为 mul 送译
    x_mixed = {
        'id': 'x-dotey:10', 'kind': 'post', 'channel': None, 'source_id': 'x-dotey', 'source_name': 'X',
        'title': '', 'summary': f'{zh_lead}\n{en_para}', 'body': f'{zh_lead}\n{en_para}',
        'url': 'https://x.com/dotey/status/10', 'published_at': (NOW - timedelta(minutes=10)).isoformat(),
        'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False,
        'blogger': {'platform': 'x', 'handle': 'dotey', 'display_name': '宝玉', 'avatar': None},
    }
    blog_mixed = {
        'id': 'blog-ruanyf:10', 'kind': 'post', 'channel': None, 'source_id': 'blog-ruanyf', 'source_name': '阮一峰',
        'title': '工程笔记', 'summary': zh_lead,
        'body': f'{zh_lead}\n{en_para}',
        'blocks': [{'type': 'p', 'text': zh_lead}, {'type': 'p', 'text': en_para}],
        'url': 'https://example.test/blog/10', 'published_at': (NOW - timedelta(minutes=10)).isoformat(),
        'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False,
        'blogger': {'platform': 'blog', 'handle': 'ruanyf', 'display_name': '阮一峰', 'avatar': None},
    }
    assert requires_chinese_release(x_mixed) is True
    assert site_item(x_mixed) is None
    assert requires_chinese_release(blog_mixed) is True
    assert site_item(blog_mixed) is None

    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(env_untranslated, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(),
        'items': [x_mixed, blog_mixed],
    }, ensure_ascii=False), encoding='utf-8')
    out = tmp_path / 'site'
    archive_dir = tmp_path / 'archive'
    monkeypatch.setattr(site, '_run_archive',
                        lambda items, dest, report, *, telegram_posts=None: build_archive(
                            items, dest, archive_dir=archive_dir, generated_at=NOW, public_telegram=telegram_posts))
    site.build(out, in_dir, now=NOW, public_base='https://news.example/',
               hot_archive_dir=tmp_path / 'hot', brief_archive_dir=tmp_path / 'brief')

    id_index = json.loads((out / 'data/id-index.json').read_text(encoding='utf-8'))
    assert set(id_index) == {'zaihuapd:11'}
    public_files = list((out / 'data').rglob('*.json')) + [out / 'rss.xml']
    for path in public_files:
        assert 'reduces memory footprint by forty percent' not in path.read_text(encoding='utf-8')


def test_b2_chinese_native_post_with_short_proper_english_title_and_version_remains_public(tmp_path, monkeypatch):
    db = tmp_path / 'tg.db'
    cases = [
        (1, 'Cloudflare Workers', '边缘计算平台今日推出全新本地调试能力，冷启动耗时显著降低。'),
        (2, 'Cursor', '代码编辑器上线多文件上下文重构能力，开发者反馈构建效率明显提高。'),
        (3, 'Claude Code 2.0', '命令行编程助手发布 2.0 正式版，支持更稳定的增量测试与工作区隔离。'),
        (4, 'Python v3.2', '老版本迁移说明汇总了标准库兼容性细节与升级注意事项。'),
    ]
    _make_tg_db(db, [
        ('zaihuapd', mid, (NOW - timedelta(minutes=mid * 5)).isoformat(), f'{title}\n{body}')
        for mid, title, body in cases
    ])
    env = collect(NOW, db=db, cache=tmp_path / 'cache', translator=None, inbox_loader=lambda _: [])
    assert validate_items_envelope(env) == []
    by_id = {it['id']: it for it in env['items']}
    for mid, title, _ in cases:
        item = by_id[f'zaihuapd:{mid}']
        assert item['lang'] == 'zh', (title, item['lang'])
        assert requires_chinese_release(item) is False, title
        assert site_item(item) is not None, title
        # 即使历史快照误标为 mul，native_zh_post 豁免仍放行短专名标题 + 纯中文正文
        legacy_mul = dict(item, lang='mul', translated=False)
        assert requires_chinese_release(legacy_mul) is False, title
        assert site_item(legacy_mul) is not None, title

    in_dir = tmp_path / 'in'
    in_dir.mkdir()
    (in_dir / 'ingest.json').write_text(json.dumps(env, ensure_ascii=False), encoding='utf-8')
    out = tmp_path / 'site'
    archive_dir = tmp_path / 'archive'
    monkeypatch.setattr(site, '_run_archive',
                        lambda items, dest, report, *, telegram_posts=None: build_archive(
                            items, dest, archive_dir=archive_dir, generated_at=NOW, public_telegram=telegram_posts))
    site.build(out, in_dir, now=NOW, hot_archive_dir=tmp_path / 'hot', brief_archive_dir=tmp_path / 'brief')
    assert set(json.loads((out / 'data/id-index.json').read_text(encoding='utf-8'))) == {
        f'zaihuapd:{mid}' for mid, _, _ in cases
    }


def test_b3_short_english_tg_posts_publish_with_faithful_translation(tmp_path, monkeypatch):
    single_src = 'OpenAI ships a fast local coding model.'
    single_zh = 'OpenAI 推出一款高速本地编程模型。'
    pair_title_src = 'SQLite 3.50 Released'
    pair_para_src = 'This update brings faster query planning and lower memory usage.'
    pair_title_zh = 'SQLite 3.50 正式发布'
    pair_para_zh = '本次更新带来更快的查询规划和更低的内存占用。'

    db = tmp_path / 'tg.db'
    _make_tg_db(db, [
        ('reorx_share', 31, (NOW - timedelta(minutes=20)).isoformat(), single_src),
        ('reorx_share', 32, (NOW - timedelta(minutes=10)).isoformat(), f'{pair_title_src}\n{pair_para_src}'),
    ])
    # 未译先拦
    raw_env = collect(NOW, db=db, cache=tmp_path / 'c1', translator=None, inbox_loader=lambda _: [])
    assert all(site_item(it) is None for it in raw_env['items'])

    # 忠实译文（不通过改写措辞绕过）：单行标题与正文同一译文；标题+一段正文等于译文标题+\n+译文摘要
    tr_cache = Cache(tmp_path / 'fc.json')
    tr_cache.put(single_src, 'en', single_zh, 'test-mt')
    tr_cache.put(pair_title_src, 'en', pair_title_zh, 'test-mt')
    tr_cache.put(pair_para_src, 'en', pair_para_zh, 'test-mt')
    tr_cache.put(f'{pair_title_src}\n{pair_para_src}', 'en', f'{pair_title_zh}\n{pair_para_zh}', 'test-mt')
    tr = Translator(engine='cache', cache=tr_cache)
    env = collect(NOW, db=db, cache=tmp_path / 'c2', translator=(tr.translate_detailed, 'cache', tr.save), inbox_loader=lambda _: [])
    by_id = {it['id']: it for it in env['items']}

    pub_single = site_item(by_id['reorx_share:31'])
    assert pub_single is not None
    assert pub_single['title'] == single_zh
    assert pub_single['body'] == single_zh

    pub_pair = site_item(by_id['reorx_share:32'])
    assert pub_pair is not None
    assert pub_pair['title'] == pair_title_zh
    assert pub_pair['summary'] == pair_para_zh
    assert pub_pair['body'] == f'{pair_title_zh}\n{pair_para_zh}'

    # 负例：标题+一段如果译文 body 只回显了译文标题、漏掉段落，仍必须拦截
    truncated_body = dict(by_id['reorx_share:32'],
                          translation={**by_id['reorx_share:32']['translation'], 'body': pair_title_zh})
    assert site_item(truncated_body) is None


def test_b4_chinese_bare_forward_with_tail_tags_or_attribution_remains_public(tmp_path, monkeypatch):
    db = tmp_path / 'tg.db'
    fwd_cases = [
        (41, '多家芯片制造商上调季度资本开支预期，先进封装产能持续紧张。\nvia Bloomberg'),
        (42, '新一代端侧推理框架发布，支持在普通消费级设备上离线运行。\n#AI #Apple'),
        (43, '热门开源终端工具发布重要稳定性更新，修复多处内存泄漏问题。\nGitHub'),
        (44, '中文导语说明开源生态动态。\nThe maintainers published a detailed migration guide explaining breaking API changes across every module.'),
    ]
    _make_tg_db(db, [
        ('tnews365', mid, (NOW - timedelta(minutes=mid)).isoformat(), text)
        for mid, text in fwd_cases
    ])
    tgmeta_store = {
        'schema': 'rebang.tgmeta/1',
        'channels': {},
        'messages': {
            f'tnews365/{mid}': {
                'published_at': (NOW - timedelta(minutes=mid)).isoformat(),
                'text': text,
                'forward': {'name': '科技前线', 'url': f'https://t.me/tech/{mid}'},
            }
            for mid, text in fwd_cases
        },
    }
    env = collect(NOW, db=db, cache=tmp_path / 'cache', tgmeta=tgmeta_store, translator=None, inbox_loader=lambda _: [])
    by_id = {it['id']: it for it in env['items']}
    for mid in (41, 42, 43):
        item = by_id[f'tnews365:{mid}']
        assert item['lang'] == 'zh', mid
        pub = site_item(item)
        assert pub is not None, mid
        assert pub['quote'] and pub['quote']['text'] == item['quote']['text']
    # 含英文整段的裸转发仍判 mul 且未译拦截
    assert by_id['tnews365:44']['lang'] == 'mul'
    assert site_item(by_id['tnews365:44']) is None


def test_archive_recovery_skips_legacy_records_without_id(tmp_path):
    archive_dir = tmp_path / 'archive'
    archive_dir.mkdir()
    # index.json 已存在但漏记 tnews365:900，强制触发 _recover_missing_telegram_dates 扫盘
    (archive_dir / 'index.json').write_text(json.dumps({
        'schema': 'rebang.archive-index/1', 'timezone': 'Asia/Shanghai', 'ids': {},
    }, ensure_ascii=False), encoding='utf-8')
    # 历史归档里夹杂无 id / 空 id / 非字典旧记录，同时含一条合法旧电报新闻归档记录
    (archive_dir / '2026-12-06.json').write_text(json.dumps({
        'schema': 'rebang.archive-day/1',
        'date': '2026-12-06',
        'timezone': 'Asia/Shanghai',
        'items': [
            {'title': '历史脏记录无 id'},
            {'id': '', 'title': '空 id 记录'},
            'not-a-dict',
            {'id': 'tnews365:900', 'first': {'id': 'tnews365:900', 'kind': 'news', 'title': '旧归档'},
             'latest': {'id': 'tnews365:900', 'kind': 'news', 'title': '旧归档'}},
        ],
    }, ensure_ascii=False), encoding='utf-8')
    out = tmp_path / 'site'
    (out / 'data').mkdir(parents=True)
    (out / 'data/meta.json').write_text(json.dumps({'publication_id': 'pub-1'}), encoding='utf-8')
    tg_post = {
        'id': 'tnews365:900', 'kind': 'post', 'channel': None, 'source_id': 'tnews365', 'source_name': '竹新社',
        'title': '新版本', 'summary': '新摘要。', 'body': '新正文。', 'url': 'https://t.me/tnews365/900',
        'published_at': '2026-12-07T09:00:00+08:00', 'lang': 'zh', 'translated': False,
        'blogger': {'platform': 'telegram', 'handle': 'tnews365', 'display_name': '竹新社', 'avatar': None},
    }
    # 不抛错，且旧新闻归档保持冻结不被新版本覆盖
    build_archive([tg_post], out, archive_dir=archive_dir, generated_at=NOW,
                  summarize_history=False, public_telegram={'tnews365:900': tg_post})
    day_doc = json.loads((archive_dir / '2026-12-06.json').read_text(encoding='utf-8'))
    saved = next(r for r in day_doc['items'] if isinstance(r, dict) and r.get('id') == 'tnews365:900')
    assert saved['latest']['title'] == '旧归档'


def test_b1_bloggers_run_upgrades_mixed_zh_english_x_post_to_mul_and_translates(tmp_path):
    from rebang.bloggers import run as bloggers_run
    from rebang.bloggers.common import summary_of
    zh_lead = '这是一段约七十个字的中文分享，介绍今天我们在端侧部署时遇到的性能瓶颈与缓存设计经验，整理成笔记方便团队成员一起参考与复盘。'
    en_para = 'This architecture cuts cold start latency in half while keeping deterministic offline builds across all worker nodes.'
    full = f'{zh_lead}\n{en_para}'
    zh_full = f'{zh_lead}\n该架构将冷启动延迟减半，同时在所有工作节点上保持确定性的离线构建。'
    dump_dir = tmp_path / 'x_dump'
    dump_dir.mkdir()
    (dump_dir / '_dump.json').write_text(json.dumps({'generated_at': NOW.isoformat()}), encoding='utf-8')
    (dump_dir / 'posts.json').write_text(json.dumps({
        'data': [{
            'id': '999001', 'author_id': 'u1', 'text': full, 'lang': 'zh',
            'created_at': (NOW - timedelta(minutes=10)).isoformat(),
            'url': 'https://x.com/dotey/status/999001',
        }],
        'includes': {'users': [{'id': 'u1', 'username': 'dotey', 'name': '宝玉'}]},
    }, ensure_ascii=False), encoding='utf-8')
    tr_cache = Cache(tmp_path / 'fc.json')
    tr_cache.put(full, 'mul', zh_full, 'test-mt')
    tr_cache.put(summary_of(full), 'mul', summary_of(zh_full), 'test-mt')
    tr = Translator(engine='cache', cache=tr_cache)
    opts = bloggers_run.Options(x_dump=str(dump_dir), pause=0, translator=tr)
    env = bloggers_run.run(('x',), http=lambda u: b'', now=NOW, opts=opts, sleep=lambda _: None)
    [post] = [it for it in env['items'] if it['id'] == 'x-dotey:999001']
    assert post['lang'] == 'mul'
    assert post['translated'] is True
    pub = site_item(post)
    assert pub is not None
    assert 'cuts cold start latency in half' not in json.dumps(pub, ensure_ascii=False)


_SIMPLE_GATE_ALLOWED_SAMPLES = [
    ('cmd_npm', 'npm install shadcn'),
    ('cmd_pip', 'pip install -U vllm'),
    ('cmd_docker', 'docker compose up -d'),
    ('cmd_git', 'git checkout -b feat/simple-gate'),
    ('cmd_brew', 'brew install ffmpeg'),
    ('cmd_curl', 'curl -fsSL https://astral.sh/uv/install.sh | sh'),
    ('cmd_prompt', '$ uv run --python 3.11 pytest -q'),
    ('inline_code', '推荐使用 `npm install shadcn` 和 `git status` 检查依赖状态。'),
    ('fenced_code', '```python\ndef compute_score(items):\n    return {"count": len(items), "ok": True}\n```'),
    ('posix_path', '/usr/local/bin/python3'),
    ('rel_path', './scripts/deploy.sh'),
    ('src_path', 'src/components/Button.tsx'),
    ('url_line', 'https://example.test/docs/getting-started'),
    ('bare_domain', 'bloomberg.com'),
    ('via_domain', 'via cnBeta.COM'),
    ('via_name', 'via The New York Times'),
    ('handles_tags', '@openai @anthropic #AI #ClaudeCode #Next-js'),
    ('proper_list_comma', 'OpenAI, Anthropic, Google'),
    ('proper_list_slash', 'OpenAI / Anthropic / Google / Meta'),
    ('proper_list_multiword', 'Claude Code, Cursor, Windsurf, GitHub Copilot'),
    ('work_title_paper', 'Attention Is All You Need'),
    ('work_title_version', 'Claude Code 2.0'),
    ('metadata_spec', 'License: Apache-2.0 / MIT'),
]

_SIMPLE_GATE_BLOCKED_SENTENCES = [
    ('b1_long_en_para',
     'This new local inference engine reduces memory footprint by forty percent while preserving full compatibility with existing tooling.'),
    ('capitalized_cmd_prose',
     'Docker is a container platform that makes deployment easy for every team.'),
    ('lowercase_cmd_prose',
     'npm is a package manager for JavaScript developers.'),
    ('ambiguous_cmd_prose',
     'Make sure you read the migration guide before upgrading.'),
    ('en_sentence_with_period',
     'The maintainers published a detailed migration guide explaining breaking API changes across every module.'),
    ('short_clause_after_zh',
     '第一句译文。This sentence stayed in English.'),
    ('try_again_clause',
     '合成正文介绍了原文事实。Try again.'),
    ('draft_review_clause',
     '中文说明。Please Review The Previous Draft.'),
]


@pytest.mark.parametrize(('case_id', 'sample'), _SIMPLE_GATE_ALLOWED_SAMPLES, ids=lambda x: x if isinstance(x, str) else '')
def test_simple_gate_production_boundary_samples_pass_both_native_and_strict_gates(case_id, sample):
    from rebang.bloggers.common import summary_of

    text = f'今天整理了端侧部署的常用配置与参考资料。\n{sample}\n以上内容在本地环境实测通过。'
    collapsed = summary_of(text)
    assert has_untranslated_english(text) is False, (case_id, text)
    assert has_untranslated_english(collapsed) is False, (case_id, collapsed)
    assert is_english_dominant(text) is False, (case_id, text)
    assert public_text(text) is True, (case_id, text)
    assert public_text(collapsed) is True, (case_id, collapsed)


@pytest.mark.parametrize(('case_id', 'sentence'), _SIMPLE_GATE_BLOCKED_SENTENCES, ids=lambda x: x if isinstance(x, str) else '')
def test_simple_gate_rejects_english_sentences_and_prose_traps(case_id, sentence):
    text = f'这是一段中文导语，用于测试简单版翻译闸门对英文句子的拦截能力。\n{sentence}'
    assert has_untranslated_english(text) is True, (case_id, text)
    assert public_text(text) is False, (case_id, text)


def test_simple_gate_pure_english_and_bracketed_clauses_always_fail_strict_gate():
    assert is_proper_list('OpenAI, Anthropic, Google') is True
    assert is_proper_list('First, we test it, then we ship it.') is False
    assert is_short_proper_title('Attention Is All You Need') is True
    assert is_short_proper_title('Claude Code 2.0') is True
    assert is_short_proper_title('Please Review The Previous Draft') is False

    # 括号内作品名放行，括号内英文句子/占位词继续拦截
    assert public_text('经典论文《Attention Is All You Need》提出 Transformer 架构。') is True
    assert public_text('支持厂商（OpenAI, Anthropic, Google）均已接入。') is True
    assert public_text('请阅读《Please Review The Previous Draft》后再修改。') is False
    assert public_text('中文标题（Coming soon.）') is False
    assert public_text('发布说明（Stop!）') is False

    # 无汉字纯英文内容永远不能通过严格公开闸门
    for pure_en in (
        'OpenAI ships a fast local coding model.',
        'OpenAI, Anthropic, Google',
        'Attention Is All You Need',
        'npm install shadcn',
        'bloomberg.com',
        'via cnBeta.COM',
    ):
        assert public_text(pure_en) is False, pure_en
    assert is_english_dominant('OpenAI, Anthropic, Google') is True
    assert is_english_dominant('Attention Is All You Need') is True


def _make_channel_post(channel, ident, *, title, summary, body, blocks=None, lang='zh', translated=False, translation=None):
    meta = {
        'telegram': ('zaihuapd', 'zaihuapd', '在花科技圈', f'https://t.me/zaihuapd/{ident}'),
        'x': ('x-dotey', 'dotey', '宝玉', f'https://x.com/dotey/status/{ident}'),
        'wechat': ('wechat-MacTalk', 'MacTalk', 'MacTalk（池建强）', f'https://mp.weixin.qq.com/s/{ident}'),
        'blog': ('blog-ruanyifeng', 'ruanyifeng', '阮一峰', f'https://www.ruanyifeng.com/blog/{ident}.html'),
        'youtube': ('youtube-UCbfYPyITQ-7l4upoX8nvctg', 'UCbfYPyITQ-7l4upoX8nvctg', 'Two Minute Papers',
                    f'https://www.youtube.com/watch?v={ident}'),
    }
    source_id, handle, display_name, url = meta[channel]
    item = {
        'id': f'{source_id}:{ident}',
        'kind': 'post',
        'channel': None,
        'source_id': source_id,
        'source_name': display_name,
        'title': title,
        'summary': summary,
        'body': body,
        'url': url,
        'published_at': (NOW - timedelta(minutes=15)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': lang,
        'translated': translated,
        'blogger': {'platform': channel, 'handle': handle, 'display_name': display_name, 'avatar': None},
    }
    if blocks is not None:
        item['blocks'] = blocks
    if translation is not None:
        item['translation'] = translation
    return item


@pytest.mark.parametrize('channel', ['telegram', 'x', 'wechat', 'blog'])
@pytest.mark.parametrize(('case_id', 'sample'), _SIMPLE_GATE_ALLOWED_SAMPLES)
def test_four_channels_native_chinese_posts_allow_commands_code_domains_via_lists_and_titles(
    tmp_path, channel, case_id, sample,
):
    from rebang.bloggers.common import summary_of

    title = '' if channel == 'x' else '端侧开发工具配置实践'
    body = f'今天整理了一份实用的工程笔记，记录常见命令与参考链接。\n{sample}\n实测可直接复用。'
    summary = summary_of(body)
    blocks = (
        [{'type': 'p', 'text': '今天整理了一份实用的工程笔记，记录常见命令与参考链接。'},
         {'type': 'p', 'text': sample},
         {'type': 'p', 'text': '实测可直接复用。'}]
        if channel in ('wechat', 'blog') else None
    )
    if channel == 'telegram':
        db = tmp_path / f'tg_{case_id}.db'
        _make_tg_db(db, [('zaihuapd', 500, (NOW - timedelta(minutes=10)).isoformat(), f'{title}\n{body}')])
        env = collect(NOW, db=db, cache=tmp_path / f'c_{case_id}', translator=None, inbox_loader=lambda _: [])
        [item] = [it for it in env['items'] if it['id'] == 'zaihuapd:500']
        assert item['lang'] == 'zh', (channel, case_id, item['lang'])
    else:
        item = _make_channel_post(channel, f'allow-{case_id}', title=title, summary=summary, body=body, blocks=blocks, lang='zh')

    assert requires_chinese_release(item) is False, (channel, case_id)
    pub = site_item(item)
    assert pub is not None, (channel, case_id)
    assert pub['translated'] is False


@pytest.mark.parametrize('channel', ['telegram', 'x', 'wechat', 'blog'])
def test_four_channels_b2_work_title_with_chinese_body_remains_public(tmp_path, channel):
    from rebang.bloggers.common import summary_of

    for idx, work_title in enumerate(('Attention Is All You Need', 'Claude Code 2.0', 'OpenAI, Anthropic, Google'), start=1):
        body = '这篇文章系统梳理了近期大模型推理引擎与工具链演进，附带常用安装命令：\nnpm install shadcn\nvia cnBeta.COM'
        summary = summary_of(body)
        if channel == 'telegram':
            db = tmp_path / f'tg_title_{idx}.db'
            _make_tg_db(db, [('zaihuapd', 600 + idx, (NOW - timedelta(minutes=idx)).isoformat(), f'{work_title}\n{body}')])
            env = collect(NOW, db=db, cache=tmp_path / f'ct_{idx}', translator=None, inbox_loader=lambda _: [])
            [item] = [it for it in env['items'] if it['id'] == f'zaihuapd:{600 + idx}']
            assert item['lang'] == 'zh', (work_title, item['lang'])
        else:
            title = '' if channel == 'x' else work_title
            full_body = f'{work_title}\n{body}' if channel == 'x' else body
            item = _make_channel_post(channel, f'title-{idx}', title=title, summary=summary_of(full_body), body=full_body, lang='zh')
        assert requires_chinese_release(item) is False, (channel, work_title)
        assert site_item(item) is not None, (channel, work_title)


@pytest.mark.parametrize('channel', ['telegram', 'x', 'wechat', 'blog'])
def test_four_channels_strict_translation_gate_preserves_commands_code_domains_via_lists_and_titles(tmp_path, channel):
    from rebang.bloggers.common import summary_of

    en_sentence = 'This new scheduler cuts tail latency in half while keeping deterministic offline builds.'
    zh_sentence = '这套新调度器将尾延迟减半，同时保持确定性的离线构建。'
    preserved_block = '\n'.join([
        'npm install shadcn',
        'pip install -U vllm',
        'docker compose up -d',
        'git clone https://github.com/openai/codex.git',
        'brew install ffmpeg',
        'curl -fsSL https://astral.sh/uv/install.sh | sh',
        '使用 `git status` 检查工作区路径 src/components/Button.tsx',
        '```bash\ndocker compose up -d\n```',
        'bloomberg.com',
        'via cnBeta.COM',
        '@openai #AI',
        'OpenAI, Anthropic, Google',
        'Attention Is All You Need',
        'Claude Code 2.0',
    ])
    src_body = f'中文导语说明今日工程更新。\n{en_sentence}\n{preserved_block}'
    zh_body = f'中文导语说明今日工程更新。\n{zh_sentence}\n{preserved_block}'
    title_src = '' if channel == 'x' else 'Claude Code 2.0'
    src_summary = summary_of(src_body)
    zh_summary = summary_of(zh_body)

    if channel == 'telegram':
        db = tmp_path / 'tg_strict.db'
        raw_text = f'{title_src}\n{src_body}'
        _make_tg_db(db, [('zaihuapd', 701, (NOW - timedelta(minutes=10)).isoformat(), raw_text)])
        # 未译先拦
        raw_env = collect(NOW, db=db, cache=tmp_path / 'c1', translator=None, inbox_loader=lambda _: [])
        [raw_item] = [it for it in raw_env['items'] if it['id'] == 'zaihuapd:701']
        assert raw_item['lang'] == 'mul'
        assert requires_chinese_release(raw_item) is True
        assert site_item(raw_item) is None

        # 译文只译英文句子，原样保留命令/代码/域名/via/专名名单/作品名 -> 必须一次通过 ingest + site_item 严格闸门
        tr_cache = Cache(tmp_path / 'fc.json')
        tr_cache.put(raw_item['summary'], 'en', zh_summary, 'test-mt')
        tr_cache.put(raw_item['body'], 'en', f'{title_src}\n{zh_body}', 'test-mt')
        tr = Translator(engine='cache', cache=tr_cache)
        env = collect(NOW, db=db, cache=tmp_path / 'c2',
                      translator=(tr.translate_detailed, 'cache', tr.save), inbox_loader=lambda _: [])
        [item] = [it for it in env['items'] if it['id'] == 'zaihuapd:701']
        assert item['translated'] is True
    else:
        src_blocks = (
            [{'type': 'p', 'text': '中文导语说明今日工程更新。'},
             {'type': 'p', 'text': en_sentence},
             {'type': 'p', 'text': preserved_block}]
            if channel in ('wechat', 'blog') else None
        )
        untranslated = _make_channel_post(
            channel, 'strict-1', title=title_src, summary=src_summary, body=src_body, blocks=src_blocks, lang='mul',
        )
        assert requires_chinese_release(untranslated) is True
        assert site_item(untranslated) is None

        item = _make_channel_post(
            channel, 'strict-1', title=title_src, summary=src_summary, body=src_body, blocks=src_blocks, lang='mul',
            translated=True,
            translation={
                'title': title_src if title_src else '',
                'summary': zh_summary,
                'body': zh_body,
                'engine': 'test-mt',
                'label': '机器翻译',
            },
        )

    pub = site_item(item)
    assert pub is not None, channel
    dumped = json.dumps(pub, ensure_ascii=False)
    assert 'cuts tail latency in half' not in dumped
    assert zh_sentence in dumped
    for kept in ('npm install shadcn', 'pip install -U vllm', 'docker compose up -d',
                 'bloomberg.com', 'via cnBeta.COM', 'OpenAI, Anthropic, Google', 'Attention Is All You Need'):
        assert kept in dumped, (channel, kept)


@pytest.mark.parametrize('channel', ['telegram', 'x', 'wechat', 'blog', 'youtube'])
@pytest.mark.parametrize('lang_hint', ['en', 'zh', 'mul'])
def test_all_channels_pure_english_and_untranslated_sentences_stay_blocked(channel, lang_hint):
    from rebang.bloggers.common import summary_of

    # 1. 纯英文帖（无论原始 lang 标为 en/zh/mul）必须 100% 严拦
    en_title = '' if channel == 'x' else 'OpenAI Releases Fast Local Coding Engine'
    en_body = 'This local inference engine cuts memory usage in half while keeping full compatibility with existing workflows.'
    pure_en = _make_channel_post(
        channel, f'en-{lang_hint}', title=en_title, summary=summary_of(en_body), body=en_body, lang=lang_hint,
    )
    assert requires_chinese_release(pure_en) is True, (channel, lang_hint)
    assert site_item(pure_en) is None, (channel, lang_hint)

    # 2. 中文帖夹带未译英文长句（即使误标 zh）必须 100% 严拦
    mixed_title = '' if channel == 'x' else '端侧推理架构演进观察'
    mixed_body = f'这是一段中文背景介绍，说明本地部署架构的优化方向。\n{en_body}'
    mixed_blocks = (
        [{'type': 'p', 'text': '这是一段中文背景介绍，说明本地部署架构的优化方向。'},
         {'type': 'p', 'text': en_body}]
        if channel in ('wechat', 'blog') else None
    )
    mixed = _make_channel_post(
        channel, f'mixed-{lang_hint}', title=mixed_title, summary=summary_of(mixed_body),
        body=mixed_body, blocks=mixed_blocks, lang=lang_hint,
    )
    assert requires_chinese_release(mixed) is True, (channel, lang_hint)
    assert site_item(mixed) is None, (channel, lang_hint)



