"""item:863 组合 A+C 收官 PR-863-FE2 真实浏览器验收测试（全合成脱敏样本，无外网请求）。

覆盖 390×844 / 844×390 / 1440×900 深浅双模：
1) 44px 下划线三节奏顶栏「快刷 · 精读 · 看片」（彻底废除 .bl-chip 药丸）+ 防抖滚隐/回现 + 筛选抽屉；
2) 三节奏分流与独立已读：快刷「上次看到这里 · HH:MM」蓝线锚点 / 精读队列条 + >800 字长动态分流 / 看片双列·横屏四列·桌面宽网格 + 内嵌播放器 + 观看进度红条 + 诚实降级格；
3) 降噪聚合：电报按小时聚合卡（默认前 3 条 + 展开全量）、同作者连发 >=3 条 32px 折叠条、推特无上下文 @ 回复默认收起（抽屉/个人页可看）；
4) 左栏博主总角标仅计精读未读且 >99 封顶 99+。
"""

from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from rebang.site import builder as site


TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 20, 11, 30, tzinfo=TZ)


def _svg_image(width: int, height: int, bg: str, fg: str, label: str) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
        f'<rect width="{width}" height="{height}" fill="{bg}"/>'
        f'<text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" '
        f'font-family="sans-serif" font-size="18" fill="{fg}">{label}</text>'
        f'</svg>'
    ).encode('utf-8')


def _build_fe2_fixture_site(root: Path, *, extra_wechat_count: int = 0) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)

    news_items = [
        {
            'id': f'dw-world:n{i}',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'dw-world',
            'source_name': 'DW World',
            'title': f'合成国际新闻 #{i + 1}',
            'summary': f'合成新闻摘要 #{i + 1}。',
            'body': f'合成新闻正文内容 #{i + 1}。' * 15,
            'url': f'https://example.test/news/{i}',
            'published_at': (NOW - timedelta(minutes=15 * (i + 1))).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        }
        for i in range(4)
    ]

    blogger_items: list[dict] = []

    # 1) 4 条同一北京小时（10:00–10:59）电报快讯 → 聚合成一张可展开电报快讯卡
    tg_base = datetime(2026, 12, 20, 10, 52, tzinfo=TZ)
    for i in range(4):
        tg_handle = ['tnews365', 'zaihuapd'][i % 2]
        tg_name = ['竹新社', '在花科技圈'][i % 2]
        blogger_items.append({
            'id': f'{tg_handle}:h{i}',
            'kind': 'post',
            'channel': None,
            'source_id': tg_handle,
            'source_name': tg_name,
            'title': f'电报快讯条目 {i + 1}：合成市场与技术速报',
            'summary': f'电报快讯详情摘要 {i + 1}。',
            'body': f'电报快讯完整正文内容 {i + 1}。' * 12,
            'url': f'https://t.me/{tg_handle}/{100 + i}',
            'published_at': (tg_base - timedelta(minutes=i * 6)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'telegram',
                'handle': tg_handle,
                'display_name': tg_name,
                'media': [],
            },
            'tg': {'views': 5200 + i * 100, 'views_label': '5.2K', 'comments_total': 2, 'reactions': []},
        })

    # 2) 推特无上下文 @ 回复（默认在快刷收起）+ 推特正常短帖 + 带上下文回复
    blogger_items.append({
        'id': 'x-dotey:at-bare',
        'kind': 'post',
        'channel': None,
        'source_id': 'x-dotey',
        'source_name': '宝玉',
        'title': '',
        'summary': '@alice 这波更新确实太快了',
        'body': '@alice 这波更新确实太快了',
        'url': 'https://x.com/dotey/status/9001',
        'published_at': datetime(2026, 12, 20, 10, 28, tzinfo=TZ).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {'platform': 'x', 'handle': 'dotey', 'display_name': '宝玉', 'media': [], 'metrics': {'reply': 0, 'repost': 0, 'like': 2}},
    })
    blogger_items.append({
        'id': 'x-dotey:normal-1',
        'kind': 'post',
        'channel': None,
        'source_id': 'x-dotey',
        'source_name': '宝玉',
        'title': '',
        'summary': '今天试用新版三节奏分流，快刷终于清爽了。',
        'body': '今天试用新版三节奏分流，快刷终于清爽了。',
        'url': 'https://x.com/dotey/status/9002',
        'published_at': datetime(2026, 12, 20, 10, 26, tzinfo=TZ).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {'platform': 'x', 'handle': 'dotey', 'display_name': '宝玉', 'media': [], 'metrics': {'reply': 5, 'repost': 3, 'like': 48}},
    })

    # 3) 同作者连续 3 条微博短动态 → 折叠成 32px 折叠条「肥威 等 3 条动态 ›」
    for i in range(3):
        blogger_items.append({
            'id': f'weibo-feiwei:s{i}',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-feiwei',
            'source_name': '肥威',
            'title': '',
            'summary': f'发布会现场速记第 {i + 1} 条：屏幕亮度与电池实测表现不错。',
            'body': f'发布会现场速记第 {i + 1} 条：屏幕亮度与电池实测表现不错。',
            'url': f'https://weibo.com/feiwei/{300 + i}',
            'published_at': datetime(2026, 12, 20, 10, 22 - i, tzinfo=TZ).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'weibo', 'handle': 'feiwei', 'display_name': '肥威', 'media': [], 'metrics': {'reply': 8, 'repost': 2, 'like': 55}},
        })

    # 4) 额外 8 条即刻/推特交替短动态用于制造充足滚动高度（测试 hide-on-scroll 与锚点落盘，不触发同作者连发折叠）
    scroll_authors = [
        ('jike', 'shaonan', '少楠'),
        ('x', 'op7418', '归藏'),
        ('x', 'karpathy', 'Andrej Karpathy'),
        ('x', 'simonw', 'Simon Willison'),
    ]
    for i in range(8):
        plat_id, handle, dname = scroll_authors[i % len(scroll_authors)]
        blogger_items.append({
            'id': f'{plat_id}-{handle}:scroll-{i}',
            'kind': 'post',
            'channel': None,
            'source_id': f'{plat_id}-{handle}',
            'source_name': dname,
            'title': '',
            'summary': f'快刷短动态第 {i + 1} 条：把长文、短帖与视频分开后，每天刷资讯的心理负担小了很多。',
            'body': f'快刷短动态第 {i + 1} 条：把长文、短帖与视频分开后，每天刷资讯的心理负担小了很多。',
            'url': f'https://example.test/{plat_id}/{handle}/{500 + i}',
            'published_at': datetime(2026, 12, 20, 9, 55 - i * 3, tzinfo=TZ).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': plat_id, 'handle': handle, 'display_name': dname, 'media': [], 'metrics': {'reply': 1, 'repost': 0, 'like': 12}},
        })

    # 5) 精读分流样本：公众号长文 + 独立博客长文 + >800 字长微博
    blogger_items.append({
        'id': 'wechat-mactalk:r1',
        'kind': 'post',
        'channel': None,
        'source_id': 'wechat-mactalk',
        'source_name': 'MacTalk',
        'title': '工程团队如何控制长期演进中的认知负债',
        'summary': '以小步可验证的架构演进取代大爆炸重写。',
        'body': '这是一篇关于软件架构演进与工程可读性的深度长文。' * 45,
        'blocks': [{'type': 'p', 'text': '这是一篇关于软件架构演进与工程可读性的深度长文。' * 15}],
        'image': {'url': 'https://img.test/wx-r1.svg', 'width': 240, 'height': 240},
        'url': 'https://mp.weixin.qq.com/s/fe2_r1',
        'published_at': datetime(2026, 12, 20, 9, 10, tzinfo=TZ).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {'platform': 'wechat', 'handle': 'mactalk', 'display_name': 'MacTalk', 'media': []},
    })
    blogger_items.append({
        'id': 'blog-ruanyf:r2',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-ruanyf',
        'source_name': '科技爱好者周刊',
        'title': '第 330 期：本地优先阅读器的信息密度实验',
        'summary': '探讨静态站如何做到接近原生 App 的阅读顺滑度。',
        'body': '独立博客长文正文内容段落。' * 40,
        'blocks': [{'type': 'p', 'text': '独立博客长文正文内容段落。' * 12}],
        'url': 'https://example.test/blog/330',
        'published_at': datetime(2026, 12, 20, 9, 5, tzinfo=TZ).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {'platform': 'blog', 'handle': 'ruanyf', 'display_name': '科技爱好者周刊', 'media': []},
    })
    blogger_items.append({
        'id': 'weibo-long:r3',
        'kind': 'post',
        'channel': None,
        'source_id': 'weibo-long',
        'source_name': '高飞',
        'title': '超过八百字的微博长评自动归入精读队列',
        'summary': '这是一段超过八百字的长微博深度复盘，不应淹没在短快刷流里。',
        'body': '这是一段超过八百字的长微博深度复盘分析内容。' * 50,
        'url': 'https://weibo.com/gaofei/long1',
        'published_at': datetime(2026, 12, 20, 9, 0, tzinfo=TZ).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {'platform': 'weibo', 'handle': 'gaofei', 'display_name': '高飞', 'media': [], 'metrics': {'reply': 15, 'repost': 6, 'like': 120}},
    })

    for idx in range(extra_wechat_count):
        blogger_items.append({
            'id': f'wechat-bulk:b{idx:03d}',
            'kind': 'post',
            'channel': None,
            'source_id': 'wechat-bulk',
            'source_name': '批量长文号',
            'title': f'精读队列封顶测试长文 #{idx + 1}',
            'summary': '验证左栏博主未读角标仅计精读且超过 99 时封顶显示 99+。',
            'body': '精读长文内容。' * 30,
            'url': f'https://mp.weixin.qq.com/s/bulk_{idx}',
            'published_at': (datetime(2026, 12, 19, 20, 0, tzinfo=TZ) - timedelta(minutes=idx)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'wechat', 'handle': 'bulk_wx', 'display_name': '批量长文号', 'media': []},
        })

    # 6) 看片（油管）5 条视频：含正常缩略图 + 1 条外链缩略图 404 诚实降级格
    for i in range(5):
        broken = (i == 4)
        vid = f'dQw4w9WgX{i}Q'
        blogger_items.append({
            'id': f'yt-karpathy:v{i}',
            'kind': 'post',
            'channel': None,
            'source_id': 'yt-karpathy',
            'source_name': 'Andrej Karpathy',
            'title': f'深度解析大模型原理第 {i + 1} 讲' + ('（缩略图降级测试）' if broken else ''),
            'summary': f'视频讲解第 {i + 1} 讲简介。',
            'body': f'视频讲解第 {i + 1} 讲完整文字介绍。',
            'url': f'https://www.youtube.com/watch?v={vid}',
            'published_at': datetime(2026, 12, 20, 8, 50 - i * 5, tzinfo=TZ).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'youtube',
                'handle': 'karpathy',
                'display_name': 'Andrej Karpathy',
                'media': [{
                    'type': 'youtube',
                    'url': f'https://www.youtube.com/watch?v={vid}',
                    'preview_url': 'https://broken.test/yt-fail.jpg' if broken else f'https://img.test/yt-{i}.svg',
                    'duration_ms': 1122000 if i == 0 else (305000 + i * 60000),
                }],
            },
        })

    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(), 'items': news_items,
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': blogger_items,
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'hotsearch.json').write_text(json.dumps({
        'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(),
        'providers': [{'id': 'baidu', 'name': '百度热搜', 'status': 'ok', 'fetched_at': NOW.isoformat(), 'items': []}],
    }, ensure_ascii=False), encoding='utf-8')

    out = root / 'site'
    with mock.patch.object(site, '_run_archive', lambda items, out_dir, report: None):
        site.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class News863Fe2RhythmTabsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = _build_fe2_fixture_site(Path(cls.tmp.name) / 'std', extra_wechat_count=0)
        cls.out_bulk = _build_fe2_fixture_site(Path(cls.tmp.name) / 'bulk', extra_wechat_count=105)
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open(self, width: int, height: int, *, color_scheme: str = 'light', touch: bool = False, out_dir: Path | None = None):
        site_root = out_dir or self.out
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=color_scheme,
            is_mobile=touch,
            has_touch=touch,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.clock.set_fixed_time(NOW)
        errors: list[str] = []
        page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
        page.on('console', lambda m: errors.append(f'console.{m.type}: {m.text}') if m.type == 'error' and 'broken.test' not in m.text and '404 (Not Found)' not in m.text else None)

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'broken.test':
                return route.fulfill(status=404, body=b'not found')
            if url.netloc == 'www.youtube-nocookie.com':
                return route.fulfill(status=200, body=b'<html><body>ok</body></html>', content_type='text/html')
            if url.netloc == 'img.test':
                label = Path(url.path).stem.upper()
                w, h = (480, 270) if 'yt' in label.lower() else (240, 240)
                return route.fulfill(status=200, body=_svg_image(w, h, '#E8EEF5', '#2563EB', label), content_type='image/svg+xml')
            rel = unquote(url.path.lstrip('/')) or 'index.html'
            target = (site_root / rel).resolve()
            if not target.is_file() or not str(target).startswith(str(site_root.resolve())):
                return route.fulfill(status=404, body=b'not found')
            ctype, _ = mimetypes.guess_type(str(target))
            return route.fulfill(status=200, body=target.read_bytes(), content_type=ctype or 'application/octet-stream')

        page.route('**/*', serve)
        page.goto('https://rebang.test/', wait_until='domcontentloaded')
        page.locator('#app:not([aria-busy])').wait_for(timeout=10000)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.wait_for(timeout=10000)
        return page, errors

    def _assert_no_rect_overlap(self, a: dict, b: dict, label: str):
        overlap_x = min(a['x'] + a['width'], b['x'] + b['width']) - max(a['x'], b['x'])
        overlap_y = min(a['y'] + a['height'], b['y'] + b['height']) - max(a['y'], b['y'])
        self.assertFalse(
            overlap_x > 0 and overlap_y > 0,
            f'{label} 发生重叠: a={a} vs b={b} (overlap={overlap_x:.1f}x{overlap_y:.1f})',
        )

    def _assert_broken_video_tile_geometry(self, page, grid, viewport_label: str):
        ok_cell = grid.locator('article[data-id="yt-karpathy:v0"] .cell.is-vid')
        broken_vid = grid.locator('article[data-id="yt-karpathy:v4"]')
        broken_vid.scroll_into_view_if_needed()
        broken_vid.locator('.cell.is-broken .media-fallback').wait_for(state='visible', timeout=5000)
        ok_box = ok_cell.bounding_box()
        brk_box = broken_vid.locator('.cell.is-broken').bounding_box()
        self.assertIsNotNone(ok_box)
        self.assertIsNotNone(brk_box)
        self.assertAlmostEqual(
            brk_box['width'], ok_box['width'], delta=2.0,
            msg=f'{viewport_label} 破图视频格缩水: broken={brk_box} vs normal={ok_box}',
        )
        self.assertAlmostEqual(
            brk_box['height'], ok_box['height'], delta=2.0,
            msg=f'{viewport_label} 破图视频格高度不齐: broken={brk_box} vs normal={ok_box}',
        )
        self.assertAlmostEqual(brk_box['width'] / brk_box['height'], 16 / 9, delta=0.12)
        dur_box = broken_vid.locator('.vid-dur').bounding_box()
        open_box = broken_vid.locator('.media-open').bounding_box()
        retry_box = broken_vid.locator('.media-retry').bounding_box()
        self.assertIsNotNone(dur_box)
        self.assertIsNotNone(open_box)
        self.assertIsNotNone(retry_box)
        self._assert_no_rect_overlap(open_box, dur_box, f'{viewport_label} .media-open 与 .vid-dur')
        self._assert_no_rect_overlap(retry_box, dur_box, f'{viewport_label} .media-retry 与 .vid-dur')
        self.assertLessEqual(open_box['y'] + open_box['height'], brk_box['y'] + brk_box['height'] + 1)

    def test_1_mobile_390x844_light_dark_rhythm_tabs_denoise_hide_on_scroll_and_anchors(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page, errors = self._open(390, 844, color_scheme=scheme, touch=True)
                page.locator('.tabbar button[data-view="blogger"]').click()
                page.locator('#blTopBar').wait_for(state='visible')
                page.locator('#blRows .bl-streak').wait_for(state='visible')

                # 1) 44px 下划线三节奏顶栏 + 废除 .bl-chip 药丸 + 手机隐藏双顶栏
                self.assertEqual(page.locator('.bl-chip').count(), 0)
                self.assertFalse(page.locator('#top').is_visible())
                self.assertAlmostEqual(page.locator('#blTopBar').bounding_box()['height'], 44, delta=2)
                tabs = page.locator('#blRhythmTabs .bl-rtab').all_inner_texts()
                self.assertEqual(tabs, ['快刷', '精读', '看片'])
                self.assertEqual(page.locator('#blRhythmTabs .bl-rtab.active').inner_text().strip(), '快刷')

                # 2) item:953 降噪 ① 电报快讯默认不混入「全部」流，切到「博主 → 电报」正常原位展示
                self.assertEqual(page.locator('#blRows .brow-digest').count(), 0)
                self.assertEqual(page.locator('#blRows article[data-ch="telegram"]').count(), 0)
                page.locator('#btnBlFilter').click()
                page.locator('#actSheet.on [data-filter-plat="telegram"]').click()
                page.locator('#blRows article[data-ch="telegram"]').first.wait_for(state='visible')
                self.assertGreaterEqual(page.locator('#blRows article[data-ch="telegram"]').count(), 4)
                page.locator('#blActiveFilter[data-bl-clear-plat]').click()
                page.locator('#blRows .bl-streak').wait_for(state='visible')

                # 3) 降噪 ② 同作者连续 >=3 条动态露最新第 1 条 + 32px 折叠条收起其余 N-1 条，点击展开
                streak = page.locator('#blRows .bl-streak').first
                streak_bar = streak.locator('.bl-streak-bar')
                self.assertTrue(streak.locator('> .tweet.brow').first.is_visible())
                self.assertAlmostEqual(streak_bar.bounding_box()['height'], 32, delta=2)
                self.assertIn('展开 肥威 其余 2 条动态', streak_bar.inner_text())
                self.assertTrue(streak.locator('[data-streak-items]').is_hidden())
                streak_bar.click()
                self.assertTrue(streak.locator('[data-streak-items]').is_visible())
                self.assertEqual(streak.locator('[data-streak-items] .tweet.brow').count(), 2)
                self.assertEqual(streak.locator('.tweet.brow').count(), 3)

                # 4) 降噪 ③ 推特无上下文 @ 回复在快刷默认收起，抽屉开启后可见
                self.assertEqual(page.locator('#blRows article[data-id="x-dotey:at-bare"]').count(), 0)
                self.assertEqual(page.locator('#blRows article[data-id="x-dotey:normal-1"]').count(), 1)
                page.locator('#btnBlFilter').click()
                page.locator('#actSheet.on [data-filter-plat]').first.wait_for(state='visible')
                plat_order = page.evaluate("() => Array.from(document.querySelectorAll('#actSheet [data-filter-plat]'), e => e.dataset.filterPlat)")
                self.assertEqual(plat_order, ['all', 'x', 'telegram', 'weibo', 'jike', 'wechat', 'youtube', 'blog'])
                page.locator('#actSheet [data-filter-at-replies]').click()
                page.locator('#actSheet [data-act="x"]').click()
                page.wait_for_selector('#actSheet.on', state='detached')
                self.assertEqual(page.locator('#blRows article[data-id="x-dotey:at-bare"]').count(), 1)
                # 关闭开关恢复默认收起，但进个人页仍可见
                page.locator('#btnBlFilter').click()
                page.locator('#actSheet [data-filter-at-replies]').click()
                page.locator('#actSheet [data-act="x"]').click()
                page.wait_for_selector('#actSheet.on', state='detached')
                self.assertEqual(page.locator('#blRows article[data-id="x-dotey:at-bare"]').count(), 0)
                page.locator('#blRows article[data-id="x-dotey:normal-1"] .bl-name').click()
                page.locator('#blProfile:not([hidden])').wait_for(state='visible')
                page.locator('#blRows article[data-id="x-dotey:at-bare"]').wait_for(state='visible')
                self.assertEqual(page.locator('#blRows article[data-id="x-dotey:at-bare"]').count(), 1)
                page.locator('[data-bl-back]').click()
                page.locator('#blProfile').wait_for(state='hidden')

                # 5) 顶栏滚动自动收起、回滑出现 + 自动记录「上次看到这里 · HH:MM」蓝线锚点
                page.evaluate('''() => {
                  const sub = document.querySelector('#blSub');
                  sub.scrollTop = 320;
                  sub.dispatchEvent(new Event('scroll'));
                  sub.scrollTop = 540;
                  sub.dispatchEvent(new Event('scroll'));
                }''')
                page.wait_for_function("() => document.querySelector('#blTopBar').classList.contains('is-bar-hidden')")
                page.wait_for_function("() => Boolean(localStorage.getItem('sg_bl_quick_anchor_v1'))")
                page.evaluate('''() => {
                  const sub = document.querySelector('#blSub');
                  sub.scrollTop = 460;
                  sub.dispatchEvent(new Event('scroll'));
                  sub.scrollTop = 380;
                  sub.dispatchEvent(new Event('scroll'));
                }''')
                page.wait_for_function("() => !document.querySelector('#blTopBar').classList.contains('is-bar-hidden')")
                # 切精读再回快刷（恢复 scrollTop>0），应渲染蓝线锚点且 #blTopBar 保持 100% 可见（绝不误触 is-bar-hidden）
                page.locator('#blRhythmTabs [data-rhythm="read"]').click()
                page.locator('#blQueueBar').wait_for(state='visible')
                page.locator('#blRhythmTabs [data-rhythm="quick"]').click()
                anchor = page.locator('#blRows .bl-anchor-line')
                anchor.wait_for(state='visible')
                self.assertRegex((anchor.text_content() or '').strip(), r'^上次看到这里 · \d{2}:\d{2}$')
                # 等两帧让浏览器异步 scroll 事件派发完毕，确认切回快刷瞬间 #blTopBar 未被误隐藏（barTop >= 0）
                page.evaluate('() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))')
                self.assertFalse(
                    page.locator('#blTopBar').evaluate('el => el.classList.contains("is-bar-hidden")'),
                    '精读切回快刷恢复 scrollTop 不得误触发顶栏隐藏',
                )
                bar_box = page.locator('#blTopBar').bounding_box()
                self.assertGreaterEqual(bar_box['y'], -0.5, f'精读切回快刷后 #blTopBar 被隐藏: {bar_box}')
                # 用户随后主动下滚仍正常收起顶栏，回滑再出现
                page.evaluate('''() => {
                  const sub = document.querySelector('#blSub');
                  sub.scrollTop = sub.scrollTop + 140;
                  sub.dispatchEvent(new Event('scroll'));
                }''')
                page.wait_for_function("() => document.querySelector('#blTopBar').classList.contains('is-bar-hidden')")
                page.evaluate('''() => {
                  const sub = document.querySelector('#blSub');
                  sub.scrollTop = Math.max(0, sub.scrollTop - 80);
                  sub.dispatchEvent(new Event('scroll'));
                }''')
                page.wait_for_function("() => !document.querySelector('#blTopBar').classList.contains('is-bar-hidden')")

                # 6) 精读 Tab：已加载的精读进度条 + 公众号/博客/>800字长微博分流进精读 + 书页阅读器更新已读进度
                page.locator('#blRhythmTabs [data-rhythm="read"]').click()
                qbar = page.locator('#blQueueBar')
                qbar.wait_for(state='visible')
                self.assertRegex(qbar.inner_text(), r'已加载的精读 3 篇 · 约 \d+ 分钟')
                self.assertEqual(page.locator('#blRows article[data-id="wechat-mactalk:r1"]').count(), 1)
                self.assertEqual(page.locator('#blRows article[data-id="blog-ruanyf:r2"]').count(), 1)
                self.assertEqual(page.locator('#blRows article[data-id="weibo-long:r3"]').count(), 1)
                page.locator('#blRows article[data-id="wechat-mactalk:r1"] .b-title a').click()
                page.locator('#articleView.on').wait_for()
                page.locator('#btnBack').click()
                page.wait_for_function("!document.querySelector('#articleView').classList.contains('on')")
                self.assertIn('已读 1 / 3', page.locator('#blQueueBar').inner_text())

                # 7) 看片 Tab：手机双列 16:9 网格 + duration_ms + 破图诚实降级格 + 内嵌播放器 + 红色观看进度条
                page.locator('#blRhythmTabs [data-rhythm="video"]').click()
                grid = page.locator('#blRows.bl-video-grid')
                grid.wait_for(state='visible')
                cols = grid.evaluate('el => getComputedStyle(el).gridTemplateColumns.split(" ").filter(Boolean).length')
                self.assertEqual(cols, 2, '手机看片必须为双列网格')
                first_vid = grid.locator('article[data-id="yt-karpathy:v0"]')
                self.assertEqual(first_vid.locator('.vid-dur').inner_text().strip(), '18:42')
                self._assert_broken_video_tile_geometry(page, grid, f'390x844-{scheme}')
                first_vid.scroll_into_view_if_needed()
                first_vid.locator('.b-title a').click()
                page.locator('#articleView.on [data-vid-embed="youtube"] iframe').wait_for(state='visible')
                iframe_src = page.locator('#articleView.on [data-vid-embed="youtube"] iframe').get_attribute('src')
                self.assertIn('youtube-nocookie.com/embed/dQw4w9WgX0Q', iframe_src)
                page.locator('#btnBack').click()
                page.wait_for_function("!document.querySelector('#articleView').classList.contains('on')")
                self.assertEqual(first_vid.locator('.bl-vid-prog').count(), 0, '跨域 YouTube iframe 打开后绝不画虚假进度红条')
                self.assertEqual(first_vid.get_attribute('data-watch-state'), 'opened', '跨域 YouTube iframe 仅标记打开过')
                self.assertEqual(first_vid.locator('[data-watch-opened]').inner_text().strip(), '打开过')

                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 390)
                self.assertEqual(errors, [])

    def test_2_landscape_844x390_light_dark_36px_topbar_and_4col_video_grid(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page, errors = self._open(844, 390, color_scheme=scheme, touch=True)
                page.locator('#btnExpandNav').click()
                page.locator('.desk-nav [data-desk-view="blogger"]').click()
                page.locator('#blTopBar').wait_for(state='visible')
                self.assertFalse(page.locator('#top').is_visible())
                self.assertLessEqual(page.locator('#blTopBar').bounding_box()['height'], 38)
                self.assertFalse(page.locator('#miniRail').is_visible())

                # 横屏看片：4 列 16:9 网格；点击视频打开右侧内嵌播放面板
                page.locator('#blRhythmTabs [data-rhythm="video"]').click()
                grid = page.locator('#blRows.bl-video-grid')
                grid.wait_for(state='visible')
                cols = grid.evaluate('el => getComputedStyle(el).gridTemplateColumns.split(" ").filter(Boolean).length')
                self.assertEqual(cols, 4, '横屏手机看片必须为 4 列网格')
                self._assert_broken_video_tile_geometry(page, grid, f'844x390-{scheme}')
                grid.locator('article[data-id="yt-karpathy:v0"]').scroll_into_view_if_needed()
                grid.locator('article[data-id="yt-karpathy:v0"] .b-title a').click()
                page.locator('#articleView.on [data-vid-embed="youtube"] iframe').wait_for(state='visible')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 844)
                self.assertEqual(errors, [])

    def test_3_desktop_1440x900_light_dark_read_only_badge_99plus_and_wide_video_grid(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                # 1) 标准样本：左栏「博主」总角标仅计精读未读（3 篇），不把快刷条数算进去
                page, errors = self._open(1440, 900, color_scheme=scheme, touch=False)
                page.locator('.desk-nav [data-desk-view="blogger"]').click()
                page.locator('#blTopBar').wait_for(state='visible')
                page.wait_for_function("() => document.querySelector('#navBloggerUnread').textContent.trim() === '3'")
                self.assertEqual(page.locator('#navBloggerUnread').inner_text().strip(), '3')

                # 2) 看片桌面宽网格：未开视频时占满中+右宽网格（>=4 列），点击视频右侧滑出内嵌播放器
                page.locator('#blRhythmTabs [data-rhythm="video"]').click()
                grid = page.locator('#blRows.bl-video-grid')
                grid.wait_for(state='visible')
                wide_cols = grid.evaluate('el => getComputedStyle(el).gridTemplateColumns.split(" ").filter(Boolean).length')
                self.assertGreaterEqual(wide_cols, 4, f'桌面看片宽网格应 >=4 列，实测 {wide_cols}')
                self._assert_broken_video_tile_geometry(page, grid, f'1440x900-{scheme}')
                grid.locator('article[data-id="yt-karpathy:v0"]').scroll_into_view_if_needed()
                grid.locator('article[data-id="yt-karpathy:v0"] .b-title a').click()
                page.locator('#articleView.on [data-vid-embed="youtube"] iframe').wait_for(state='visible')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 1440)
                self.assertEqual(errors, [])

                # 3) 超 99 条精读样本：左栏「博主」角标封顶显示 99+
                page_bulk, errors_bulk = self._open(1440, 900, color_scheme=scheme, touch=False, out_dir=self.out_bulk)
                page_bulk.locator('.desk-nav [data-desk-view="blogger"]').click()
                page_bulk.locator('#blTopBar').wait_for(state='visible')
                page_bulk.wait_for_function("() => document.querySelector('#navBloggerUnread').textContent.trim() === '99+'")
                self.assertEqual(page_bulk.locator('#navBloggerUnread').inner_text().strip(), '99+')
                self.assertLessEqual(page_bulk.evaluate('document.documentElement.scrollWidth'), 1440)
                self.assertEqual(errors_bulk, [])


if __name__ == '__main__':
    unittest.main()
