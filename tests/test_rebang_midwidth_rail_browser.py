"""item:823 红队浏览器回归测试：中宽屏 56px 极窄图标导轨、横滑条恢复、跨流切换清旧详情与防误杀、底部留白与安全区。"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from rebang.site import builder as site

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 18, 10, 0, tzinfo=BJT)

CHANNELS = [
    ('current', '时事', 'dw-world', 'DW World'),
    ('finance', '财经', 'wsj-cn', '财经观察'),
    ('tech-ai', '科技与 AI', 'google-blog', 'Google 工程'),
    ('digital', '数码', 'apple-newsroom', 'Apple 新闻稿'),
    ('tools', '工具与项目', 'selfhst', '开源周刊'),
]

PLATFORMS = [
    ('x', '推特', [
        ('karpathy', 'Andrej Karpathy'),
        ('simonw', 'Simon Willison'),
    ]),
    ('telegram', '电报', [('tnews365', '竹新社电报')]),
    ('weibo', '微博', [('1560906700', '阑夕')]),
    ('jike', '即刻', [('jike-demo', '产品沉思录')]),
    ('wechat', '公众号', [('wx-demo', '拾光技术观察')]),
    ('youtube', '油管', [('yt-demo', '3Blue1Brown')]),
    ('blog', '博客', [('blog-demo', '独立博客观察')]),
]


def _svg_image(w: int, h: int, bg: str, accent: str, label: str) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<rect width="{w}" height="{h}" fill="{bg}"/>'
        f'<text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" '
        f'fill="{accent}" font-family="sans-serif" font-size="16" font-weight="700">{label}</text>'
        '</svg>'
    ).encode('utf-8')


def build_midwidth_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    news_items: list[dict] = []
    long_paragraphs = [
        f'第 {k} 段正文：用于验证中宽屏与桌面右栏书页滚到底部时，最后一行正文与底部 .d-dock 浮条之间拥有充足呼吸留白，绝不遮挡半行文字。'
        for k in range(1, 22)
    ]
    long_body = '\n\n'.join(long_paragraphs) + '\n\n尾段哨兵：这是最后一行完整正文。'

    for ch_idx, (slug, cname, sid, sname) in enumerate(CHANNELS):
        for j in range(4):
            t = NOW - timedelta(minutes=15 * (ch_idx * 4 + j + 1))
            news_items.append({
                'id': f'{sid}:mw-{j}',
                'kind': 'news',
                'channel': slug,
                'source_id': sid,
                'source_name': sname,
                'title': f'{sname}：{cname}焦点观察 #{j + 1}',
                'summary': f'{cname}频道合成摘要 #{j + 1}，验证中宽屏 56px 导轨与跨流清旧详情。',
                'body': long_body if (ch_idx == 0 and j == 0) else f'{cname}完整正文 #{j + 1}。',
                'url': f'https://example.test/{slug}/{j}',
                'published_at': t.isoformat(),
                'fetched_at': NOW.isoformat(),
                'lang': 'zh',
                'translated': False,
                'image': {'url': f'https://rebang.test/synth-img/{slug}-{j}.svg', 'width': 320, 'height': 220} if j == 0 else None,
            })

    blogger_items: list[dict] = []
    seq = 0
    for pid, pname, accounts in PLATFORMS:
        for handle, dname in accounts:
            for j in range(2):
                seq += 1
                t = NOW - timedelta(minutes=10 * seq)
                blogger_items.append({
                    'id': f'{pid}-{handle}:mw-{j}',
                    'kind': 'post',
                    'channel': None,
                    'source_id': f'{pid}-{handle}',
                    'source_name': dname,
                    'title': f'{dname}：{pname}动态 #{j + 1}',
                    'summary': f'{dname} 在 {pname} 的合成帖文 #{j + 1}。',
                    'body': (long_body if (pid == 'x' and j == 0) else f'{dname} 在 {pname} 发布的完整合成帖文 #{j + 1}。'),
                    'url': f'https://example.test/blogger/{pid}/{handle}/{j}',
                    'published_at': t.isoformat(),
                    'fetched_at': NOW.isoformat(),
                    'lang': 'zh',
                    'translated': False,
                    'blogger': {
                        'platform': pid,
                        'handle': handle,
                        'display_name': dname,
                        'media': [],
                        'metrics': {'reply': 10 + j, 'repost': 20 + seq, 'like': 100 + seq * 5},
                    },
                })

    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1',
        'producer': 'ingest',
        'generated_at': NOW.isoformat(),
        'items': news_items,
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1',
        'producer': 'bloggers',
        'generated_at': NOW.isoformat(),
        'items': blogger_items,
    }, ensure_ascii=False), encoding='utf-8')

    health_doc = {
        'schema': 'rebang.source-health/1',
        'generated_at': NOW.isoformat(),
        'sources': [
            {'id': 'dw-world', 'name': 'DW World', 'group': 1, 'status': 'ok', 'last_ok_at': (NOW - timedelta(minutes=15)).isoformat()},
            {'id': 'google-blog', 'name': 'Google 工程', 'group': 2, 'status': 'ok', 'last_ok_at': (NOW - timedelta(minutes=25)).isoformat()},
        ],
    }

    out = root / 'site'
    with mock.patch.object(site, '_run_archive', lambda items, out_dir, report: None):
        site.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
    (out / 'data/health.json').write_text(json.dumps(health_doc, ensure_ascii=False), encoding='utf-8')
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class MidwidthRailAndPaneSyncBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = build_midwidth_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open(self, width: int, height: int, *, color_scheme: str = 'light', init_script: str | None = None):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=color_scheme,
            is_mobile=width < 768,
            has_touch=width < 768,
        )
        self.addCleanup(ctx.close)
        if init_script:
            ctx.add_init_script(init_script)
        page = ctx.new_page()
        errors: list[str] = []
        page.on('pageerror', lambda e: errors.append(str(e)))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            if url.path.startswith('/synth-img/'):
                label = url.path.rsplit('/', 1)[-1].replace('.svg', '').upper()[:8]
                return route.fulfill(
                    status=200,
                    body=_svg_image(320, 220, '#E8EEF5', '#2563EB', label),
                    content_type='image/svg+xml',
                )
            rel = unquote(url.path.lstrip('/')) or 'index.html'
            target = (self.out / rel).resolve()
            if not target.is_file() or not str(target).startswith(str(self.out.resolve())):
                return route.fulfill(status=404, body=b'not found')
            ctype, _ = mimetypes.guess_type(str(target))
            return route.fulfill(status=200, body=target.read_bytes(), content_type=ctype or 'application/octet-stream')

        page.route('**/*', serve)
        page.goto('https://rebang.test/', wait_until='domcontentloaded')
        page.locator('#app:not([aria-busy])').wait_for(timeout=10000)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.wait_for(timeout=10000)
        return page, errors

    # 红队 1：920×720（iPhone Duo 横屏）与 768×1024（iPad 竖屏）56px 导轨 + 5 入口热区 ≥44×44 + 横滑条恢复 + 0 横向溢出
    def test_rt1_duo_920x720_and_ipad_768x1024_rail_chips_zero_overflow(self):
        for width, height in ((920, 720), (768, 1024)):
            with self.subTest(viewport=f'{width}x{height}'):
                page, errors = self._open(width, height)
                rail = page.locator('#miniRail')
                self.assertTrue(rail.is_visible())
                rail_box = rail.bounding_box()
                self.assertAlmostEqual(rail_box['width'], 56, delta=2)

                btns = rail.locator('.rail-btn')
                self.assertEqual(btns.count(), 6)
                labels = [btns.nth(i).get_attribute('aria-label') for i in range(6)]
                self.assertEqual(labels, ['简报', '资讯', '博主', '热搜榜', '收藏', '订阅'])
                for i in range(6):
                    box = btns.nth(i).bounding_box()
                    self.assertGreaterEqual(box['width'], 44, f'{labels[i]} 宽不足 44px')
                    self.assertGreaterEqual(box['height'], 44, f'{labels[i]} 高不足 44px')

                self.assertEqual(rail.locator('[data-rail-view="channels"]').get_attribute('aria-current'), 'page')
                self.assertTrue(page.locator('#chBar').is_visible())
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)

                # 一键切热搜榜：导轨高亮同步、0 横向溢出
                rail.locator('[data-rail-view="hot"]').click()
                self.assertEqual(rail.locator('[data-rail-view="hot"]').get_attribute('aria-current'), 'page')
                self.assertEqual(rail.locator('[data-rail-view="channels"]').get_attribute('aria-current'), 'false')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)

                # 一键切博主：44px 三节奏顶栏可见，导轨高亮同步，整页 0 横向溢出
                rail.locator('[data-rail-view="blogger"]').click()
                page.locator('#blRhythmTabs .bl-rtab').first.wait_for(state='visible')
                self.assertTrue(page.locator('#blTopBar').is_visible())
                self.assertEqual(rail.locator('[data-rail-view="blogger"]').get_attribute('aria-current'), 'page')
                self.assertEqual(rail.locator('[data-rail-view="channels"]').get_attribute('aria-current'), 'false')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)
                self.assertEqual(errors, [])

    # 红队 2：跨一级视图切换清旧详情（920×720 与 1440×900），绝不自动打开或标已读新列表第 1 条
    def test_rt2_cross_primary_view_clears_stale_detail_without_auto_reading(self):
        for width, height, nav_sel in (
            (920, 720, '#miniRail [data-rail-view="blogger"]'),
            (1440, 900, '.desk-nav [data-desk-view="blogger"]'),
        ):
            with self.subTest(viewport=f'{width}x{height}'):
                page, errors = self._open(width, height)
                first_news = page.locator('.ch-sec[data-ch="current"] .feed-row').first
                first_news.click()
                page.locator('#articleView.on').wait_for()
                self.assertIn('DW World', page.locator('#artCh').inner_text())

                # 切到博主视图：旧新闻详情立刻清回 .reader-empty，且博主第 1 条保持未读
                page.locator(nav_sel).click()
                page.locator('#blRows .tweet.brow').first.wait_for(state='visible')
                self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
                self.assertTrue(page.locator('#readerEmpty').is_visible())
                self.assertEqual(page.evaluate('location.hash'), '')
                first_blogger_row = page.locator('#blRows .tweet.brow').first
                self.assertTrue(first_blogger_row.evaluate('el => el.classList.contains("unread")'))

                # 点开博主精读长帖后切回资讯：旧博主帖立刻清回 .reader-empty
                page.locator('#blRhythmTabs [data-rhythm="read"]').click()
                page.locator('#blRows .tweet.brow').first.wait_for(state='visible')
                page.locator('#blRows .tweet.brow').first.click()
                page.locator('#articleView.on').wait_for()
                news_nav = '#miniRail [data-rail-view="channels"]' if width < 1024 else '.desk-nav [data-desk-view="channels"]'
                page.locator(news_nav).click()
                self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
                self.assertTrue(page.locator('#readerEmpty').is_visible())

                # 打开未收藏文章切「收藏」→ 清空；先收藏再切「收藏」→ 保留
                page.locator('.ch-sec[data-ch="current"] .feed-row').nth(1).click()
                page.locator('#articleView.on').wait_for()
                fav_nav = '#miniRail [data-rail-view="favorites"]' if width < 1024 else '.desk-nav [data-desk-view="favorites"]'
                page.locator(fav_nav).click()
                self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
                self.assertTrue(page.locator('#readerEmpty').is_visible())

                page.locator(news_nav).click()
                page.locator('.ch-sec[data-ch="current"] .feed-row').nth(1).click()
                page.locator('#articleView.on').wait_for()
                page.locator('#btnArtFav').click()
                page.locator(fav_nav).click()
                self.assertTrue(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
                self.assertEqual(errors, [])

    # 红队 3：跨频道 / 跨博主平台 / 指定博主筛选自动清旧详情
    def test_rt3_cross_channel_cross_platform_and_blogger_filter_clears_stale_detail(self):
        page, errors = self._open(920, 720)
        # 1) 跨资讯频道：时事 → 科技与 AI
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        page.locator('#chBar [data-ch-pill="tech-ai"]').click()
        self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        self.assertTrue(page.locator('#readerEmpty').is_visible())

        # 2) 跨博主平台：推特 → 电报（通过平台筛选抽屉切换）
        page.locator('#miniRail [data-rail-view="blogger"]').click()
        page.locator('#btnBlFilter').wait_for(state='visible')
        page.locator('#btnBlFilter').click()
        page.locator('#actSheet [data-filter-plat="x"]').click()
        page.locator('#blRows .tweet.brow').first.wait_for(state='visible')
        page.locator('#blRows .tweet.brow').first.click()
        page.locator('#articleView.on').wait_for()

        page.locator('#btnBlFilter').click()
        page.locator('#actSheet [data-filter-plat="telegram"]').click()
        self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        self.assertTrue(page.locator('#readerEmpty').is_visible())

        # 3) 指定博主筛选：打开某位推特博主帖后，切另一位推特博主 → 清旧详情
        page.locator('#btnBlFilter').click()
        page.locator('#actSheet [data-filter-plat="x"]').click()
        page.locator('#blRows .tweet.brow').first.wait_for(state='visible')
        first_person = page.locator('#blRows .tweet.brow [data-person]').first.get_attribute('data-person')
        page.locator('#blRows .tweet.brow').first.click()
        page.locator('#articleView.on').wait_for()
        other_handle = 'simonw' if first_person == 'karpathy' else 'karpathy'
        page.locator(f'#blRows [data-person="{other_handle}"]').first.click()
        self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        self.assertTrue(page.locator('#readerEmpty').is_visible())
        self.assertEqual(errors, [])

    # 红队 4：铁律防误杀（未读筛选打开标已读 + 最新↔未读来回切换 + doRefresh 静默刷新均不踢出正在读的文章）
    def test_rt4_anti_false_positive_unread_filter_and_silent_refresh(self):
        page, errors = self._open(920, 720)
        page.locator('#listTabs [data-read-filter="unread"]').click()
        unread_row = page.locator('.ch-sec[data-ch="current"] .feed-row:not([hidden])').first
        opened_id = unread_row.get_attribute('data-id')
        unread_row.click()
        page.locator('#articleView.on').wait_for()
        # 刚被标为已读后，文章依然保持打开
        self.assertTrue(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        self.assertEqual(page.locator(f'.feed-row[data-id="{opened_id}"]').evaluate('el => el.classList.contains("read")'), True)

        # 同流内来回切 最新 ↔ 未读，绝不踢出正在读的文章
        page.locator('#listTabs [data-read-filter="all"]').click()
        self.assertTrue(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        page.locator('#listTabs [data-read-filter="unread"]').click()
        self.assertTrue(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))

        # 点击刷新触发 doRefresh 同流静默刷新，绝不踢出正在读的文章
        page.locator('#btnRefresh').click()
        page.wait_for_timeout(350)
        self.assertTrue(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        self.assertEqual(errors, [])

    # 红队 5：沉浸模式、完整抽屉与三姿态零回归（<768px 手机、768–1023px 中宽屏、≥1024px 桌面）
    def test_rt5_immersive_drawer_and_three_postures_zero_regression(self):
        # 920×720：沉浸隐藏导轨 + 抽屉展开/选择频道收起
        page, errors = self._open(920, 720)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        page.keyboard.press('i')
        self.assertTrue(page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'))
        self.assertFalse(page.locator('#miniRail').is_visible())
        page.keyboard.press('Escape')
        self.assertFalse(page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'))
        self.assertTrue(page.locator('#miniRail').is_visible())

        # 顶栏 [|] 展开 256px 抽屉，选科技频道自动收起并清掉旧时事文章
        page.locator('#btnExpandNav').click()
        page.locator('#navChannelTree [data-nav-ch="tech-ai"]').wait_for(state='visible')
        self.assertAlmostEqual(page.locator('#paneNav').bounding_box()['width'], 256, delta=2)
        page.locator('#navChannelTree [data-nav-ch="tech-ai"]').click()
        self.assertFalse(page.locator('#app').evaluate('el => el.classList.contains("is-nav-drawer-open")'))
        self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        self.assertEqual(page.locator('#miniRail [data-rail-view="channels"]').get_attribute('aria-current'), 'page')

        # 手机 390×844：隐藏导轨，保持原 5 钮底栏
        mob, mob_err = self._open(390, 844)
        self.assertFalse(mob.locator('#miniRail').is_visible())
        self.assertTrue(mob.locator('.tabbar').is_visible())
        self.assertEqual(mob.locator('.tabbar button').count(), 5)

        # 桌面 1440×900：隐藏导轨，保持原 232px 左栏与折叠态
        desk, desk_err = self._open(1440, 900)
        self.assertFalse(desk.locator('#miniRail').is_visible())
        self.assertAlmostEqual(desk.locator('#paneNav').bounding_box()['width'], 232, delta=2)
        desk.locator('#btnCollapseNav').click()
        self.assertTrue(desk.locator('#app').evaluate('el => el.classList.contains("is-nav-collapsed")'))
        self.assertFalse(desk.locator('#miniRail').is_visible())
        self.assertEqual(errors + mob_err + desk_err, [])

    # 红队 6：右栏底部留白（最后一行正文严格在 .d-dock 之上）与 .article-bar 安全区右内边距
    def test_rt6_reader_bottom_padding_and_article_bar_safe_right(self):
        page, errors = self._open(920, 720)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        page.locator('#articleBody .b-p, #articleBody .art-text p').last.wait_for()

        # 滚到正文最底部
        page.locator('#articleBody').evaluate('el => { el.scrollTop = el.scrollHeight; }')
        last_p_box = page.locator('#articleBody .b-p, #articleBody .art-text p').last.bounding_box()
        dock_box = page.locator('#dDock').bounding_box()
        self.assertIsNotNone(last_p_box)
        self.assertIsNotNone(dock_box)
        self.assertLessEqual(
            last_p_box['y'] + last_p_box['height'],
            dock_box['y'],
            f'正文末行被 .d-dock 遮挡: last_bottom={last_p_box["y"] + last_p_box["height"]}, dock_top={dock_box["y"]}',
        )

        # 验证 .article-bar 右内边距尊重 max(16px, var(--safe-right))
        default_pr = page.locator('#artBar').evaluate('el => parseFloat(getComputedStyle(el).paddingRight)')
        self.assertAlmostEqual(default_pr, 16.0, delta=0.5)
        page.evaluate('document.documentElement.style.setProperty("--safe-right", "44px")')
        safe_pr = page.locator('#artBar').evaluate('el => parseFloat(getComputedStyle(el).paddingRight)')
        self.assertAlmostEqual(safe_pr, 44.0, delta=0.5)
        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
