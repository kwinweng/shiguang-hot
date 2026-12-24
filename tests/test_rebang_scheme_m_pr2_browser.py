"""PR-2 浏览器端到端回归与红队边界测试：
滑动 Tab 指示条 × 展开全文平滑过渡 × 点赞/收藏微弹 × 收藏 Tab 取消后实时同步 ×
桌面 1280px 右侧 420px 评论抽屉 / 手机 390px 半屏抽屉 × 灯箱键盘导航与互斥 ×
焦点管理与 prefers-reduced-motion: reduce 全量归零。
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

from rebang.site import builder

NOW = datetime(2026, 12, 8, 2, 30, tzinfo=timezone.utc)
PNG_1X1 = (
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
    b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0'
    b'\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82'
)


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


class SchemeMPr2BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir(parents=True)
        cls.out = root / 'site'

        news_items = [
            _item('bbc-world:p2-1', channel='current', source_id='bbc-world', source_name='BBC World', title='全球电网储能新规划'),
            _item('of-dollars-and-data:p2-2', channel='finance', source_id='of-dollars-and-data', source_name='Of Dollars And Data', title='现金流再平衡观察'),
            _item('openai-blog:p2-3', channel='tech-ai', source_id='openai-blog', source_name='OpenAI Blog', title='端侧推理延迟突破'),
            _item('apple-newsroom:p2-4', channel='digital', source_id='apple-newsroom', source_name='Apple Newsroom', title='低反镀膜实测进展'),
            _item('github-trending:p2-5', channel='tools', source_id='github-trending', source_name='GitHub Trending', title='local/reader-kit'),
        ]
        long_body = (
            '这是一段超过一百四十个字的合成长正文，用来验证方案 M PR-2 展开全文与收起时的平滑高度过渡，'
            '确保展开与收起不抖动、不破坏长文阅读体验，并且快速连点时状态干净可控。'
        ) * 4
        blogger_items = [
            _item(
                'zaihuapd:p2-tg',
                kind='post',
                channel=None,
                source_id='zaihuapd',
                source_name='在花科技圈',
                title='电报呼吸卡与评论抽屉测试',
                summary='端侧推理功耗下降 42%，点击下方评论按钮可拉起电报评论抽屉。',
                blogger={'platform': 'telegram', 'handle': 'zaihuapd', 'display_name': '在花科技圈', 'avatar': None},
                tg={
                    'views': 12300,
                    'views_label': '12.3K',
                    'comments_total': 12,
                    'reactions': [{'emoji': '👍', 'count': 66, 'label': '66'}],
                    'comments': [
                        {'id': 1, 'display_name': '林深处', 'text': '这个实测曲线很清晰，能耗降幅真实可感。', 'published_at': '2026-12-08T01:50:00Z'},
                        {'id': 2, 'display_name': '行云小记', 'text': '16GB 笔记本离线摘要终于稳进 1.2 秒了。', 'published_at': '2026-12-08T01:55:00Z'},
                    ],
                },
            ),
            _item(
                'weibo-p2:hot',
                kind='post',
                channel=None,
                source_id='weibo-p2',
                source_name='陈栖迟',
                title='',
                summary=long_body,
                blogger={
                    'platform': 'weibo',
                    'handle': '1560906700',
                    'display_name': '陈栖迟',
                    'avatar': None,
                    'metrics': {'reply': 48, 'repost': 19, 'like': 315},
                    'media': [
                        {'type': 'image', 'url': 'https://img.test/p1.png'},
                        {'type': 'image', 'url': 'https://img.test/p2.png'},
                        {'type': 'image', 'url': 'https://img.test/p3.png'},
                    ],
                    'comments': [
                        {
                            'display_name': '知微见著',
                            'handle': 'zhiwei',
                            'like': 186,
                            'is_hot': True,
                            'text': '确实！换了低反镀膜之后 600 尼特在阳台上也很通透。',
                            'published_at': '2026-12-08T01:52:00Z',
                        },
                        {
                            'display_name': '极客早茶',
                            'handle': 'geek',
                            'like': 42,
                            'text': '峰值亮度和稳态亮度分开测，参考价值高多了。',
                            'published_at': '2026-12-08T01:56:00Z',
                        },
                    ],
                },
            ),
            _item(
                'zaihuapd:p2-empty-cmt',
                kind='post',
                channel=None,
                source_id='zaihuapd',
                source_name='在花科技圈',
                title='无评论条目诚实降级',
                summary='这条没有公开评论，点评论抽屉应诚实提示暂无公开评论。',
                blogger={'platform': 'telegram', 'handle': 'zaihuapd', 'display_name': '在花科技圈', 'avatar': None},
                tg={'views': 800, 'views_label': '800', 'comments_total': 0, 'reactions': []},
            ),
        ]
        (in_dir / 'ingest.json').write_text(
            json.dumps({'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(), 'items': news_items}, ensure_ascii=False),
            encoding='utf-8',
        )
        (in_dir / 'bloggers.json').write_text(
            json.dumps({'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': blogger_items}, ensure_ascii=False),
            encoding='utf-8',
        )
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open(self, w: int, h: int, *, scheme: str = 'light', reduced_motion: str = 'no-preference'):
        ctx = self.browser.new_context(
            viewport={'width': w, 'height': h},
            color_scheme=scheme,
            reduced_motion=reduced_motion,
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(4000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                return route.fulfill(status=200, body=PNG_1X1, content_type='image/png')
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

    def test_sliding_tab_indicator_and_favorites_tab_sync_and_copy(self):
        page = self._open(1280, 800, scheme='light')
        # 1. 桌面左栏频道树切换频道；热搜分段 Tab 滑动下划线跟随激活项移动
        self.assertEqual(page.locator('#chBar .tab-indicator').count(), 0)
        page.locator('#navChannelTree [data-nav-ch="tech-ai"]').click()
        page.wait_for_timeout(200)
        on = page.locator('#navChannelTree .nav-item.on')
        self.assertEqual(on.get_attribute('data-nav-ch'), 'tech-ai')
        page.locator('.desk-nav [data-desk-view="hot"]').click()
        ind = page.locator('#hotHost .hot-tabs .tab-indicator')
        ind.wait_for(state='attached')
        x_before = ind.evaluate('el => el.getBoundingClientRect().x')
        self.assertGreater(ind.evaluate('el => el.getBoundingClientRect().width'), 15)
        page.locator('#hotHost .hot-tabs button').nth(1).click()
        page.wait_for_timeout(280)
        x_after = page.locator('#hotHost .hot-tabs .tab-indicator').evaluate('el => el.getBoundingClientRect().x')
        self.assertGreater(x_after, x_before + 20)

        # 2. 空收藏页文案准确提及收藏说明
        page.locator('.desk-nav [data-desk-view="favorites"]').click()
        empty_txt = page.locator('.empty-state[data-favorites-empty]').inner_text()
        self.assertIn('打开任意文章点击收藏按钮', empty_txt)
        self.assertFalse(page.locator('[data-favorites-note]').is_visible(), '空态时同一段说明只出现一次')

        # 3. 回到频道页打开正文收藏 -> 收藏页取消收藏 -> 切回正文收藏态实时同步
        page.locator('#navChannelTree [data-nav-ch="current"]').click()
        page.locator('.ch-sec[data-ch=current] .feed-row').first.click()
        page.wait_for_selector('#articleView.on')
        page.locator('#btnArtFav').click()
        self.assertEqual(page.locator('#btnArtFav').get_attribute('aria-pressed'), 'true')

        # 切到「收藏」Tab，点进条目取消收藏，关正文验证同步
        page.locator('.desk-nav [data-desk-view="favorites"]').click()
        self.assertIn('在阅读页点收藏按钮', page.locator('[data-favorites-note]').inner_text())
        page.locator('[data-favorites-list] [data-item-id]').first.click()
        page.wait_for_selector('#articleView.on')
        page.locator('#btnArtFav').click()
        self.assertEqual(page.locator('#btnArtFav').get_attribute('aria-pressed'), 'false')
        page.keyboard.press('Escape')
        page.wait_for_selector('#articleView.on', state='detached')
        page.locator('#navChannelTree [data-nav-ch="current"]').click()
        page.locator('.ch-sec[data-ch=current] .feed-row').first.click()
        page.wait_for_selector('#articleView.on')
        self.assertEqual(page.locator('#btnArtFav').get_attribute('aria-pressed'), 'false', '从收藏 Tab 取消收藏后切回列表必须立即同步')

    def test_desktop_420px_comment_drawer_focus_scroll_lock_and_lightbox_mutual_exclusion(self):
        page = self._open(1280, 800, scheme='light')
        page.locator('.desk-nav [data-desk-view="blogger"]').click()
        weibo = page.locator('#blRows article[data-id="weibo-p2:hot"]')
        weibo.wait_for()

        # 1. 展开全文 / 收起平滑过渡，快速连点不卡死内联高度
        exp_btn = weibo.locator('[data-body-expand]')
        exp_btn.click()
        self.assertEqual(exp_btn.get_attribute('aria-expanded'), 'true')
        exp_btn.click()
        exp_btn.click()
        page.wait_for_timeout(300)
        self.assertEqual(exp_btn.get_attribute('aria-expanded'), 'true')
        self.assertEqual(weibo.locator('.b-text').evaluate('el => el.style.height'), '')

        # 2. 点赞还原为诚实纯静态只读计数：点击不变红、不挂假动画、不冒泡打开详情
        like_btn = weibo.locator('[data-metric="like"]')
        for _ in range(3):
            like_btn.click()
        self.assertIsNone(like_btn.get_attribute('aria-pressed'))
        self.assertFalse(like_btn.evaluate('el => el.classList.contains("is-liked")'))
        self.assertEqual(page.locator('#articleView.on').count(), 0)

        # 3. v2.1 动态卡取消堆叠 .hot-cmt 尾巴；点击单行互动栏回复入口打开桌面右侧 420px 评论抽屉
        self.assertEqual(weibo.locator('.hot-cmt').count(), 0)
        reply_btn = weibo.locator('[data-metric="reply"][data-open-comments]')
        self.assertTrue(reply_btn.is_visible())
        reply_btn.click()
        page.wait_for_selector('#actSheet.on.is-drawer .cmt-drawer')
        page.wait_for_timeout(320)
        drawer_box = page.locator('#actSheet .cmt-drawer').bounding_box()
        self.assertAlmostEqual(drawer_box['width'], 420.0, delta=1.5)
        self.assertAlmostEqual(drawer_box['x'] + drawer_box['width'], 1280.0, delta=2.0)
        self.assertAlmostEqual(drawer_box['height'], 800.0, delta=2.0)
        self.assertFalse(page.locator('#actSheet .handle').is_visible())
        # 锁滚动 + 焦点落入关闭按钮 + 关闭按钮 >=44px
        self.assertTrue(page.locator('#app').evaluate('el => el.classList.contains("is-scroll-locked")'))
        close_btn = page.locator('#actSheet .drawer-close')
        close_box = close_btn.bounding_box()
        self.assertGreaterEqual(close_box['width'], 44.0)
        self.assertGreaterEqual(close_box['height'], 44.0)
        # 方案 M 差距 7：程序聚焦落在 tabindex=-1 的抽屉面板上，不把焦点环套在 ✕ 上；键盘 Tab 一步进到 ✕
        self.assertTrue(page.locator('#actSheet .box').evaluate('el => el === document.activeElement'))
        page.keyboard.press('Tab')
        self.assertTrue(close_btn.evaluate('el => el === document.activeElement'))
        self.assertTrue(close_btn.evaluate("el => el.matches(':focus-visible')"), '键盘 Tab 时仍显示焦点环')
        # ESC 关闭并恢复焦点与滚动
        page.keyboard.press('Escape')
        page.wait_for_selector('#actSheet.on', state='detached')
        self.assertFalse(page.locator('#app').evaluate('el => el.classList.contains("is-scroll-locked")'))
        self.assertTrue(reply_btn.evaluate('el => el === document.activeElement'))

        # 4. 电报有评论与无评论抽屉（含诚实空态降级；item:953 切入「博主 → 电报」原位查看）
        page.locator('#btnBlFilter').click()
        page.locator('#actSheet.on [data-filter-plat="telegram"]').click()
        tg_card = page.locator('#blRows article[data-id="zaihuapd:p2-tg"]')
        tg_card.wait_for(state='visible')
        tg_card.locator('.act-reply[data-open-comments]').click()
        page.wait_for_selector('#actSheet.on.is-drawer .cmt-drawer')
        self.assertIn('林深处', page.locator('#actSheet .cmts').inner_text())
        # 点击遮罩左侧空白关闭
        page.mouse.click(200, 400)
        page.wait_for_selector('#actSheet.on', state='detached')

        tg_empty = page.locator('#blRows article[data-id="zaihuapd:p2-empty-cmt"]')
        tg_empty.locator('.act-reply[data-open-comments]').click()
        page.wait_for_selector('#actSheet.on.is-drawer .empty-cmt')
        self.assertIn('暂时没有抓到公开评论', page.locator('#actSheet .empty-cmt').inner_text())
        page.locator('#actSheet .drawer-close').click()
        page.wait_for_selector('#actSheet.on', state='detached')
        page.locator('#blActiveFilter[data-bl-clear-plat]').click()
        weibo.wait_for(state='visible')

        # 5. 全屏灯箱键盘导航、>=44px 按钮、与评论抽屉互斥不叠层
        weibo.locator('.media-grid .cell').first.click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text(), '1 / 3')
        self.assertTrue(page.locator('#zoomClose').evaluate('el => el === document.activeElement'))
        for sel in ('#zoomClose', '#zoomPrev', '#zoomNext'):
            b = page.locator(sel).bounding_box()
            self.assertGreaterEqual(b['width'], 44.0)
            self.assertGreaterEqual(b['height'], 44.0)
        page.keyboard.press('ArrowRight')
        self.assertEqual(page.locator('#zoomCount').inner_text(), '2 / 3')
        page.keyboard.press('ArrowLeft')
        self.assertEqual(page.locator('#zoomCount').inner_text(), '1 / 3')
        # 互斥校验：灯箱开着时触发评论抽屉不应叠层
        page.evaluate('document.querySelector("#blRows article[data-id=\\"weibo-p2:hot\\"] [data-open-comments]").click()')
        page.wait_for_selector('#actSheet.on.is-drawer')
        self.assertEqual(page.locator('#zoomView.on').count(), 0, '灯箱与评论抽屉必须互斥不叠层')
        page.keyboard.press('Escape')
        page.wait_for_selector('#actSheet.on', state='detached')

    def test_mobile_390px_half_sheet_drawer_and_dual_theme_no_overflow(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page = self._open(390, 844, scheme=scheme)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 390)
                page.locator('.tabbar [data-view="blogger"]').click()
                weibo = page.locator('#blRows article[data-id="weibo-p2:hot"]')
                weibo.wait_for()
                weibo.locator('[data-metric="reply"][data-open-comments]').click()
                page.wait_for_selector('#actSheet.on.is-drawer .cmt-drawer')
                page.wait_for_timeout(320)
                box = page.locator('#actSheet .cmt-drawer').bounding_box()
                self.assertAlmostEqual(box['width'], 390.0, delta=1.5)
                self.assertGreater(box['y'], 100.0, '手机端必须保持底部半屏抽屉')
                self.assertAlmostEqual(box['y'] + box['height'], 844.0, delta=2.0)
                self.assertTrue(page.locator('#actSheet .handle').is_visible())
                page.keyboard.press('Escape')
                page.wait_for_selector('#actSheet.on', state='detached')

    def test_prefers_reduced_motion_zeroes_all_pr2_durations(self):
        page = self._open(1280, 800, scheme='light', reduced_motion='reduce')
        tokens = page.evaluate("""() => {
            const cs = getComputedStyle(document.documentElement);
            const ind = document.querySelector('#chBar .ch-pill');
            const sh = document.querySelector('#actSheet');
            const box = document.querySelector('#actSheet .box');
            return {
                durFast: cs.getPropertyValue('--dur-fast').trim(),
                durBase: cs.getPropertyValue('--dur-base').trim(),
                durSlow: cs.getPropertyValue('--dur-slow').trim(),
                durationFast: cs.getPropertyValue('--duration-fast').trim(),
                durationBase: cs.getPropertyValue('--duration-base').trim(),
                durationSlow: cs.getPropertyValue('--duration-slow').trim(),
                indTr: ind ? getComputedStyle(ind).transitionDuration : '',
                shTr: getComputedStyle(sh).transitionDuration,
                boxTr: getComputedStyle(box).transitionDuration,
            };
        }""")
        for k in ('durFast', 'durBase', 'durSlow', 'durationFast', 'durationBase', 'durationSlow'):
            self.assertEqual(tokens[k], '0ms', f'{k} must be 0ms under prefers-reduced-motion: reduce')
        self.assertIn('0s', tokens['indTr'])
        self.assertTrue(all(part.strip() == '0s' for part in tokens['shTr'].split(',')))
        self.assertEqual(tokens['boxTr'], '0s')

        # 动效降级下收藏/展开仍即时生效且不挂动画类，点赞保持纯静态只读
        page.locator('.desk-nav [data-desk-view="blogger"]').click()
        weibo = page.locator('#blRows article[data-id="weibo-p2:hot"]')
        weibo.wait_for()
        like_btn = weibo.locator('[data-metric="like"]')
        like_btn.click()
        self.assertIsNone(like_btn.get_attribute('aria-pressed'))
        self.assertFalse(like_btn.evaluate('el => el.classList.contains("is-pop")'))
        fav_btn = weibo.locator('[data-card-fav]')
        fav_btn.click()
        self.assertEqual(fav_btn.get_attribute('aria-pressed'), 'true')
        self.assertFalse(fav_btn.evaluate('el => el.classList.contains("is-pop")'))
        exp_btn = weibo.locator('[data-body-expand]')
        exp_btn.click()
        self.assertEqual(exp_btn.get_attribute('aria-expanded'), 'true')
        self.assertFalse(weibo.locator('.b-text').evaluate('el => el.classList.contains("is-expanding")'))


if __name__ == '__main__':
    unittest.main()
