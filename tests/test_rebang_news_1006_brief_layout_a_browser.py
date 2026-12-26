"""item:1041 PR-1「拾光资讯简报页二合一（每日简报 + 我有 5 分钟上下合页）」浏览器端到端回归测试。

覆盖全部核心验收项（100% 合成离线数据，零联网，不触碰 tg.db / .env / 生产目录）：
1. 频道首页双端（手机 390×844 / 桌面 1440×900）清空顶部简报堆叠，首屏直达 01 头条大图与 02/03，底栏严格保持 5 项；
2. 桌面右栏空白态 #readerEmpty 极简瘦身，零「本轮导读」文案，「前往简报」按钮点击直达合页 #view-brief；
3. 合页 #/brief（桌面亮/暗、手机暗色、横屏暗色）：
   - 页面零「本轮导读」可见文案，且前端不发起 data/round.json 请求，保留本地旧 sg_round_read_v1 不清空；
   - 冷启动首页、进入默认简报、页面滚动、点击页内跳转「5 分钟读什么 ↓」、切换往期/当日日期，对 data/search-index.json 请求严格 === 0；
   - 0 圆角、3px 分栏线、≥44px 触控热区、0px 横向溢出、0 console/pageerror；
   - 查看往期日期（2026-12-25）隐藏「我有 5 分钟」与顶部跳转入口；
   - 点击「开始挑选」按需加载 search-index.json（精确 1 次），5 分钟包与当期简报全部条目（allBriefItems）及主已读集合 readIds 严格 0 重合；
   - 所有非简报在架条目均已读时诚实展示空态文案，绝不拿已读或简报条目填充；
   - 从每日简报或 5 分钟队列点开详情再返回，精准恢复滚动位置、锁住当前 5 分钟队列并恢复焦点；
   - 搜索面板 Wave-1A「关注单 / + 追后续」不受影响。
"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from importlib import import_module
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from rebang.brief import BRIEF_SCHEMA, MODEL
from rebang.site import builder

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

CST = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 26, 12, 15, tzinfo=CST)
LEAD_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="800" height="450">'
    '<rect width="100%" height="100%" fill="#1f2937"/>'
    '<text x="40" y="220" fill="#fff" font-size="36">LEAD 01</text></svg>'
)

BRIEF_ITEM_IDS = {'blog-simonw:1006-1', 'wechat-fp:1006-1', 'cna-world:1006-1'}


def _build_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    news_items = [
        {
            'id': 'cna-world:1006-1',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'cna-world',
            'source_name': 'CNA International',
            'title': '01 头条：合成国际要闻大图直达首屏验证',
            'summary': '这是用于验证清空简报堆叠后首屏第一眼直达 01 头条大图的合成摘要。',
            'body': '这是第一篇合成国际要闻的完整中文正文。' * 24,
            'image': {'url': 'https://rebang.test/media/lead-01.svg', 'width': 800, 'height': 450},
            'url': 'https://example.test/news/1006-1',
            'published_at': (NOW - timedelta(minutes=10)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        },
        {
            'id': 'bbc-world:1006-2',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': 'BBC World',
            'title': '02 双列卡：合成欧洲能源与供应链观察',
            'summary': '用于验证 02/03 双列文字卡紧随 01 头条进入首屏。',
            'body': '第二篇合成新闻完整中文正文。' * 16,
            'url': 'https://example.test/news/1006-2',
            'published_at': (NOW - timedelta(minutes=20)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        },
        {
            'id': 'dw-world:1006-3',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'dw-world',
            'source_name': '德国之声中文',
            'title': '03 双列卡：合成欧亚科技合作评估报告',
            'summary': '第三篇合成时事新闻摘要内容。',
            'body': '第三篇合成新闻完整中文正文。' * 16,
            'url': 'https://example.test/news/1006-3',
            'published_at': (NOW - timedelta(minutes=30)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        },
        {
            'id': 'wallstreetcn:1006-4',
            'kind': 'news',
            'channel': 'finance',
            'source_id': 'wallstreetcn',
            'source_name': '华尔街见闻',
            'title': '合成财经要闻：半导体资本开支季度速览',
            'summary': '用于凑足多频道未读补充样本。',
            'body': '财经频道合成长文正文段落。' * 30,
            'url': 'https://example.test/news/1006-4',
            'published_at': (NOW - timedelta(minutes=15)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        },
        {
            'id': 'mit-news-ai:1006-5',
            'kind': 'news',
            'channel': 'tech-ai',
            'source_id': 'mit-news-ai',
            'source_name': 'MIT News AI',
            'title': '合成科技频道：开源代码沙箱最新进展',
            'summary': '科技频道合成摘要。',
            'body': '科技频道合成正文内容。' * 35,
            'url': 'https://example.test/news/1006-5',
            'published_at': (NOW - timedelta(minutes=25)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        },
        {
            'id': 'selfhst:1006-6',
            'kind': 'news',
            'channel': 'tools',
            'source_id': 'selfhst',
            'source_name': 'selfh.st',
            'title': '合成工具项目：极速静态站阅读器工具',
            'summary': '工具与项目合成摘要。',
            'body': '工具与项目合成正文内容。' * 22,
            'url': 'https://example.test/news/1006-6',
            'published_at': (NOW - timedelta(minutes=35)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        },
    ]
    post_items = [
        {
            'id': 'blog-simonw:1006-1',
            'kind': 'post',
            'channel': None,
            'source_id': 'blog-simonw',
            'source_name': 'Simon Willison',
            'title': '合成博客：如何设计清爽的合页简报中心',
            'summary': '合成博客精选摘要内容。',
            'body': '合成博客长文正文。' * 30,
            'url': 'https://example.test/blog/1006-1',
            'published_at': (NOW - timedelta(minutes=12)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'blog', 'handle': 'simonw', 'display_name': 'Simon Willison', 'media': []},
        },
        {
            'id': 'x-karpathy:1006-own',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-karpathy',
            'source_name': 'Andrej Karpathy',
            'title': '合成原创推文：实测本地长上下文推理缓存',
            'summary': '合成原创推文摘要。',
            'body': '合成原创推文完整正文。' * 14,
            'url': 'https://example.test/x/1006-own',
            'published_at': (NOW - timedelta(minutes=18)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'x', 'handle': 'karpathy', 'display_name': 'Andrej Karpathy', 'media': []},
        },
        {
            'id': 'wechat-fp:1006-1',
            'kind': 'post',
            'channel': None,
            'source_id': 'wechat-fp',
            'source_name': 'Founder Park',
            'title': '合成公众号：AI 编程工作流演进复盘',
            'summary': '合成公众号精选摘要。',
            'body': '合成公众号深度正文内容。' * 28,
            'url': 'https://example.test/wechat/1006-1',
            'published_at': (NOW - timedelta(minutes=40)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {'platform': 'wechat', 'handle': 'fp', 'display_name': 'Founder Park', 'media': []},
        },
    ]
    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(), 'items': news_items,
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': post_items,
    }, ensure_ascii=False), encoding='utf-8')

    brief_dir = root / 'brief'
    brief_dir.mkdir(parents=True, exist_ok=True)
    for day in ('2026-12-26', '2026-12-25'):
        doc = {
            'schema': BRIEF_SCHEMA,
            'date': day,
            'timezone': 'Asia/Shanghai',
            'generated_at': f'{day}T06:08:00+08:00',
            'model': MODEL,
            'read_minutes': 2,
            'short_lead': f'{day} 合成简报导语：聚焦人工智能工具与前端布局演进。',
            'overview': (
                f'{day} 合成总览第一句：梳理今日核心科技与财经进展。'
                '第二句：总结订阅博主深度工程观察与开源实践。'
                '第三句：重点频道要闻同步覆盖国际与行业动态。'
            ),
            'groups': [
                {
                    'id': 'ai-dev',
                    'name': 'AI 工程实践',
                    'items': [
                        {
                            'item_id': 'blog-simonw:1006-1',
                            'source_type': 'blogger',
                            'author': 'Simon Willison',
                            'platform': '博客',
                            'platform_id': 'blog',
                            'published_at': f'{day}T05:10:00+08:00',
                            'title_zh': f'{day} 博主精选：合页简报中心实测',
                            'summary_zh': '合成博主精选中文要点。',
                            'url': 'https://example.test/blog/1006-1',
                        },
                        {
                            'item_id': 'wechat-fp:1006-1',
                            'source_type': 'blogger',
                            'author': 'Founder Park',
                            'platform': '公众号',
                            'platform_id': 'wechat',
                            'published_at': f'{day}T05:00:00+08:00',
                            'title_zh': f'{day} 博主精选：编程工作流复盘',
                            'summary_zh': '合成公众号精选中文要点。',
                            'url': 'https://example.test/wechat/1006-1',
                        },
                    ],
                },
            ],
            'channels': [
                {
                    'item_id': 'cna-world:1006-1',
                    'source_type': 'channel',
                    'channel': '时事',
                    'channel_slug': 'current',
                    'author': 'CNA International',
                    'source_name': 'CNA International',
                    'platform': '时事',
                    'published_at': f'{day}T04:30:00+08:00',
                    'title_zh': f'{day} 频道要闻：国际要闻直达首屏',
                    'summary_zh': '合成频道要闻中文速览。',
                    'url': 'https://example.test/news/1006-1',
                },
            ],
        }
        (brief_dir / f'{day}.json').write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')

    out = root / 'site'
    archive_mod = import_module('rebang.archive.build')
    with mock.patch.object(archive_mod, 'DEFAULT_ARCHIVE_DIR', root / 'private-archive'):
        builder.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=brief_dir)
    (out / 'media').mkdir(parents=True, exist_ok=True)
    (out / 'media' / 'lead-01.svg').write_text(LEAD_SVG, encoding='utf-8')
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class BriefMergedPageBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.site = _build_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _new_page(self, width: int, height: int, *, scheme: str, touch: bool, init_script: str | None = None):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=scheme,
            is_mobile=touch,
            has_touch=touch,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        if init_script:
            page.add_init_script(init_script)
        page.clock.install(time=NOW)
        errors: list[str] = []
        reqs: list[str] = []
        page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
        page.on('console', lambda m: errors.append(f'console.error: {m.text}') if m.type == 'error' else None)
        self.addCleanup(lambda: self.assertEqual(errors, [], f'{width}x{height} {scheme} errors: {errors}'))

        def serve(route):
            url = urlsplit(route.request.url)
            reqs.append(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            target = self.site / rel
            if target.is_file():
                return route.fulfill(
                    status=200,
                    body=target.read_bytes(),
                    content_type=mimetypes.guess_type(str(target))[0] or 'application/octet-stream',
                )
            return route.fulfill(status=404, body=b'missing')

        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html', wait_until='networkidle')
        page.locator('#app:not([aria-busy])').wait_for(timeout=10000)
        return page, reqs

    def test_1_channel_homepage_zero_brief_stack_and_zero_round_requests(self):
        for w, h, scheme, touch in ((390, 844, 'light', True), (390, 844, 'dark', True), (1440, 900, 'light', False)):
            with self.subTest(viewport=f'{w}x{h}', scheme=scheme):
                page, reqs = self._new_page(w, h, scheme=scheme, touch=touch)
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])
                self.assertEqual([u for u in reqs if 'round.json' in u], [])
                self.assertEqual(page.locator('#sgBriefHost, #sgBriefBlock, #sgRoundBlock, #sgFiveMinBlock').count(), 0)
                self.assertEqual(page.locator('.tabbar button').count(), 5)
                self.assertNotIn('本轮导读', page.locator('body').inner_text())

                lead = page.locator('.ch-sec[data-ch="current"] .feed-row.is-lead').first
                lead.wait_for(state='visible')
                lead_box = lead.bounding_box()
                self.assertIsNotNone(lead_box)
                self.assertLess(lead_box['y'], 300, f'{w}x{h} 01 头条起始纵坐标过高: {lead_box["y"]}px')
                card02 = page.locator('.ch-sec[data-ch="current"] .feed-row.is-grid-card').first
                card02_box = card02.bounding_box()
                self.assertIsNotNone(card02_box)
                self.assertLess(card02_box['y'], h, f'{w}x{h} 02 双列卡应进入首屏: y={card02_box["y"]}')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth - window.innerWidth'), 0)

    def test_2_desktop_empty_pane_minimal_zero_round_copy_and_go_brief_direct(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page, reqs = self._new_page(1440, 900, scheme=scheme, touch=False)
                self.assertEqual(page.locator('#readerGuideList, #qwEmptySwitch, #qwDesktopHost').count(), 0)
                self.assertTrue(page.locator('#readerEmpty').is_visible())
                self.assertTrue(page.locator('#btnStartReading').is_visible())
                self.assertTrue(page.locator('#btnGoBrief').is_visible())
                btn_text = page.locator('#btnGoBrief').inner_text()
                self.assertIn('前往「简报」看早报与 5 分钟短读', btn_text)
                self.assertNotIn('本轮导读', btn_text)
                self.assertTrue(page.locator('#readerEmpty .kbd-sheet').is_visible())

                page.locator('#btnGoBrief').click()
                page.locator('#view-brief.on .overview-card').wait_for(state='visible')
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])
                self.assertEqual([u for u in reqs if 'round.json' in u], [])
                self.assertNotIn('本轮导读', page.locator('#view-brief').inner_text())
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth - window.innerWidth'), 0)

    def test_3_merged_brief_cold_start_dedupe_past_hide_return_focus_and_watch_intact(self):
        matrix = [
            (1440, 900, 'light', False),
            (1440, 900, 'dark', False),
            (390, 844, 'dark', True),
            (844, 390, 'dark', True),
        ]
        # 预置 1 条主已读 + 1 条旧 sg_round_read_v1（验证严格排除 readIds 且不清旧本机记录）
        init_script = (
            "localStorage.setItem('sg_read_ids_v1', JSON.stringify(['bbc-world:1006-2']));"
            "localStorage.setItem('sg_round_read_v1', JSON.stringify({v:1, key:'old', ids:['cna-world:1006-1']}));"
        )
        for w, h, scheme, touch in matrix:
            with self.subTest(viewport=f'{w}x{h}', scheme=scheme):
                page, reqs = self._new_page(w, h, scheme=scheme, touch=touch, init_script=init_script)
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])
                self.assertEqual([u for u in reqs if 'round.json' in u], [])

                # 打开「简报」页
                if w >= 1024 and h > 520:
                    page.locator('.desk-nav [data-desk-view="brief"]').click()
                elif h <= 520:
                    page.locator('#btnExpandNav').click()
                    page.locator('.desk-nav [data-desk-view="brief"]').click()
                else:
                    page.locator('.tabbar [data-view="brief"]').click()

                page.locator('#view-brief.on .overview-card').wait_for(state='visible')
                # 1) 零「本轮导读」可见文案、无三段标签、保留旧 sg_round_read_v1、0 次索引请求
                self.assertEqual(page.locator('#briefSubTabs, #briefRoundPanel').count(), 0)
                self.assertNotIn('本轮导读', page.locator('#view-brief').inner_text())
                self.assertIsNotNone(page.evaluate("localStorage.getItem('sg_round_read_v1')"))
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])
                self.assertEqual([u for u in reqs if 'round.json' in u], [])
                self.assertTrue(page.locator('#briefDates').is_visible())
                self.assertTrue(page.locator('#briefFiveSection').is_visible())
                self.assertTrue(page.locator('#briefFiveSection [data-qw-start]').is_visible())
                self.assertTrue(page.locator('#briefJumpFive').is_visible())

                # 校验 0 圆角、3px 分栏线、>=44px 触控热区、0px 溢出
                border_top = page.locator('#briefFiveSection').evaluate('el => getComputedStyle(el).borderTopWidth')
                self.assertEqual(border_top, '3px')
                for sel in ('#briefJumpFive', '#briefFiveSection [data-qw-start]', '#briefFiveSection [data-qw-budget="5"]'):
                    box = page.locator(sel).bounding_box()
                    self.assertGreaterEqual(box['height'], 44, f'{sel} 触控高度不足 44px: {box}')
                    rad = page.locator(sel).evaluate('el => getComputedStyle(el).borderTopLeftRadius')
                    self.assertEqual(rad, '0px')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth - window.innerWidth'), 0)

                # 2) 页面滚动 + 点击页内跳转 + 切换往期日期 + 切回当日 -> search-index.json 请求仍严格 === 0
                page.locator('#briefJumpFive').click()
                page.wait_for_timeout(120)
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])

                page.locator('#briefDates [data-brief-date="2026-12-25"]').click()
                page.locator('#briefDates [data-brief-date="2026-12-25"].on').wait_for(state='visible')
                # 往期隐藏「我有 5 分钟」与顶部跳转入口
                self.assertEqual(page.locator('#briefFiveSection').count(), 0)
                self.assertEqual(page.locator('#briefJumpFive').count(), 0)
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])

                # 切回当日
                page.locator('#briefDates [data-brief-date="2026-12-26"]').click()
                page.locator('#briefFiveSection [data-qw-start]').wait_for(state='visible')
                self.assertEqual([u for u in reqs if 'search-index.json' in u], [])

                # 3) 点击「开始挑选」才按需加载 search-index.json（精确 1 次）
                page.locator('#briefFiveSection [data-qw-start]').click()
                page.locator('#briefFivePanel [data-qw-item-id]').first.wait_for(state='visible')
                self.assertEqual(len([u for u in reqs if 'search-index.json' in u]), 1)

                # 校验 5 分钟包与当期简报条目（BRIEF_ITEM_IDS）及主已读集合（bbc-world:1006-2）严格 0 重合
                picked_5 = page.locator('#briefFivePanel [data-qw-item-id]').evaluate_all('els => els.map(e => e.dataset.qwItemId)')
                self.assertGreaterEqual(len(picked_5), 1)
                self.assertEqual(set(picked_5) & BRIEF_ITEM_IDS, set(), f'不得与当期简报重合: {picked_5}')
                self.assertNotIn('bbc-world:1006-2', picked_5, '不得包含已读条目')

                # 切 10 分钟预算同样严格 0 重合，且不发起第二次索引请求
                page.locator('#briefFivePanel [data-qw-budget="10"]').click()
                self.assertEqual(len([u for u in reqs if 'search-index.json' in u]), 1)
                self.assertEqual(json.loads(page.evaluate("localStorage.getItem('sg_five_min_prefs_v1')"))['budget'], 10)
                queue_before = page.locator('#briefFivePanel [data-qw-item-id]').evaluate_all('els => els.map(e => e.dataset.qwItemId)')
                self.assertEqual(set(queue_before) & BRIEF_ITEM_IDS, set())
                self.assertNotIn('bbc-world:1006-2', queue_before)

                # 4) 从「我有 5 分钟」打开详情再返回：锁住当前队列、精准恢复滚动位与焦点
                target_five_btn = page.locator('#briefFivePanel [data-qw-item-id]').first
                target_five_id = target_five_btn.get_attribute('data-qw-item-id')
                target_five_btn.scroll_into_view_if_needed()
                five_scroll_before = page.evaluate('Math.round(document.querySelector("#view-brief .brief-sub").scrollTop)')
                target_five_btn.click()
                page.locator('#articleView.on').wait_for(state='visible')
                page.locator('#btnBack').click()
                page.locator('#articleView').wait_for(state='hidden')
                page.locator('#view-brief.on #briefFivePanel [data-qw-item-id]').first.wait_for(state='visible')
                queue_after = page.locator('#briefFivePanel [data-qw-item-id]').evaluate_all('els => els.map(e => e.dataset.qwItemId)')
                self.assertEqual(queue_after, queue_before, '返回后必须锁住当前 5 分钟队列')
                five_scroll_after = page.evaluate('Math.round(document.querySelector("#view-brief .brief-sub").scrollTop)')
                self.assertLessEqual(abs(five_scroll_after - five_scroll_before), 16, f'滚动位漂移: before={five_scroll_before}, after={five_scroll_after}')
                focused_five_id = page.evaluate('document.activeElement?.dataset?.qwItemId || null')
                self.assertEqual(focused_five_id, target_five_id, '返回后应恢复焦点至原条目')

                # 5) 从「每日简报」打开详情再返回：精准恢复位置、焦点，且 5 分钟队列仍锁住不丢失
                daily_btn = page.locator('#view-brief [data-brief-item="blog-simonw:1006-1"]').first
                daily_btn.scroll_into_view_if_needed()
                daily_scroll_before = page.evaluate('Math.round(document.querySelector("#view-brief .brief-sub").scrollTop)')
                daily_btn.click()
                page.locator('#articleView.on').wait_for(state='visible')
                page.locator('#btnBack').click()
                page.locator('#articleView').wait_for(state='hidden')
                daily_scroll_after = page.evaluate('Math.round(document.querySelector("#view-brief .brief-sub").scrollTop)')
                self.assertLessEqual(abs(daily_scroll_after - daily_scroll_before), 16)
                focused_daily_id = page.evaluate('document.activeElement?.dataset?.briefItem || null')
                self.assertEqual(focused_daily_id, 'blog-simonw:1006-1')
                self.assertEqual(
                    page.locator('#briefFivePanel [data-qw-item-id]').evaluate_all('els => els.map(e => e.dataset.qwItemId)'),
                    queue_before,
                )
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth - window.innerWidth'), 0)

                # 6) Wave-1A 搜索面板「关注单 / + 追后续」不受影响，底栏仍为 5 项
                self.assertEqual(page.locator('.tabbar button').count(), 5)
                if w >= 1024 and h > 520:
                    page.locator('.desk-nav [data-desk-view="channels"]').click()
                elif h <= 520:
                    page.locator('#btnExpandNav').click()
                    page.locator('.desk-nav [data-desk-view="channels"]').click()
                else:
                    page.locator('.tabbar [data-view="channels"]').click()
                page.locator('#btnSearch').click()
                page.locator('#search-panel.on [data-watch-section]').wait_for(state='visible')
                page.locator('[data-search-input]').fill('沙箱')
                page.locator('[data-search-watch]').wait_for(state='visible')
                page.locator('[data-search-watch]').click()
                self.assertEqual(page.locator('[data-search-watch]').inner_text().strip(), '已关注')
                page.locator('[data-search-close]').click()
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth - window.innerWidth'), 0)

    def test_4_all_non_brief_items_read_shows_honest_empty_state(self):
        all_non_brief = [
            'bbc-world:1006-2', 'dw-world:1006-3', 'wallstreetcn:1006-4',
            'mit-news-ai:1006-5', 'selfhst:1006-6', 'x-karpathy:1006-own',
        ]
        init_script = f"localStorage.setItem('sg_read_ids_v1', JSON.stringify({json.dumps(all_non_brief)}));"
        page, reqs = self._new_page(390, 844, scheme='light', touch=True, init_script=init_script)
        page.locator('.tabbar [data-view="brief"]').click()
        page.locator('#briefFiveSection [data-qw-start]').wait_for(state='visible')
        self.assertEqual([u for u in reqs if 'search-index.json' in u], [])
        page.locator('#briefFiveSection [data-qw-start]').click()
        page.locator('#briefFivePanel [data-qw-empty]').wait_for(state='visible')
        self.assertEqual(page.locator('#briefFivePanel [data-qw-item-id]').count(), 0)
        self.assertIn('这期简报之外暂无符合当前预算的未读条目', page.locator('#briefFivePanel [data-qw-empty]').inner_text())


if __name__ == '__main__':
    unittest.main()
