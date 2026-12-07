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
from rebang.chinese_news import public_bio, requires_chinese_release, site_item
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

    # 公开 JSON 零未译英文外露
    public_blob = '\n'.join(p.read_text(encoding='utf-8') for p in (out / 'data').rglob('*.json'))
    for leaked in (
        'Open Source Local AI Stack',
        'Apple Silicon',
        'SQLite WAL mode scales cleanly',
        'Building small language models',
        'Detailed untranslated English blog paragraph',
        'New Physics Simulator Runs Ten Times Faster',
        'Independent software engineering notes',
    ):
        assert leaked not in public_blob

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
        page.wait_for_selector('#platChips .bl-chip[data-plat="telegram"]')

        # 1. 顶部筛选胶囊与下拉菜单均有「电报」+ telegram.svg，且纯中文无英文（04-chinese-labels）
        tg_chip = page.locator('#platChips .bl-chip[data-plat="telegram"]')
        self.assertEqual(tg_chip.inner_text().strip(), '电报')
        self.assertEqual(tg_chip.locator('img.plat-ico').get_attribute('src'), 'icons/telegram.svg')

        labels = page.evaluate("() => Array.from(document.querySelectorAll('#platChips .bl-chip, #blRows .bl-platform'), n => n.textContent.trim())")
        self.assertIn('电报', labels)
        self.assertTrue(all(not re.search(r'[A-Za-z]', label) for label in labels), labels)

        page.locator('#chBtn').click()
        drop_tg = page.locator('#dropList button[data-drop-plat="telegram"]')
        self.assertEqual(drop_tg.locator('.dn').inner_text().strip(), '电报')
        self.assertEqual(drop_tg.locator('img.plat-ico').get_attribute('src'), 'icons/telegram.svg')
        drop_tg.click()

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

        # 4. 详情页完整保留表情回应、浏览数、引用卡、公开评论楼与「返回电报」
        ordinary.locator('.b-title a').click()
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
        page.wait_for_selector('#articleView.on .tg-detail .q-card')
        self.assertIn('被引用的中文原帖正文内容', page.locator('#articleBody .q-card').inner_text())
