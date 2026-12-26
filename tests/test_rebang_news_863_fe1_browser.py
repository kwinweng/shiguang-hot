"""item:863 组合 A+C 第一棒底座浏览器回归测试（390×844 / 844×390 / 1440×900 深浅双模，纯合成样本）。"""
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
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=BJT)


def _svg_image(w: int, h: int, bg: str, fg: str, label: str) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<rect width="{w}" height="{h}" fill="{bg}"/>'
        f'<text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" '
        f'fill="{fg}" font-family="sans-serif" font-size="16" font-weight="700">{label}</text>'
        '</svg>'
    ).encode('utf-8')


def build_fe1_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    long_paras = [
        f'第 {i} 段深度正文：验证长文卡进入书页阅读器后的排版、连读与触屏键盘提示隐藏。' * 2
        for i in range(1, 14)
    ]
    long_body = '\n\n'.join(long_paras)
    wall_title = '当中国品牌开始替代进口时，重做一台咖啡机。' + '异常灌入标题字段的公众号超长正文内容用来测试标题两行强制截断兜底。' * 25

    news_items = [
        {
            'id': f'dw-world:n-{i}',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'dw-world',
            'source_name': 'DW World',
            'title': f'时事合成焦点新闻 #{i + 1}',
            'summary': f'时事合成新闻摘要 #{i + 1}。',
            'body': long_body,
            'url': f'https://example.test/news/{i}',
            'published_at': (NOW - timedelta(minutes=10 * (i + 1))).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        }
        for i in range(3)
    ]

    blogger_items = [
        # 1) 推特短帖（<280 字且无正文块）+ 坏外链单图（验证原地展开与外链占位不塌成细线）
        {
            'id': 'x-dotey:short-1',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-dotey',
            'source_name': '宝玉',
            'title': '',
            'summary': '这是一条简短推特动态，点击应当原地展开全文与评论，绝不打开整页书页阅读器。',
            'body': '这是一条简短推特动态，点击应当原地展开全文与评论，绝不打开整页书页阅读器。附带链接 https://example.test/thread',
            'url': 'https://x.com/dotey/status/1001',
            'published_at': (NOW - timedelta(minutes=5)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'x',
                'handle': 'dotey',
                'display_name': '宝玉',
                'metrics': {'reply': 18, 'repost': 42, 'like': 310},
                'comments': [{'display_name': '读者甲', 'handle': 'reader_a', 'like': 25, 'text': '原地展开太顺手了！'}],
            },
        },
        {
            'id': 'x-broken:img-1',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-broken',
            'source_name': '外链图测试',
            'title': '',
            'summary': '附带一张外链加载失败的单图，验证绝不塌成细线。',
            'body': '附带一张外链加载失败的单图，验证绝不塌成细线。',
            'url': 'https://x.com/broken/status/1002',
            'published_at': (NOW - timedelta(minutes=8)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'x',
                'handle': 'broken',
                'display_name': '外链图测试',
                'media': [{'type': 'image', 'url': 'https://rebang.test/broken-img/fail.png'}],
            },
        },
        # 2) 电报短帖（带表情+浏览+评论，验证列表卡取消 3 层尾巴，仅 1 行灰字互动）
        {
            'id': 'tnews365:tg-1',
            'kind': 'post',
            'channel': None,
            'source_id': 'tnews365',
            'source_name': '竹新社',
            'title': '电报单行互动测试',
            'summary': '验证电报动态卡精简为单行灰字互动，不堆叠三层尾巴。',
            'body': '验证电报动态卡精简为单行灰字互动，不堆叠三层尾巴。',
            'url': 'https://t.me/tnews365/1',
            'published_at': (NOW - timedelta(minutes=12)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'telegram', 'handle': 'tnews365', 'display_name': '竹新社'},
            'tg': {
                'views': 18500,
                'views_label': '18.5K',
                'comments_total': 2,
                'reactions': [{'emoji': '👍', 'count': 68, 'label': '68'}],
                'comments': [{'id': 1, 'display_name': '电报读者', 'text': '展开后就能直接看电报评论。', 'published_at': (NOW - timedelta(minutes=10)).isoformat()}],
            },
        },
        # 3) 微博短帖（带热评，列表卡取消堆叠热评框，原地展开可见热评）
        {
            'id': 'weibo-demo:wb-1',
            'kind': 'post',
            'channel': None,
            'source_id': 'weibo-demo',
            'source_name': '微博博主',
            'title': '',
            'summary': '一条精简微博动态，目标卡高 120–160px。',
            'body': '一条精简微博动态，目标卡高 120–160px。',
            'url': 'https://weibo.com/10001/1',
            'published_at': (NOW - timedelta(minutes=16)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'weibo',
                'handle': '10001',
                'display_name': '微博博主',
                'metrics': {'reply': 12, 'repost': 5, 'like': 88},
                'comments': [{'display_name': '微博热评者', 'handle': '9001', 'like': 55, 'is_hot': True, 'text': '精简卡片爽多了！'}],
            },
        },
        # 4) 即刻短帖
        {
            'id': 'jike-demo:jk-1',
            'kind': 'post',
            'channel': None,
            'source_id': 'jike-demo',
            'source_name': '少楠',
            'title': '',
            'summary': '明天见，即刻十六字短帖。',
            'body': '明天见，即刻十六字短帖。',
            'url': 'https://m.okjike.com/originalPosts/1',
            'published_at': (NOW - timedelta(minutes=18)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'jike', 'handle': 'shaonan', 'display_name': '少楠'},
        },
        # 5) 公众号：1104 字文字墙 + 同篇 3 个不同 ID（MacTalk / MacTalk（池建强））+ 72×72 封面 + 阅读时长
        {
            'id': 'wechat-mactalk:MP_WXS_A1',
            'kind': 'post',
            'channel': None,
            'source_id': 'wechat-mactalk',
            'source_name': 'MacTalk',
            'title': wall_title,
            'summary': wall_title,
            'body': long_body,
            'image': {'url': 'https://rebang.test/synth-img/cover-wx.svg', 'width': 400, 'height': 400},
            'blocks': [{'type': 'p', 'text': p} for p in long_paras],
            'url': 'https://mp.weixin.qq.com/s/demo-a1',
            'published_at': (NOW - timedelta(minutes=20)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'wechat', 'handle': 'mactalk', 'display_name': 'MacTalk'},
        },
        {
            'id': 'wechat-mactalk:MP_WXS_B2',
            'kind': 'post',
            'channel': None,
            'source_id': 'wechat-mactalk',
            'source_name': 'MacTalk（池建强）',
            'title': '当中国品牌开始替代进口时，重做一台咖啡机',
            'summary': '重复入库的同一篇公众号文章 B2。',
            'body': long_body,
            'url': 'https://mp.weixin.qq.com/s/demo-b2',
            'published_at': (NOW - timedelta(minutes=22)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'wechat', 'handle': 'mactalk_dup', 'display_name': 'MacTalk（池建强）'},
        },
        {
            'id': 'wechat-mactalk:__biz_C3',
            'kind': 'post',
            'channel': None,
            'source_id': 'wechat-mactalk',
            'source_name': 'MacTalk',
            'title': '当中国品牌开始替代进口时，重做一台咖啡机',
            'summary': '重复入库的同一篇公众号文章 C3。',
            'body': long_body,
            'url': 'https://mp.weixin.qq.com/s/demo-c3',
            'published_at': (NOW - timedelta(minutes=23)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'wechat', 'handle': 'mactalk', 'display_name': 'MacTalk'},
        },
        # 6) 油管视频卡（16:9 缩略图 + duration_ms 时长角标，不显示阅读时长）
        {
            'id': 'yt-karpathy:v1',
            'kind': 'post',
            'channel': None,
            'source_id': 'yt-karpathy',
            'source_name': 'Andrej Karpathy',
            'title': '从零手写一个 Tokenizer 完整教学',
            'summary': '油管视频简介，绝不应显示约 1 分钟阅读时长。',
            'body': '油管视频简介，绝不应显示约 1 分钟阅读时长。',
            'url': 'https://www.youtube.com/watch?v=zduSFxRajkE',
            'published_at': (NOW - timedelta(minutes=25)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': 'youtube',
                'handle': 'karpathy',
                'display_name': 'Andrej Karpathy',
                'media': [{
                    'type': 'youtube',
                    'url': 'https://www.youtube-nocookie.com/embed/zduSFxRajkE',
                    'preview_url': 'https://rebang.test/synth-img/yt-thumb.svg',
                    'duration_ms': 1122000,  # 18:42
                }],
            },
        },
        # 7) 独立博客长文（验证长文卡 + 书页阅读器 + 连读下一篇）
        {
            'id': 'blog-demo:b1',
            'kind': 'post',
            'channel': None,
            'source_id': 'blog-demo',
            'source_name': '独立博客观察',
            'title': '独立博客长文样本 A',
            'summary': '长文卡片摘要预览，点击进入书页阅读器。',
            'body': long_body,
            'image': {'url': 'https://rebang.test/synth-img/cover-blog.svg', 'width': 400, 'height': 400},
            'blocks': [{'type': 'p', 'text': p} for p in long_paras],
            'url': 'https://blog.example.test/post/1',
            'published_at': (NOW - timedelta(minutes=30)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'blog', 'handle': 'blog-demo', 'display_name': '独立博客观察'},
        },
    ]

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

    # 故意把 briefs 写入，验证横屏手机和博主视图右侧空态绝不摆无关「今日简报导读」
    brief_dir = root / 'brief'
    brief_dir.mkdir(parents=True, exist_ok=True)
    today_str = NOW.strftime('%Y-%m-%d')
    (brief_dir / 'index.json').write_text(json.dumps({
        'schema': 'rebang.brief-index/1',
        'today': today_str,
        'latest_date': today_str,
        'dates': [today_str],
    }, ensure_ascii=False), encoding='utf-8')
    (brief_dir / f'{today_str}.json').write_text(json.dumps({
        'schema': 'rebang.brief/1',
        'date': today_str,
        'overview': '今日简报总览测试。',
        'channels': [{'slug': 'current', 'name': '时事', 'items': [{'item_id': 'dw-world:n-0', 'title_zh': '今日简报无关条目', 'source': 'DW World'}]}],
        'groups': [],
    }, ensure_ascii=False), encoding='utf-8')

    out = root / 'site'
    with mock.patch.object(site, '_run_archive', lambda items, out_dir, report: None):
        site.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=brief_dir)

    # 刻意把 bloggers.json 里 platforms 顺序打乱，验证前端双端仍统一按 orderBloggerPlatforms 排序
    bl_idx_path = out / 'data/bloggers.json'
    bl_idx = json.loads(bl_idx_path.read_text(encoding='utf-8'))
    bl_idx['platforms'] = list(reversed(bl_idx['platforms']))
    bl_idx_path.write_text(json.dumps(bl_idx, ensure_ascii=False), encoding='utf-8')
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class News863Fe1DesignBaseBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = build_fe1_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open(self, width: int, height: int, *, color_scheme: str = 'light', touch: bool | None = None):
        is_touch = (width < 768 or height <= 520) if touch is None else touch
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=color_scheme,
            is_mobile=is_touch and width < 768,
            has_touch=is_touch,
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        errors: list[str] = []
        page.on('pageerror', lambda e: errors.append(str(e)))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            if url.path.startswith('/broken-img/'):
                return route.fulfill(status=404, body=b'not found')
            if url.path.startswith('/synth-img/'):
                label = url.path.rsplit('/', 1)[-1].replace('.svg', '').upper()[:8]
                w, h = (480, 270) if 'yt' in label.lower() else (240, 240)
                return route.fulfill(status=200, body=_svg_image(w, h, '#E8EEF5', '#2563EB', label), content_type='image/svg+xml')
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

    def test_1_mobile_390x844_light_dark_cards_dedup_inline_expand_broken_img_touch_kbd(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page, errors = self._open(390, 844, color_scheme=scheme, touch=True)
                page.locator('.tabbar button[data-view="blogger"]').click()
                page.locator('#blRows .tweet.brow').first.wait_for(state='visible')

                # 双端平台顺序统一走 orderBloggerPlatforms（筛选抽屉内校验，尽管 JSON 刻意倒序）
                page.locator('#btnBlFilter').click()
                page.locator('#actSheet.on [data-filter-plat]').first.wait_for(state='visible')
                chip_plats = page.evaluate("() => Array.from(document.querySelectorAll('#actSheet [data-filter-plat]'), e => e.dataset.filterPlat)")
                self.assertEqual(chip_plats, ['all', 'x', 'telegram', 'weibo', 'jike', 'wechat', 'youtube', 'blog'])
                # 统计行诚实标示「已加载 X / 共 Y 条」
                stat_txt = page.locator('#actSheet .drawer-head small').inner_text().strip()
                self.assertRegex(stat_txt, r'^已加载 \d+ / 共 \d+ 条 · \d+ 未读$')
                page.locator('#actSheet [data-act="x"]').click()
                page.wait_for_selector('#actSheet.on', state='detached')

                # 动态卡取消 3 层尾巴，紧凑 1 行灰字互动，高度在合理紧凑范围
                wb_card = page.locator('#blRows article[data-id="weibo-demo:wb-1"]')
                self.assertEqual(wb_card.get_attribute('data-card-kind'), 'feed')
                self.assertEqual(wb_card.locator('.hot-cmt').count(), 0)
                wb_h = wb_card.bounding_box()['height']
                self.assertLessEqual(wb_h, 175, f'动态卡过高: {wb_h}px')

                # item:953：电报不混入「全部」流，切到「博主 → 电报」校验 .bl-tg-meta 紧凑单行灰字互动
                page.locator('#btnBlFilter').click()
                page.locator('#actSheet.on [data-filter-plat="telegram"]').click()
                tg_card = page.locator('#blRows article[data-id="tnews365:tg-1"]')
                tg_card.wait_for(state='visible')
                self.assertEqual(tg_card.locator('.tg-stats').count(), 0)
                self.assertEqual(tg_card.locator('.bl-tg-meta').count(), 1)
                page.locator('#blActiveFilter[data-bl-clear-plat]').click()
                page.locator('#blRows article[data-id="weibo-demo:wb-1"]').wait_for(state='visible')

                # 外链单图加载失败：不塌成细线（≥120px）且渲染诚实占位 + 重试钮
                broken_cell = page.locator('#blRows article[data-id="x-broken:img-1"] .media-grid.n1 .cell')
                broken_cell.scroll_into_view_if_needed()
                page.locator('#blRows article[data-id="x-broken:img-1"] .cell.is-broken .media-fallback').wait_for(state='visible', timeout=5000)
                self.assertGreaterEqual(broken_cell.bounding_box()['height'], 120)
                self.assertEqual(broken_cell.locator('[data-media-retry]').count(), 1)

                # 短帖原地展开全文与评论，不打开整页书页阅读器
                short_card = page.locator('#blRows article[data-id="x-dotey:short-1"]')
                short_card.scroll_into_view_if_needed()
                short_card.locator('.b-text a').click()
                short_card.locator('[data-inline-detail]').wait_for(state='visible')
                self.assertIn('原地展开太顺手了', short_card.locator('[data-inline-detail]').inner_text())
                self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
                self.assertTrue(short_card.evaluate('el => el.classList.contains("read")'))
                short_card.locator('[data-inline-collapse]').click()
                self.assertEqual(short_card.locator('[data-inline-detail]').count(), 0)

                # 切公众号单平台：去掉重复平台小字 + 同篇 3 个异 ID 合并为 1 条 + 1104 字文字墙截断 + 72×72 封面 + 阅读时长
                page.locator('#btnBlFilter').click()
                page.locator('#actSheet [data-filter-plat="wechat"]').click()
                page.locator('#blRows article[data-id="wechat-mactalk:MP_WXS_A1"]').wait_for(state='visible')
                self.assertEqual(page.locator('#blRows .tweet.brow').count(), 1, '同篇 3 个异 ID 必须前端去重为 1 条')
                wx_card = page.locator('#blRows article[data-id="wechat-mactalk:MP_WXS_A1"]')
                self.assertEqual(wx_card.get_attribute('data-card-kind'), 'longform')
                self.assertEqual(wx_card.locator('.bl-platform').count(), 0, '单平台视图不重复显示平台小字')
                self.assertLess(wx_card.bounding_box()['height'], 260, '1104 字异常标题不得撑成 863px 文字墙')
                cover_box = wx_card.locator('.thumb.bl-cover-72').bounding_box()
                self.assertAlmostEqual(cover_box['width'], 72, delta=2)
                self.assertAlmostEqual(cover_box['height'], 72, delta=2)
                self.assertRegex(wx_card.locator('.bl-read-time').inner_text().strip(), r'^约 \d+ 分钟$')

                # 切油管单平台（自动落到看片网格）：16:9 视频格 + 右下角 18:42 时长角标，列表与详情均不显示阅读时长
                page.locator('#btnBlFilter').click()
                page.locator('#actSheet [data-filter-plat="youtube"]').click()
                yt_card = page.locator('#blRows article[data-id="yt-karpathy:v1"]')
                yt_card.wait_for(state='visible')
                self.assertEqual(yt_card.get_attribute('data-card-kind'), 'video')
                self.assertEqual(yt_card.locator('.vid-dur').inner_text().strip(), '18:42')
                self.assertEqual(yt_card.locator('.bl-read-time').count(), 0)
                yt_card.locator('.b-title a').click()
                page.locator('#articleView.on').wait_for()
                self.assertNotIn('约 ', page.locator('#articleBody .hd .meta').inner_text())
                page.locator('#btnBack').click()

                # 触屏设备打开带下一篇的长文（新闻频道），「J 连读」键盘提示必须隐藏
                page.locator('.tabbar button[data-view="channels"]').click()
                page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
                page.locator('#artNextCard').wait_for(state='visible')
                self.assertEqual(page.locator('#artNextCard .nc-kbd').count(), 0, '触屏设备不得渲染 J 连读提示')
                page.locator('#btnBack').click()

                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 390)
                self.assertEqual(errors, [])

    def test_2_landscape_844x390_light_dark_dual_pane_36px_top_no_brief_empty(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page, errors = self._open(844, 390, color_scheme=scheme, touch=True)
                # 禁误触平板三栏：#miniRail 必须隐藏，仅 2 栏（#paneList + #readerPane）
                self.assertFalse(page.locator('#miniRail').is_visible(), '横屏手机禁止显示 56px 平板导轨')
                list_box = page.locator('#paneList').bounding_box()
                reader_box = page.locator('#readerPane').bounding_box()
                self.assertGreater(list_box['width'], 280)
                self.assertGreater(reader_box['width'], 380)
                self.assertAlmostEqual(list_box['x'], 0, delta=2)

                # 顶栏压至 36px
                head_box = page.locator('.list-head').bounding_box()
                self.assertLessEqual(head_box['height'], 38, f'横屏顶栏过高: {head_box["height"]}px')

                # 右侧空态极简：无导读列表与操作按钮/快捷键表
                self.assertTrue(page.locator('#readerEmpty').is_visible())
                self.assertEqual(page.locator('#readerGuideList').count(), 0)
                self.assertFalse(page.locator('#readerEmptyActs').is_visible())

                # 通过顶栏抽屉切博主，验证横屏双栏博主模式 + 视频卡横排 + 右侧空态无简报
                page.locator('#btnExpandNav').click()
                page.locator('.desk-nav [data-desk-view="blogger"]').click()
                page.locator('#blRows .tweet.brow').first.wait_for(state='visible')
                self.assertEqual(page.locator('#readerEmpty').get_attribute('data-empty-mode'), 'blogger')
                self.assertEqual(page.locator('#readerGuideList').count(), 0)

                # 切看片 Tab：横屏四列 16:9 视频网格，顶栏仍压至 36px
                self.assertLessEqual(page.locator('#blTopBar').bounding_box()['height'], 38)
                page.locator('#blRhythmTabs [data-rhythm="video"]').click()
                yt_card = page.locator('#blRows article[data-id="yt-karpathy:v1"]')
                yt_card.wait_for(state='visible')
                thumb_box = yt_card.locator('.cell.is-vid').bounding_box()
                self.assertGreater(thumb_box['width'], 140)
                self.assertAlmostEqual(thumb_box['width'] / thumb_box['height'], 16 / 9, delta=0.12)

                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 844)
                self.assertEqual(errors, [])

    def test_3_desktop_1440x900_light_dark_unified_order_blogger_empty_and_kbd_hint(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page, errors = self._open(1440, 900, color_scheme=scheme, touch=False)
                nav_plats = page.evaluate("() => Array.from(document.querySelectorAll('#navBloggerTree [data-nav-plat]'), e => e.dataset.navPlat)")
                self.assertEqual(nav_plats, ['x', 'telegram', 'weibo', 'jike', 'wechat', 'youtube', 'blog'])

                # 桌面切博主：右侧空态为极简博主提示，不再摆无关「今日简报导读」或导读列表
                page.locator('.desk-nav [data-desk-view="blogger"]').click()
                page.locator('#blRows .tweet.brow').first.wait_for(state='visible')
                self.assertEqual(page.locator('#readerEmpty').get_attribute('data-empty-mode'), 'blogger')
                self.assertEqual(page.locator('#readerEmptyTitle').inner_text().strip(), '挑选一篇开始阅读')
                self.assertEqual(page.locator('#readerGuideList').count(), 0)
                self.assertTrue(page.locator('#btnStartReading').is_visible())
                self.assertTrue(page.locator('#btnGoBrief').is_visible())
                self.assertNotIn('今日简报无关条目', page.locator('#readerEmpty').inner_text())

                # 桌面非触屏打开长文：文末保留「J 连读」键盘提示
                page.locator('.desk-nav [data-desk-view="channels"]').click()
                page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
                page.locator('#artNextCard .nc-kbd').wait_for(state='visible')
                self.assertIn('J', page.locator('#artNextCard .nc-kbd').inner_text())

                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 1440)
                self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
