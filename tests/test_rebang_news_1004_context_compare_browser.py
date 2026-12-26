"""Wave-2A（item:1004）：详情页零 AI 找前情（三区回溯）与双源手动对照看 Playwright Chromium 端到端测试。

100% 合成数据、零联网、零修改已跟踪文件、绝不触碰 tg.db / .env / 生产目录。
覆盖：
- 1440x900 亮/暗、390x844 暗三视口与主题；
- 冷启动 search-index.json 与历史简报请求数严格 === 0；
- 点击「找前情」按需展开三区（本期相关 / 近期简报提及 / 本机曾看过），内存缓存复用零重复请求；
- 「+ 追后续」联动 Wave-1A 关注单且绝不污染 localStorage.sg_read_ids_v1；
- 桌面（>=900px）左右双栏独立滚动对照、交换左右、切换对照源与退出对照，不挤压破坏左/中两栏；
- 手机（<900px）双标签切换（当前篇 / 对照篇）严格 0px 横向溢出与退出对照；
- 历史简报不可得与对照正文缺失时的优雅静默降级（绝不白屏报错）；
- 0 console.error / 0 pageerror。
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

NOW = datetime(2026, 12, 26, 9, 30, 0, tzinfo=UTC)


def _make_post(
    platform: str,
    handle: str,
    name: str,
    idx: int,
    published_at: datetime,
    *,
    title: str = '',
    summary: str = '',
    body: str = '',
    blocks: list | None = None,
) -> dict:
    sid = handle if platform == 'telegram' else f'{platform}-{handle}'
    item = {
        'id': f'{sid}:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': sid,
        'source_name': name,
        'title': title,
        'summary': summary,
        'body': body,
        'url': f'https://example.test/{platform}/{handle}/{idx}',
        'published_at': published_at.isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
        'blogger': {
            'platform': platform,
            'handle': handle,
            'display_name': name,
            'avatar': None,
            'media': [],
            'quote': None,
        },
    }
    if blocks is not None:
        item['blocks'] = blocks
    return item


def _long_body(label: str, count: int = 24) -> str:
    return '\n\n'.join(
        f'{label} 第 {i + 1} 段：关于 NovaX-70B 推理吞吐、量化策略与多源对照实测的详细合成正文内容。'
        for i in range(count)
    )


def _build_synthetic_items() -> list[dict]:
    items: list[dict] = []
    # 主篇：带长正文便于验证双栏独立滚动
    items.append(
        news(
            'mit-news-ai', 'tech-ai', 1001,
            title='科技频道：NovaX-70B 推理框架进展',
            summary='NovaX-70B 在本地量化部署中实现吞吐翻倍。',
            body=_long_body('主篇 MIT News AI', 26),
            url='https://news.example.test/tech/1001',
            source_name='MIT News AI',
        ) | {'published_at': (NOW - timedelta(minutes=5)).isoformat(), 'chinese_release': True}
    )
    # 本期相关 #1：同主题财经报道（带长正文用于验证右栏独立滚动）
    items.append(
        news(
            'chattymoney', 'finance', 2001,
            title='财经观察：NovaX-70B 算力成本与云端定价变化',
            summary='多家云厂商围绕 NovaX-70B 调整推理计费模型。',
            body=_long_body('对照篇一 ChattyMoney', 26),
            url='https://news.example.test/finance/2001',
            source_name='ChattyMoney',
        ) | {'published_at': (NOW - timedelta(minutes=12)).isoformat(), 'chinese_release': True}
    )
    # 本期相关 #2：同主题时事报道
    items.append(
        news(
            'cna-world', 'current', 3001,
            title='时事快讯：NovaX-70B 开源生态与行业评测汇总',
            summary='开源社区公布 NovaX-70B 多项基准复现结果。',
            body=_long_body('对照篇二 CNA', 20),
            url='https://news.example.test/current/3001',
            source_name='CNA International',
        ) | {'published_at': (NOW - timedelta(minutes=20)).isoformat(), 'chinese_release': True}
    )
    # 本期相关 #3：博主帖子
    items.append(
        _make_post(
            'x', 'karpathy', 'Andrej Karpathy', 1, NOW - timedelta(minutes=25),
            title='实测 NovaX-70B 本地 4-bit 推理延迟',
            summary='今天在单卡上跑了 NovaX-70B，首字延迟与显存占用都很克制。',
            body='今天在单卡上跑了 NovaX-70B，首字延迟与显存占用都很克制。\n\n' + '补充测试日志与量化参数对比细节。' * 20,
        )
    )
    # 其余频道占位条目，确保 5 频道完整
    items.append(
        news(
            'apple-newsroom', 'digital', 4001,
            title='数码快讯：移动端能效实测',
            summary='移动端电池续航与散热曲线记录。',
            body='移动端电池续航与散热曲线记录。',
            url='https://news.example.test/digital/4001',
            source_name='Apple Newsroom',
        ) | {'published_at': (NOW - timedelta(minutes=30)).isoformat()}
    )
    items.append(
        news(
            'selfhst', 'tools', 5001,
            title='工具与项目：离线静态阅读器更新',
            summary='改进纯前端离线索引体验。',
            body='改进纯前端离线索引体验。',
            url='https://news.example.test/tools/5001',
            source_name='selfh.st',
        ) | {'published_at': (NOW - timedelta(minutes=40)).isoformat()}
    )
    return items


def _write_synthetic_briefs(site_dir: Path) -> None:
    brief_dir = site_dir / 'data' / 'brief'
    brief_dir.mkdir(parents=True, exist_ok=True)
    dates = [
        '2026-12-26',
        '2026-12-25',
        '2026-12-24',
        '2026-12-23',
        '2026-12-22',
        '2026-12-21',
        '2026-12-20',
    ]
    index_payload = {
        'schema': 'rebang.brief-index/1',
        'today': '2026-12-26',
        'latest_date': '2026-12-26',
        'degraded': False,
        'latest': {
            'date': '2026-12-26',
            'generated_at': '2026-12-26T06:00:00+08:00',
            'read_minutes': 2,
            'short_lead': '今日简报涵盖 AI 推理与基础设施动态。',
            'blogger_count': 1,
            'channel_count': 1,
            'group_names': ['AI 推理'],
        },
        'dates': [{'date': d, 'has_data': True} for d in dates],
    }
    (brief_dir / 'index.json').write_text(json.dumps(index_payload, ensure_ascii=False), encoding='utf-8')

    for d in dates:
        if d == '2026-12-24':
            doc = {
                'schema': 'rebang.brief/1',
                'date': d,
                'generated_at': f'{d}T06:00:00+08:00',
                'read_minutes': 2,
                'overview': '12月24日简报重点梳理 NovaX-70B 发布前夜的架构预告。',
                'groups': [{
                    'id': 'ai-infer',
                    'name': 'AI 推理',
                    'items': [{
                        'item_id': 'x-karpathy:old1',
                        'author': 'Andrej Karpathy',
                        'platform': '推特',
                        'platform_id': 'x',
                        'title_zh': 'NovaX-70B 早期权重结构流出解读',
                        'summary_zh': '重点分析 NovaX-70B 的分组注意力与显存优化。',
                        'published_at': f'{d}T05:10:00+08:00',
                        'url': 'https://example.test/brief/2026-12-24/1',
                    }],
                }],
                'channels': [],
            }
        elif d == '2026-12-22':
            doc = {
                'schema': 'rebang.brief/1',
                'date': d,
                'generated_at': f'{d}T06:00:00+08:00',
                'read_minutes': 2,
                'overview': '12月22日简报关注开源模型训练动态。',
                'groups': [],
                'channels': [{
                    'item_id': 'mit-news-ai:old2',
                    'channel': '科技与 AI',
                    'source_name': 'MIT News AI',
                    'title_zh': 'NovaX-70B 训练集群算力披露',
                    'summary_zh': '研究团队公开了 NovaX-70B 的训练能耗指标。',
                    'published_at': f'{d}T04:30:00+08:00',
                    'url': 'https://example.test/brief/2026-12-22/1',
                }],
            }
        else:
            doc = {
                'schema': 'rebang.brief/1',
                'date': d,
                'generated_at': f'{d}T06:00:00+08:00',
                'read_minutes': 2,
                'overview': f'{d} 常规行业动态汇总。',
                'groups': [],
                'channels': [],
            }
        (brief_dir / f'{d}.json').write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class ContextCompareBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / 'in').mkdir()
        (root / 'in' / 'ingest.json').write_text(json.dumps(envelope(_build_synthetic_items())), encoding='utf-8')
        (root / 'in' / 'hotsearch.json').write_text(json.dumps(hotsearch()), encoding='utf-8')
        cls.out = root / 'site'
        builder.build(cls.out, root / 'in', now=NOW, hot_archive_dir=root / 'hot')
        _write_synthetic_briefs(cls.out)
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open_page(
        self,
        *,
        viewport: dict,
        color_scheme: str = 'light',
        has_touch: bool = False,
        seed_recent: list[dict] | None = None,
        block_paths: set[str] | None = None,
    ):
        ctx = self.browser.new_context(
            viewport=viewport,
            color_scheme=color_scheme,
            has_touch=has_touch,
        )
        page = ctx.new_page()
        console_errors: list[str] = []
        page_errors: list[str] = []
        requests: list[str] = []
        page.on('console', lambda m: console_errors.append(m.text) if m.type == 'error' else None)
        page.on('pageerror', lambda e: page_errors.append(str(e)))

        def handler(route):
            req_path = unquote(urlsplit(route.request.url).path).lstrip('/') or 'index.html'
            requests.append(req_path)
            if block_paths and any(req_path.endswith(bp) for bp in block_paths):
                route.fulfill(status=404, body='Not Found')
                return
            file_path = self.out / req_path
            if file_path.is_file():
                ctype = mimetypes.guess_type(file_path.name)[0] or 'application/octet-stream'
                route.fulfill(status=200, content_type=ctype, body=file_path.read_bytes())
                return
            route.fulfill(status=404, body='Not Found')

        page.route('http://rebang.test/**', handler)
        if seed_recent is not None:
            page.add_init_script(f"localStorage.setItem('rebang_recent_v1', {json.dumps(json.dumps(seed_recent, ensure_ascii=False))});")
        page.goto('http://rebang.test/index.html', wait_until='networkidle')
        page.wait_for_selector('#channelRoot .feed-row')
        return ctx, page, requests, console_errors, page_errors

    def _seed_recent_items(self) -> list[dict]:
        return [{
            'id': 'hist-prev:1',
            'kind': 'news',
            'title': '上周回顾：NovaX-70B 基准预告片与路线图',
            'source_id': 'mit-news-ai',
            'source_name': 'MIT News AI',
            'channel': 'tech-ai',
            'platform': '',
            'published_at': '2026-12-20T08:00:00+08:00',
            'url': 'https://news.example.test/hist/1',
            'preview_only': False,
            'viewed_at': int(datetime(2026, 12, 23, 14, 30, tzinfo=UTC).timestamp() * 1000),
        }]

    def _open_tech_channel(self, page, is_desktop: bool) -> None:
        if is_desktop:
            page.locator('#navChannelTree [data-nav-ch="tech-ai"]').click()
        else:
            page.locator('[data-ch-pill="tech-ai"]').click()

    def test_desktop_light_and_dark_full_flow(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                ctx, page, requests, console_errors, page_errors = self._open_page(
                    viewport={'width': 1440, 'height': 900},
                    color_scheme=scheme,
                    seed_recent=self._seed_recent_items(),
                )
                try:
                    # 1. 冷启动：search-index.json 与历史简报（2026-12-24 等往期）请求数严格 === 0
                    self.assertEqual([r for r in requests if 'search-index.json' in r], [])
                    self.assertEqual(
                        [r for r in requests if r.startswith('data/brief/2026-12-') and not r.endswith('2026-12-26.json')],
                        [],
                        '冷启动严禁预拉历史简报',
                    )

                    # 打开科技频道中的 NovaX-70B 主篇
                    self._open_tech_channel(page, is_desktop=True)
                    row = page.locator('#channelRoot [data-id="mit-news-ai:1001"]').first
                    row.wait_for(state='visible')
                    row.click()
                    page.wait_for_selector('#articleView.on #btnArtContext:not([hidden])')

                    # 打开详情页后未点找前情前：search-index.json 与历史简报仍严格 === 0
                    self.assertEqual([r for r in requests if 'search-index.json' in r], [])
                    self.assertEqual(
                        [r for r in requests if r.startswith('data/brief/2026-12-') and not r.endswith('2026-12-26.json')],
                        [],
                    )

                    # 记录点击 + 追后续前的 sg_read_ids_v1 快照
                    read_before_ctx = page.evaluate("localStorage.getItem('sg_read_ids_v1')")

                    # 2. 点击「找前情」按需展开三区
                    page.locator('#btnArtContext').click()
                    page.wait_for_selector('#artContextPanel:not([hidden]) [data-cc-current-row="chattymoney:2001"]')
                    page.wait_for_selector('#artContextPanel [data-cc-brief-date="2026-12-24"]')
                    page.wait_for_selector('#artContextPanel [data-cc-history-id="hist-prev:1"]')

                    # 确认自动提取关键词为 NovaX-70B，且当前篇已排除出「本期相关」
                    self.assertEqual(page.locator('#artContextPanel [data-cc-input]').input_value(), 'NovaX-70B')
                    self.assertEqual(page.locator('#artContextPanel [data-cc-current-row="mit-news-ai:1001"]').count(), 0)
                    self.assertEqual(page.locator('#artContextPanel [data-cc-current-row]').count(), 3)
                    self.assertGreaterEqual(page.locator('#artContextPanel [data-cc-brief-date]').count(), 2)
                    self.assertEqual(page.locator('#artContextPanel [data-cc-history-id]').count(), 1)
                    self.assertIn('看过于', page.locator('#artContextPanel [data-cc-history-id="hist-prev:1"]').inner_text())

                    # 确认 search-index.json 与历史简报仅各按需请求一次
                    search_reqs_after_first = len([r for r in requests if 'search-index.json' in r])
                    hist_brief_reqs_after_first = len([r for r in requests if r == 'data/brief/2026-12-24.json'])
                    self.assertEqual(search_reqs_after_first, 1)
                    self.assertEqual(hist_brief_reqs_after_first, 1)

                    # 3. 微调关键词重搜：无命中分区优雅折叠且不重复发请求
                    page.locator('#artContextPanel [data-cc-input]').fill('绝无此词XYZ999')
                    page.locator('#artContextPanel .cc-submit').click()
                    page.wait_for_function("() => document.querySelector('#artContextPanel [data-cc-zone=\"current\"]')?.classList.contains('is-empty')")
                    self.assertTrue(page.locator('#artContextPanel [data-cc-zone-body="current"]').is_hidden())
                    self.assertTrue(page.locator('#artContextPanel [data-cc-zone-body="brief"]').is_hidden())
                    self.assertTrue(page.locator('#artContextPanel [data-cc-zone-body="history"]').is_hidden())
                    self.assertEqual(len([r for r in requests if 'search-index.json' in r]), 1, '重搜应复用内存缓存')
                    self.assertEqual(len([r for r in requests if r == 'data/brief/2026-12-24.json']), 1, '重搜应复用简报缓存')

                    # 点回提取词芯片 NovaX-70B
                    page.locator('#artContextPanel [data-cc-kw-chip="NovaX-70B"]').click()
                    page.wait_for_selector('#artContextPanel [data-cc-current-row="chattymoney:2001"]')

                    # 4. 点击「+ 追后续」联动 Wave-1A 关注单，不污染 sg_read_ids_v1
                    watch_btn = page.locator('#artContextPanel [data-cc-watch]')
                    self.assertEqual(watch_btn.inner_text().strip(), '+ 追后续')
                    watch_btn.click()
                    page.wait_for_function("() => document.querySelector('#artContextPanel [data-cc-watch]')?.getAttribute('aria-pressed') === 'true'")
                    self.assertEqual(watch_btn.inner_text().strip(), '已关注')
                    watch_raw = page.evaluate("localStorage.getItem('sg_watch_topics_v1')")
                    self.assertIn('NovaX-70B', watch_raw or '')
                    self.assertEqual(page.evaluate("localStorage.getItem('sg_read_ids_v1')"), read_before_ctx)

                    # Esc 收起找前情，不关闭文章
                    page.keyboard.press('Escape')
                    page.wait_for_selector('#artContextPanel', state='hidden')
                    self.assertTrue(page.locator('#articleView.on').is_visible())

                    # 再次打开找前情并进入「双源手动对照看」
                    page.locator('#btnArtContext').click()
                    page.wait_for_selector('#artContextPanel [data-cc-compare-id="chattymoney:2001"]')
                    nav_box_before = page.locator('#paneNav').bounding_box()
                    list_box_before = page.locator('#paneList').bounding_box()

                    page.locator('#artContextPanel [data-cc-compare-id="chattymoney:2001"]').click()
                    page.wait_for_selector('#articleView.is-compare-mode #artCompareView:not([hidden])')
                    page.wait_for_function("() => document.querySelector('.cc-cmp-pane-right')?.innerText.includes('对照篇一 ChattyMoney')")

                    # 5. 桌面双栏验证：左右并排、不挤压破坏左/中两栏、各自独立滚动、0 横向溢出
                    nav_box_after = page.locator('#paneNav').bounding_box()
                    list_box_after = page.locator('#paneList').bounding_box()
                    self.assertAlmostEqual(nav_box_before['width'], nav_box_after['width'], delta=1.5)
                    self.assertAlmostEqual(list_box_before['width'], list_box_after['width'], delta=1.5)

                    left_box = page.locator('.cc-cmp-pane-left').bounding_box()
                    right_box = page.locator('.cc-cmp-pane-right').bounding_box()
                    self.assertGreater(left_box['width'], 300)
                    self.assertGreater(right_box['width'], 300)
                    self.assertLessEqual(left_box['x'] + left_box['width'], right_box['x'] + 2)
                    self.assertFalse(page.locator('.cc-cmp-tabs').is_visible())

                    # 独立滚动校验
                    scroll_check = page.evaluate("""() => {
                        const l = document.querySelector('.cc-cmp-pane-left');
                        const r = document.querySelector('.cc-cmp-pane-right');
                        l.scrollTop = 180;
                        const rAfterL = r.scrollTop;
                        r.scrollTop = 140;
                        return { lTop: l.scrollTop, rTop: r.scrollTop, rAfterL, lOverflow: l.scrollHeight > l.clientHeight, rOverflow: r.scrollHeight > r.clientHeight };
                    }""")
                    self.assertTrue(scroll_check['lOverflow'] and scroll_check['rOverflow'])
                    self.assertEqual(scroll_check['rAfterL'], 0)
                    self.assertGreaterEqual(scroll_check['lTop'], 150)
                    self.assertGreaterEqual(scroll_check['rTop'], 120)

                    # 验证对照篇原链完整可用
                    self.assertEqual(
                        page.locator('.cc-cmp-pane-right .cc-pane-link').get_attribute('href'),
                        'https://news.example.test/finance/2001',
                    )

                    # 交换左右 & 切换对照源
                    page.locator('[data-cc-cmp-swap]').click()
                    self.assertEqual(page.locator('.cc-cmp-pane-left').get_attribute('data-cc-role'), 'compare')
                    self.assertEqual(page.locator('.cc-cmp-pane-right').get_attribute('data-cc-role'), 'primary')

                    page.locator('[data-cc-cmp-select]').select_option('cna-world:3001')
                    page.wait_for_function("() => document.querySelector('#artCompareView')?.innerText.includes('对照篇二 CNA')")

                    # 桌面 0 横向溢出
                    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    self.assertLessEqual(overflow, 0)

                    # 退出对照回到正常单栏详情
                    page.locator('[data-cc-cmp-exit]').click()
                    page.wait_for_function("() => !document.querySelector('#articleView')?.classList.contains('is-compare-mode')")
                    self.assertTrue(page.locator('#articleBody').is_visible())

                    self.assertEqual(console_errors, [], f'{scheme} console errors: {console_errors}')
                    self.assertEqual(page_errors, [], f'{scheme} page errors: {page_errors}')
                finally:
                    ctx.close()

    def test_mobile_390_dark_dual_tabs_and_zero_horizontal_overflow(self):
        ctx, page, requests, console_errors, page_errors = self._open_page(
            viewport={'width': 390, 'height': 844},
            color_scheme='dark',
            has_touch=True,
            seed_recent=self._seed_recent_items(),
        )
        try:
            self.assertEqual([r for r in requests if 'search-index.json' in r], [])
            page.locator('[data-ch-pill="tech-ai"]').click()
            row = page.locator('#channelRoot [data-id="mit-news-ai:1001"]').first
            row.wait_for(state='visible')
            row.click()
            page.wait_for_selector('#articleView.on #btnArtContext:not([hidden])')
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"),
                0,
                '手机详情态严禁横向溢出',
            )

            # 点找前情展开三区
            page.locator('#btnArtContext').click()
            page.wait_for_selector('#artContextPanel [data-cc-compare-id="chattymoney:2001"]')
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"),
                0,
                '手机找前情展开态严禁横向溢出',
            )

            # 进入双源对照：手机端为「当前篇 / 对照篇」双标签切换，非并排双列，严格 0px 横向溢出
            page.locator('#artContextPanel [data-cc-compare-id="chattymoney:2001"]').click()
            page.wait_for_selector('#articleView.is-compare-mode .cc-cmp-tabs')
            page.wait_for_function("() => document.querySelector('#artCompareView')?.innerText.includes('对照篇一 ChattyMoney')")

            self.assertTrue(page.locator('.cc-cmp-tabs').is_visible())
            self.assertFalse(page.locator('[data-cc-cmp-swap]').is_visible())
            self.assertTrue(page.locator('.cc-cmp-pane[data-cc-role="compare"]').is_visible())
            self.assertFalse(page.locator('.cc-cmp-pane[data-cc-role="primary"]').is_visible())
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"),
                0,
                '手机对照篇标签严禁横向溢出',
            )

            # 切换回「当前篇」标签
            page.locator('[data-cc-cmp-tab="primary"]').click()
            self.assertTrue(page.locator('.cc-cmp-pane[data-cc-role="primary"]').is_visible())
            self.assertFalse(page.locator('.cc-cmp-pane[data-cc-role="compare"]').is_visible())
            self.assertLessEqual(
                page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"),
                0,
                '手机当前篇标签严禁横向溢出',
            )

            # 退出对照恢复单栏详情与底栏
            page.locator('[data-cc-cmp-exit]').click()
            page.wait_for_function("() => !document.querySelector('#articleView')?.classList.contains('is-compare-mode')")
            self.assertTrue(page.locator('#articleBody').is_visible())
            self.assertTrue(page.locator('#dDock').is_visible())

            self.assertEqual(console_errors, [], f'mobile console errors: {console_errors}')
            self.assertEqual(page_errors, [], f'mobile page errors: {page_errors}')
        finally:
            ctx.close()

    def test_graceful_degradation_when_briefs_and_compare_detail_unavailable(self):
        # 模拟历史简报文件与对照条目完整页均不可得：绝不白屏或 pageerror
        ctx, page, _, _, page_errors = self._open_page(
            viewport={'width': 1440, 'height': 900},
            color_scheme='light',
            block_paths={'brief/index.json', 'id-index.json'},
        )
        try:
            self._open_tech_channel(page, is_desktop=True)
            page.locator('#channelRoot [data-id="mit-news-ai:1001"]').first.click()
            page.wait_for_selector('#articleView.on #btnArtContext:not([hidden])')

            page.locator('#btnArtContext').click()
            page.wait_for_selector('#artContextPanel [data-cc-compare-id="x-karpathy:1"]')
            # 简报分区静默降级折叠为「暂不可用」
            self.assertIn('暂不可用', page.locator('#artContextPanel [data-cc-zone="brief"]').inner_text())

            # 对照目标 x-karpathy:1 无法加载完整正文时，如实展示索引摘要 + 发布时间（search-index 不含 url 时不伪造空链接），不白屏报错
            page.locator('#artContextPanel [data-cc-compare-id="x-karpathy:1"]').click()
            page.wait_for_selector('#articleView.is-compare-mode .cc-fallback-note')
            right_text = page.locator('.cc-cmp-pane-right').inner_text()
            self.assertIn('未获取到完整正文', right_text)
            self.assertIn('实测 NovaX-70B 本地 4-bit 推理延迟', right_text)
            self.assertIn('今天在单卡上跑了 NovaX-70B', right_text)
            self.assertEqual(page.locator('.cc-cmp-pane-right .cc-pane-link').count(), 0)
            self.assertEqual(page_errors, [], f'degradation page errors: {page_errors}')
        finally:
            ctx.close()


if __name__ == '__main__':
    unittest.main()
