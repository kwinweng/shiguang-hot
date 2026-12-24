"""item:916 PR-1：博主信息流 P0 全部 4 项 Playwright Chromium 端到端回归测试（100% 合成离线夹具）。

覆盖桌面 1440×900 与手机 390×844 × 深浅双模（light / dark）：
1. P0-1 引用卡/回复卡右上角「原帖 ↗」直达正确 URL（target=_blank rel=noopener noreferrer，阻止冒泡）；
   点 @starkljm 102 字三段引用正文原地展开全文不折父卡、去假红框 hover、极短 @lqdsggd 回复不出假展开；
2. P0-2 短帖原地展开 DOM 与视觉 Y 轴顺序严守「博主评论在上 → 引用/回复在下 → 展开脚部 → 操作栏」零倒置；
   桌面端脚部提供「在阅读器打开」，手机端隐藏；
3. P0-3 140–279 字短帖统一展开状态机（无双开关打架）；展开态开放 user-select:text 支持划词复制，
   点卡片空白/正文/引用绝不误收起，仅点显式「收起」关闭；
4. P0-4 底栏 repost/like 纯静态只读（cursor:default、无 toast/无假红心、点击不冒泡展开）；
   底栏可交互按钮间距 >=10px 且 44×44px 热区互不重叠；
5. 全程 0 JS 报错、0 横向溢出。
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

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from rebang.site import builder

NOW = datetime(2026, 12, 23, 3, 10, tzinfo=timezone.utc)  # 北京时间 2026-12-23 11:10

YIHUI_QUOTE_URL = 'https://x.com/starkljm/status/2135568439171575966'
YIHUI_REPLY_URL = 'https://x.com/lqdsggd/status/2135568560839889130'
YIHUI_POST_URL = 'https://x.com/yihui_indie/status/2135571617451565263'

STARK_QUOTE_TEXT = (
    '最近我的 B 站流量有点停滞，最多日播放也就一万多\n\n'
    '昨晚尝试让GPT 在@yihui_indie 的Skillry 中选了一个适合我的 skills 直接制作\n\n'
    '今天发完三小时就破两万了，有望日播放冲击十万'
)
LQ_REPLY_TEXT = '我前两年买的几块8t企业盘在吃灰，1000多买的😄'
MID_SHORT_TEXT = (
    '这是一条处于一百四十到二百七十九字区间的合成短帖正文，用于端到端验证统一后的原地展开状态机。'
    '过去这条卡片会同时挂着呼吸卡展开全文按钮和整卡原地展开，两个开关互掐。'
    '现在只保留唯一一套原地展开与显式收起机制，点击后展开完整正文并支持直接划词复制。'
    '补充最后一句说明完整内容已全部可见，并且包含可点链接 https://example.test/p0-mid 验证链接化。'
)


def _build_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir = root / 'site'

    news = [{
        'id': 'bbc-world:p0-1',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'bbc-world',
        'source_name': '合成新闻社',
        'title': '合成新闻占位条目',
        'summary': '用于频道首屏快速挂载的合成条目。',
        'body': '用于频道首屏快速挂载的合成条目。',
        'url': 'https://example.test/news/1',
        'published_at': '2026-12-23T03:00:00Z',
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
    }]

    posts = [
        {
            'id': 'x-yihui_indie:2135571617451565263',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-yihui_indie',
            'source_name': 'yihui_indie',
            'title': '',
            'summary': '我靠！！！Skillry 制作爆款视频👍👍👍',
            'body': '我靠！！！Skillry 制作爆款视频👍👍👍',
            'url': YIHUI_POST_URL,
            'published_at': '2026-12-23T11:02:05+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'blogger': {
                'platform': 'x',
                'handle': 'yihui_indie',
                'display_name': 'yihui_indie',
                'avatar': None,
                'media': [],
                'metrics': {'reply': 6, 'repost': 14, 'like': 89},
                'quote': {
                    'handle': 'starkljm',
                    'display_name': 'Mr.鼓先生',
                    'published_at': '2026-12-23T10:49:27+08:00',
                    'url': YIHUI_QUOTE_URL,
                    'text': STARK_QUOTE_TEXT,
                },
            },
        },
        {
            'id': 'x-yihui_indie:2135571380540420280',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-yihui_indie',
            'source_name': 'yihui_indie',
            'title': '',
            'summary': '正好拿来搭家庭 NAS 存视频素材。',
            'body': '正好拿来搭家庭 NAS 存视频素材。',
            'url': 'https://x.com/yihui_indie/status/2135571380540420280',
            'published_at': '2026-12-23T11:01:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'blogger': {
                'platform': 'x',
                'handle': 'yihui_indie',
                'display_name': 'yihui_indie',
                'avatar': None,
                'media': [],
                'metrics': {'reply': 3, 'repost': 1, 'like': 22},
                'reply_to': {
                    'handle': 'lqdsggd',
                    'text': LQ_REPLY_TEXT,
                    'url': YIHUI_REPLY_URL,
                },
            },
        },
        {
            'id': 'x-demo:mid-180',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-demo',
            'source_name': '中长短帖博主',
            'title': '',
            'summary': MID_SHORT_TEXT,
            'body': MID_SHORT_TEXT,
            'url': 'https://x.com/demo/status/2135570000000000001',
            'published_at': '2026-12-23T10:55:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'blogger': {
                'platform': 'x',
                'handle': 'demo',
                'display_name': '中长短帖博主',
                'avatar': None,
                'media': [],
                'metrics': {'reply': 5, 'repost': 9, 'like': 41},
            },
        },
    ]

    for name, producer, items in (('ingest', 'ingest', news), ('bloggers', 'bloggers', posts)):
        (in_dir / f'{name}.json').write_text(
            json.dumps({
                'schema': 'rebang.items/1',
                'producer': producer,
                'generated_at': NOW.isoformat(),
                'items': items,
            }),
            encoding='utf-8',
        )
    (in_dir / 'hotsearch.json').write_text(
        json.dumps({'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': []}),
        encoding='utf-8',
    )
    with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
        builder.build(out_dir, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
    return out_dir


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class News916BloggerP0BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = _build_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open_blogger(self, width: int, height: int, *, scheme: str, mobile: bool):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=scheme,
            is_mobile=mobile,
            has_touch=mobile,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(8000)
        page.clock.set_fixed_time(NOW)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('console', lambda m: errors.append(f'console.error: {m.text}') if m.type == 'error' else None)

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            route.fulfill(
                status=200 if path.is_file() else 404,
                body=path.read_bytes() if path.is_file() else b'',
                content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
            )

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        if mobile:
            page.locator('.tabbar [data-view="blogger"]').click()
        else:
            page.locator('.desk-nav [data-desk-view="blogger"]').click()
        page.locator('#blRows article[data-id="x-yihui_indie:2135571617451565263"]').wait_for(state='visible')
        return page, errors

    def test_p0_all_four_fixes_across_desktop_mobile_and_dual_themes(self):
        matrix = (
            (1440, 900, False, 'light'),
            (1440, 900, False, 'dark'),
            (390, 844, True, 'light'),
            (390, 844, True, 'dark'),
        )
        for w, h, mobile, scheme in matrix:
            with self.subTest(viewport=f'{w}x{h}', scheme=scheme):
                page, errors = self._open_blogger(w, h, scheme=scheme, mobile=mobile)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)

                quote_card = page.locator('#blRows article[data-id="x-yihui_indie:2135571617451565263"]')
                reply_card = page.locator('#blRows article[data-id="x-yihui_indie:2135571380540420280"]')
                mid_card = page.locator('#blRows article[data-id="x-demo:mid-180"]')

                # --- P0-1：引用右上角原帖链接 + 点引用原地展开全文不折父卡 + 去假红框；他评默认收起，点开开关后校验回复卡 ---
                quote_box = quote_card.locator('.quote[data-ref="quote"]')
                quote_origin = quote_box.locator('a.q-origin[data-quote-link]')
                self.assertTrue(quote_origin.is_visible())
                self.assertEqual(quote_origin.inner_text().strip(), '原帖 ↗')
                self.assertEqual(quote_origin.get_attribute('href'), YIHUI_QUOTE_URL)
                self.assertEqual(quote_origin.get_attribute('target'), '_blank')
                self.assertEqual(quote_origin.get_attribute('rel'), 'noopener noreferrer')

                # item:953：纯他评在列表默认隐藏，开启「显示 X 他评/转推」后可见并保留 P0-1 回复卡交互
                self.assertEqual(reply_card.count(), 0, '纯他评在博主默认列表应隐藏')
                page.locator('#blFilterLineNote').click()
                reply_card.wait_for(state='visible')
                reply_box = reply_card.locator('.quote[data-ref="reply"]')
                reply_origin = reply_box.locator('a.q-origin[data-quote-link]')
                self.assertTrue(reply_origin.is_visible())
                self.assertEqual(reply_origin.inner_text().strip(), '原帖 ↗')
                self.assertEqual(reply_origin.get_attribute('href'), YIHUI_REPLY_URL)
                self.assertEqual(reply_box.locator('[data-ref-toggle]').count(), 0, '极短单行回复不出假展开')
                self.assertEqual(reply_box.evaluate('el => getComputedStyle(el).cursor'), 'default')

                # 桌面悬停引用卡与回复卡：严禁出现 --accent 信号红框
                if not mobile:
                    accent_rgb = page.evaluate("""() => {
                        const probe = document.createElement('span');
                        probe.style.borderColor = 'var(--accent)';
                        document.body.appendChild(probe);
                        const c = getComputedStyle(probe).borderTopColor;
                        probe.remove();
                        return c;
                    }""")
                    quote_box.hover()
                    self.assertNotEqual(quote_box.evaluate('el => getComputedStyle(el).borderTopColor'), accent_rgb)
                    reply_box.hover()
                    self.assertNotEqual(reply_box.evaluate('el => getComputedStyle(el).borderTopColor'), accent_rgb)

                # 折叠态：引用卡 3 行截断（scrollHeight > clientHeight），点击引用正文原地展开全文且不触发父卡
                self.assertEqual(quote_box.evaluate('el => getComputedStyle(el).cursor'), 'pointer')
                q_body = quote_box.locator('.t-body')
                clamped_before = q_body.evaluate('el => el.scrollHeight > el.clientHeight + 2')
                self.assertTrue(clamped_before, '102 字三段引用在折叠态应被 3 行截断')
                q_body.click()
                self.assertTrue(quote_box.evaluate('el => el.classList.contains("is-ref-expanded")'))
                self.assertFalse(quote_card.evaluate('el => el.classList.contains("is-inline-expanded")'), '点引用不得误展开父卡')
                self.assertEqual(page.locator('#articleView.on').count(), 0)
                self.assertEqual(quote_box.locator('[data-ref-toggle]').inner_text().strip(), '收起')
                unclamped_after = q_body.evaluate('el => el.scrollHeight <= el.clientHeight + 2')
                self.assertTrue(unclamped_after, '点引用展开后必须解除 3 行截断显示完整三段原文')
                self.assertIn('有望日播放冲击十万', q_body.inner_text())

                # 再次点击引用卡收起按钮回到折叠态，父卡依旧未展开
                quote_box.locator('[data-ref-toggle]').click()
                self.assertFalse(quote_box.evaluate('el => el.classList.contains("is-ref-expanded")'))
                self.assertFalse(quote_card.evaluate('el => el.classList.contains("is-inline-expanded")'))

                # --- P0-2：短帖原地展开 DOM 与视觉顺序归正 ---
                quote_card.locator('.bl-content .b-text').click()
                quote_card.locator('[data-inline-content]').wait_for(state='visible')
                quote_card.locator('[data-inline-detail]').wait_for(state='visible')
                self.assertTrue(quote_card.evaluate('el => el.classList.contains("is-inline-expanded")'))
                self.assertEqual(page.locator('#articleView.on').count(), 0)

                body_box = quote_card.locator('[data-inline-content]').bounding_box()
                q_rect = quote_box.bounding_box()
                foot_box = quote_card.locator('[data-inline-detail]').bounding_box()
                act_box = quote_card.locator('.act-bar').bounding_box()
                self.assertLess(body_box['y'], q_rect['y'], '博主评论必须在引用框上方')
                self.assertLess(q_rect['y'], foot_box['y'], '引用框必须在展开脚部上方')
                self.assertLess(foot_box['y'], act_box['y'], '展开脚部必须在操作栏上方')

                # 父卡展开态：引用卡同样完整可读（不截断）并保留右上角原帖链接
                self.assertTrue(q_body.evaluate('el => el.scrollHeight <= el.clientHeight + 2'))
                self.assertTrue(quote_origin.is_visible())
                self.assertFalse(quote_box.locator('[data-ref-toggle]').is_visible())

                # 桌面端显示「在阅读器打开」，手机端隐藏
                reader_btn = quote_card.locator('[data-inline-reader]')
                if mobile:
                    self.assertFalse(reader_btn.is_visible())
                else:
                    self.assertTrue(reader_btn.is_visible())

                # --- P0-3：展开态允许划词复制，点空白/正文/引用绝不误收起，仅显式「收起」关闭 ---
                self.assertEqual(quote_card.evaluate('el => getComputedStyle(el).userSelect'), 'text')
                self.assertEqual(quote_box.evaluate('el => getComputedStyle(el).userSelect'), 'text')
                selected_txt = quote_card.evaluate("""card => {
                    const body = card.querySelector('[data-inline-content] .bl-inline-body');
                    const q = card.querySelector('.quote .t-body');
                    const r = document.createRange();
                    r.setStart(body.firstChild, 0);
                    r.setEnd(q.lastChild, q.lastChild.textContent.length);
                    const s = window.getSelection();
                    s.removeAllRanges();
                    s.addRange(r);
                    const txt = s.toString();
                    s.removeAllRanges();
                    return txt;
                }""")
                self.assertIn('Skillry', selected_txt)
                self.assertIn('有望日播放冲击十万', selected_txt)

                # 点击已展开卡片的正文、引用区与空白处均不得误收起
                quote_card.locator('[data-inline-content] .bl-inline-body').click()
                self.assertTrue(quote_card.evaluate('el => el.classList.contains("is-inline-expanded")'))
                q_body.click()
                self.assertTrue(quote_card.evaluate('el => el.classList.contains("is-inline-expanded")'))
                quote_card.locator('.bl-who').click()
                self.assertTrue(quote_card.evaluate('el => el.classList.contains("is-inline-expanded")'))

                # 桌面端验证「在阅读器打开」能正常进入右侧阅读器
                if not mobile:
                    reader_btn.click()
                    page.wait_for_selector('#articleView.on')
                    self.assertIn('Skillry', page.locator('#articleBody').inner_text())
                    page.keyboard.press('Escape')
                    page.wait_for_selector('#articleView.on', state='detached')

                # 仅点击显式「收起」关闭原地展开
                quote_card.locator('[data-inline-collapse]').click()
                self.assertFalse(quote_card.evaluate('el => el.classList.contains("is-inline-expanded")'))
                self.assertEqual(quote_card.locator('[data-inline-content]').count(), 0)
                self.assertEqual(quote_card.locator('[data-inline-detail]').count(), 0)

                # 140-279 字短帖：无 data-body-expand 双开关冲突，点「展开全文」统一进 .is-inline-expanded
                self.assertEqual(mid_card.locator('[data-body-expand]').count(), 0)
                self.assertEqual(mid_card.locator('[data-inline-expand]').count(), 1)
                mid_card.locator('[data-inline-expand]').click()
                mid_card.locator('[data-inline-content]').wait_for(state='visible')
                self.assertTrue(mid_card.evaluate('el => el.classList.contains("is-inline-expanded")'))
                self.assertEqual(mid_card.locator('[data-inline-content] a.t-link').get_attribute('href'), 'https://example.test/p0-mid')
                mid_card.locator('[data-inline-collapse]').click()
                self.assertFalse(mid_card.evaluate('el => el.classList.contains("is-inline-expanded")'))

                # --- P0-4：repost/like 纯静态只读不冒泡 + 可交互按钮间距 >=10px 且 44px 热区不重叠 ---
                repost_el = quote_card.locator('[data-metric="repost"]')
                like_el = quote_card.locator('[data-metric="like"]')
                for metric_el in (repost_el, like_el):
                    self.assertEqual(metric_el.evaluate('el => getComputedStyle(el).cursor'), 'default')
                    self.assertIsNone(metric_el.get_attribute('role'))
                    self.assertIsNone(metric_el.get_attribute('aria-pressed'))
                    metric_el.click()
                    self.assertFalse(quote_card.evaluate('el => el.classList.contains("is-inline-expanded")'), '点静态计数不得冒泡展开卡片')
                    self.assertEqual(page.locator('#articleView.on').count(), 0)
                    self.assertFalse(metric_el.evaluate('el => el.classList.contains("is-liked")'))
                    self.assertFalse(page.locator('#toast').evaluate('el => el.classList.contains("on")'))

                # 底栏右侧可交互按钮（收藏/分享）间距 >=10px 且 44px 隐形热区互不重叠
                fav_box = quote_card.locator('[data-card-fav]').bounding_box()
                share_box = quote_card.locator('[data-card-share]').bounding_box()
                gap_px = share_box['x'] - (fav_box['x'] + fav_box['width'])
                self.assertGreaterEqual(gap_px, 10.0, f'收藏/分享视觉间距不足 10px: {gap_px}')
                fav_cx = fav_box['x'] + fav_box['width'] / 2
                share_cx = share_box['x'] + share_box['width'] / 2
                self.assertGreaterEqual((share_cx - 22.0) - (fav_cx + 22.0), 0.0, '收藏与分享 44px 热区不得重叠')

                # 左侧评论按钮 44px 热区不覆盖相邻 repost 静态计数
                reply_box_m = quote_card.locator('[data-metric="reply"]').bounding_box()
                repost_box_m = repost_el.bounding_box()
                reply_right_hit = reply_box_m['x'] + reply_box_m['width'] / 2 + max(reply_box_m['width'], 44.0) / 2
                self.assertLessEqual(reply_right_hit, repost_box_m['x'] + 1.0, '评论按钮 44px 热区不得压到转发计数')

                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)
                self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
