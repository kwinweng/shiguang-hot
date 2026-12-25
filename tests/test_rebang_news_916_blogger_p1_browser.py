"""item:916 PR-2：博主信息流 P1 全部 5 项 Playwright Chromium 端到端回归测试（100% 合成离线夹具）。

覆盖桌面 1440×900 与手机 390×844：
1. P1-1：listContext 与 #btnStartReading 严格排除电报小时聚合卡；博主列表态 J/K 移动焦点游标、
   Enter 原地展开短帖或打开长帖阅读器，切篇不撞聚合卡报错；
2. P1-2：桌面单图灯箱隐藏置灰 < > 箭头、支持双击 2× 切换缩放与滚轮缩放；快刷灯箱播放视频写入 blVideoWatch；
3. P1-3：同作者连发 >=3 条露最新第 1 条 + 折叠其余 N-1 条；快刷选「公众号」进精读后点「公众号 ×」恢复「快刷」；
   #blFilterLineNote 一键切换显示/收起无上下文 @ 回复；电报小时聚合子项点读后变灰已读态且隔离 listContext；
4. P1-4：桌面端下滚不隐藏 .bl-topbar；手机端轻滑 (<48px) 不抖动隐藏，大滑 (>=48px) 正常隐藏并上滑 (>=32px) 恢复；
   loadSeg 分页追加锚定当前可见卡片不闪跳；手机斜向滑动（dx <= dy*1.6）不误触 blswipe 切节奏；
5. P1-5：带 reply_to.handle 的 X 帖子正文剥离大小写一致的前导 @lqdsggd，大小写不同保留；
6. 全程 0 JS 报错、0 横向溢出。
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

NOW = datetime(2026, 12, 23, 3, 20, tzinfo=timezone.utc)  # 北京时间 2026-12-23 11:20


def _svg(w: int, h: int, label: str = 'IMG') -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        '<rect width="100%" height="100%" fill="#1F2329"/>'
        f'<text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" fill="#FFFFFF" font-size="18">{label}</text>'
        '</svg>'
    ).encode('utf-8')


def _build_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir = root / 'site'

    news = [{
        'id': 'bbc-world:p1-n1',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'bbc-world',
        'source_name': '合成新闻社',
        'title': '合成新闻占位条目',
        'summary': '合成摘要。',
        'body': '合成正文。',
        'url': 'https://example.test/news/p1-1',
        'published_at': (NOW - timedelta(minutes=2)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
    }]

    posts = [
        # 1) 电报同小时 4 条放最顶部，用于验证 listContext / #btnStartReading 排除 digest + 子项已读变灰
        {
            'id': 'tg-ch1:d1', 'kind': 'post', 'channel': None, 'source_id': 'tg-ch1', 'source_name': '电报快讯甲',
            'title': '电报小时聚合第一条快讯', 'summary': '电报聚合第 1 条完整正文。', 'body': '电报聚合第 1 条完整正文。',
            'url': 'https://t.me/ch1/1', 'published_at': (NOW - timedelta(minutes=1)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {'platform': 'telegram', 'handle': 'ch1', 'display_name': '电报快讯甲', 'avatar': None},
            'tg': {'views': 1200, 'views_label': '1.2K', 'reactions': [], 'comments_total': 0},
        },
        {
            'id': 'tg-ch2:d2', 'kind': 'post', 'channel': None, 'source_id': 'tg-ch2', 'source_name': '电报快讯乙',
            'title': '电报小时聚合第二条快讯', 'summary': '电报聚合第 2 条完整正文。', 'body': '电报聚合第 2 条完整正文。',
            'url': 'https://t.me/ch2/2', 'published_at': (NOW - timedelta(minutes=2)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {'platform': 'telegram', 'handle': 'ch2', 'display_name': '电报快讯乙', 'avatar': None},
            'tg': {'views': 900, 'views_label': '900', 'reactions': [], 'comments_total': 0},
        },
        {
            'id': 'tg-ch3:d3', 'kind': 'post', 'channel': None, 'source_id': 'tg-ch3', 'source_name': '电报快讯丙',
            'title': '电报小时聚合第三条快讯', 'summary': '电报聚合第 3 条完整正文。', 'body': '电报聚合第 3 条完整正文。',
            'url': 'https://t.me/ch3/3', 'published_at': (NOW - timedelta(minutes=3)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {'platform': 'telegram', 'handle': 'ch3', 'display_name': '电报快讯丙', 'avatar': None},
            'tg': {'views': 800, 'views_label': '800', 'reactions': [], 'comments_total': 0},
        },
        {
            'id': 'tg-ch4:d4', 'kind': 'post', 'channel': None, 'source_id': 'tg-ch4', 'source_name': '电报快讯丁',
            'title': '电报小时聚合第四条快讯', 'summary': '电报聚合第 4 条完整正文。', 'body': '电报聚合第 4 条完整正文。',
            'url': 'https://t.me/ch4/4', 'published_at': (NOW - timedelta(minutes=4)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {'platform': 'telegram', 'handle': 'ch4', 'display_name': '电报快讯丁', 'avatar': None},
            'tg': {'views': 700, 'views_label': '700', 'reactions': [], 'comments_total': 0},
        },
        # 2) X 带 reply_to + 大小写一致前导 @lqdsggd（P1-5 去重 + P1-1 短帖 Enter 展开 + 单图灯箱缩放）
        {
            'id': 'x-yihui:reply-dedup', 'kind': 'post', 'channel': None, 'source_id': 'x-yihui', 'source_name': 'yihui_indie',
            'title': '', 'summary': '@lqdsggd 8T 企业盘现在刚好用来搭备份阵。', 'body': '@lqdsggd 8T 企业盘现在刚好用来搭备份阵。',
            'url': 'https://x.com/yihui_indie/status/2135571380540420280', 'published_at': (NOW - timedelta(minutes=5)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {
                'platform': 'x', 'handle': 'yihui_indie', 'display_name': 'yihui_indie', 'avatar': None,
                'media': [{'type': 'image', 'url': 'https://img.test/single-p1.svg'}],
                'reply_to': {'handle': 'lqdsggd', 'text': '我前两年买的几块8t企业盘在吃灰，1000多买的😄', 'url': 'https://x.com/lqdsggd/status/2135568560839889130'},
            },
        },
        # 3) 快刷长动态（>=280 字且 <=800 字，留在快刷但 Enter 打开阅读器）
        {
            'id': 'x-longquick:p1-lq', 'kind': 'post', 'channel': None, 'source_id': 'x-longquick', 'source_name': '长短评博主',
            'title': '', 'summary': '这是一条处于三百到五百字之间的快刷长帖，用于验证键盘 Enter 打开阅读器以及切篇不撞电报聚合卡。' * 8,
            'body': '这是一条处于三百到五百字之间的快刷长帖，用于验证键盘 Enter 打开阅读器以及切篇不撞电报聚合卡。' * 8,
            'url': 'https://x.com/longquick/status/1', 'published_at': (NOW - timedelta(minutes=6)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {'platform': 'x', 'handle': 'longquick', 'display_name': '长短评博主', 'avatar': None, 'media': []},
        },
        # 4) 快刷带视频的 X 动态（用于验证灯箱播放写入 blVideoWatch）
        {
            'id': 'x-vid:p1-v1', 'kind': 'post', 'channel': None, 'source_id': 'x-vid', 'source_name': '快刷视频主',
            'title': '', 'summary': '一段用于验证快刷灯箱视频进度写入 blVideoWatch 的测试动态。',
            'body': '一段用于验证快刷灯箱视频进度写入 blVideoWatch 的测试动态。',
            'url': 'https://x.com/vid/status/1', 'published_at': (NOW - timedelta(minutes=7)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {
                'platform': 'x', 'handle': 'vid', 'display_name': '快刷视频主', 'avatar': None,
                'media': [
                    {'type': 'video', 'url': 'https://img.test/demo.mp4', 'preview_url': 'https://img.test/vid-poster.svg', 'duration_ms': 35000},
                    {'type': 'image', 'url': 'https://img.test/vid-extra.svg'},
                ],
            },
        },
        # 5) 推特无上下文 @ 回复（用于验证 #blFilterLineNote 一键切换）
        {
            'id': 'x-dotey:at-bare-p1', 'kind': 'post', 'channel': None, 'source_id': 'x-dotey', 'source_name': '宝玉',
            'title': '', 'summary': '@randomuser 无上下文的孤立回复测试条。', 'body': '@randomuser 无上下文的孤立回复测试条。',
            'url': 'https://x.com/dotey/status/99', 'published_at': (NOW - timedelta(minutes=8)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {'platform': 'x', 'handle': 'dotey', 'display_name': '宝玉', 'avatar': None, 'media': []},
        },
        # 6) 同作者连发 3 条微博（露第 1 条 + 折叠其余 2 条）
        *[
            {
                'id': f'wb-feiwei:s{i}', 'kind': 'post', 'channel': None, 'source_id': 'wb-feiwei', 'source_name': '肥威',
                'title': '', 'summary': f'肥威连发第 {i} 条测试动态。', 'body': f'肥威连发第 {i} 条测试动态。',
                'url': f'https://weibo.com/100/{i}', 'published_at': (NOW - timedelta(minutes=9 + i)).isoformat(),
                'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
                'blogger': {'platform': 'weibo', 'handle': 'feiwei', 'display_name': '肥威', 'avatar': None, 'media': []},
            }
            for i in range(1, 4)
        ],
        # 7) 公众号长文（用于验证 快刷→选公众号自动进精读→点「公众号 ×」恢复快刷）
        {
            'id': 'wechat-late:p1-r1', 'kind': 'post', 'channel': None, 'source_id': 'wechat-late', 'source_name': '晚点LatePost',
            'title': '深度精读测试长文', 'summary': '深度精读摘要。', 'body': '深度精读正文。' * 120,
            'blocks': [{'type': 'p', 'text': '深度精读正文。' * 120}],
            'url': 'https://mp.weixin.qq.com/s/p1-r1', 'published_at': (NOW - timedelta(minutes=15)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {'platform': 'wechat', 'handle': 'late', 'display_name': '晚点LatePost', 'avatar': None, 'media': []},
        },
    ]

    # 8) 额外补足 75 条快刷分页数据（超 30/页且远超 1200px 预加载边距，验证 loadSeg 分页加载与滚动锚点防闪跳）
    for idx in range(75):
        posts.append({
            'id': f'x-pad-{idx % 5}:p1-{idx:02d}', 'kind': 'post', 'channel': None, 'source_id': f'x-pad-{idx % 5}', 'source_name': f'快刷博主{idx % 5}',
            'title': '', 'summary': f'分页填充短动态 #{idx:02d}，用于测试滚动防抖和加载下一页不跳动。',
            'body': f'分页填充短动态 #{idx:02d}，用于测试滚动防抖和加载下一页不跳动。',
            'url': f'https://x.com/pad_{idx % 5}/status/{2135500000000000000 + idx}', 'published_at': (NOW - timedelta(minutes=20 + idx)).isoformat(),
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, 'chinese_release': True,
            'blogger': {'platform': 'x', 'handle': f'pad_{idx % 5}', 'display_name': f'快刷博主{idx % 5}', 'avatar': None, 'media': []},
        })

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
class News916BloggerP1BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = _build_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open_blogger(self, width: int, height: int, *, mobile: bool):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme='light',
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

        pending_routes = []
        self.addCleanup(lambda: [r.abort() for r in pending_routes if True])

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                if url.path.endswith('.mp4'):
                    pending_routes.append(route)
                    return
                return route.fulfill(body=_svg(800, 450, label='P1'), content_type='image/svg+xml')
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
        page.locator('#blRows article[data-id="x-longquick:p1-lq"]').wait_for(state='visible')
        return page, errors

    def test_desktop_1440_p1_keyboard_lightbox_filters_topbar_and_reply_dedup(self):
        page, errors = self._open_blogger(1440, 900, mobile=False)
        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 1440)

        # item:953：默认「全部」流不混入电报快讯，纯他评 x-yihui:reply-dedup 与孤立 @ 回复默认收起
        self.assertEqual(page.locator('#blRows .brow-digest').count(), 0)
        self.assertEqual(page.locator('#blRows article[data-ch="telegram"]').count(), 0)
        self.assertEqual(page.locator('#blRows article[data-id="x-yihui:reply-dedup"]').count(), 0)
        self.assertEqual(page.locator('#blRows article[data-id="x-dotey:at-bare-p1"]').count(), 0)

        # 开启 #blFilterLineNote 一键开关后，x-yihui:reply-dedup 可见并保留 P1-5 前导 @handle 去重与单图灯箱交互
        note_btn = page.locator('#blFilterLineNote')
        self.assertEqual(note_btn.get_attribute('aria-pressed'), 'false')
        note_btn.click()
        self.assertEqual(note_btn.get_attribute('aria-pressed'), 'true')
        reply_card = page.locator('#blRows article[data-id="x-yihui:reply-dedup"]')
        reply_card.wait_for(state='visible')
        self.assertEqual(reply_card.locator('.bl-content .b-text').inner_text().strip(), '8T 企业盘现在刚好用来搭备份阵。')
        self.assertIn('@lqdsggd', reply_card.locator('.quote[data-ref="reply"]').inner_text())

        # P1-1：#btnStartReading 打开真实帖子，且 listContext 不含 tg-digest:*
        page.locator('#btnStartReading').click()
        page.wait_for_selector('#articleView.on')
        self.assertNotIn('tg-digest:', page.evaluate('location.hash'))
        page.keyboard.press('Escape')
        page.wait_for_selector('#articleView.on', state='detached')

        # P1-1：博主列表态 J/K 移动游标、Enter 原地展开短帖、J→Enter 打开长帖阅读器
        page.keyboard.press('j')
        focused_1 = page.locator('#blRows .tweet.brow.is-kbd-focus')
        self.assertEqual(focused_1.count(), 1)
        self.assertEqual(focused_1.get_attribute('data-id'), 'x-yihui:reply-dedup')
        page.keyboard.press('Enter')
        self.assertTrue(reply_card.evaluate('el => el.classList.contains("is-inline-expanded")'))
        self.assertEqual(page.locator('#articleView.on').count(), 0)
        # 展开态正文同样无重复 @lqdsggd
        self.assertEqual(reply_card.locator('[data-inline-content] .bl-inline-body').inner_text().strip(), '8T 企业盘现在刚好用来搭备份阵。')
        page.keyboard.press('Enter')
        self.assertFalse(reply_card.evaluate('el => el.classList.contains("is-inline-expanded")'))

        page.keyboard.press('j')
        focused_2 = page.locator('#blRows .tweet.brow.is-kbd-focus')
        self.assertEqual(focused_2.get_attribute('data-id'), 'x-longquick:p1-lq')
        page.keyboard.press('k')
        self.assertEqual(page.locator('#blRows .tweet.brow.is-kbd-focus').get_attribute('data-id'), 'x-yihui:reply-dedup')
        page.keyboard.press('j')
        page.keyboard.press('Enter')
        page.wait_for_selector('#articleView.on')
        self.assertIn('快刷长帖', page.locator('#articleBody').inner_text())
        # 在阅读器按 k 切上一条，落回真实帖子，不报错
        page.keyboard.press('k')
        page.wait_for_function("() => document.querySelector('#articleBody').textContent.includes('8T 企业盘')")
        page.keyboard.press('Escape')
        page.wait_for_selector('#articleView.on', state='detached')

        # P1-2：单图灯箱隐藏置灰 < > 箭头 + 双击 2× 缩放 + 滚轮缩放
        reply_card.locator('.media-grid .cell').first.click()
        page.wait_for_selector('#zoomView.on')
        self.assertTrue(page.locator('#zoomPrev').is_hidden())
        self.assertTrue(page.locator('#zoomNext').is_hidden())
        self.assertEqual(page.locator('#zoomStage').get_attribute('data-zoom-scale'), '1')
        page.locator('#zoomStage img').dblclick()
        self.assertEqual(page.locator('#zoomStage').get_attribute('data-zoom-scale'), '2')
        page.locator('#zoomStage img').dblclick()
        self.assertEqual(page.locator('#zoomStage').get_attribute('data-zoom-scale'), '1')
        img_box = page.locator('#zoomStage img').bounding_box()
        page.mouse.move(img_box['x'] + img_box['width'] / 2, img_box['y'] + img_box['height'] / 2)
        page.mouse.wheel(0, -120)
        self.assertGreater(float(page.locator('#zoomStage').get_attribute('data-zoom-scale')), 1.0)
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

        # P1-2：快刷灯箱播放视频在有效时长与真实播放推进时同步写入实测进度 blVideoWatch
        vid_card = page.locator('#blRows article[data-id="x-vid:p1-v1"]')
        vid_card.locator('.media-grid .cell.is-vid').first.click()
        page.wait_for_selector('#zoomView.on video')
        watch_map = page.evaluate('''() => {
            const v = document.querySelector('#zoomStage video');
            let dur = 100, cur = 0, paused = false;
            Object.defineProperty(v, 'duration', {get: () => dur, configurable: true});
            Object.defineProperty(v, 'currentTime', {get: () => cur, configurable: true});
            Object.defineProperty(v, 'paused', {get: () => paused, configurable: true});
            v.dispatchEvent(new Event('play'));
            cur = 24;
            v.dispatchEvent(new Event('timeupdate'));
            return JSON.parse(localStorage.getItem('sg_video_watch_v1') || '{}');
        }''')
        self.assertIn('x-vid:p1-v1', watch_map)
        self.assertEqual(watch_map['x-vid:p1-v1']['pct'], 24)
        self.assertEqual(watch_map['x-vid:p1-v1']['status'], 'progress')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

        # P1-3 ① 同作者连发：默认露最新第 1 条 + 折叠其余 2 条
        streak = page.locator('#blRows .bl-streak').first
        self.assertTrue(streak.locator('> article[data-id="wb-feiwei:s1"]').is_visible())
        self.assertIn('展开 肥威 其余 2 条动态', streak.locator('.bl-streak-bar').inner_text())
        self.assertTrue(streak.locator('[data-streak-items]').is_hidden())
        streak.locator('.bl-streak-bar').click()
        self.assertTrue(streak.locator('[data-streak-items]').is_visible())
        self.assertIn('收起 肥威 其余 2 条动态', streak.locator('.bl-streak-bar').inner_text())

        # P1-3 ② 再次点击 #blFilterLineNote 一键收起 X 他评/孤立 @ 回复
        self.assertEqual(page.locator('#blRows article[data-id="x-dotey:at-bare-p1"]').count(), 1)
        note_btn.click()
        self.assertEqual(note_btn.get_attribute('aria-pressed'), 'false')
        self.assertEqual(page.locator('#blRows article[data-id="x-dotey:at-bare-p1"]').count(), 0)
        self.assertEqual(page.locator('#blRows article[data-id="x-yihui:reply-dedup"]').count(), 0)

        # P1-3 ③ 电报频道在「博主 → 电报」原位可读并正常记录已读
        page.locator('#btnBlFilter').click()
        page.locator('#actSheet [data-filter-plat="telegram"]').click()
        tg_first = page.locator('#blRows article[data-id="tg-ch1:d1"]')
        tg_first.wait_for(state='visible')
        tg_first.click()
        self.assertTrue(tg_first.evaluate('el => el.classList.contains("is-inline-expanded") || el.classList.contains("read")'))
        page.locator('#blActiveFilter[data-bl-clear-plat]').click()
        page.locator('#blRows article[data-id="x-longquick:p1-lq"]').wait_for(state='visible')

        # P1-3 ④ 快刷选公众号切到精读，清空平台筛选（公众号 ×）后自动恢复回快刷
        page.locator('#btnBlFilter').click()
        page.locator('#actSheet [data-filter-plat="wechat"]').click()
        page.wait_for_function("() => document.querySelector('#view-blogger').dataset.rhythm === 'read'")
        page.locator('#blActiveFilter[data-bl-clear-plat]').click()
        page.wait_for_function("() => document.querySelector('#view-blogger').dataset.rhythm === 'quick'")
        self.assertEqual(page.locator('#view-blogger').get_attribute('data-plat'), 'all')

        # P1-4 桌面端下滑禁用 .bl-topbar 自动隐藏
        page.evaluate('''() => {
          const sub = document.querySelector('#blSub');
          sub.scrollTop = 320;
          sub.dispatchEvent(new Event('scroll'));
          sub.scrollTop = 640;
          sub.dispatchEvent(new Event('scroll'));
        }''')
        self.assertFalse(page.locator('#blTopBar').evaluate('el => el.classList.contains("is-bar-hidden")'))

        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 1440)
        self.assertEqual(errors, [])

    def test_mobile_390_p1_topbar_thresholds_blswipe_ratio_and_pagination_anchor(self):
        page, errors = self._open_blogger(390, 844, mobile=True)
        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 390)

        # P1-4 手机端防抖阈值 48px/32px：轻滑 (<48px) 不隐藏顶栏，累计下滚 >=48px 隐藏，回滑 (<32px) 不误弹，>=32px 恢复
        page.evaluate('''() => {
          const sub = document.querySelector('#blSub');
          sub.scrollTop = 30;
          sub.dispatchEvent(new Event('scroll'));
          sub.scrollTop = 25;
          sub.dispatchEvent(new Event('scroll'));
          sub.scrollTop = 60;
          sub.dispatchEvent(new Event('scroll'));
        }''')
        self.assertFalse(page.locator('#blTopBar').evaluate('el => el.classList.contains("is-bar-hidden")'), '下滑不足 48px 不得隐藏顶栏')
        page.evaluate('''() => {
          const sub = document.querySelector('#blSub');
          sub.scrollTop = 100;
          sub.dispatchEvent(new Event('scroll'));
        }''')
        self.assertTrue(page.locator('#blTopBar').evaluate('el => el.classList.contains("is-bar-hidden")'))
        page.evaluate('''() => {
          const sub = document.querySelector('#blSub');
          sub.scrollTop = 80;
          sub.dispatchEvent(new Event('scroll'));
        }''')
        self.assertTrue(page.locator('#blTopBar').evaluate('el => el.classList.contains("is-bar-hidden")'), '回滑不足 32px 不得抖动显出顶栏')
        page.evaluate('''() => {
          const sub = document.querySelector('#blSub');
          sub.scrollTop = 40;
          sub.dispatchEvent(new Event('scroll'));
        }''')
        self.assertFalse(page.locator('#blTopBar').evaluate('el => el.classList.contains("is-bar-hidden")'))

        # P1-4 分页追加（滚到接近底部触发 loadSeg 下一页）后保留稳定可视锚点且 0 溢出
        before_count = page.locator('#blRows .tweet.brow').count()
        anchor_info = page.evaluate('''() => {
          const sub = document.querySelector('#blSub');
          sub.scrollTop = Math.max(0, sub.scrollHeight - sub.clientHeight - 400);
          sub.dispatchEvent(new Event('scroll'));
          const subTop = sub.getBoundingClientRect().top;
          const cards = Array.from(document.querySelectorAll('#blRows .tweet.brow[data-id]:not([hidden])'));
          for (const el of cards) {
            const r = el.getBoundingClientRect();
            if (r.bottom > subTop + 8) return {id: el.dataset.id, top: r.top};
          }
          return null;
        }''')
        self.assertIsNotNone(anchor_info)
        page.wait_for_function(f"() => document.querySelectorAll('#blRows .tweet.brow').length > {before_count}")
        after_top = page.evaluate(
            "(id) => document.querySelector(`#blRows .tweet.brow[data-id=\"${CSS.escape(id)}\"]`)?.getBoundingClientRect().top",
            anchor_info['id'],
        )
        self.assertIsNotNone(after_top)
        self.assertAlmostEqual(after_top, anchor_info['top'], delta=2.0, msg='loadSeg 重排后当前可见卡片必须锚定不跳动')
        self.assertGreater(page.locator('#blRows .tweet.brow').count(), before_count)

        # P1-4 斜向滑动（dx=72, dy=60，不满足 |dx| > |dy|*1.6）不误触 blswipe 切节奏
        cdp = page.context.new_cdp_session(page)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': 260, 'y': 300}]})
        for step_i in range(1, 7):
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': 260 - step_i * 12, 'y': 300 - step_i * 10}]})
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        self.assertEqual(page.locator('#view-blogger').get_attribute('data-rhythm'), 'quick', '斜向滑动不得误切节奏')
        self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), 390)
        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
