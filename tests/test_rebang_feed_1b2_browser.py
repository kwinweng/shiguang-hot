"""PR 1B-2 Playwright 浏览器 E2E 回归测试：
真实脱敏 buildComments fixture 端到端建站 -> 微博热评高亮条 -> 桌面 420px 侧滑 / 手机 390px 半屏评论抽屉 ->
隐藏微博纯数字 @uid、莫兰迪首字圆标、零未译英文热评外露、纯表情短评转发不重复原帖、X 诚实降级。
"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright

from rebang.bloggers import weibo as weibo_mod
from rebang.site import builder

NOW = datetime(2026, 12, 8, 4, 0, tzinfo=timezone.utc)
FX_WB = Path(__file__).parent / 'fixtures' / 'rebang' / 'weibo'


def _build_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True)
    out = root / 'site'

    raw_cmts = json.loads((FX_WB / 'buildComments-5373596746648722.sanitized.json').read_text(encoding='utf-8'))
    parsed_10 = weibo_mod.parse_comments(raw_cmts, limit=10)
    # 混入 1 条未译英文评论（应被出版边界剔除，绝不出现在公网或抽屉里）和 1 条已译英文评论（显示中文 + 机器翻译标）
    parsed_with_en = list(parsed_10[:9]) + [
        {
            'id': '99001',
            'handle': '9000000020',
            'display_name': '评论用户20',
            'text': 'Are you CiCi？[doge]',
            'text_zh': '你是 CiCi 吗？[doge]',
            'like': 8,
            'published_at': '2026-12-07T22:49:11+08:00',
        },
        {
            'id': '99002',
            'handle': '9000000099',
            'display_name': '未译英文路人',
            'text': 'SECRET_EN_COMMENT_MUST_NOT_LEAK This comment is still waiting for translation.',
            'like': 999,
            'published_at': '2026-12-07T23:00:00+08:00',
        },
    ]

    empty_raw = json.loads((FX_WB / 'buildComments-5373139450069251-empty.sanitized.json').read_text(encoding='utf-8'))
    assert weibo_mod.parse_comments(empty_raw) == []

    blogger_items = [
        {
            'id': 'weibo-1560906700:5373596746648722',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1560906700',
            'source_name': '阑夕',
            'title': '',
            'summary': '数字人深夜直播整活现场，评论区已经笑翻了。',
            'body': '数字人深夜直播整活现场，评论区已经笑翻了。',
            'url': 'https://weibo.com/1560906700/DemoHot1',
            'published_at': '2026-12-08T03:00:00Z',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': '1560906700',
                'display_name': '阑夕',
                'media': [],
                'quote': None,
                'metrics': {'reply': 67, 'repost': 18, 'like': 420},
                'comments': parsed_with_en,
            },
        },
        {
            'id': 'weibo-1560906700:horse-repost',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1560906700',
            'source_name': '阑夕',
            'title': '',
            'summary': '🐎',
            'body': '🐎',
            'url': 'https://weibo.com/1560906700/HorseRepost',
            'published_at': '2026-12-08T02:30:00Z',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': '1560906700',
                'display_name': '阑夕',
                'media': [],
                'metrics': {'reply': 0, 'repost': 3, 'like': 15},
                'quote': {
                    'handle': '1708877153',
                    'display_name': '都市观察',
                    'text': '原帖唯一正文：纯表情短评转发绝不应在列表卡重复输出这段原帖预览。',
                    'url': 'https://weibo.com/1708877153/OrigHorse',
                    'published_at': '2026-12-08T01:00:00Z',
                },
            },
        },
        {
            'id': 'x-karpathy:honest-1b2',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-karpathy',
            'source_name': 'Andrej Karpathy',
            'title': '',
            'summary': '关于端侧小模型推理优化的中文译文笔记。',
            'body': '关于端侧小模型推理优化的中文译文笔记。',
            'url': 'https://x.com/karpathy/status/1',
            'published_at': '2026-12-08T02:00:00Z',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'x',
                'handle': 'karpathy',
                'display_name': 'Andrej Karpathy',
                'media': [],
                'quote': None,
                'metrics': {'reply': 35, 'repost': 22, 'like': 510},
            },
        },
    ]

    news_items = [{
        'id': 'bbc-world:1b2-1',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'bbc-world',
        'source_name': 'BBC World',
        'title': '全球能源转型最新观察',
        'summary': '多地储能项目加速落地。',
        'body': '多地储能项目加速落地。',
        'url': 'https://example.test/bbc/1',
        'published_at': '2026-12-08T03:00:00Z',
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
    }]

    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(), 'items': news_items,
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': blogger_items,
    }, ensure_ascii=False), encoding='utf-8')

    with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
        builder.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
    return out


class Feed1B2BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = _build_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open(self, w: int, h: int, *, scheme: str = 'light'):
        ctx = self.browser.new_context(viewport={'width': w, 'height': h}, color_scheme=scheme)
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(4000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            route.fulfill(
                status=200 if path.is_file() else 404,
                body=path.read_bytes() if path.is_file() else b'missing',
                content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
            )

        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        return page

    def test_desktop_weibo_hot_comment_drawer_hides_uid_and_emoji_repost_no_dup(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page = self._open(1280, 800, scheme=scheme)
                page.locator('.desk-nav [data-desk-view="blogger"]').click()

                # 1. 微博热评高亮条可见且显示最高赞热评（非未译英文评）
                wb = page.locator('#blRows article[data-id="weibo-1560906700:5373596746648722"]')
                wb.wait_for()
                hot_bar = wb.locator('.hot-cmt')
                self.assertTrue(hot_bar.is_visible())
                hot_txt = hot_bar.inner_text()
                self.assertIn('女鬼直播，在线刷纸火箭', hot_txt)
                self.assertIn('147 赞', hot_txt)
                self.assertIn('原帖 67 条评论', hot_txt)
                self.assertNotIn('@90000000', hot_txt)

                # 2. 点击热评条打开桌面右侧 420px 评论抽屉
                hot_bar.click()
                page.wait_for_selector('#actSheet.on.is-drawer .cmt-drawer')
                page.wait_for_timeout(280)
                box = page.locator('#actSheet .cmt-drawer').bounding_box()
                self.assertAlmostEqual(box['width'], 420.0, delta=1.5)
                cmts = page.locator('#actSheet .cmts .comment')
                self.assertEqual(cmts.count(), 10)
                drawer_text = page.locator('#actSheet .cmts').inner_text()
                self.assertIn('女鬼直播，在线刷纸火箭', drawer_text)
                self.assertIn('你是 CiCi 吗？[doge]', drawer_text)
                self.assertNotIn('SECRET_EN_COMMENT_MUST_NOT_LEAK', drawer_text)
                self.assertNotIn('Are you CiCi', drawer_text)
                self.assertNotIn('@90000000', drawer_text)
                # 全员莫兰迪首字圆标，零外链头像图
                self.assertEqual(page.locator('#actSheet .cmts .comment .av.letter[data-av-tone]').count(), 10)
                self.assertEqual(page.locator('#actSheet .cmts .comment img').count(), 0)
                # 抽屉头部显示真实总评论数 67 条
                shown = page.locator('#actSheet .comment').count()
                self.assertIn(f'显示 {shown} 条 · 原帖共 67 条', page.locator('#actSheet .drawer-head').inner_text())
                page.keyboard.press('Escape')
                page.wait_for_selector('#actSheet.on', state='detached')

                # 3. 纯表情短评转发（body="🐎"）：卡片显示 🐎 且原帖正文只出现一次
                horse = page.locator('#blRows article[data-id="weibo-1560906700:horse-repost"]')
                horse_txt = horse.inner_text()
                self.assertIn('🐎', horse_txt)
                self.assertEqual(horse_txt.count('原帖唯一正文：纯表情短评转发绝不应在列表卡重复输出这段原帖预览。'), 1)

                # 4. X 卡片保持诚实降级：无热评条，点击回复展示诚实空态
                x_card = page.locator('#blRows article[data-id="x-karpathy:honest-1b2"]')
                self.assertEqual(x_card.locator('.hot-cmt').count(), 0)
                x_card.locator('[data-metric="reply"][data-open-comments]').click()
                page.wait_for_selector('#actSheet.on.is-drawer .empty-cmt')
                self.assertIn('暂时没有抓到公开评论', page.locator('#actSheet .empty-cmt').inner_text())
                page.keyboard.press('Escape')
                page.wait_for_selector('#actSheet.on', state='detached')

    def test_mobile_390px_half_sheet_weibo_comments_drawer_dual_theme(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page = self._open(390, 844, scheme=scheme)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 390)
                page.locator('.tabbar [data-view="blogger"]').click()
                wb = page.locator('#blRows article[data-id="weibo-1560906700:5373596746648722"]')
                wb.wait_for()
                wb.locator('.hot-cmt').click()
                page.wait_for_selector('#actSheet.on.is-drawer .cmt-drawer')
                page.wait_for_timeout(280)
                box = page.locator('#actSheet .cmt-drawer').bounding_box()
                self.assertAlmostEqual(box['width'], 390.0, delta=1.5)
                self.assertGreater(box['y'], 100.0)
                self.assertEqual(page.locator('#actSheet .cmts .comment').count(), 10)
                self.assertNotIn('@90000000', page.locator('#actSheet .cmts').inner_text())
                self.assertEqual(page.locator('#actSheet .cmts .comment .av.letter[data-av-tone]').count(), 10)
                page.keyboard.press('Escape')
                page.wait_for_selector('#actSheet.on', state='detached')


if __name__ == '__main__':
    unittest.main()
