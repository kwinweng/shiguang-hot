"""每日简报前端浏览器端到端回归测试（离线构建 + 合成数据，覆盖手机/桌面、正常/降级、7 天切换、openItem 联动）。"""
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
NOW = datetime(2026, 12, 7, 6, 15, tzinfo=BEIJING)


def _build_demo_site(root: Path, *, degraded: bool = False):
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    posts = []
    for i in range(1, 9):
        posts.append({
            'id': f'blog-synth:{i}',
            'kind': 'post',
            'channel': None,
            'source_id': 'blog-synth',
            'source_name': f'合成博主{i}',
            'title': f'合成博主中文长文标题第 {i} 篇',
            'summary': f'这是第 {i} 篇合成博主中文摘要，验证简报点击直达站内详情抽屉。',
            'body': f'这是第 {i} 篇合成博主完整中文正文，不含任何未译英文。',
            'url': f'https://example.test/post/{i}',
            'published_at': (NOW - timedelta(hours=i)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'blog', 'handle': f'author{i}', 'display_name': f'合成博主{i}'},
        })
    news = []
    for idx, (slug, name) in enumerate([('tech-ai', '合成科技联播'), ('finance', '合成财经观察'), ('current', '合成国际速览')], 1):
        news.append({
            'id': f'tnews365:{2000 + idx}',
            'kind': 'news',
            'channel': slug,
            'source_id': 'tnews365',
            'source_name': name,
            'title': f'合成频道重点新闻第 {idx} 条',
            'summary': f'这是第 {idx} 条合成频道中文重点新闻摘要。',
            'body': f'这是第 {idx} 条合成频道中文重点新闻完整正文。',
            'url': f'https://example.test/news/{idx}',
            'published_at': (NOW - timedelta(hours=idx)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        })
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': posts,
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(), 'items': news,
    }, ensure_ascii=False), encoding='utf-8')

    archive = root / 'brief-archive'
    archive.mkdir(parents=True, exist_ok=True)
    days = ['2026-12-06', '2026-12-04', '2026-12-03']
    if not degraded:
        days.insert(0, '2026-12-07')
    for day in days:
        doc = {
            'schema': BRIEF_SCHEMA,
            'date': day,
            'timezone': 'Asia/Shanghai',
            'generated_at': f'{day}T06:08:00+08:00',
            'model': MODEL,
            'read_minutes': 2,
            'short_lead': f'{day} 订阅博主聚焦端侧推理与静态化工程实践，附 3 条频道重点补位。',
            'overview': (
                f'{day} 你订阅的工程类博主密集分享了端侧推理与自动化运维实践。'
                '产品创作者复盘了静态化交付如何降低长期维护成本。'
                '重点频道补位涵盖科技、财经与国际三条大事件，两分钟即可扫完。'
            ),
            'groups': [
                {
                    'id': 'ai',
                    'name': 'AI 与工程实践',
                    'items': [
                        {
                            'item_id': f'blog-synth:{i}',
                            'source_type': 'blogger',
                            'author': f'合成博主{i}',
                            'platform': '博客',
                            'platform_id': 'blog',
                            'published_at': f'{day}T05:1{i}:00+08:00',
                            'title_zh': f'{day} 博主精选第 {i} 条：本地化工具实测',
                            'summary_zh': f'{day} 第 {i} 条博主精选中文要点总结。',
                            'url': f'https://example.test/post/{i}',
                        }
                        for i in range(1, 5)
                    ],
                },
                {
                    'id': 'biz',
                    'name': '产品与数字生活',
                    'items': [
                        {
                            'item_id': f'blog-synth:{i}',
                            'source_type': 'blogger',
                            'author': f'合成博主{i}',
                            'platform': '博客',
                            'platform_id': 'blog',
                            'published_at': f'{day}T04:1{i}:00+08:00',
                            'title_zh': f'{day} 博主精选第 {i} 条：静态站阅读体验',
                            'summary_zh': f'{day} 第 {i} 条产品随笔中文要点总结。',
                            'url': f'https://example.test/post/{i}',
                        }
                        for i in range(5, 9)
                    ],
                },
            ],
            'channels': [
                {
                    'item_id': f'tnews365:{2000 + idx}',
                    'source_type': 'channel',
                    'channel': ch_name,
                    'channel_slug': slug,
                    'author': src_name,
                    'source_name': src_name,
                    'platform': ch_name,
                    'published_at': f'{day}T03:0{idx}:00+08:00',
                    'title_zh': f'{day} 频道补位第 {idx} 条大事件',
                    'summary_zh': f'{day} 第 {idx} 条频道补位中文速览。',
                    'url': f'https://example.test/news/{idx}',
                }
                for idx, (slug, ch_name, src_name) in enumerate([
                    ('tech-ai', '科技与 AI', '合成科技联播'),
                    ('finance', '财经', '合成财经观察'),
                    ('current', '时事', '合成国际速览'),
                ], 1)
            ],
        }
        (archive / f'{day}.json').write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')

    out = root / ('site-degraded' if degraded else 'site-normal')
    with mock.patch.object(site, '_run_archive', lambda items, out_dir, report: None):
        site.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=archive)
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class DailyBriefBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        cls.normal_out = _build_demo_site(root / 'normal', degraded=False)
        cls.degraded_out = _build_demo_site(root / 'degraded', degraded=True)
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _new_page(self, folder: Path, *, viewport=None, is_mobile=True):
        ctx = self.browser.new_context(
            viewport=viewport or {'width': 390, 'height': 844},
            is_mobile=is_mobile,
            has_touch=is_mobile,
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda err: errors.append(str(err)))
        self.addCleanup(lambda: self.assertEqual(errors, []))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            path = folder / (unquote(url.path).lstrip('/') or 'index.html')
            route.fulfill(
                status=200 if path.is_file() else 404,
                body=path.read_bytes() if path.is_file() else b'missing',
                content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
            )

        page.route('**/*', serve)
        return page

    def test_mobile_entry_brief_date_switch_and_open_item_drawer(self):
        page = self._new_page(self.normal_out)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        page.wait_for_timeout(150)
        # 2026-12-10 阿欢：首页不再放「每日简报」横条，入口只留底栏「简报」
        self.assertEqual(page.locator('#briefEntry, #briefEntrySlot').count(), 0)

        # 方案 M 差距 8：手机底栏同步 5 项（频道 / 博主 / 简报 / 热搜 / 收藏），与桌面左轨同一组入口
        self.assertEqual(page.locator('.tabbar button').count(), 5)
        self.assertEqual(page.locator('.tabbar [data-view="brief"]').inner_text().strip(), '简报')

        # 点底栏「简报」进入 #/brief；简报现在是底栏一项：底栏保留且「简报」高亮，简报页用自带返回头（隐藏 44px 顶栏）
        page.locator('.tabbar [data-view="brief"]').click()
        page.wait_for_selector('#view-brief.on .overview-card')
        self.assertEqual(urlsplit(page.url).fragment, '/brief')
        self.assertTrue(page.locator('.tabbar').is_visible())
        self.assertEqual(page.locator('.tabbar button.on').get_attribute('data-view'), 'brief')
        self.assertFalse(page.locator('#top').is_visible())
        self.assertEqual(page.locator('#view-brief .brief-card').count(), 8)
        self.assertEqual(page.locator('#view-brief .channel-row').count(), 3)
        self.assertEqual(page.locator('#briefDates .chip').count(), 7)
        self.assertTrue(page.locator('#briefDates [data-brief-date="2026-12-05"]').is_disabled())

        # 切换到 12/6 历史简报
        page.locator('#briefDates [data-brief-date="2026-12-06"]').click()
        page.wait_for_function("() => document.querySelector('#ovText')?.textContent?.includes('2026-12-06')")
        self.assertEqual(urlsplit(page.url).fragment, '/brief/2026-12-06')

        # 点击简报条目 → 调用 openItem(id) 打开现行 #articleView 抽屉
        page.locator('#view-brief .brief-card').first.click()
        page.wait_for_selector('#articleView.on')
        self.assertIn('合成博主中文长文标题第 1 篇', page.locator('#articleBody').inner_text())
        self.assertIn('合成博主完整中文正文', page.locator('#articleBody').inner_text())

        # 关闭详情抽屉回到 #/brief，再点返回频道回到频道首屏
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        self.assertTrue(page.locator('#view-brief.on').is_visible())
        page.locator('#briefBack').click()
        page.wait_for_selector('#view-channels.on')
        self.assertTrue(page.locator('.tabbar').is_visible())

    def test_degraded_entry_and_fallback_banner(self):
        page = self._new_page(self.degraded_out)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        self.assertEqual(page.locator('#briefEntry').count(), 0, '首页不放简报横条（降级也不放）')
        page.locator('.tabbar [data-view="brief"]').click()
        page.wait_for_selector('#briefDegraded')
        self.assertIn('暂未生成今日（12月7日）简报，当前展示最近一期（12月6日）', page.locator('#briefDegraded').inner_text())
        self.assertIn('2026-12-06', page.locator('#ovText').inner_text())
        self.assertTrue(page.locator('#briefDates [data-brief-date="2026-12-07"]').is_disabled())

    def test_desktop_deep_link_brief_date(self):
        page = self._new_page(self.normal_out, viewport={'width': 1280, 'height': 800}, is_mobile=False)
        page.goto('https://rebang.test/index.html#/brief/2026-12-04')
        page.wait_for_selector('#view-brief.on .overview-card')
        self.assertIn('2026-12-04', page.locator('#ovText').inner_text())
        self.assertTrue(page.locator('#top').is_visible())
        # 桌面端每日简报铺满右主读区（Wave 1），不横穿、不遮住左栏导航树，且无横向溢出
        nav, head = page.locator('#paneNav').bounding_box(), page.locator('.brief-top').bounding_box()
        self.assertGreaterEqual(head['x'], nav['x'] + nav['width'] - 1)
        self.assertGreaterEqual(head['width'], 600)
        self.assertLessEqual(head['x'] + head['width'], 1281)
        self.assertTrue(page.locator('.desk-nav [data-desk-view="brief"]').evaluate("e => e.classList.contains('on')"))
        self.assertLessEqual(page.locator('#view-brief .brief-main').evaluate('e => e.getBoundingClientRect().width'), 861)

    def test_missing_brief_index_degrades_silently_on_home(self):
        page = self._new_page(self.normal_out)
        page.route('**/data/brief/index.json*', lambda route: route.fulfill(status=404, body=b'missing'))
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        page.wait_for_timeout(150)
        self.assertEqual(page.locator('#briefEntry').count(), 0)
        self.assertTrue(page.locator('#briefEntrySlot').is_hidden())


if __name__ == '__main__':
    unittest.main()
