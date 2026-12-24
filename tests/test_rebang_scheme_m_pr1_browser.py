"""PR-1 浏览器端到端契约测试：方案 M + 款 1 温润浮卡 × 全站 620px 单列 × 13 渠道图标 × 44px 热区与互动栏。"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

from unittest import mock

from playwright.sync_api import sync_playwright

from rebang.site import builder

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 8, 2, 30, tzinfo=timezone.utc)


def _item(
    item_id: str,
    *,
    kind: str = 'news',
    channel: str | None = 'current',
    source_id: str = 'bbc-world',
    source_name: str = 'BBC World',
    title: str = '合成新闻标题',
    summary: str = '合成中文新闻摘要内容。',
    blogger: dict | None = None,
    tg: dict | None = None,
    translated: bool = False,
) -> dict:
    row = {
        'id': item_id,
        'kind': kind,
        'channel': channel,
        'source_id': source_id,
        'source_name': source_name,
        'title': title,
        'summary': summary,
        'body': summary,
        'url': f'https://example.test/{item_id.replace(":", "/")}',
        'published_at': '2026-12-08T01:45:00Z',
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': translated,
    }
    if blogger is not None:
        row['blogger'] = blogger
    if tg is not None:
        row['tg'] = tg
    return row


class SchemeMPr1BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir(parents=True)
        cls.out = root / 'site'
        news_items = [
            _item('bbc-world:sm1', channel='current', source_id='bbc-world', source_name='BBC World', title='全球电网储能新规划'),
            _item('of-dollars-and-data:sm2', channel='finance', source_id='of-dollars-and-data', source_name='Of Dollars And Data', title='现金流再平衡观察'),
            _item('openai-blog:sm3', channel='tech-ai', source_id='openai-blog', source_name='OpenAI Blog', title='端侧推理延迟突破'),
            _item('apple-newsroom:sm4', channel='digital', source_id='apple-newsroom', source_name='Apple Newsroom', title='低反镀膜实测进展'),
            _item('github-trending:sm5', channel='tools', source_id='github-trending', source_name='GitHub Trending', title='local/reader-kit'),
        ]
        blogger_items = [
            _item(
                'zaihuapd:sm-tg', kind='post', channel=None, source_id='zaihuapd', source_name='在花科技圈',
                title='电报呼吸卡标题', summary='电报正文内容。',
                blogger={'platform': 'telegram', 'handle': 'zaihuapd', 'display_name': '在花科技圈', 'avatar': None},
                tg={'views': 12300, 'views_label': '12.3K', 'comments_total': 12,
                    'reactions': [{'emoji': '👍', 'count': 66, 'label': '66'}]},
            ),
            _item(
                'weibo-sm:pending', kind='post', channel=None, source_id='weibo-sm', source_name='陈栖迟',
                title='', summary='博主中文点评，下方演示原帖翻译中骨架。', translated=False,
                blogger={
                    'platform': 'weibo', 'handle': '1560906700', 'display_name': '陈栖迟', 'avatar': None,
                    'metrics': {'reply': 8, 'repost': 12, 'like': 45},
                    'quote': {
                        'handle': '90001', 'display_name': 'VectorCore', 'published_at': '2026-12-08T00:30:00Z',
                        'url': 'https://weibo.com/90001/en',
                        'text': 'Untranslated English architecture thread waiting for Chinese translation.',
                    },
                },
            ),
        ]
        (in_dir / 'ingest.json').write_text(json.dumps({
            'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(), 'items': news_items,
        }, ensure_ascii=False), encoding='utf-8')
        (in_dir / 'bloggers.json').write_text(json.dumps({
            'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': blogger_items,
        }, ensure_ascii=False), encoding='utf-8')
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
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

    def test_four_viewports_single_column_news_blogger_rail_and_dual_theme(self):
        for w, h in ((1280, 800), (669, 840), (956, 440), (390, 844)):
            for scheme in ('light', 'dark'):
                with self.subTest(w=w, h=h, scheme=scheme):
                    page = self._open(w, h, scheme=scheme)
                    self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)
                    # 背景画布符合 v2 浅色/暖灰深色纸感令牌；列表为无重卡透明行
                    bg = page.evaluate('getComputedStyle(document.body).backgroundColor')
                    card_bg = page.locator('.feed-row').first.evaluate('e => getComputedStyle(e).backgroundColor')
                    self.assertEqual(bg, 'rgb(255, 255, 255)' if scheme == 'light' else 'rgb(11, 13, 16)')
                    self.assertEqual(card_bg, 'rgba(0, 0, 0, 0)')
                    row_box = page.locator('.ch-sec[data-ch=current] .feed-row').first.bounding_box()
                    if w >= 1024:
                        # 桌面 ≥1024：三栏工作台（左栏 232px + 中栏 344px + 右栏 1fr）
                        nav = page.locator('#paneNav').bounding_box()
                        self.assertAlmostEqual(nav['width'], 232.0, delta=2.0)
                        self.assertAlmostEqual(row_box['x'], 232.0, delta=2.0)
                        self.assertAlmostEqual(row_box['width'], 343.0, delta=3.0)
                        self.assertTrue(page.locator('#readerPane').is_visible())
                    elif w >= 768 and h <= 520:
                        # 横屏手机（orientation:landscape 且 max-height<=520px）：专属双栏断点，禁进平板三栏（隐藏 #miniRail）
                        self.assertFalse(page.locator('#miniRail').is_visible())
                        self.assertGreaterEqual(row_box['width'], 280.0)
                        self.assertLessEqual(row_box['width'], 382.0)
                        self.assertTrue(page.locator('#btnExpandNav').is_visible())
                        self.assertTrue(page.locator('#readerPane').is_visible())
                    elif w >= 768:
                        # 中宽屏 768–1023（且高度 >520）：56px Mini Rail + 弹性中栏（260–320px）+ 右栏 1fr + 顶部抽屉按钮
                        self.assertAlmostEqual(page.locator('#miniRail').bounding_box()['width'], 56.0, delta=2.0)
                        self.assertGreaterEqual(row_box['width'], 258.0)
                        self.assertLessEqual(row_box['width'], 321.0)
                        self.assertTrue(page.locator('#btnExpandNav').is_visible())
                        self.assertTrue(page.locator('#readerPane').is_visible())
                    else:
                        self.assertTrue(page.locator('.tabbar').is_visible())
                        self.assertEqual(page.locator('.tabbar button').count(), 5)
                        self.assertLessEqual(row_box['width'], w)

    def test_channel_pills_card_fav_share_44px_targets_and_pending_skeleton(self):
        page = self._open(1280, 800, scheme='light')
        # 桌面左栏 5 频道树均带 Lucide 24×24 1.6px 线性内联图标
        nav_chs = page.locator('#navChannelTree [data-nav-ch]')
        self.assertEqual(nav_chs.count(), 5)
        self.assertEqual(nav_chs.nth(0).locator('svg.ch-ico').get_attribute('viewBox'), '0 0 24 24')
        self.assertEqual(nav_chs.nth(0).locator('svg.ch-ico').get_attribute('stroke-width'), '1.6')

        # 点击新闻条目在右栏原地展开，收藏钮热区 ≥44×44px，零「看原文」假按钮
        first_card = page.locator('.ch-sec[data-ch=current] .feed-row').first
        first_card.click()
        page.wait_for_selector('#articleView.on')
        fav_btn = page.locator('#btnArtFav')
        hit = fav_btn.evaluate("""el => {
            const r = el.getBoundingClientRect();
            const cs = getComputedStyle(el, '::after');
            return {w: Math.max(r.width, parseFloat(cs.width) || 0), h: Math.max(r.height, parseFloat(cs.height) || 0)};
        }""")
        self.assertGreaterEqual(hit['w'], 43.9)
        self.assertGreaterEqual(hit['h'], 43.9)
        fav_btn.click()
        self.assertEqual(fav_btn.get_attribute('aria-pressed'), 'true')

        # 切换到博主页：先校验快刷中的 1B-1 原帖翻译中骨架，再切「博主 → 电报」校验电报角标与展开表情条
        page.locator('.desk-nav [data-desk-view="blogger"]').click()
        pending = page.locator('#blRows article[data-id="weibo-sm:pending"]')
        pending.wait_for()
        self.assertEqual(pending.locator('.quote.is-pending .skel-line').count(), 2)
        self.assertIn('原帖翻译中', pending.locator('.quote.is-pending').inner_text())

        page.locator('#btnBlFilter').click()
        page.locator('#actSheet.on [data-filter-plat="telegram"]').click()
        tg = page.locator('#blRows article[data-id="zaihuapd:sm-tg"]')
        tg.wait_for()
        self.assertEqual(tg.locator('.pl.ch-badge[data-pl=telegram] svg').count(), 1)
        self.assertEqual(tg.locator('.bl-who .pl').count(), 0, '头行绝不重复堆叠 Logo')
        # v2.1 动态卡精简为单行灰字互动（.bl-tg-meta），点击短帖原地展开后完整 .tg-stats .rx 照常保留
        self.assertEqual(tg.locator('.bl-tg-meta').count(), 1)
        tg.locator('.b-title a').click()
        tg.locator('[data-inline-detail] .tg-stats .rx').first.wait_for()
        self.assertGreaterEqual(tg.locator('[data-inline-detail] .tg-stats .rx').first.bounding_box()['height'], 22.0)


if __name__ == '__main__':
    unittest.main()
