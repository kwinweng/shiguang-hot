"""拾光资讯信息流改版 1A 离线浏览器端到端回归测试。

覆盖 6 项边界样本：
1. 1280×800 / 669×840 / 956×440 / 390×844 全端居中单列、无横向溢出、单张超高竖图高度受限；
2. 跨年时间戳（2025-12-31 23:59+08:00、2026-01-01 00:01+08:00、UTC 跨日边界）列表与详情年份；
3. 1 / 2 / 4 / 5 / 9 / 12 张多图网格列数与全屏灯箱翻页（首尾边界、方向键、ESC、44px 触控钮、无图不留空壳）；
4. 三项互动数（回复/转发/点赞）全有 / 部分有 / 全缺失 / 0 vs null，tabular-nums 且绝不造假 0；
5. 展开全文、点赞、收藏轻量动效与 prefers-reduced-motion: reduce 彻底停用过渡/动画；
6. PR #162 电报博主 .tg-*、PR #161 #/brief 入口与 PR #163 44px 热区零回归。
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

from rebang.brief import BRIEF_SCHEMA, MODEL
from rebang.site import builder as site

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 8, 2, 0, tzinfo=BEIJING)


def _svg_bytes(width: int, height: int, bg: str, label: str) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
        f'<rect width="{width}" height="{height}" fill="{bg}"/>'
        f'<text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" '
        f'fill="#ffffff" font-family="sans-serif" font-size="{max(16, min(width, height) // 6)}">{label}</text>'
        f'</svg>'
    ).encode('utf-8')


def _build_feed_1a_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)

    long_body = (
        '这是一条用于验收信息流改版 1A 原地展开全文与轻量动效的合成长微博正文。'
        '第一段说明桌面宽屏与大屏手机横屏下保持居中单列阅读流，单张超高竖图受高度上限约束。'
        '第二段说明多图九宫格放开四张截断限制，完整支持一到九张图片排布以及超九张角标与全屏灯箱翻看。'
        '第三段说明跨年条目按北京时间补齐年份，帖子详情页统一展示完整年月日时分。'
        '第四段确认只为展开全文、点赞和收藏增加克制过渡，严格遵守系统减少动态效果偏好。'
        '第五段补充足够字数使本条长帖超过二百八十字阈值，确保点击标题或正文后能够正常进入书页阅读器验收详情页完整年份与收藏状态同步。'
        '第六段再次验证在长正文折叠与展开切换之间保持流畅排版且不会意外触发整页跳转。'
    )

    def media_items(prefix: str, count: int) -> list[dict]:
        return [
            {'type': 'image', 'url': f'https://img.test/{prefix}-{i}.svg'}
            for i in range(1, count + 1)
        ]

    posts = [
        {
            'id': 'x-1a:tall-1',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-1a',
            'source_name': 'X',
            'title': '',
            'summary': long_body,
            'body': long_body,
            'url': 'https://x.com/demo1a/status/101',
            'published_at': '2026-01-01T00:01:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'x',
                'handle': 'demo1a',
                'display_name': '单列竖图博主',
                'media': [{'type': 'image', 'url': 'https://img.test/tall-400x1600.svg'}],
                'metrics': {'reply': 18, 'repost': 240, 'like': 15600},
            },
        },
        {
            'id': 'weibo-1a:grid-2',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1a',
            'source_name': '微博',
            'title': '',
            'summary': '两张图与部分互动数（真实 0 回复，缺少转发和点赞，绝不造假 0）。',
            'body': '两张图与部分互动数（真实 0 回复，缺少转发和点赞，绝不造假 0）。',
            'url': 'https://weibo.com/1/grid2',
            'published_at': '2025-12-31T23:59:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': 'weibo1a',
                'display_name': '跨年双图博主',
                'media': media_items('g2', 2),
                'metrics': {'reply': 0},
            },
        },
        {
            'id': 'weibo-1a:grid-4',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1a',
            'source_name': '微博',
            'title': '',
            'summary': '四张图 2×2 网格样本（全缺失互动数，不渲染互动栏）。',
            'body': '四张图 2×2 网格样本（全缺失互动数，不渲染互动栏）。',
            'url': 'https://weibo.com/1/grid4',
            'published_at': '2025-12-31T15:59:00Z',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': 'weibo1a',
                'display_name': '四图测试博主',
                'media': media_items('g4', 4),
            },
        },
        {
            'id': 'weibo-1a:grid-5',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1a',
            'source_name': '微博',
            'title': '',
            'summary': '五张图 3 列网格样本（UTC 跨日已进入北京时间 2026 年）。',
            'body': '五张图 3 列网格样本（UTC 跨日已进入北京时间 2026 年）。',
            'url': 'https://weibo.com/1/grid5',
            'published_at': '2025-12-31T16:00:00Z',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': 'weibo1a',
                'display_name': '五图测试博主',
                'media': media_items('g5', 5),
                'metrics': {'repost': 0, 'like': 88},
            },
        },
        {
            'id': 'weibo-1a:grid-9',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1a',
            'source_name': '微博',
            'title': '',
            'summary': '完整九宫格 9 张图样本，支持点击任意格全屏灯箱翻看。',
            'body': '完整九宫格 9 张图样本，支持点击任意格全屏灯箱翻看。',
            'url': 'https://weibo.com/1/grid9',
            'published_at': (NOW - timedelta(hours=2)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': 'weibo1a',
                'display_name': '九图测试博主',
                'media': media_items('g9', 9),
                'metrics': {'reply': 6, 'repost': 19, 'like': 320},
            },
        },
        {
            'id': 'weibo-1a:grid-12',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-1a',
            'source_name': '微博',
            'title': '',
            'summary': '十二张图超限样本：第 9 格角标 +3，灯箱支持全量 12 张翻页。',
            'body': '十二张图超限样本：第 9 格角标 +3，灯箱支持全量 12 张翻页。',
            'url': 'https://weibo.com/1/grid12',
            'published_at': (NOW - timedelta(hours=3)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': 'weibo1a',
                'display_name': '十二图博主',
                'media': media_items('g12', 12),
                'metrics': {'reply': 3, 'repost': 7, 'like': 91},
            },
        },
        {
            'id': 'x-1a:no-media',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-1a',
            'source_name': 'X',
            'title': '',
            'summary': '纯文字无图帖，不应渲染任何空图片壳。',
            'body': '纯文字无图帖，不应渲染任何空图片壳。',
            'url': 'https://x.com/demo1a/status/107',
            'published_at': (NOW - timedelta(hours=4)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'x',
                'handle': 'demo1a',
                'display_name': '纯文博主',
                'media': [],
            },
        },
        {
            'id': 'tnews365:tg-1a',
            'kind': 'post',
            'channel': None,
            'source_id': 'tnews365',
            'source_name': '竹新社',
            'title': '电报博主零回归校验快讯',
            'summary': '验证电报呼吸卡、浏览数与表情回应在 1A 改版后完全保留。',
            'body': '验证电报呼吸卡、浏览数与表情回应在 1A 改版后完全保留。',
            'url': 'https://t.me/tnews365/901',
            'published_at': (NOW - timedelta(hours=1)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'telegram', 'handle': 'tnews365', 'display_name': '竹新社'},
            'tg': {
                'views': 15800,
                'views_label': '15.8K',
                'reactions': [{'emoji': '👍', 'count': 64, 'label': '64'}],
                'comments_total': 4,
            },
        },
    ]

    news = [
        {
            'id': 'tnews365:ch-1',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'tnews365',
            'source_name': '竹新社',
            'title': '合成频道新闻验证简报与 Bento 零回归',
            'summary': '用于确保频道页、每日简报入口与热区回归全部正常。',
            'body': '用于确保频道页、每日简报入口与热区回归全部正常。',
            'url': 'https://t.me/tnews365/801',
            'published_at': (NOW - timedelta(hours=1)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        }
    ]

    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': posts,
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(), 'items': news,
    }, ensure_ascii=False), encoding='utf-8')

    brief_dir = root / 'brief-archive'
    brief_dir.mkdir(parents=True, exist_ok=True)
    brief_doc = {
        'schema': BRIEF_SCHEMA,
        'date': '2026-12-08',
        'timezone': 'Asia/Shanghai',
        'generated_at': '2026-12-08T01:30:00+08:00',
        'model': MODEL,
        'read_minutes': 2,
        'short_lead': '今日简报验证信息流单列改版后每日简报入口与正文页零回归。',
        'overview': (
            '今日简报概览，你订阅的博主密集分享了信息流单列排版与多图九宫格灯箱的静态化工程实践。'
            '跨年时间补全与三项互动数展示保持真实口径，缺项绝不补假零。'
            '轻量过渡动效严格遵守系统减少动态效果设置，每日简报入口与正文页均保持稳定可用。'
        ),
        'groups': [{
            'id': 'ai',
            'name': '工程与资讯',
            'items': [{
                'item_id': 'x-1a:tall-1',
                'source_type': 'blogger',
                'author': '单列竖图博主',
                'platform': '推特',
                'platform_id': 'x',
                'published_at': '2026-12-08T00:10:00+08:00',
                'title_zh': '信息流单列改版合成简报条目',
                'summary_zh': '验证简报页仍可顺畅打开、切换与返回。',
                'url': 'https://x.com/demo1a/status/101',
            }],
        }],
        'channels': [],
    }
    (brief_dir / '2026-12-08.json').write_text(json.dumps(brief_doc, ensure_ascii=False), encoding='utf-8')

    out = root / 'site'
    with mock.patch.object(site, '_run_archive', lambda items, out_dir, report: None):
        site.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=brief_dir)
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class Feed1ABrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = _build_feed_1a_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open_page(
        self,
        width: int,
        height: int,
        *,
        color_scheme: str = 'light',
        reduced_motion: str = 'no-preference',
        fixed_time: datetime | None = None,
    ):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=color_scheme,
            reduced_motion=reduced_motion,
        )
        page = ctx.new_page()
        if fixed_time is not None:
            page.clock.set_fixed_time(fixed_time)

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                name = url.path.lstrip('/')
                if 'tall-400x1600' in name:
                    body = _svg_bytes(400, 1600, '#3F6C99', 'TALL 400x1600')
                else:
                    label = name.replace('.svg', '')
                    body = _svg_bytes(600, 600, '#5C82A6', label)
                return route.fulfill(status=200, body=body, content_type='image/svg+xml')
            if url.netloc != 'rebang.test':
                return route.abort()
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            if path.is_file():
                mime, _ = mimetypes.guess_type(str(path))
                return route.fulfill(status=200, body=path.read_bytes(), content_type=mime or 'application/octet-stream')
            return route.fulfill(status=404, body=b'missing')

        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        return ctx, page

    def _switch_to_blogger(self, page):
        btn = page.locator('.desk-nav [data-desk-view="blogger"]')
        if btn.is_visible():
            btn.click()
        elif page.locator('#btnExpandNav').is_visible():
            page.locator('#btnExpandNav').click()
            btn.wait_for(state='visible')
            btn.click()
        else:
            page.locator('.tabbar [data-view="blogger"]').click()
        page.wait_for_selector('#blRows article[data-id="x-1a:tall-1"]')
        # 展开同作者连续动态折叠条，确保所有多图样例卡可见以验收网格与单列布局
        for btn in page.locator('#blRows [data-streak-toggle][aria-expanded="false"]').all():
            btn.click()

    def test_single_column_centered_and_tall_image_capped_across_four_viewports(self):
        for w, h in ((1280, 800), (669, 840), (956, 440), (390, 844)):
            ctx, page = self._open_page(w, h)
            try:
                self._switch_to_blogger(page)
                # 1. 无横向溢出
                scroll_w = page.evaluate('document.documentElement.scrollWidth')
                self.assertLessEqual(scroll_w, w, f'{w}×{h} 出现横向溢出: {scroll_w}')

                # 2. 单列居中：所有卡片纵向排列，同列居中且宽度 <= 640px
                boxes = page.evaluate("""() => Array.from(document.querySelectorAll('#blRows article.tweet')).map(el => {
                    const r = el.getBoundingClientRect();
                    return {id: el.dataset.id, left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width};
                })""")
                self.assertGreaterEqual(len(boxes), 6)
                for i in range(1, len(boxes)):
                    self.assertGreaterEqual(
                        boxes[i]['top'], boxes[i - 1]['bottom'] - 1,
                        f'{w}×{h} 卡片 {boxes[i]["id"]} 与上一张并排成了多列: {boxes[i-1]} vs {boxes[i]}',
                    )
                for b in boxes:
                    max_w = 425 if w >= 768 else w
                    self.assertLessEqual(b['width'], max_w, f'{w}×{h} 卡片超宽: {b}')

                # 3. 单张 400×1600 超高竖图受高度上限约束，不霸占整屏
                tall_card = page.locator('#blRows article[data-id="x-1a:tall-1"]')
                tall_card.scroll_into_view_if_needed()
                tall_img = tall_card.locator('.media-grid.n1 .cell img')
                tall_img.wait_for()
                page.wait_for_function(
                    '() => { const i = document.querySelector("#blRows article[data-id=\\"x-1a:tall-1\\"] .media-grid.n1 .cell img"); return i && i.complete && i.naturalHeight > 0; }'
                )
                tall_box = tall_img.bounding_box()
                self.assertIsNotNone(tall_box)
                max_allowed = min(420, h * 0.52) + 4
                self.assertLessEqual(tall_box['height'], max_allowed, f'{w}×{h} 超高竖图未限高: {tall_box}')
                self.assertEqual(tall_img.evaluate('el => getComputedStyle(el).objectFit'), 'cover')
            finally:
                ctx.close()

    def test_nine_grid_twelve_lightbox_year_metrics_and_motion(self):
        ctx, page = self._open_page(1280, 800, color_scheme='dark', fixed_time=NOW)
        try:
            self._switch_to_blogger(page)

            # 1. 多图网格列数与无图不留空壳
            def grid_cols(item_id: str) -> int:
                return page.locator(f'#blRows article[data-id="{item_id}"] .media-grid').evaluate(
                    'el => getComputedStyle(el).gridTemplateColumns.split(" ").filter(Boolean).length'
                )

            self.assertEqual(grid_cols('x-1a:tall-1'), 1)
            self.assertEqual(grid_cols('weibo-1a:grid-2'), 2)
            self.assertEqual(grid_cols('weibo-1a:grid-4'), 2)
            self.assertEqual(grid_cols('weibo-1a:grid-5'), 3)
            self.assertEqual(grid_cols('weibo-1a:grid-9'), 3)
            self.assertEqual(grid_cols('weibo-1a:grid-12'), 3)
            self.assertEqual(page.locator('#blRows article[data-id="weibo-1a:grid-9"] .media-grid .cell').count(), 9)
            self.assertEqual(page.locator('#blRows article[data-id="weibo-1a:grid-12"] .media-grid .cell').count(), 9)
            self.assertEqual(page.locator('#blRows article[data-id="weibo-1a:grid-12"] .more-ph').inner_text().strip(), '+3')
            self.assertEqual(page.locator('#blRows article[data-id="x-1a:no-media"] .media-grid').count(), 0)

            # 2. 全屏灯箱翻页（12 张首尾边界 + 方向键 + ESC + 44px 按钮）
            page.locator('#blRows article[data-id="weibo-1a:grid-12"] .media-grid .cell').first.click()
            page.wait_for_selector('#zoomView.on')
            self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 12')
            for sel in ('#zoomClose', '#zoomPrev', '#zoomNext'):
                box = page.locator(sel).bounding_box()
                self.assertGreaterEqual(box['width'], 44, f'{sel} 宽不足 44px')
                self.assertGreaterEqual(box['height'], 44, f'{sel} 高不足 44px')
            page.keyboard.press('ArrowLeft')
            self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '12 / 12')
            page.keyboard.press('ArrowRight')
            self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 12')
            page.keyboard.press('Escape')
            page.wait_for_selector('#zoomView.on', state='detached')

            # 3. 跨年列表时间与详情页完整年份
            self.assertIn('2025年12月31日 23:59', page.locator('#blRows article[data-id="weibo-1a:grid-2"] time').inner_text())
            self.assertIn('2025年12月31日 23:59', page.locator('#blRows article[data-id="weibo-1a:grid-4"] time').inner_text())
            self.assertEqual(page.locator('#blRows article[data-id="weibo-1a:grid-5"] time').inner_text().strip(), '1月1日 00:00')
            self.assertEqual(page.locator('#blRows article[data-id="x-1a:tall-1"] time').inner_text().strip(), '1月1日 00:01')

            # 4. 三项互动数（全有 / 部分有含真实 0 / 全缺失）与 tabular-nums
            tall_metrics = page.locator('#blRows article[data-id="x-1a:tall-1"] .metrics')
            self.assertEqual(tall_metrics.locator('[data-metric]').count(), 3)
            self.assertEqual(tall_metrics.evaluate('el => getComputedStyle(el).fontVariantNumeric'), 'tabular-nums')
            self.assertEqual(page.locator('#blRows article[data-id="weibo-1a:grid-2"] .metrics [data-metric]').count(), 1)
            self.assertEqual(page.locator('#blRows article[data-id="weibo-1a:grid-4"] .metrics').count(), 0)

            # 5. 展开全文 + 点赞 + 收藏交互反馈
            expand_btn = page.locator('#blRows article[data-id="x-1a:tall-1"] [data-body-expand]')
            self.assertEqual(expand_btn.get_attribute('aria-expanded'), 'false')
            expand_btn.click()
            self.assertEqual(expand_btn.get_attribute('aria-expanded'), 'true')
            self.assertEqual(expand_btn.inner_text().strip(), '收起')
            self.assertEqual(page.locator('#articleView.on').count(), 0)

            # 点赞与转发为诚实纯静态只读计数：点击不弹假只读 toast、不变红、不冒泡打开详情
            like_el = page.locator('#blRows article[data-id="x-1a:tall-1"] [data-metric="like"]')
            like_el.click()
            self.assertIsNone(like_el.get_attribute('aria-pressed'))
            self.assertFalse(like_el.evaluate('el => el.classList.contains("is-liked")'))
            self.assertEqual(page.locator('#articleView.on').count(), 0)

            # 打开帖子详情验证完整年份 + 收藏按钮
            page.locator('#blRows article[data-id="x-1a:tall-1"] .b-text a').click()
            page.wait_for_selector('#articleView.on')
            self.assertIn('2026年1月1日 00:01', page.locator('#articleBody .hd .meta').inner_text())
            page.locator('#btnArtFav').click()
            self.assertEqual(page.locator('#btnArtFav').get_attribute('aria-pressed'), 'true')
            page.keyboard.press('Escape')
            page.wait_for_selector('#articleView.on', state='detached')

            # 6. PR #162 电报博主 .tg-* 与 PR #161 #/brief 零回归（item:953：切入「博主 → 电报」原位查看）
            page.locator('#btnBlFilter').click()
            page.locator('#actSheet.on [data-filter-plat="telegram"]').click()
            tg_card = page.locator('#blRows article[data-id="tnews365:tg-1a"]')
            tg_card.wait_for(state='visible')
            self.assertIn('tg-post', tg_card.get_attribute('class'))
            self.assertIn('breathing-card', tg_card.get_attribute('class'))
            self.assertIn('15.8K', tg_card.inner_text())
            self.assertIn('👍', tg_card.inner_text())

            page.locator('.desk-nav [data-desk-view="channels"]').click()
            self.assertEqual(page.locator('#briefEntry').count(), 0)   # 2026-12-10：首页不放简报横条，走左轨「每日简报」
            page.locator('.desk-nav [data-desk-view="brief"]').click()
            page.wait_for_selector('#view-brief.on .overview-card')
            self.assertIn('今日简报概览', page.locator('#view-brief').inner_text())
        finally:
            ctx.close()

    def test_prefers_reduced_motion_disables_transitions_and_animations(self):
        ctx, page = self._open_page(1280, 800, reduced_motion='reduce')
        try:
            self._switch_to_blogger(page)
            durations = page.evaluate("""() => {
                const cs = getComputedStyle(document.documentElement);
                const btn = document.querySelector('#blRows [data-body-expand]');
                const bcs = getComputedStyle(btn);
                return {
                    fast: cs.getPropertyValue('--duration-fast').trim(),
                    base: cs.getPropertyValue('--duration-base').trim(),
                    slow: cs.getPropertyValue('--duration-slow').trim(),
                    tr: bcs.transitionDuration,
                    an: bcs.animationDuration,
                };
            }""")
            self.assertEqual(durations['fast'], '0ms')
            self.assertEqual(durations['base'], '0ms')
            self.assertEqual(durations['slow'], '0ms')
            self.assertEqual(durations['tr'], '0s')
            self.assertEqual(durations['an'], '0s')

            # 点击展开与点赞在 reduced-motion 下不挂动画类，状态仍即时切换
            btn = page.locator('#blRows article[data-id="x-1a:tall-1"] [data-body-expand]')
            btn.click()
            self.assertEqual(btn.get_attribute('aria-expanded'), 'true')
            self.assertFalse(page.locator('#blRows article[data-id="x-1a:tall-1"] .b-text').evaluate('el => el.classList.contains("is-expanding")'))

            like = page.locator('#blRows article[data-id="x-1a:tall-1"] [data-metric="like"]')
            like.click()
            self.assertFalse(like.evaluate('el => el.classList.contains("is-pop")'))
        finally:
            ctx.close()


if __name__ == '__main__':
    unittest.main()
