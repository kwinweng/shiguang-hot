"""item:1002（Wave-1C 前端 PR-2：YouTube 详情页章节目录与一键跳原片时间戳）Playwright 浏览器验收测试。

100% 合成数据、零联网、零修改已跟踪文件、绝不触碰 tg.db / .env / 生产目录。
覆盖：
- 桌面 1440x900（亮/暗）与手机 390x844（暗）
- 12 章默认折叠前 8 章、展开全部 12 章 / 收起切换
- 8 章边界全展开无折叠按钮
- 点击章节安全构造 https://www.youtube.com/watch?v=<11位id>&t=<start_s>s、rel="noopener noreferrer"、
  当前选中高亮反馈、内嵌 iframe start 参数平滑同步
- XSS 载荷纯文本转义（0 脚本执行）
- 无章节 / 非法章节视频零渲染、零报错
- 严守 item:983 诚实观看状态（点击章节仍为「打开过」，绝无假 100% 红条）
- 冷启动 search-index.json 请求 === 0、底栏保持 5 Tab、0 console.error、0 pageerror、0 横向溢出
"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

from rebang.site import builder
from tests.rebang_site_testdata import envelope, hotsearch, news

NOW = datetime(2026, 12, 26, 9, 0, 0, tzinfo=UTC)
VID_12 = 'dQw4w9WgXcQ'
VID_8 = 'M7lc1UVf-VE'
VID_NONE = 'aqz-KE-bpKQ'
VID_ONE = 'jNQXAC9IVRw'

SVG_THUMB = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180">'
    b'<rect width="320" height="180" fill="#18202c"/>'
    b'<polygon points="140,60 140,120 192,90" fill="#ffffff"/>'
    b'</svg>'
)


def _yt_post(
    vid: str,
    idx: int,
    *,
    title: str,
    summary: str,
    duration_ms: int = 5400000,
    chapters: list[dict] | None = None,
) -> dict:
    media_entry: dict = {
        'type': 'youtube',
        'url': f'https://www.youtube-nocookie.com/embed/{vid}',
        'preview_url': f'https://rebang.test/thumb-{idx}.svg',
        'duration_ms': duration_ms,
    }
    if chapters is not None:
        media_entry['chapters'] = chapters
    return {
        'id': f'youtube-demo:{vid}',
        'kind': 'post',
        'channel': None,
        'source_id': 'youtube-demo',
        'source_name': 'Demo Tech',
        'title': title,
        'summary': summary,
        'body': summary,
        'url': f'https://www.youtube.com/watch?v={vid}',
        'published_at': (NOW - timedelta(minutes=idx * 5)).isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
        'blogger': {
            'platform': 'youtube',
            'handle': 'demo',
            'display_name': 'Demo Tech',
            'avatar': None,
            'media': [media_entry],
            'quote': None,
        },
    }


def _site_items() -> list[dict]:
    chapters_12 = [
        {'start_s': 0, 'title': '开场导览与核心议题'},
        {'start_s': 75, 'title': '<img src=x onerror="window.__ytXssHit=1">XSS转义验证与"引号"&符号'},
        {'start_s': 190, 'title': '超长连续无空格章节测试_super_long_identifier_without_spaces_abcdefghijklmnopqrstuvwxyz_0123456789_end'},
        {'start_s': 320, 'title': '架构权衡与缓存策略'},
        {'start_s': 510, 'title': '本地索引与冷启动开销'},
        {'start_s': 740, 'title': '移动端交互与 44px 触控热区'},
        {'start_s': 1020, 'title': '双主题高对比与瑞士栅格'},
        {'start_s': 1400, 'title': '边界用例与回退处理'},
        {'start_s': 1860, 'title': '第九章：折叠后默认隐藏'},
        {'start_s': 3665, 'title': '第十章：跨小时 H:MM:SS 时间戳验证'},
        {'start_s': 4120, 'title': '第十一章：回归验证清单'},
        {'start_s': 4800, 'title': '第十二章：总结与后续规划'},
    ]
    chapters_8 = [
        {'start_s': i * 180, 'title': f'八章边界第 {i + 1} 节'}
        for i in range(8)
    ]
    return [
        news(
            'cna-world', 'current', 1002,
            title='时事合成基线报道',
            summary='用于冷启动频道页基线验证。',
            body='用于冷启动频道页基线验证的正文段落。' * 12,
            url='https://news.example.test/current/1002',
            source_name='CNA',
        ) | {'published_at': (NOW - timedelta(minutes=2)).isoformat()},
        _yt_post(
            VID_12, 1,
            title='十二章深度讲解视频（含跨小时与边界标题）',
            summary='覆盖 12 章节目录折叠展开与一键跳原片时间戳。',
            duration_ms=5400000,
            chapters=chapters_12,
        ),
        _yt_post(
            VID_8, 2,
            title='八章边界视频（默认全展开无折叠按钮）',
            summary='验证恰好 8 章时不出现折叠按钮。',
            duration_ms=2400000,
            chapters=chapters_8,
        ),
        _yt_post(
            VID_NONE, 3,
            title='无章节旧数据视频',
            summary='完全没有 chapters 字段的历史视频。',
            duration_ms=900000,
            chapters=None,
        ),
        _yt_post(
            VID_ONE, 4,
            title='单章异常数据视频',
            summary='仅含 1 条章节不应渲染目录。',
            duration_ms=900000,
            chapters=[{'start_s': 0, 'title': '只有一章'}],
        ),
    ]


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class YoutubeChaptersBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / 'in').mkdir()
        (root / 'in' / 'ingest.json').write_text(json.dumps(envelope(_site_items())), encoding='utf-8')
        (root / 'in' / 'hotsearch.json').write_text(json.dumps(hotsearch()), encoding='utf-8')
        cls.out = root / 'site'
        builder.build(cls.out, root / 'in', now=NOW, hot_archive_dir=root / 'hot')
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _new_page(self, *, width: int, height: int, color_scheme: str = 'light'):
        is_mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            is_mobile=is_mobile,
            has_touch=is_mobile,
            color_scheme=color_scheme,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        errors: list[str] = []
        console_errors: list[str] = []
        requests_log: list[str] = []

        def serve(route):
            req_url = route.request.url
            requests_log.append(req_url)
            parsed = urlsplit(req_url)
            if parsed.netloc == 'rebang.test':
                rel = unquote(parsed.path).lstrip('/') or 'index.html'
                if rel.startswith('thumb-') and rel.endswith('.svg'):
                    return route.fulfill(status=200, body=SVG_THUMB, content_type='image/svg+xml')
                path = self.out / rel
                return route.fulfill(
                    status=200 if path.is_file() else 404,
                    body=path.read_bytes() if path.is_file() else b'missing',
                    content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
                )
            if parsed.netloc in ('www.youtube-nocookie.com', 'www.youtube.com'):
                # 离线模拟：阻止外网连接，同时允许 iframe / 新标签安全完成加载断言
                return route.fulfill(status=200, body=b'<!doctype html><title>offline-yt</title>', content_type='text/html')
            return route.abort()

        ctx.route('**/*', serve)
        page = ctx.new_page()
        page.clock.install(time=NOW)
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('console', lambda m: console_errors.append(m.text) if m.type == 'error' else None)
        self.addCleanup(lambda: self.assertEqual(errors, [], f'JS pageerror: {errors}'))
        self.addCleanup(lambda: self.assertEqual(console_errors, [], f'console.error: {console_errors}'))
        return ctx, page, requests_log

    def _open_watch_tab(self, page, *, mobile: bool):
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        page.wait_for_timeout(150)
        if mobile:
            page.locator('.tabbar [data-view="blogger"]').click()
        else:
            page.locator('.desk-nav [data-desk-view="blogger"]').click()
        page.locator('#blRhythmTabs [data-rhythm="video"]').click()
        page.locator(f'#blRows article[data-id="youtube-demo:{VID_12}"]').wait_for(state='visible')

    def _assert_zero_overflow(self, page, label: str):
        overflow = page.evaluate("""() => {
          const docOv = document.documentElement.scrollWidth - document.documentElement.clientWidth;
          const body = document.querySelector('#articleBody');
          const bodyOv = body ? (body.scrollWidth - body.clientWidth) : 0;
          return {docOv, bodyOv};
        }""")
        self.assertLessEqual(overflow['docOv'], 0, f'{label}: document horizontal overflow {overflow}')
        self.assertLessEqual(overflow['bodyOv'], 0, f'{label}: #articleBody horizontal overflow {overflow}')

    def test_desktop_light_and_dark_chapters_fold_click_xss_and_honest_watch(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                ctx, page, reqs = self._new_page(width=1440, height=900, color_scheme=scheme)
                self._open_watch_tab(page, mobile=False)

                # 冷启动 search-index.json 请求严格为 0
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])

                # 1. 打开 12 章视频
                page.locator(f'#blRows article[data-id="youtube-demo:{VID_12}"] .b-title').click()
                page.locator('#articleBody [data-yt-chapters]').wait_for(state='visible')
                self.assertEqual(page.locator('#articleBody [data-yt-chapter-idx]:visible').count(), 8)
                self.assertEqual(page.locator('#articleBody [data-yt-chapter-extra]').count(), 4)
                toggle = page.locator('#articleBody [data-yt-chapters-toggle]')
                self.assertEqual(toggle.inner_text().strip(), '展开全部 12 章')
                self.assertEqual(toggle.get_attribute('aria-expanded'), 'false')

                # XSS 纯文本转义且零执行
                self.assertIsNone(page.evaluate('window.__ytXssHit ?? null'))
                second_title = page.locator('#articleBody [data-yt-chapter-idx="1"] .yt-chapter-title').inner_text()
                self.assertIn('<img src=x onerror="window.__ytXssHit=1">', second_title)

                # 零横向溢出（含超长连续标题）
                self._assert_zero_overflow(page, f'desktop-{scheme}-collapsed')

                # 2. 展开全部 12 章 -> 收起 -> 再展开
                toggle.click()
                self.assertEqual(page.locator('#articleBody [data-yt-chapter-idx]:visible').count(), 12)
                self.assertEqual(toggle.inner_text().strip(), '收起')
                self.assertEqual(toggle.get_attribute('aria-expanded'), 'true')
                self._assert_zero_overflow(page, f'desktop-{scheme}-expanded')

                toggle.click()
                self.assertEqual(page.locator('#articleBody [data-yt-chapter-idx]:visible').count(), 8)
                self.assertEqual(toggle.inner_text().strip(), '展开全部 12 章')
                self.assertEqual(toggle.get_attribute('aria-expanded'), 'false')

                toggle.click()
                # 3. 校验第 10 章（3665s -> 1:01:05）链接与安全属性并点击
                ch10 = page.locator('#articleBody [data-yt-chapter-idx="9"]')
                self.assertEqual(ch10.locator('.yt-chapter-time').inner_text().strip(), '1:01:05')
                expected_url = f'https://www.youtube.com/watch?v={VID_12}&t=3665s'
                self.assertEqual(ch10.get_attribute('href'), expected_url)
                self.assertEqual(ch10.get_attribute('target'), '_blank')
                self.assertEqual(ch10.get_attribute('rel'), 'noopener noreferrer')

                with ctx.expect_page() as popup_info:
                    ch10.click()
                popup = popup_info.value
                popup.wait_for_load_state('domcontentloaded')
                self.assertEqual(popup.url, expected_url)
                popup.close()

                # 当前选中状态与内嵌 iframe 同步
                self.assertTrue('is-active' in (ch10.get_attribute('class') or ''))
                self.assertEqual(ch10.get_attribute('aria-current'), 'true')
                self.assertEqual(
                    page.locator('#articleBody [data-yt-chapters-active]').inner_text().strip(),
                    '已选 1:01:05',
                )
                iframe_src = page.locator('#articleBody [data-vid-embed="youtube"] iframe').get_attribute('src')
                self.assertEqual(iframe_src, f'https://www.youtube-nocookie.com/embed/{VID_12}?start=3665&rel=0')

                # 严守 item:983 诚实观看状态：仍是 opened（「打开过」），绝无假 100% 进度条
                watch_raw = page.evaluate("localStorage.getItem('sg_video_watch_v1')")
                watch_map = json.loads(watch_raw)
                entry = watch_map[f'youtube-demo:{VID_12}']
                self.assertEqual(entry.get('status'), 'opened')
                self.assertNotIn('pct', entry)
                tile = page.locator(f'#blRows article[data-id="youtube-demo:{VID_12}"]')
                self.assertEqual(tile.get_attribute('data-watch-state'), 'opened')
                self.assertEqual(tile.locator('.bl-vid-prog').count(), 0)
                self.assertEqual(tile.locator('[data-watch-opened]').inner_text().strip(), '打开过')

                # 4. 8 章边界视频：全部可见，无折叠按钮
                page.locator(f'#blRows article[data-id="youtube-demo:{VID_8}"] .b-title').click()
                page.locator('#articleBody [data-yt-chapters]').wait_for(state='visible')
                self.assertEqual(page.locator('#articleBody [data-yt-chapter-idx]:visible').count(), 8)
                self.assertEqual(page.locator('#articleBody [data-yt-chapters-toggle]').count(), 0)

                # 5. 无章节旧视频 & 仅 1 章视频：完全不渲染章节区块
                for vid in (VID_NONE, VID_ONE):
                    page.locator(f'#blRows article[data-id="youtube-demo:{vid}"] .b-title').click()
                    page.wait_for_function(
                        '(id) => document.querySelector("#articleBody > .tweet")?.dataset?.id === id',
                        arg=f'youtube-demo:{vid}',
                    )
                    self.assertEqual(page.locator('#articleBody [data-yt-chapters]').count(), 0)

                # 全程无新增 search-index.json 请求
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])

    def test_mobile_dark_chapters_flow_touch_targets_and_zero_overflow(self):
        ctx, page, reqs = self._new_page(width=390, height=844, color_scheme='dark')
        self._open_watch_tab(page, mobile=True)

        # 不新增底栏、不触发 search-index.json
        self.assertEqual(page.locator('.tabbar button').count(), 5)
        self.assertEqual([u for u in reqs if 'search-index.json' in u], [])

        # 打开 12 章视频全屏详情
        page.locator(f'#blRows article[data-id="youtube-demo:{VID_12}"] .b-title').click()
        page.locator('#articleView.on #articleBody [data-yt-chapters]').wait_for(state='visible')
        self.assertEqual(page.locator('#articleBody [data-yt-chapter-idx]:visible').count(), 8)
        self._assert_zero_overflow(page, 'mobile-dark-collapsed')

        # 触控热区 >= 44px
        heights = page.evaluate("""() => {
          const row = document.querySelector('#articleBody [data-yt-chapter-idx="0"]');
          const btn = document.querySelector('#articleBody [data-yt-chapters-toggle]');
          return {
            rowH: row ? row.getBoundingClientRect().height : 0,
            btnH: btn ? btn.getBoundingClientRect().height : 0,
          };
        }""")
        self.assertGreaterEqual(heights['rowH'], 44)
        self.assertGreaterEqual(heights['btnH'], 44)

        # 展开 12 章 -> 点击第 1 章 -> 校验跳转、选中反馈、无假进度条
        toggle = page.locator('#articleBody [data-yt-chapters-toggle]')
        toggle.click()
        self.assertEqual(page.locator('#articleBody [data-yt-chapter-idx]:visible').count(), 12)
        self.assertEqual(toggle.inner_text().strip(), '收起')
        self._assert_zero_overflow(page, 'mobile-dark-expanded')

        ch4 = page.locator('#articleBody [data-yt-chapter-idx="3"]')
        expected_url = f'https://www.youtube.com/watch?v={VID_12}&t=320s'
        with ctx.expect_page() as popup_info:
            ch4.click()
        popup = popup_info.value
        popup.wait_for_load_state('domcontentloaded')
        self.assertEqual(popup.url, expected_url)
        popup.close()

        self.assertEqual(ch4.get_attribute('aria-current'), 'true')
        self.assertEqual(page.locator('#articleBody [data-yt-chapters-active]').inner_text().strip(), '已选 05:20')
        watch_map = json.loads(page.evaluate("localStorage.getItem('sg_video_watch_v1')"))
        self.assertEqual(watch_map[f'youtube-demo:{VID_12}'].get('status'), 'opened')
        self.assertNotIn('pct', watch_map[f'youtube-demo:{VID_12}'])

        # 返回列表并打开无章节视频：零渲染、无假红条
        page.locator('#btnBack').click()
        page.locator('#articleView.on').wait_for(state='detached')
        tile = page.locator(f'#blRows article[data-id="youtube-demo:{VID_12}"]')
        self.assertEqual(tile.locator('.bl-vid-prog').count(), 0)
        self.assertEqual(tile.locator('[data-watch-opened]').inner_text().strip(), '打开过')

        page.locator(f'#blRows article[data-id="youtube-demo:{VID_NONE}"] .b-title').click()
        page.locator('#articleView.on #articleBody > .tweet').wait_for(state='visible')
        self.assertEqual(page.locator('#articleBody [data-yt-chapters]').count(), 0)
        self._assert_zero_overflow(page, 'mobile-dark-no-chapters')
        self.assertEqual([u for u in reqs if 'search-index.json' in u], [])


if __name__ == '__main__':
    unittest.main()
