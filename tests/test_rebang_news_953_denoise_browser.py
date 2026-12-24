"""item:953 前端默认止噪 Playwright Chromium 端到端回归测试（100% 合成离线夹具）。

覆盖桌面 1440×900 与手机 390×844（深/浅双色）：
1. 博主「全部」(快刷) 默认不混入电报快讯，默认隐藏 X 纯他评（reply_to 非自回复）与纯转推，
   保留 X 原创帖、X 自回复与 X 引用推文（且 item:916 引用展开正常可用）；
2. 切到「X」平台列表默认仍隐藏纯他评与纯转推；点击一键开关或筛选抽屉开关可查看全部帖子；
   点击进入单个博主个人页时无需开开关即展示完整帖子（含他评与纯转推，零丢数据）；
3. 切到「电报」平台原位查看电报快讯，不破坏电报先图后文（item:933）与收藏功能；
4. 全程 0 JS/console 错误、0 横向溢出。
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

from rebang.site import builder

NOW = datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc)  # 北京时间 2026-12-24 12:00


def _svg(w: int, h: int, label: str = 'TG') -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        '<rect width="100%" height="100%" fill="#1B8FCB"/>'
        f'<text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" fill="#FFFFFF" font-size="18">{label}</text>'
        '</svg>'
    ).encode('utf-8')


def _build_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir = root / 'site'

    news = [{
        'id': 'bbc-world:953-n1', 'kind': 'news', 'channel': 'current',
        'source_id': 'bbc-world', 'source_name': 'BBC World',
        'title': '合成时事测试条目', 'summary': '合成摘要。', 'body': '合成正文。',
        'url': 'https://example.test/news/953-1',
        'published_at': (NOW - timedelta(minutes=2)).isoformat(),
        'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
    }]

    long_quote = '这是一段超过五十五字且包含多行换行的引用原帖正文，用于验证在 item:953 止噪上线后，item:916 的引用展开交互依然完全正常。\n第二行补充更多关键细节。\n第三行确认完整展开后可阅读全部内容。'
    posts = [
        # 电报快讯（带图片，用于验证不混入「全部」流、在「博主 → 电报」先图后文+可收藏）
        {
            'id': 'tnews365:953-tg1', 'kind': 'post', 'channel': None, 'source_id': 'tnews365', 'source_name': '竹新社',
            'title': '电报快讯测试一', 'summary': '电报快讯测试一正文内容。', 'body': '电报快讯测试一完整正文内容，足够长以打开详情页验证先图后文与收藏。' * 12,
            'url': 'https://t.me/tnews365/9531', 'published_at': (NOW - timedelta(minutes=1)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'image': {'url': 'https://img.test/tg-953.svg', 'width': 800, 'height': 500},
            'blogger': {'platform': 'telegram', 'handle': 'tnews365', 'display_name': '竹新社', 'avatar': None},
            'tg': {'views': 520, 'views_label': '520', 'reactions': [], 'comments_total': 0},
        },
        # X 原创帖
        {
            'id': 'x-karpathy:953-own', 'kind': 'post', 'channel': None, 'source_id': 'x-karpathy', 'source_name': 'Andrej Karpathy',
            'title': '', 'summary': '原创推文：今天分享一份全新的小模型训练笔记。', 'body': '原创推文：今天分享一份全新的小模型训练笔记。',
            'url': 'https://x.com/karpathy/status/95301', 'published_at': (NOW - timedelta(minutes=3)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {'platform': 'x', 'handle': 'karpathy', 'display_name': 'Andrej Karpathy', 'avatar': None, 'media': []},
        },
        # X 自回复（reply_to 自己：必须保留）
        {
            'id': 'x-karpathy:953-self', 'kind': 'post', 'channel': None, 'source_id': 'x-karpathy', 'source_name': 'Andrej Karpathy',
            'title': '', 'summary': '自回复补充：学习率预热建议设为 200 步。', 'body': '自回复补充：学习率预热建议设为 200 步。',
            'url': 'https://x.com/karpathy/status/95302', 'published_at': (NOW - timedelta(minutes=4)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {
                'platform': 'x', 'handle': 'karpathy', 'display_name': 'Andrej Karpathy', 'avatar': None, 'media': [],
                'reply_to': {'handle': 'Karpathy', 'text': '原创推文：今天分享一份全新的小模型训练笔记。', 'url': 'https://x.com/karpathy/status/95301'},
            },
        },
        # X 引用推文（带自己点评 + 长引用：必须保留且支持引用展开）
        {
            'id': 'x-simonw:953-quote', 'kind': 'post', 'channel': None, 'source_id': 'x-simonw', 'source_name': 'Simon Willison',
            'title': '', 'summary': '这篇实验报告值得通读。', 'body': '这篇实验报告值得通读。',
            'url': 'https://x.com/simonw/status/95303', 'published_at': (NOW - timedelta(minutes=5)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {
                'platform': 'x', 'handle': 'simonw', 'display_name': 'Simon Willison', 'avatar': None, 'media': [],
                'quote': {'handle': 'karpathy', 'display_name': 'Andrej Karpathy', 'text': long_quote, 'url': 'https://x.com/karpathy/status/95301'},
            },
        },
        # X 纯他评（reply_to 他人且不带 @ 前缀的较长回复：默认在全部/X 列表与桌面博主精选均隐藏，开开关或进个人页可见）
        {
            'id': 'x-karpathy:953-reply-other', 'kind': 'post', 'channel': None, 'source_id': 'x-karpathy', 'source_name': 'Andrej Karpathy',
            'title': '他评测试：确实如此，我也是这么测的',
            'summary': '确实如此，我也是这么测的，而且在多卡环境下复现非常稳定，这里展开写满一段以确认不会被旧 isContextlessAtReply 漏进桌面右侧博主精选。' * 6,
            'body': '确实如此，我也是这么测的，而且在多卡环境下复现非常稳定，这里展开写满一段以确认不会被旧 isContextlessAtReply 漏进桌面右侧博主精选。' * 6,
            'url': 'https://x.com/karpathy/status/95304', 'published_at': (NOW - timedelta(minutes=6)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {
                'platform': 'x', 'handle': 'karpathy', 'display_name': 'Andrej Karpathy', 'avatar': None, 'media': [],
                'reply_to': {'handle': 'simonw', 'text': '别人发的原推', 'url': 'https://x.com/simonw/status/95303'},
            },
        },
        # X 纯转推（quote.kind='forward'：默认在全部/X 列表隐藏，开开关或进个人页可见）
        {
            'id': 'x-karpathy:953-rt', 'kind': 'post', 'channel': None, 'source_id': 'x-karpathy', 'source_name': 'Andrej Karpathy',
            'title': '', 'summary': '', 'body': '',
            'url': 'https://x.com/karpathy/status/95305', 'published_at': (NOW - timedelta(minutes=7)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {
                'platform': 'x', 'handle': 'karpathy', 'display_name': 'Andrej Karpathy', 'avatar': None, 'media': [],
                'quote': {'kind': 'forward', 'handle': 'simonw', 'display_name': 'Simon Willison', 'text': '被纯转推的原帖正文。', 'url': 'https://x.com/simonw/status/95303'},
            },
        },
    ]

    for name, producer, items in (('ingest', 'ingest', news), ('bloggers', 'bloggers', posts)):
        (in_dir / f'{name}.json').write_text(
            json.dumps({'schema': 'rebang.items/1', 'producer': producer, 'generated_at': NOW.isoformat(), 'items': items}),
            encoding='utf-8',
        )
    (in_dir / 'hotsearch.json').write_text(
        json.dumps({'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': []}),
        encoding='utf-8',
    )
    with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report, **kw: None):
        builder.build(out_dir, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
    return out_dir


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class News953DenoiseBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = _build_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open_blogger(self, width: int, height: int, *, mobile: bool, scheme: str):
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
            if url.netloc == 'img.test':
                return route.fulfill(body=_svg(800, 500), content_type='image/svg+xml')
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
        page.locator('#blRows article[data-id="x-karpathy:953-own"]').wait_for(state='visible')
        return page, errors

    def test_denoise_x_and_telegram_across_desktop_mobile_and_themes(self):
        for w, h, mobile, scheme in ((1440, 900, False, 'light'), (390, 844, True, 'dark')):
            with self.subTest(viewport=f'{w}x{h}', scheme=scheme):
                page, errors = self._open_blogger(w, h, mobile=mobile, scheme=scheme)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)

                # 1) 博主「全部」流：电报不混入；X 原创/自回复/引用可见；X 纯他评与纯转推隐藏
                self.assertEqual(page.locator('#blRows article[data-id="tnews365:953-tg1"]').count(), 0)
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-own"]').count(), 1)
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-self"]').count(), 1)
                self.assertEqual(page.locator('#blRows article[data-id="x-simonw:953-quote"]').count(), 1)
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-reply-other"]').count(), 0)
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-rt"]').count(), 0)
                if not mobile:
                    guide_ids = page.locator('#readerGuideList [data-guide-id]').evaluate_all('els => els.map(e => e.dataset.guideId)')
                    self.assertNotIn('tnews365:953-tg1', guide_ids, '桌面「全部」博主精选不得泄漏电报快讯')
                    self.assertNotIn('x-karpathy:953-reply-other', guide_ids, '桌面「全部」博主精选默认不得泄漏 X 纯他评')
                    self.assertNotIn('x-karpathy:953-rt', guide_ids, '桌面「全部」博主精选默认不得泄漏 X 纯转推')
                    self.assertIn('x-karpathy:953-own', guide_ids)

                # 保留 item:916 引用原地展开
                quote_box = page.locator('#blRows article[data-id="x-simonw:953-quote"] .quote[data-ref="quote"]')
                quote_box.locator('[data-ref-toggle]').click()
                self.assertTrue(quote_box.evaluate('el => el.classList.contains("is-ref-expanded")'))

                # 2) 切到 X 平台列表：默认同样隐藏纯他评与纯转推；开关打开后可见；关闭后进博主个人页完整可见
                page.locator('#btnBlFilter').click()
                page.locator('#actSheet.on [data-filter-plat="x"]').click()
                page.locator('#blRows article[data-id="x-karpathy:953-own"]').wait_for(state='visible')
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-reply-other"]').count(), 0)
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-rt"]').count(), 0)
                if not mobile:
                    x_guide_ids = page.locator('#readerGuideList [data-guide-id]').evaluate_all('els => els.map(e => e.dataset.guideId)')
                    self.assertNotIn('x-karpathy:953-reply-other', x_guide_ids, '桌面「X」博主精选默认不得泄漏纯他评')
                    self.assertNotIn('x-karpathy:953-rt', x_guide_ids, '桌面「X」博主精选默认不得泄漏纯转推')

                page.locator('#blFilterLineNote').click()
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-reply-other"]').count(), 1)
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-rt"]').count(), 1)
                if not mobile:
                    x_guide_on = page.locator('#readerGuideList [data-guide-id]').evaluate_all('els => els.map(e => e.dataset.guideId)')
                    self.assertIn('x-karpathy:953-reply-other', x_guide_on, '开启显示全部回复后，桌面右侧博主精选应同步包含他评')
                    self.assertIn('x-karpathy:953-rt', x_guide_on, '开启显示全部回复后，桌面右侧博主精选应同步包含转推')

                page.locator('#blFilterLineNote').click()
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-reply-other"]').count(), 0)
                self.assertEqual(page.locator('#blRows article[data-id="x-karpathy:953-rt"]').count(), 0)
                if not mobile:
                    x_guide_off = page.locator('#readerGuideList [data-guide-id]').evaluate_all('els => els.map(e => e.dataset.guideId)')
                    self.assertNotIn('x-karpathy:953-reply-other', x_guide_off)
                    self.assertNotIn('x-karpathy:953-rt', x_guide_off)

                # 点击进入 Karpathy 个人页：无需开开关即可看全量帖子（含他评与纯转推）
                page.locator('#blRows article[data-id="x-karpathy:953-own"] .bl-name').click()
                page.locator('#blProfile:not([hidden])').wait_for(state='visible')
                page.locator('#blRows article[data-id="x-karpathy:953-reply-other"]').wait_for(state='visible')
                page.locator('#blRows article[data-id="x-karpathy:953-rt"]').wait_for(state='visible')
                if not mobile:
                    prof_guide_ids = page.locator('#readerGuideList [data-guide-id]').evaluate_all('els => els.map(e => e.dataset.guideId)')
                    self.assertIn('x-karpathy:953-reply-other', prof_guide_ids, '单博主主页右侧博主精选应展示完整帖子（含他评）')
                    self.assertIn('x-karpathy:953-rt', prof_guide_ids, '单博主主页右侧博主精选应展示完整帖子（含转推）')
                page.locator('[data-bl-back]').click()
                page.locator('#blProfile').wait_for(state='hidden')

                # 3) 切到「电报」平台：原位可见，打开详情验证先图后文 + 收藏按钮可用
                page.locator('#btnBlFilter').click()
                page.locator('#actSheet.on [data-filter-plat="telegram"]').click()
                tg_card = page.locator('#blRows article[data-id="tnews365:953-tg1"]')
                tg_card.wait_for(state='visible')
                tg_card.click()
                page.wait_for_selector('#articleView.on')
                # 电报先图后文（配图在 .t-body 之前）
                media_y = page.locator('#articleBody .media-grid, #articleBody .d-figure, #articleBody .art-body-zh img').first.bounding_box()['y']
                body_y = page.locator('#articleBody .t-body').first.bounding_box()['y']
                self.assertLess(media_y, body_y, '电报详情页必须保持先图后文')
                # 收藏按钮正常切换（桌面顶栏 #btnArtFav，手机底栏 #dFav）
                fav_btn = page.locator('#dFav' if mobile else '#btnArtFav')
                self.assertEqual(fav_btn.get_attribute('aria-pressed'), 'false')
                fav_btn.click()
                self.assertEqual(fav_btn.get_attribute('aria-pressed'), 'true')

                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)
                self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
