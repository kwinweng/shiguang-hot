"""PR-1（item:677）QMReader 三栏阅读工作台与无重卡移动流 7 组红队浏览器回归测试。"""
from __future__ import annotations

import json
import math
import mimetypes
import re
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
NOW = datetime(2026, 12, 16, 12, 0, tzinfo=BJT)

CHANNELS = [
    ('current', '时事', 'cna-world', '中央社国际'),
    ('finance', '财经', 'chattymoney', '财经观察'),
    ('tech-ai', '科技与 AI', 'google-blog', 'Google 工程'),
    ('digital', '数码', 'apple-newsroom', 'Apple 新闻稿'),
    ('tools', '工具与项目', 'selfhst', '开源周刊'),
]

PLATFORMS = [
    ('x', '推特', 'karpathy', 'Andrej Karpathy'),
    ('telegram', '电报', 'tnews365', '竹新社电报'),
    ('weibo', '微博', '1560906700', '阑夕'),
    ('jike', '即刻', 'jike-demo', '产品沉思录'),
    ('wechat', '公众号', 'wx-demo', '拾光技术观察'),
    ('youtube', '油管', 'yt-demo', '3Blue1Brown'),
    ('blog', '博客', 'blog-demo', 'Simon Willison'),
]


def _svg_image(w: int, h: int, bg: str, accent: str, label: str) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<rect width="{w}" height="{h}" fill="{bg}"/>'
        f'<circle cx="{w // 2}" cy="{h // 2}" r="{min(w, h) // 3}" fill="{accent}" opacity="0.28"/>'
        f'<text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" '
        f'fill="{accent}" font-family="sans-serif" font-size="{max(14, min(w, h) // 6)}" font-weight="700">{label}</text>'
        '</svg>'
    ).encode('utf-8')


def _parse_rgba(css_color: str) -> tuple[float, float, float, float]:
    m = re.match(r'rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)(?:\s*,\s*([0-9.]+))?\s*\)', css_color.strip())
    if not m:
        raise ValueError(f'无法解析颜色: {css_color!r}')
    r, g, b = float(m.group(1)), float(m.group(2)), float(m.group(3))
    a = float(m.group(4)) if m.group(4) is not None else 1.0
    return r, g, b, a


def _blend_over(fg: tuple[float, float, float, float], bg: tuple[float, float, float, float]) -> tuple[float, float, float]:
    fr, fg_c, fb, fa = fg
    br, bg_c, bb, _ = bg
    return (
        fr * fa + br * (1.0 - fa),
        fg_c * fa + bg_c * (1.0 - fa),
        fb * fa + bb * (1.0 - fa),
    )


def _rel_luminance(rgb: tuple[float, float, float]) -> float:
    def lin(c: float) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast_ratio(fg_css: str, bg_css: str) -> float:
    bg_rgba = _parse_rgba(bg_css)
    fg_rgba = _parse_rgba(fg_css)
    bg_rgb = (bg_rgba[0], bg_rgba[1], bg_rgba[2])
    fg_rgb = _blend_over(fg_rgba, bg_rgba)
    l1 = _rel_luminance(fg_rgb)
    l2 = _rel_luminance(bg_rgb)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def build_qmreader_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)

    sample_titles = [
        '半导体先进封装产能加速扩张，2026 下半年供应链交付周期趋稳',
        'SupercalifragilisticexpialidociousWorkbenchStressTestTitleWithoutSpaces20261216 与超长中文标题在窄屏三栏与移动无重卡列表中的断行零溢出压力测试样本',
        '全球央行利率决议落地：温和通胀预期下的长期债券定价逻辑重塑',
        '新一代本地推理引擎发布：消费级笔记本离线运行长上下文模型延迟减半',
        '深度评测：纸感墨水屏阅读器与三栏桌面阅读工作台的护眼对比实验',
        '城市轨道交通智慧调度系统上线，高峰期准点率提升至历史新高',
        '开源静态站构建器年度总结：零外链字体与极细分隔线的设计演进',
        '跨平台同步协议草案公布，离线优先阅读体验成为主流共识',
        '新能源储能电站并网规模突破新节点，峰谷电价机制持续完善',
        '欧洲数字市场合规报告发布，浏览器生态与隐私沙盒迎来新平衡',
    ]

    news_items = []
    idx = 0
    for ch_idx, (slug, ch_name, src_id, src_name) in enumerate(CHANNELS):
        count = 10 if slug == 'current' else 4
        for i in range(count):
            t = NOW - timedelta(minutes=12 * (idx + 1))
            title = sample_titles[i % len(sample_titles)] if slug == 'current' else f'{ch_name}精选观察 #{i + 1}：{sample_titles[(i + ch_idx) % len(sample_titles)]}'
            item: dict = {
                'id': f'{src_id}:pr1-{i}',
                'kind': 'news',
                'channel': slug,
                'source_id': src_id,
                'source_name': src_name,
                'title': title,
                'summary': f'{ch_name}频道第 {i + 1} 条合成摘要，用于验证三栏工作台、无重卡列表首屏密度与本机未读闭环。',
                'body': (
                    f'这是「{title}」的第一段正文，检验书页级排版行高、字号与三套纸感主题对比度。\n\n'
                    '三栏工作台让左栏导航树、中栏紧凑信息流与右栏书页正文同屏协作，切换文章时中栏滚动位保持原样。'
                    '全站四套字体全部走系统本机字体栈，图标全部内联 24×24 Lucide 1.6px 线性 SVG，零外部字体与 CDN 请求。\n\n'
                    '在移动端 390×844 视口下，列表采用 1px 极细分隔线与右侧 56×56 小方图，兼顾一屏信息密度与轻盈可读性。'
                ),
                'blocks': [
                    {'type': 'p', 'text': f'这是「{title}」的第一段正文，检验书页级排版行高、字号与三套纸感主题对比度。'},
                    {'type': 'h', 'level': 2, 'text': '一、核心变化与工程背景'},
                    {'type': 'p', 'text': '三栏工作台让左栏导航树、中栏紧凑信息流与右栏书页正文同屏协作，切换文章时中栏滚动位保持原样。' * 4},
                    {'type': 'h', 'level': 2, 'text': '二、离线零外链与无障碍约束'},
                    {'type': 'p', 'text': '全站四套字体全部走系统本机字体栈，图标全部内联 24×24 Lucide 1.6px 线性 SVG，零外部字体与 CDN 请求。' * 4},
                ],
                'url': f'https://example.test/{slug}/{i}',
                'published_at': t.isoformat(),
                'fetched_at': NOW.isoformat(),
                'lang': 'zh',
                'translated': False,
            }
            # 构造有图、无图、破图三类样本（覆盖红队 4）
            if slug == 'current' and i == 1:
                # 超长标题 + 破图样本（缩略图与正文破图降级）
                item['image'] = {'url': 'https://rebang.test/broken-thumb.png', 'width': 480, 'height': 320}
                item['blocks'].insert(1, {'type': 'img', 'src': 'https://rebang.test/broken-body.png', 'alt': '破图测试'})
            elif slug == 'current' and i == 2:
                # 纯无图条目
                item['image'] = None
            elif i % 3 != 2:
                item['image'] = {'url': f'https://rebang.test/synth-img/{slug}-{i}.svg', 'width': 640, 'height': 420}
            news_items.append(item)
            idx += 1

    blogger_items = []
    for p_idx, (pid, pname, handle, dname) in enumerate(PLATFORMS):
        for j in range(2):
            t = NOW - timedelta(minutes=25 * (p_idx * 2 + j + 1))
            blogger_items.append({
                'id': f'{pid}-{handle}:pr1-{j}',
                'kind': 'post',
                'channel': None,
                'source_id': f'{pid}-{handle}',
                'source_name': dname,
                'title': f'{dname}：{pname}视角下的阅读工具演进 #{j + 1}',
                'summary': f'{dname} 在 {pname} 发布的合成帖文 #{j + 1}，验证 7 平台博主树未读计数实时联动。',
                'body': f'{dname} 在 {pname} 发布的完整合成帖文 #{j + 1}，正文结构清晰，适合桌面右栏与手机全屏阅读。',
                'url': f'https://example.test/blogger/{pid}/{j}',
                'published_at': t.isoformat(),
                'fetched_at': NOW.isoformat(),
                'lang': 'zh',
                'translated': False,
                'blogger': {
                    'platform': pid,
                    'handle': handle,
                    'display_name': dname,
                    'media': [{'type': 'image', 'url': f'https://rebang.test/synth-img/{pid}-{j}.svg'}] if j == 0 else [],
                    'metrics': {'reply': 12 + j, 'repost': 34 + p_idx, 'like': 180 + p_idx * 10},
                },
            })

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

    health_doc = {
        'schema': 'rebang.source-health/1',
        'generated_at': NOW.isoformat(),
        'sources': [
            {'id': 'cna-world', 'name': '中央社国际', 'group': 1, 'status': 'ok', 'last_ok_at': (NOW - timedelta(minutes=20)).isoformat()},
            {'id': 'wsj-cn', 'name': '华尔街日报', 'group': 2, 'status': 'stale', 'last_ok_at': (NOW - timedelta(hours=36)).isoformat(), 'reason': '超过 24 小时未见新稿'},
            {'id': 'openai-blog', 'name': 'OpenAI 工程', 'group': 3, 'status': 'error', 'last_ok_at': (NOW - timedelta(hours=5)).isoformat(), 'reason': '抓取超时'},
            {
                'id': 'bloggers-x',
                'name': '推特',
                'platform': 'x',
                'status': 'ok',
                'accounts': [
                    {'name': 'Andrej Karpathy', 'status': 'ok', 'last_ok_at': (NOW - timedelta(minutes=30)).isoformat()},
                ],
            },
        ],
    }

    out = root / 'site'
    with mock.patch.object(site, '_run_archive', lambda items, out_dir, report: None):
        site.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
    (out / 'data/health.json').write_text(json.dumps(health_doc, ensure_ascii=False), encoding='utf-8')
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class QMReaderPR1BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = build_qmreader_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open(self, width: int, height: int, *, color_scheme: str = 'light', init_script: str | None = None):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=color_scheme,
            is_mobile=width < 768,
            has_touch=width < 768,
        )
        self.addCleanup(ctx.close)
        if init_script:
            ctx.add_init_script(init_script)
        page = ctx.new_page()
        errors: list[str] = []
        external_reqs: list[str] = []
        page.on('pageerror', lambda e: errors.append(str(e)))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                external_reqs.append(route.request.url)
                return route.abort()
            if url.path in ('/broken-thumb.png', '/broken-body.png'):
                return route.fulfill(status=404, body=b'not found')
            if url.path.startswith('/synth-img/'):
                label = url.path.rsplit('/', 1)[-1].replace('.svg', '').upper()[:8]
                return route.fulfill(
                    status=200,
                    body=_svg_image(320, 220, '#E8EEF5', '#2563EB', label),
                    content_type='image/svg+xml',
                )
            fp = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            if fp.is_file():
                mime, _ = mimetypes.guess_type(str(fp))
                return route.fulfill(status=200, body=fp.read_bytes(), content_type=mime or 'application/octet-stream')
            return route.fulfill(status=404, body=b'missing')

        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        return page, errors, external_reqs

    # 红队 1：无痕模式（localStorage 抛错）与损坏 JSON 写入安全降级零抛错
    def test_rt1_incognito_storage_errors_and_corrupt_json_degrade_safely(self):
        throw_script = """
        (() => {
            const fail = () => { throw new DOMException('Blocked in incognito', 'SecurityError'); };
            Storage.prototype.getItem = fail;
            Storage.prototype.setItem = fail;
            Storage.prototype.removeItem = fail;
        })();
        """
        page, errors, _ = self._open(1440, 900, init_script=throw_script)
        page.locator('#btnTheme').click()
        self.assertEqual(page.evaluate('document.documentElement.dataset.theme'), 'dark')
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        page.locator('#btnMarkAllRead').click()
        page.locator('#toast.on .toast-undo').wait_for()
        page.locator('#toast.on .toast-undo').click()
        page.locator('#btnCollapseNav').click()
        self.assertTrue(page.locator('#app').evaluate('el => el.classList.contains("is-nav-collapsed")'))
        self.assertEqual(errors, [], f'无痕模式出现未捕获异常: {errors}')

        corrupt_script = """
        (() => {
            localStorage.setItem('sg_read_ids_v1', '{broken-json');
            localStorage.setItem('sg_reader_prefs_v1', '{"theme":"evil","font":"comic","fontSize":999,"lineHeight":"huge","colWidth":"giant"}');
            localStorage.setItem('sg_workbench_v1', '{"listWidth":"NaN","navCollapsed":"not-bool"}');
        })();
        """
        page2, errors2, _ = self._open(1440, 900, init_script=corrupt_script)
        self.assertEqual(errors2, [], f'损坏 JSON 导致页面报错: {errors2}')
        # 越界字号 999 应钳位到安全上限 22px；非法的 listWidth:"NaN" 回退默认值 344px
        self.assertEqual(page2.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--rfs').trim()"), '22px')
        self.assertEqual(page2.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--wb-list-w').trim()"), '344px')
        self.assertGreater(page2.locator('.ch-sec[data-ch="current"] .feed-row.unread').count(), 5)

        bad_json_script = """
        (() => {
            localStorage.setItem('sg_read_ids_v1', 'not-json');
            localStorage.setItem('sg_reader_prefs_v1', '{invalid');
            localStorage.setItem('sg_workbench_v1', '[1,2,3');
        })();
        """
        page3, errors3, _ = self._open(1440, 900, init_script=bad_json_script)
        self.assertEqual(errors3, [], f'语法损坏 JSON 导致页面报错: {errors3}')
        self.assertEqual(page3.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--rfs').trim()"), '17px')
        self.assertEqual(page3.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--wb-list-w').trim()"), '344px')

    # 红队 2：一键全标已读 + 5 秒内撤销精准恢复该批次 + 超过 2,000 条上限 FIFO 裁剪
    def test_rt2_mark_all_read_exact_undo_and_2000_cap_eviction(self):
        page, errors, _ = self._open(1440, 900)
        rows = page.locator('.ch-sec[data-ch="current"] .feed-row')
        total = rows.count()
        self.assertGreaterEqual(total, 8)
        pre_read_id = rows.nth(0).get_attribute('data-id')
        rows.nth(0).click()
        page.locator('#articleView.on').wait_for()
        self.assertTrue(rows.nth(0).evaluate('el => el.classList.contains("read")'))
        self.assertEqual(page.locator('#unreadTabCount').inner_text().strip(), str(total - 1))

        # 一键全标已读，仅标记当前视图剩余未读项
        page.locator('#btnMarkAllRead').click()
        undo = page.locator('#toast.on .toast-undo')
        undo.wait_for()
        self.assertEqual(undo.inner_text().strip(), '撤销')
        self.assertEqual(page.locator('#unreadTabCount').inner_text().strip(), '0')
        self.assertEqual(page.locator('#navChannelTree [data-nav-ch-cnt="current"]').inner_text().strip(), '')

        # 点击撤销：精准恢复该批次，绝不误改此前已读的 pre_read_id
        undo.click()
        self.assertEqual(page.locator('#unreadTabCount').inner_text().strip(), str(total - 1))
        self.assertTrue(
            page.locator(f'.ch-sec[data-ch="current"] .feed-row[data-id="{pre_read_id}"]').evaluate('el => el.classList.contains("read")'),
            '撤销不应回滚此前已读条目',
        )
        self.assertTrue(
            rows.nth(1).evaluate('el => el.classList.contains("unread")'),
            '撤销应精准恢复本次批量标记的条目',
        )

        # 2,000 条上限 FIFO 裁剪实测
        seed_script = """
        (() => {
            const ids = Array.from({length: 2000}, (_, i) => 'seed:' + i);
            localStorage.setItem('sg_read_ids_v1', JSON.stringify(ids));
        })();
        """
        page2, errors2, _ = self._open(1440, 900, init_script=seed_script)
        first_row = page2.locator('.ch-sec[data-ch="current"] .feed-row').first
        first_id = first_row.get_attribute('data-id')
        first_row.click()
        page2.locator('#articleView.on').wait_for()
        stored = page2.evaluate("JSON.parse(localStorage.getItem('sg_read_ids_v1') || '[]')")
        self.assertEqual(len(stored), 2000)
        self.assertNotIn('seed:0', stored, '超出 2,000 上限应 FIFO 裁剪最早条目')
        self.assertIn('seed:1', stored)
        self.assertEqual(stored[-1], first_id)
        self.assertEqual(errors + errors2, [])

    # 红队 3：当前视图 0 未读 / 全已读空态 + 5 频道 / 7 平台博主未读角标实时联动
    def test_rt3_zero_unread_empty_state_and_5ch_7plat_live_unread_sync(self):
        page, errors, _ = self._open(1440, 900)
        self.assertEqual(page.locator('#navChannelTree [data-nav-ch]').count(), 5)
        self.assertEqual(page.locator('#navBloggerTree [data-nav-plat]').count(), 7)

        # 切到「未读」后点全标已读 → 出现 0 未读空态 → 点「查看全部」切回
        page.locator('#listTabs [data-read-filter="unread"]').click()
        page.locator('#btnMarkAllRead').click()
        empty = page.locator('.ch-sec[data-ch="current"] [data-unread-empty]')
        empty.wait_for(state='visible')
        self.assertIn('没有未读条目', empty.inner_text())
        empty.locator('[data-show-all-read]').click()
        self.assertEqual(page.locator('#app').get_attribute('data-read-filter'), 'all')
        self.assertEqual(empty.count(), 0)

        # 切换财经频道并点开第一篇，校验左栏频道角标与中栏未读计数同步 -1
        page.locator('#navChannelTree [data-nav-ch="finance"]').click()
        page.locator('.ch-sec[data-ch="finance"] .feed-row').first.wait_for(state='visible')
        fin_cnt = page.locator('#navChannelTree [data-nav-ch-cnt="finance"]')
        before_fin = int(fin_cnt.inner_text().strip())
        self.assertGreater(before_fin, 1)
        page.locator('.ch-sec[data-ch="finance"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        self.assertEqual(int(fin_cnt.inner_text().strip()), before_fin - 1)
        self.assertEqual(int(page.locator('#unreadTabCount').inner_text().strip()), before_fin - 1)
        self.assertIn(f'{before_fin - 1} 未读', page.locator('#listStat').inner_text())

        # 切到博主 7 平台树中的「推特」，点击短帖原地展开并验证平台角标实时联动
        page.locator('#navBloggerTree [data-nav-plat="x"]').click()
        page.locator('#blRows .tweet.brow').first.wait_for()
        x_cnt = page.locator('#navBloggerTree [data-nav-plat-cnt="x"]')
        before_x = int(x_cnt.inner_text().strip())
        self.assertGreaterEqual(before_x, 2)
        page.locator('#blRows .tweet.brow .b-title').first.click()
        page.locator('#blRows .tweet.brow.is-inline-expanded [data-inline-detail]').first.wait_for()
        self.assertEqual(int(x_cnt.inner_text().strip()), before_x - 1)
        self.assertEqual(errors, [])

    # 红队 4：超长中英文标题、无图、破图降级在 56×56 右侧小图与桌面三栏下零横向溢出（且无假双语钮）
    def test_rt4_long_titles_no_image_broken_image_zero_overflow_and_no_fake_bilingual_btn(self):
        for w, h in ((390, 844), (1440, 900)):
            with self.subTest(viewport=f'{w}x{h}'):
                page, errors, _ = self._open(w, h)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)
                # 超长连续英文+中文标题 + 破图条目（cna-world:pr1-1）
                broken_row = page.locator('.ch-sec[data-ch="current"] .feed-row[data-id="cna-world:pr1-1"]')
                broken_row.scroll_into_view_if_needed()
                box = broken_row.bounding_box()
                self.assertLessEqual(box['x'] + box['width'], w + 1)
                h3_overflow = broken_row.locator('h3').evaluate('el => el.scrollWidth - el.clientWidth')
                self.assertLessEqual(h3_overflow, 1, '超长连续英文标题必须断行不溢出')
                # 无图条目（cna-world:pr1-2）
                noimg_row = page.locator('.ch-sec[data-ch="current"] .feed-row[data-id="cna-world:pr1-2"]')
                self.assertTrue(noimg_row.evaluate('el => el.classList.contains("noimg")'))
                self.assertEqual(noimg_row.locator('.thumb').count(), 0)
                # 打开破图条目：正文出现定高破图占位与 ≥44×44 重试按钮，且无假「中文｜原文」切换钮
                broken_row.locator('h3').click()
                page.locator('#articleView.on').wait_for()
                fb = page.locator('#articleBody .img-fallback')
                fb.wait_for(state='visible')
                retry_box = fb.locator('[data-img-retry]').bounding_box()
                self.assertGreaterEqual(retry_box['width'], 44)
                self.assertGreaterEqual(retry_box['height'], 44)
                self.assertEqual(page.locator('#articleView [data-art-orig]').count(), 0, '无站内双语原文时不摆假切换钮')
                self.assertTrue(page.locator('#btnArtOrig').is_visible(), '保留原网页直达链接')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)
                self.assertEqual(errors, [])

    # 红队 5：桌面三栏拖拽 300/420px 极限持久化 + 左栏折叠持久化 + 768px 平板双栏/抽屉零断层
    def test_rt5_desktop_resizer_collapse_persistence_and_tablet_768_drawer(self):
        page, errors, _ = self._open(1440, 900)
        nav_w = page.locator('#paneNav').bounding_box()['width']
        list_w = page.locator('#paneList').bounding_box()['width']
        reader_w = page.locator('#readerPane').bounding_box()['width']
        self.assertAlmostEqual(nav_w, 232, delta=2)
        self.assertAlmostEqual(list_w, 344, delta=2)
        self.assertGreater(reader_w, 700)

        # 拖拽分隔条到下限 300px 并刷新持久化
        resizer = page.locator('#paneResizer')
        rb = resizer.bounding_box()
        page.mouse.move(rb['x'] + rb['width'] / 2, rb['y'] + 200)
        page.mouse.down()
        page.mouse.move(nav_w + 180, rb['y'] + 200)  # 故意拖超下限，验证钳位至 300px
        page.mouse.up()
        self.assertAlmostEqual(page.locator('#paneList').bounding_box()['width'], 300, delta=2)
        page.reload()
        page.wait_for_selector('#app:not([aria-busy])')
        self.assertAlmostEqual(page.locator('#paneList').bounding_box()['width'], 300, delta=2)

        # 拖拽分隔条到上限 420px 并刷新持久化
        rb2 = page.locator('#paneResizer').bounding_box()
        page.mouse.move(rb2['x'] + rb2['width'] / 2, rb2['y'] + 200)
        page.mouse.down()
        page.mouse.move(nav_w + 560, rb2['y'] + 200)  # 故意拖超上限，验证钳位至 420px
        page.mouse.up()
        self.assertAlmostEqual(page.locator('#paneList').bounding_box()['width'], 420, delta=2)
        page.reload()
        page.wait_for_selector('#app:not([aria-busy])')
        self.assertAlmostEqual(page.locator('#paneList').bounding_box()['width'], 420, delta=2)

        # 左栏折叠与展开持久化
        page.locator('#btnCollapseNav').click()
        self.assertTrue(page.locator('#app').evaluate('el => el.classList.contains("is-nav-collapsed")'))
        self.assertAlmostEqual(page.locator('#paneNav').bounding_box()['width'], 0, delta=1)
        self.assertTrue(page.locator('#btnExpandNav').is_visible())
        page.reload()
        page.wait_for_selector('#app:not([aria-busy])')
        self.assertTrue(page.locator('#app').evaluate('el => el.classList.contains("is-nav-collapsed")'))
        page.locator('#btnExpandNav').click()
        self.assertFalse(page.locator('#app').evaluate('el => el.classList.contains("is-nav-collapsed")'))
        self.assertAlmostEqual(page.locator('#paneNav').bounding_box()['width'], 232, delta=2)

        # 平板 768×1024：56px Mini Rail + 弹性中栏（260–320px）+ 右栏 + 顶部抽屉呼出/Esc 收起零断层
        tab_page, tab_errors, _ = self._open(768, 1024)
        self.assertAlmostEqual(tab_page.locator('#miniRail').bounding_box()['width'], 56, delta=2)
        tab_list_w = tab_page.locator('#paneList').bounding_box()['width']
        self.assertGreaterEqual(tab_list_w, 259)
        self.assertLessEqual(tab_list_w, 321)
        self.assertGreater(tab_page.locator('#readerPane').bounding_box()['width'], 400)
        self.assertFalse(tab_page.locator('.desk-nav [data-desk-view="blogger"]').is_visible())
        self.assertTrue(tab_page.locator('#btnExpandNav').is_visible())
        tab_page.locator('#btnExpandNav').click()
        tab_page.locator('.desk-nav [data-desk-view="blogger"]').wait_for(state='visible')
        self.assertTrue(tab_page.locator('#app').evaluate('el => el.classList.contains("is-nav-drawer-open")'))
        tab_page.keyboard.press('Escape')
        self.assertFalse(tab_page.locator('#app').evaluate('el => el.classList.contains("is-nav-drawer-open")'))
        self.assertLessEqual(tab_page.evaluate('document.documentElement.scrollWidth'), 768)
        self.assertEqual(errors + tab_errors, [])

    # 红队 6：0 外部字体 / 0 外部 CDN 请求断言 + 三套主题全部文字对比度 ≥ 4.5:1 自动核验
    def test_rt6_zero_external_cdn_requests_and_three_themes_wcag_contrast(self):
        page, errors, external_reqs = self._open(1440, 900)
        # 打开一篇文章，确保正文/目录/顶栏/左栏/中栏均渲染到位
        rows = page.locator('.ch-sec[data-ch="current"] .feed-row')
        rows.first.click()
        page.locator('#articleView.on').wait_for()
        page.locator('#articleBody .b-p, #articleBody .art-text').first.wait_for()
        # 触发已读样式以便测实际 .feed-row.read h3 对比度
        rows.nth(1).click()
        page.locator('#articleView.on').wait_for()
        page.locator('#articleBody .b-p, #articleBody .art-text').first.wait_for()

        # v3.0 瑞士锐报：浅色 -> 深色 -> 跟随系统，双模全部文字对比度 ≥ 4.5:1
        theme_order = ['light', 'dark', 'system']
        for idx, expected_theme in enumerate(theme_order):
            if idx > 0:
                page.locator('#btnTheme').click()
                if expected_theme == 'system':
                    self.assertIsNone(page.evaluate('document.documentElement.dataset.theme ?? null'))
                else:
                    self.assertEqual(page.evaluate('document.documentElement.dataset.theme'), expected_theme)
            colors = page.evaluate("""() => {
                const probe = (fgVar, bgVar) => {
                    const wrap = document.createElement('div');
                    wrap.style.backgroundColor = `var(${bgVar})`;
                    wrap.style.color = `var(${fgVar})`;
                    document.body.appendChild(wrap);
                    const cs = getComputedStyle(wrap);
                    const out = [cs.color, cs.backgroundColor];
                    wrap.remove();
                    return out;
                };
                const readH3 = document.querySelector('.ch-sec[data-ch="current"] .feed-row.read h3');
                const listEl = document.querySelector('#paneList');
                const bodyP = document.querySelector('#articleBody .b-p, #articleBody .art-text');
                const readerEl = document.querySelector('#articleBody');
                return {
                    ink_on_list: probe('--ink', '--list-bg'),
                    ink_on_reader: probe('--ink', '--reader-bg'),
                    body_on_reader: [getComputedStyle(bodyP).color, getComputedStyle(readerEl).backgroundColor],
                    secondary_on_list: probe('--ink-secondary', '--list-bg'),
                    secondary_on_nav: probe('--ink-secondary', '--nav-bg'),
                    muted_on_list: probe('--ink-muted', '--list-bg'),
                    muted_on_nav: probe('--ink-muted', '--nav-bg'),
                    read_on_list: [getComputedStyle(readH3).color, getComputedStyle(listEl).backgroundColor],
                    accent_on_list: probe('--accent', '--list-bg'),
                };
            }""")
            for pair_name, (fg_css, bg_css) in colors.items():
                ratio = _contrast_ratio(fg_css, bg_css)
                self.assertGreaterEqual(
                    ratio, 4.5,
                    f'主题 {expected_theme} 的 {pair_name} 对比度 {ratio:.2f}:1 < 4.5:1 ({fg_css} on {bg_css})',
                )

        # 切回深色并验证主题持久化与 PR-2 字段结构完整
        page.locator('#btnTheme').click()  # system -> light
        page.locator('#btnTheme').click()  # light -> dark
        saved = page.evaluate("JSON.parse(localStorage.getItem('sg_reader_prefs_v1') || '{}')")
        self.assertEqual(saved.get('theme'), 'dark')
        for key in ('theme', 'font', 'fontSize', 'lineHeight', 'colWidth'):
            self.assertIn(key, saved)
        page.reload()
        page.wait_for_selector('#app:not([aria-busy])')
        self.assertEqual(page.evaluate('document.documentElement.dataset.theme'), 'dark')
        # 严守 0 外部字体 / 0 外部 CDN 请求
        self.assertEqual(external_reqs, [], f'检测到外部网络请求: {external_reqs}')
        self.assertEqual(errors, [])

    # 红队 7：手机 390×844 首屏可视 ≥ 4.5 条 + 无重卡流 + #search-panel + #/health 三态 + 实底 6 钮底栏零回归
    def test_rt7_mobile_390_density_search_health_and_solid_6btn_dock(self):
        page, errors, external_reqs = self._open(390, 844)
        # 1. 无重卡流与首屏可视条目数 ≥ 4.5
        metrics = page.evaluate("""() => {
            const root = document.querySelector('#channelRoot');
            const tabbar = document.querySelector('.tabbar');
            const chBar = document.querySelector('#chBar');
            const rRect = root.getBoundingClientRect();
            const topEdge = chBar ? chBar.getBoundingClientRect().bottom : rRect.top;
            const botEdge = tabbar ? tabbar.getBoundingClientRect().top : rRect.bottom;
            const rows = [...document.querySelectorAll('.ch-sec[data-ch="current"] .feed-row')];
            let visibleFraction = 0;
            const shadows = [];
            for (const row of rows) {
                const b = row.getBoundingClientRect();
                const cs = getComputedStyle(row);
                if (cs.boxShadow && cs.boxShadow !== 'none') shadows.push(cs.boxShadow);
                const overlap = Math.max(0, Math.min(b.bottom, botEdge) - Math.max(b.top, topEdge));
                if (overlap > 0 && b.height > 0) visibleFraction += overlap / b.height;
            }
            return {visibleFraction, shadows, totalRows: rows.length};
        }""")
        self.assertEqual(metrics['shadows'], [], '手机列表应彻底去除重卡外框阴影')
        self.assertGreaterEqual(
            metrics['visibleFraction'], 4.5,
            f'390×844 首屏可视条数仅 {metrics["visibleFraction"]:.2f} 条，未达 ≥ 4.5 条要求',
        )

        # 2. #search-panel 最近看过 + 组合筛选零回归
        first_row = page.locator('.ch-sec[data-ch="current"] .feed-row').first
        first_row.click()
        page.locator('#articleView.on').wait_for()
        # 验证手机实底 6 钮底栏（< > | Aa 收藏 分享 评论）零透字零压字
        dock_info = page.evaluate("""() => {
            const dock = document.querySelector('.d-dock');
            const body = document.querySelector('#articleBody');
            const btns = [...document.querySelectorAll('.d-bar button')];
            const dBox = dock.getBoundingClientRect();
            const bBox = body.getBoundingClientRect();
            const bg = getComputedStyle(dock).backgroundColor;
            return {
                btnCount: btns.length,
                dockBg: bg,
                bodyBottom: bBox.bottom,
                dockTop: dBox.top,
                scrollW: document.documentElement.scrollWidth,
            };
        }""")
        self.assertEqual(dock_info['btnCount'], 6, '手机文章底栏须保留 6 钮')
        self.assertEqual(_parse_rgba(dock_info['dockBg'])[3], 1.0, '实底托盘透明度必须为 1.0，零透字')
        self.assertLessEqual(dock_info['bodyBottom'], dock_info['dockTop'] + 1, '正文区不得压进底栏')
        self.assertLessEqual(dock_info['scrollW'], 390)

        page.locator('#btnBack').click()
        page.locator('#articleView.on').wait_for(state='hidden')

        # 打开 #search-panel，确认最近看过记录与三组筛选控件可用
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on').wait_for()
        self.assertGreaterEqual(page.locator('#search-panel .recent-row').count(), 1)
        self.assertTrue(page.locator('#search-panel [data-search-scope]').is_visible())
        self.assertTrue(page.locator('#search-panel [data-search-source]').is_visible())
        self.assertTrue(page.locator('#search-panel [data-search-date]').is_visible())
        page.locator('#search-panel [data-search-close]').click()
        page.locator('#search-panel.on').wait_for(state='hidden')

        # 打开 #/health（订阅管理），确认三态异常筛选胶囊零回归
        page.evaluate("location.hash = '#/health'")
        dialog = page.locator('#healthView[open]')
        dialog.wait_for()
        for state in ('all', 'issue', 'ok'):
            pill = dialog.locator(f'[data-sub-filter="{state}"]')
            pill.wait_for(state='visible')
            pbox = pill.bounding_box()
            self.assertGreaterEqual(pbox['height'], 44)
        dialog.locator('[data-sub-filter="issue"]').click()
        self.assertEqual(dialog.locator('.sub-row').count(), 2, '异常胶囊应精准筛出 2 条异常来源')
        dialog.locator('#healthBack').click()
        self.assertEqual(external_reqs, [])
        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
