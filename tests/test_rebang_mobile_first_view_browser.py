"""手机/外网慢网冷启动首屏回归测试（全部使用合成数据）。

覆盖：
1. 无关后台频道（tools）首屏 JSON 卡住时，首个频道（current）立即渲染可读可交互，后台放行后正确局部补绘；
   切到 tools 分组时后台默认流返回不覆盖当前分组。
2. 热搜（hotsearch.json）卡住时不阻塞首屏；切到热搜页显示在途加载态，放行后立即补绘。
3. 脚本未完成（app.js 被按住）时首屏即有明确可见加载反馈（浅/深双主题、满不透明度）；
   尾部扩展脚本（features/*.js）卡住时不阻塞首屏渲染与阅读，放行后扩展功能正常挂载。
4. 关键请求（meta.json / 当前首屏频道 page-1.json）卡住限时给出可操作重试，
   重试成功后完成完整正常启动（含搜索、分组、深链）。
5. 刷新换版（v1 -> v2）期间旧版后台频道迟到不串旧、不重复报错；深链不被后台阻塞。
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

from playwright.sync_api import sync_playwright

from rebang.site import builder

NOW = datetime(2026, 12, 8, 2, 30, tzinfo=timezone.utc)
NOW_V2 = datetime(2026, 12, 8, 3, 30, tzinfo=timezone.utc)


def _hot(prefix: str, n: int = 8) -> dict:
    return {
        'schema': 'rebang.hotsearch/1',
        'generated_at': NOW.isoformat(),
        'providers': [
            {
                'id': 'baidu',
                'name': '百度热搜',
                'status': 'ok',
                'fetched_at': NOW.isoformat(),
                'items': [
                    {
                        'rank': i + 1,
                        'title': f'{prefix}热搜 {i + 1}',
                        'url': f'https://hot.test/{prefix}/{i}',
                        'hot': 1000 - i,
                    }
                    for i in range(n)
                ],
            }
        ],
    }


def _build_site(root: Path, version: str, now: datetime) -> Path:
    in_dir = root / f'in_{version}'
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir = root / f'site_{version}'
    items = []
    # current (时事) - 首屏默认频道
    for n in range(6):
        items.append({
            'id': f'bbc-world:{version}-{n}',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': 'BBC World',
            'title': f'[{version}] 时事新闻 {n + 1}',
            'summary': f'[{version}] 时事合成摘要 {n + 1}。',
            'body': f'[{version}] 时事合成正文段落 {n + 1}。',
            'url': f'https://example.test/{version}/current/{n}',
            'published_at': f'2026-12-08T02:{25 - n:02d}:00Z',
            'fetched_at': now.isoformat(),
            'lang': 'zh',
            'translated': False,
        })
    # finance (财经)
    for n in range(4):
        items.append({
            'id': f'net-interest:{version}-{n}',
            'kind': 'news',
            'channel': 'finance',
            'source_id': 'net-interest',
            'source_name': 'Net Interest',
            'title': f'[{version}] 财经报道 {n + 1}',
            'summary': f'[{version}] 财经合成摘要 {n + 1}。',
            'body': f'[{version}] 财经合成正文 {n + 1}。',
            'url': f'https://example.test/{version}/finance/{n}',
            'published_at': f'2026-12-08T01:{50 - n:02d}:00Z',
            'fetched_at': now.isoformat(),
            'lang': 'zh',
            'translated': False,
        })
    # tools (工具与项目) - 带分组（official-blog / oss-tools）
    for idx, (sid, sname, label) in enumerate((
        ('openai-blog', 'OpenAI Blog', '官方博客样本 A'),
        ('google-blog', 'Google Blog', '官方博客样本 B'),
        ('github-trending', 'GitHub Trending', '开源工具样本 A'),
        ('selfhst', 'selfh.st', '开源工具样本 B'),
    )):
        items.append({
            'id': f'{sid}:{version}-{idx}',
            'kind': 'news',
            'channel': 'tools',
            'source_id': sid,
            'source_name': sname,
            'title': f'[{version}] {label}',
            'summary': f'[{version}] 工具合成摘要 {idx + 1}。',
            'body': f'[{version}] 工具合成正文 {idx + 1}。',
            'url': f'https://example.test/{version}/tools/{idx}',
            'published_at': f'2026-12-08T01:{20 - idx:02d}:00Z',
            'fetched_at': now.isoformat(),
            'lang': 'zh',
            'translated': False,
        })
    (in_dir / 'ingest.json').write_text(
        json.dumps({'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': now.isoformat(), 'items': items}),
        encoding='utf-8',
    )
    (in_dir / 'hotsearch.json').write_text(json.dumps(_hot(f'今天-{version}')), encoding='utf-8')
    with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
        builder.build(out_dir, in_dir, now=now, hot_archive_dir=root / f'hot_{version}', brief_archive_dir=root / f'brief_{version}')
    return out_dir


class MobileFirstViewBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        cls.site_v1 = _build_site(root, 'v1', NOW)
        cls.site_v2 = _build_site(root, 'v2', NOW_V2)
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _fulfill_static(self, route, site: Path, rel: str):
        path = site / rel
        if path.is_file():
            ctype = mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
            route.fulfill(status=200, body=path.read_bytes(), content_type=ctype)
        else:
            route.fulfill(status=404, body=b'')

    def _make_page(
        self,
        width: int = 390,
        *,
        handler=None,
        color_scheme: str = 'light',
        install_clock: bool = False,
        allow_page_errors: bool = False,
    ):
        mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': 844 if mobile else 900},
            is_mobile=mobile,
            has_touch=mobile,
            timezone_id='Asia/Shanghai',
            color_scheme=color_scheme,
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(5000)
        if install_clock:
            page.clock.install(time=NOW)
        else:
            page.clock.set_fixed_time(NOW)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        if not allow_page_errors:
            self.addCleanup(lambda: self.assertEqual(errors, []))
        state = {'site': self.site_v1}

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            if handler and handler(route, rel, state):
                return
            self._fulfill_static(route, state['site'], rel)

        ctx.route('**/*', serve)
        return page, state, errors

    def test_held_background_channel_does_not_block_first_channel_and_repaints_on_release(self):
        """按住无关 tools 首屏 JSON：时事应立即渲染并可交互，切到 tools 显示加载态，放行后正确局部补绘。"""
        for width in (390, 1280):
            with self.subTest(width=width):
                held_tools = []
                release_tools = {'open': False}

                def handler(route, rel, state):
                    if rel == 'data/channel/tools/page-1.json' and not release_tools['open']:
                        held_tools.append(route)
                        return True
                    return False

                page, state, _ = self._make_page(width, handler=handler)
                page.goto('https://rebang.test/index.html')
                page.wait_for_selector('#app:not([aria-busy])', timeout=3000)

                # 首屏时事已立即可读，未读数不为 0
                cur_rows = page.locator('.ch-sec[data-ch="current"] .feed-row')
                self.assertEqual(cur_rows.count(), 6)
                self.assertIn('[v1] 时事新闻 1', cur_rows.first.inner_text())
                self.assertGreater(int(page.locator('#unreadTabCount').inner_text().strip()), 0)

                # 首屏可正常点开文章并返回
                cur_rows.first.click()
                page.locator('#articleView.on').wait_for(timeout=3000)
                self.assertIn('[v1] 时事新闻 1', page.locator('#articleTitle').inner_text())
                if width < 600:
                    page.locator('#btnBack').click()
                    page.locator('#articleView.on').wait_for(state='hidden', timeout=3000)

                # 切到仍在后台加载中的 tools 频道：显示明确加载提示，不误报空频道
                if width < 600:
                    page.locator('#chBar [data-ch-pill="tools"]').click()
                else:
                    page.locator('#navChannelTree [data-nav-ch="tools"]').click()
                tools_sec = page.locator('.ch-sec[data-ch="tools"]')
                tools_sec.locator('.load-hint').wait_for(state='visible', timeout=3000)
                self.assertNotIn('暂时还没有内容', tools_sec.inner_text())

                # 放行 tools 首屏 JSON：局部补绘，列表出现
                release_tools['open'] = True
                self.assertGreaterEqual(len(held_tools), 1)
                for r in held_tools:
                    self._fulfill_static(r, state['site'], 'data/channel/tools/page-1.json')
                tools_sec.locator('.feed-row').first.wait_for(state='visible', timeout=3000)
                self.assertEqual(tools_sec.locator('.feed-row').count(), 4)
                self.assertIn('[v1] 官方博客样本 A', tools_sec.inner_text())

    def test_held_background_default_channel_does_not_clobber_active_group_view(self):
        """tools 默认流仍在途时用户切进分组，默认流迟到返回不得覆盖当前分组视图。"""
        held_tools = []
        release_tools = {'open': False}

        def handler(route, rel, _state):
            if rel == 'data/channel/tools/page-1.json' and not release_tools['open']:
                held_tools.append(route)
                return True
            return False

        page, state, _ = self._make_page(390, handler=handler)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)

        page.locator('#chBar [data-ch-pill="tools"]').click()
        page.locator('#chGroupBar:not([hidden])').wait_for(state='visible', timeout=3000)
        page.locator('#chGroupBar button[data-ch-group="official-blog"]').click()
        tools_sec = page.locator('.ch-sec[data-ch="tools"]')
        page.wait_for_function(
            "() => document.querySelectorAll('.ch-sec[data-ch=\"tools\"] .feed-row').length === 2",
            timeout=3000,
        )

        # 放行默认流 tools/page-1.json：当前分组视图（2 条官方博客）必须保持不变
        release_tools['open'] = True
        for r in held_tools:
            self._fulfill_static(r, state['site'], 'data/channel/tools/page-1.json')
        page.wait_for_timeout(200)
        self.assertEqual(tools_sec.locator('.feed-row').count(), 2)
        self.assertNotIn('开源工具样本', tools_sec.inner_text())

        # 切回「全部」分组，应直接看到后台已拉到的 4 条
        page.locator('#chGroupBar button[data-ch-group=""]').click()
        page.wait_for_function(
            "() => document.querySelectorAll('.ch-sec[data-ch=\"tools\"] .feed-row').length === 4",
            timeout=3000,
        )
        self.assertIn('开源工具样本 A', tools_sec.inner_text())

    def test_held_hotsearch_does_not_block_first_channel_and_shows_inflight_loading_in_hot_tab(self):
        """按住 hotsearch.json：时事首屏立即可读；切到热搜显示在途加载，放行后立即补绘。"""
        held_hot = []
        release_hot = {'open': False}

        def handler(route, rel, _state):
            if rel == 'data/hotsearch.json' and not release_hot['open']:
                held_hot.append(route)
                return True
            return False

        page, state, _ = self._make_page(390, handler=handler)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)

        self.assertEqual(page.locator('.ch-sec[data-ch="current"] .feed-row').count(), 6)

        # 切到热搜：必须看到在途加载，不能误判为加载失败
        page.locator('.tabbar [data-view="hot"]').click()
        page.locator('#view-hot.on').wait_for(timeout=3000)
        page.wait_for_function(
            "() => (document.querySelector('#hotHost')?.textContent || '').includes('正在加载')",
            timeout=3000,
        )
        self.assertNotIn('热搜暂时没加载出来', page.locator('#hotHost').inner_text())

        # 放行 hotsearch.json：热搜榜立刻补绘
        release_hot['open'] = True
        self.assertGreaterEqual(len(held_hot), 1)
        for r in held_hot:
            self._fulfill_static(r, state['site'], 'data/hotsearch.json')
        page.locator('#hotHost .hot-list li').first.wait_for(state='visible', timeout=3000)
        self.assertIn('今天-v1热搜 1', page.locator('#hotHost .hot-list li').first.inner_text())

    def test_immediate_loading_feedback_before_scripts_finish_light_and_dark(self):
        """app.js 尚未加载完成时，纯 HTML/CSS 加载反馈应立即在首屏可见（浅/深双主题）。"""
        for scheme in ('light', 'dark'):
            with self.subTest(color_scheme=scheme):
                held_app = []

                def handler(route, rel, _state):
                    if rel == 'app.js':
                        held_app.append(route)
                        return True
                    return False

                page, state, _ = self._make_page(390, handler=handler, color_scheme=scheme)
                page.goto('https://rebang.test/index.html', wait_until='commit')
                loader = page.locator('#bootLoading')
                loader.wait_for(state='visible', timeout=3000)
                self.assertIn('正在加载', loader.inner_text())
                reload_link = loader.locator('a[data-boot-reload]')
                reload_link.wait_for(state='visible', timeout=3000)
                self.assertIn('重新加载', reload_link.inner_text())
                metrics = loader.evaluate("""el => {
                    const r = el.getBoundingClientRect();
                    const views = el.closest('.views');
                    const link = el.querySelector('a[data-boot-reload]');
                    const lr = link ? link.getBoundingClientRect() : {width: 0, height: 0};
                    const href = link ? (link.getAttribute('href') || '') : '';
                    const inlineEv = link ? [...link.attributes].some(a => a.name.toLowerCase().startsWith('on')) : true;
                    return {
                        h: r.height,
                        w: r.width,
                        opacity: getComputedStyle(el).opacity,
                        viewsOpacity: views ? getComputedStyle(views).opacity : '1',
                        linkW: lr.width,
                        linkH: lr.height,
                        href,
                        inlineEv,
                        overflowX: document.documentElement.scrollWidth > document.documentElement.clientWidth,
                    };
                }""")
                self.assertGreater(metrics['h'], 40)
                self.assertGreater(metrics['w'], 200)
                self.assertEqual(metrics['opacity'], '1')
                self.assertEqual(metrics['viewsOpacity'], '1')
                self.assertGreater(metrics['linkW'], 40)
                self.assertGreaterEqual(metrics['linkH'], 30)
                self.assertTrue(metrics['href'])
                self.assertFalse(metrics['href'].lower().startswith('javascript:'))
                self.assertFalse(metrics['inlineEv'])
                self.assertFalse(metrics['overflowX'])

                # 放行 app.js 后正常启动并移除 #bootLoading
                for r in held_app:
                    self._fulfill_static(r, state['site'], 'app.js')
                page.wait_for_selector('#app:not([aria-busy])', timeout=5000)
                self.assertEqual(page.locator('#bootLoading').count(), 0)
                self.assertEqual(page.locator('[data-boot-reload]').count(), 0)
                self.assertEqual(page.locator('.ch-sec[data-ch="current"] .feed-row').count(), 6)

    def test_static_reload_link_works_without_js_when_core_scripts_hang(self):
        """lib.js/app.js 均卡住时，点击静态加载态原生重新加载链接可不依赖 JS 重新请求页面并恢复。"""
        doc_hits = {'count': 0}
        block_scripts = {'active': True}

        def handler(route, rel, _state):
            if rel == 'index.html':
                doc_hits['count'] += 1
                return False
            if rel in ('lib.js', 'app.js') and block_scripts['active']:
                return True
            return False

        page, _state, _ = self._make_page(390, handler=handler)
        page.goto('https://rebang.test/index.html#/item/bbc-world:v1-0', wait_until='commit')
        reload_link = page.locator('#bootLoading a[data-boot-reload]')
        reload_link.wait_for(state='visible', timeout=3000)
        self.assertEqual(doc_hits['count'], 1)

        # 解除脚本卡死后点击静态链接：即使此前零 JS 执行，仍触发真实页面重请求并完成正常启动
        block_scripts['active'] = False
        reload_link.click()
        page.wait_for_selector('#app:not([aria-busy])', timeout=5000)
        self.assertGreaterEqual(doc_hits['count'], 2)
        self.assertEqual(page.locator('#bootLoading').count(), 0)
        self.assertEqual(page.locator('.ch-sec[data-ch="current"] .feed-row').count(), 6)

    def test_hung_tail_feature_script_does_not_block_first_channel_and_late_feature_mounts(self):
        """尾部 features/search.js 卡住时，时事首屏仍立即渲染可阅读，放行后搜索功能正常挂载。"""
        held_search = []

        def handler(route, rel, _state):
            if rel == 'features/search.js':
                held_search.append(route)
                return True
            return False

        page, state, _ = self._make_page(390, handler=handler)
        page.goto('https://rebang.test/index.html', wait_until='commit')
        page.wait_for_selector('#app:not([aria-busy])', timeout=4000)

        # 尾部脚本仍卡住时，时事已可读并能点开详情
        self.assertGreaterEqual(len(held_search), 1)
        cur_rows = page.locator('.ch-sec[data-ch="current"] .feed-row')
        self.assertEqual(cur_rows.count(), 6)
        cur_rows.first.click()
        page.locator('#articleView.on').wait_for(timeout=3000)
        page.locator('#btnBack').click()
        page.locator('#articleView.on').wait_for(state='hidden', timeout=3000)

        # 放行 features/search.js：迟到的搜索模块应正常挂载，且点击不误弹「搜索功能还没接入」
        for r in held_search:
            self._fulfill_static(r, state['site'], 'features/search.js')
        page.wait_for_function("() => Boolean(window.RebangSearch)", timeout=3000)
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on').wait_for(timeout=3000)
        page.locator('#search-panel [data-search-input]').wait_for(state='visible', timeout=3000)
        self.assertNotIn('搜索功能还没接入', page.locator('#toast').inner_text())

    def test_hung_meta_times_out_and_retry_completes_full_boot(self):
        """meta.json 卡住应限时给出可操作重试，重试成功后完成完整正常启动（含搜索与深链）。"""
        hold_meta = {'active': True}
        held_meta = []

        def handler(route, rel, _state):
            if rel == 'data/meta.json' and hold_meta['active']:
                held_meta.append(route)
                return True
            return False

        page, _state, _ = self._make_page(390, handler=handler, install_clock=True)
        page.goto('https://rebang.test/index.html#/item/bbc-world:v1-0', wait_until='domcontentloaded')
        page.locator('#bootLoading').wait_for(state='visible', timeout=3000)
        page.wait_for_function("() => true")
        self.assertGreaterEqual(len(held_meta), 1)

        # 快进超过启动限时：应中止卡死请求并出现可点重试
        page.clock.fast_forward(10_000)
        retry_btn = page.locator('#channelRoot [data-boot-retry]')
        retry_btn.wait_for(state='visible', timeout=3000)
        self.assertFalse(page.locator('#app').get_attribute('aria-busy'))

        # 恢复网络并点击重试：完成完整启动，深链与搜索均正常可用
        hold_meta['active'] = False
        retry_btn.click()
        page.locator('#articleView.on').wait_for(timeout=3000)
        self.assertIn('[v1] 时事新闻 1', page.locator('#articleTitle').inner_text())
        page.locator('#btnBack').click()
        page.locator('#articleView.on').wait_for(state='hidden', timeout=3000)
        self.assertEqual(page.locator('.ch-sec[data-ch="current"] .feed-row').count(), 6)
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on').wait_for(timeout=3000)
        page.locator('#search-panel [data-search-input]').wait_for(state='visible', timeout=3000)

    def test_meta_503_boot_retry_completes_full_boot_and_search_input(self):
        """首次 meta.json 返回 503，点 data-boot-retry 后恢复首屏，且 #btnSearch 打开含输入框的搜索面板。"""
        fail_meta = {'active': True}

        def handler(route, rel, _state):
            if rel == 'data/meta.json' and fail_meta['active']:
                route.fulfill(status=503, body='unavailable')
                return True
            return False

        page, _state, _ = self._make_page(390, handler=handler)
        page.goto('https://rebang.test/index.html')
        retry_btn = page.locator('#channelRoot [data-boot-retry]')
        retry_btn.wait_for(state='visible', timeout=3000)

        fail_meta['active'] = False
        retry_btn.click()
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)
        self.assertEqual(page.locator('.ch-sec[data-ch="current"] .feed-row').count(), 6)

        # 点搜索按钮必须弹出搜索层并带可见输入框（不能因未完成启动而失效）
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on').wait_for(timeout=3000)
        search_input = page.locator('#search-panel [data-search-input]')
        search_input.wait_for(state='visible', timeout=3000)
        self.assertNotIn('搜索功能还没接入', page.locator('#toast').inner_text())

        # 关闭搜索并切换频道与分组，确认无重复绑定异常
        page.keyboard.press('Escape')
        page.locator('#search-panel.on').wait_for(state='hidden', timeout=3000)
        page.locator('#chBar [data-ch-pill="tools"]').click()
        page.locator('#chGroupBar:not([hidden])').wait_for(state='visible', timeout=3000)
        page.locator('#chGroupBar button[data-ch-group="official-blog"]').click()
        page.wait_for_function(
            "() => document.querySelectorAll('.ch-sec[data-ch=\"tools\"] .feed-row').length === 2",
            timeout=3000,
        )

    def test_background_channel_timeout_does_not_abort_detail_lookup(self):
        """后台频道长超时（25s，trackFind=false）不得干扰在途详情查找（5s，trackFind=true），且超时后可重试恢复。"""
        held_id_index = []
        block_tools = {'active': True}

        def handler(route, rel, _state):
            if rel == 'data/channel/tools/page-1.json' and block_tools['active']:
                return True  # 模拟后台频道卡死直到触发后台长超时
            if rel == 'data/channel/finance/page-1.json':
                return True
            if rel == 'data/id-index.json':
                held_id_index.append(route)
                return True
            return False

        page, state, _ = self._make_page(390, handler=handler, install_clock=True)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)

        # 前进 23s（超过首屏 8s 短超时，但未满后台 25s 长超时）：后台 tools 仍在等待、尚未报错
        page.clock.fast_forward(23_000)
        self.assertEqual(page.locator('.ch-sec[data-ch="tools"] .load-err').count(), 0)

        # 发起详情按 id 查找（限时 5s，在 t=28s 才过期）
        page.evaluate("() => { window.Rebang.openItem('net-interest:v1-0'); }")
        page.wait_for_function("() => true")
        self.assertEqual(len(held_id_index), 1)

        # 再前进 2.5s（总 25.5s）：后台 tools/finance 触发 25s 超时中止，但详情查找仅过 2.5s 不得被连带中止
        page.clock.fast_forward(2_500)
        finance_bytes = (state['site'] / 'data/channel/finance/page-1.json').read_bytes()
        page.route(
            '**/data/channel/finance/page-1.json*',
            lambda route: route.fulfill(status=200, body=finance_bytes, content_type='application/json'),
        )
        self._fulfill_static(held_id_index[0], state['site'], 'data/id-index.json')

        page.locator('#articleView.on').wait_for(timeout=3000)
        self.assertIn('[v1] 财经报道 1', page.locator('#articleTitle').inner_text())

        # 后台超时的 tools 频道给出可操作重试入口，放行后重试可完整恢复
        page.locator('#btnBack').click()
        page.locator('#articleView.on').wait_for(state='hidden', timeout=3000)
        page.locator('#chBar [data-ch-pill="tools"]').click()
        retry_tools = page.locator('.ch-sec[data-ch="tools"] .load-err [data-retry="tools"]')
        retry_tools.wait_for(state='visible', timeout=3000)
        block_tools['active'] = False
        retry_tools.click()
        page.wait_for_function(
            "() => document.querySelectorAll('.ch-sec[data-ch=\"tools\"] .feed-row').length === 4",
            timeout=3000,
        )
        self.assertEqual(page.locator('.ch-sec[data-ch="tools"] .load-err').count(), 0)

    def test_slow_background_channel_and_hotsearch_succeed_past_short_timeout(self):
        """后台频道与热搜在 10s~16s 慢返回时不得被 8s 首屏短超时误杀，放行后正确补绘；卡死超 25s 后仍可报错/重试。"""
        held_tools = []
        held_hot = []
        release = {'open': False}

        def handler(route, rel, _state):
            if rel == 'data/channel/tools/page-1.json' and not release['open']:
                held_tools.append(route)
                return True
            if rel == 'data/hotsearch.json' and not release['open']:
                held_hot.append(route)
                return True
            return False

        page, state, _ = self._make_page(390, handler=handler, install_clock=True)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)

        # 模拟 10s 后切到 tools：不得因 8s 短超时报错
        page.clock.fast_forward(10_000)
        page.locator('#chBar [data-ch-pill="tools"]').click()
        tools_sec = page.locator('.ch-sec[data-ch="tools"]')
        tools_sec.locator('.load-hint').wait_for(state='visible', timeout=3000)
        self.assertEqual(tools_sec.locator('.load-err').count(), 0)

        # 模拟 16s（高于实测 15.2s）后后台返回：tools 与热搜均正常补绘
        page.clock.fast_forward(6_000)
        release['open'] = True
        self.assertGreaterEqual(len(held_tools), 1)
        self.assertGreaterEqual(len(held_hot), 1)
        for r in held_tools:
            self._fulfill_static(r, state['site'], 'data/channel/tools/page-1.json')
        for r in held_hot:
            self._fulfill_static(r, state['site'], 'data/hotsearch.json')

        page.wait_for_function(
            "() => document.querySelectorAll('.ch-sec[data-ch=\"tools\"] .feed-row').length === 4",
            timeout=3000,
        )
        self.assertEqual(tools_sec.locator('.load-err').count(), 0)

        page.locator('.tabbar [data-view="hot"]').click()
        page.locator('#hotHost .hot-list li').first.wait_for(state='visible', timeout=3000)
        self.assertIn('今天-v1热搜 1', page.locator('#hotHost .hot-list li').first.inner_text())
        self.assertNotIn('热搜暂时没加载出来', page.locator('#hotHost').inner_text())

    def test_hung_hotsearch_eventually_times_out_past_background_timeout(self):
        """hotsearch.json 彻底卡死超过后台超时（25s）后，热搜页应退出加载态并给出明确失败提示。"""
        def handler(route, rel, _state):
            if rel == 'data/hotsearch.json':
                return True
            return False

        page, _state, _ = self._make_page(390, handler=handler, install_clock=True)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)
        page.locator('.tabbar [data-view="hot"]').click()
        page.wait_for_function(
            "() => (document.querySelector('#hotHost')?.textContent || '').includes('正在加载')",
            timeout=3000,
        )

        # 16s 时仍在耐心等待
        page.clock.fast_forward(16_000)
        self.assertIn('正在加载', page.locator('#hotHost').inner_text())

        # 超过 25s 后台限时后，给出失败提示与页内可点击重试按钮，不再死挂
        page.clock.fast_forward(10_000)
        page.wait_for_function(
            "() => (document.querySelector('#hotHost')?.textContent || '').includes('热搜暂时没加载出来')",
            timeout=3000,
        )
        page.locator('#hotHost .load-err button[data-hot-retry]').wait_for(state='visible', timeout=3000)

    def test_hot_failure_and_timeout_provide_visible_in_place_retry_and_recover(self):
        """热搜页 #btnRefresh 隐藏时，连接重置与 25s 超时均应在页内提供真实可点击重试，无自动重试循环，放行后恢复。"""
        cases = (
            (390, 'light', 'connectionreset'),
            (390, 'dark', 'connectionreset'),
            (1280, 'dark', 'timeout'),
        )
        for width, scheme, mode in cases:
            with self.subTest(width=width, scheme=scheme, mode=mode):
                hot_hits = {'count': 0}
                fail_mode = {'active': mode}

                def handler(route, rel, _state):
                    if rel == 'data/hotsearch.json':
                        hot_hits['count'] += 1
                        if fail_mode['active'] == 'connectionreset':
                            route.abort('connectionreset')
                            return True
                        if fail_mode['active'] == 'timeout':
                            return True
                    return False

                page, _state, _ = self._make_page(
                    width,
                    handler=handler,
                    color_scheme=scheme,
                    install_clock=(mode == 'timeout'),
                )
                page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
                page.wait_for_selector('#app:not([aria-busy])', timeout=3000)

                if width < 600:
                    page.locator('.tabbar [data-view="hot"]').click()
                else:
                    page.locator('.desk-nav [data-desk-view="hot"]').click()
                page.locator('#view-hot.on').wait_for(timeout=3000)
                self.assertFalse(page.locator('#btnRefresh').is_visible())

                if mode == 'timeout':
                    page.clock.fast_forward(26_000)

                retry_btn = page.locator('#hotHost .load-err button[data-hot-retry]')
                retry_btn.wait_for(state='visible', timeout=3000)
                hot_text = page.locator('#hotHost').inner_text()
                self.assertIn('热搜暂时没加载出来', hot_text)
                self.assertNotIn('点右上角刷新', hot_text)
                box = retry_btn.bounding_box()
                self.assertIsNotNone(box)
                self.assertGreater(box['width'], 40)
                self.assertGreaterEqual(box['height'], 36)

                # 无隐式自动重试循环
                hits_before = hot_hits['count']
                if mode == 'timeout':
                    page.clock.fast_forward(5_000)
                else:
                    page.wait_for_timeout(300)
                self.assertEqual(hot_hits['count'], hits_before)

                # 首次手动重试仍失败时，仅发 1 次请求并回到可重试态，不陷入自动循环
                retry_btn.click()
                if mode == 'timeout':
                    page.clock.fast_forward(26_000)
                retry_btn.wait_for(state='visible', timeout=3000)
                self.assertEqual(hot_hits['count'], hits_before + 1)

                # 恢复网络后真实点击重试按钮，成功渲染热搜列表
                fail_mode['active'] = None
                retry_btn.click()
                page.locator('#hotHost .hot-list li').first.wait_for(state='visible', timeout=3000)
                self.assertEqual(hot_hits['count'], hits_before + 2)
                self.assertIn('今天-v1热搜 1', page.locator('#hotHost .hot-list li').first.inner_text())
                self.assertEqual(page.locator('#hotHost .load-err').count(), 0)

    def test_hot_retry_avoids_duplicate_past_day_overwrite_and_stale_build_drift(self):
        """热搜重试防重复发包、切往日不被迟到今日结果覆盖，且跨版本发布时自动换版不漂移。"""
        # 1) 重试在途防重复 + 切换历史日不被今日迟到响应覆盖
        phase = {'step': 'fail'}
        held_retry = []

        def handler_past(route, rel, _state):
            if rel == 'data/hotsearch/index.json':
                route.fulfill(json={'schema': 'rebang.hotsearch-index/1', 'dates': [{'date': '2026-12-08'}, {'date': '2026-12-07'}]})
                return True
            if rel == 'data/hotsearch/2026-12-07.json':
                route.fulfill(json=_hot('往日-12-07'))
                return True
            if rel == 'data/hotsearch.json':
                if phase['step'] == 'fail':
                    route.abort('connectionreset')
                    return True
                if phase['step'] == 'hold':
                    held_retry.append(route)
                    return True
            return False

        page, state, _ = self._make_page(390, handler=handler_past)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)
        page.locator('.tabbar [data-view="hot"]').click()
        retry_btn = page.locator('#hotHost .load-err button[data-hot-retry]')
        retry_btn.wait_for(state='visible', timeout=3000)

        phase['step'] = 'hold'
        retry_btn.click()
        page.wait_for_function(
            "() => (document.querySelector('#hotHost')?.textContent || '').includes('正在加载')",
            timeout=3000,
        )
        self.assertEqual(len(held_retry), 1)
        self.assertEqual(page.locator('#hotHost button[data-hot-retry]').count(), 0)

        # 今日重试在途时切到 12月7日，再放行今日热搜：不得覆盖 12月7日视图
        page.locator('#hotDates [data-hot-day="2026-12-07"]').click()
        page.locator('#hotHost .hot-list li').first.wait_for(state='visible', timeout=3000)
        self.assertIn('往日-12-07热搜 1', page.locator('#hotHost .hot-list li').first.inner_text())

        self._fulfill_static(held_retry[0], state['site'], 'data/hotsearch.json')
        page.wait_for_timeout(200)
        self.assertEqual(page.locator('#hotDates .chip.on').inner_text(), '12月7日')
        self.assertIn('往日-12-07热搜 1', page.locator('#hotHost .hot-list li').first.inner_text())

        # 切回「今天」，直接看到已就绪的今日热搜
        page.locator('#hotDates [data-hot-day=""]').click()
        page.wait_for_function(
            "() => (document.querySelector('#hotHost .hot-list li')?.textContent || '').includes('今天-v1热搜 1')",
            timeout=3000,
        )

        # 2) 冷启动 v1 热搜失败，服务端切到 v2 后点重试：应恢复为 v2 热搜，不留旧版漂移
        fail_v1 = {'active': True}

        def handler_stale(route, rel, st):
            if rel == 'data/hotsearch.json' and fail_v1['active']:
                route.abort('connectionreset')
                return True
            return False

        page2, state2, _ = self._make_page(390, handler=handler_stale)
        page2.goto('https://rebang.test/index.html')
        page2.wait_for_selector('#app:not([aria-busy])', timeout=3000)
        page2.locator('.tabbar [data-view="hot"]').click()
        retry_btn2 = page2.locator('#hotHost .load-err button[data-hot-retry]')
        retry_btn2.wait_for(state='visible', timeout=3000)

        fail_v1['active'] = False
        state2['site'] = self.site_v2
        retry_btn2.click()
        page2.wait_for_function(
            "() => (document.querySelector('#hotHost .hot-list li')?.textContent || '').includes('今天-v2热搜 1')",
            timeout=4000,
        )
        self.assertNotIn('今天-v1', page2.locator('#hotHost').inner_text())

    def test_hot_tab_when_meta_pending_and_failed_reboots_on_click(self):
        """R1 阻断 1：meta.json 在途时切热搜须显示加载中；超时失败后点热搜页「再试一次」须重启加载并恢复全功能。"""
        counts = {'meta': 0, 'hot': 0}
        hold_meta = {'active': True}

        def handler(route, rel, _state):
            if rel == 'data/meta.json':
                counts['meta'] += 1
                if hold_meta['active']:
                    return True
            if rel == 'data/hotsearch.json':
                counts['hot'] += 1
            return False

        page, _state, _ = self._make_page(390, handler=handler, install_clock=True)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')

        # 1) meta.json 仍在请求时切到热搜：必须显示「正在加载」，不能误报失败
        page.locator('.tabbar [data-view="hot"]').click()
        page.locator('#view-hot.on').wait_for(timeout=3000)
        page.wait_for_function(
            "() => (document.querySelector('#hotHost')?.textContent || '').includes('正在加载')",
            timeout=3000,
        )
        self.assertNotIn('热搜暂时没加载出来', page.locator('#hotHost').inner_text())
        self.assertEqual(page.locator('#hotHost [data-hot-retry]').count(), 0)
        self.assertFalse(page.locator('#btnRefresh').is_visible())

        # 2) 推进至 meta.json 超时：热搜页转为失败态且出现可点击「再试一次」，#app 解除忙碌
        page.clock.fast_forward(10_000)
        retry_btn = page.locator('#hotHost .load-err button[data-hot-retry]')
        retry_btn.wait_for(state='visible', timeout=3000)
        self.assertIsNone(page.locator('#app').get_attribute('aria-busy'))

        # 3) 首次点「再试一次」若仍超时，应回到可重试态且无自动循环
        meta_before_fail_retry = counts['meta']
        retry_btn.click()
        page.wait_for_function(
            "() => (document.querySelector('#hotHost')?.textContent || '').includes('正在加载')",
            timeout=3000,
        )
        self.assertEqual(counts['meta'], meta_before_fail_retry + 1)
        page.clock.fast_forward(10_000)
        retry_btn.wait_for(state='visible', timeout=3000)

        # 4) 恢复网络后真实点击「再试一次」：仅增 1 次 meta 请求，完成启动并渲染热搜，按钮消失
        hold_meta['active'] = False
        meta_before = counts['meta']
        retry_btn.click()
        page.locator('#hotHost .hot-list li').first.wait_for(state='visible', timeout=4000)
        self.assertEqual(counts['meta'], meta_before + 1)
        self.assertEqual(counts['hot'], 1)
        self.assertEqual(page.locator('#hotHost [data-hot-retry]').count(), 0)
        self.assertIn('今天-v1热搜 1', page.locator('#hotHost .hot-list li').first.inner_text())
        self.assertIsNone(page.locator('#app').get_attribute('aria-busy'))

        # 5) 搜索、频道内容与刷新均正常可用
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on').wait_for(timeout=3000)
        page.locator('#search-panel [data-search-input]').wait_for(state='visible', timeout=3000)
        page.keyboard.press('Escape')
        page.locator('#search-panel.on').wait_for(state='hidden', timeout=3000)

        page.locator('.tabbar [data-view="channels"]').click()
        self.assertEqual(page.locator('.ch-sec[data-ch="current"] .feed-row').count(), 6)
        meta_before_refresh = counts['meta']
        page.locator('#btnRefresh').click()
        page.wait_for_function("() => document.querySelector('#toast')?.textContent.includes('已是最新')", timeout=3000)
        self.assertEqual(counts['meta'], meta_before_refresh + 1)

    def test_mid_boot_hot_retry_version_change_completes_boot_and_clears_busy(self):
        """R1 阻断 2：启动途中首屏频道卡住且热搜失败，切 v2 点热搜重试换版后必须完成启动收尾并清 aria-busy。"""
        state_flags = {'v2': False, 'held_v1_current': [], 'meta_hits': 0}

        def handler(route, rel, _state):
            if rel == 'data/meta.json':
                state_flags['meta_hits'] += 1
                return False
            if rel == 'data/channel/current/page-1.json' and not state_flags['v2']:
                state_flags['held_v1_current'].append(route)
                return True
            if rel == 'data/hotsearch.json' and not state_flags['v2']:
                route.abort('connectionreset')
                return True
            return False

        page, state, _ = self._make_page(390, handler=handler)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        page.wait_for_function("() => true")
        page.wait_for_timeout(150)

        # 启动尚未结束（v1 current 卡住），用户切到热搜看到重试按钮
        page.locator('.tabbar [data-view="hot"]').click()
        retry_btn = page.locator('#hotHost .load-err button[data-hot-retry]')
        retry_btn.wait_for(state='visible', timeout=3000)

        # 服务端切到 v2 后点热搜「再试一次」，触发换版安装
        state_flags['v2'] = True
        state['site'] = self.site_v2
        retry_btn.click()
        page.wait_for_function(
            "() => (document.querySelector('#hotHost .hot-list li')?.textContent || '').includes('今天-v2热搜 1')",
            timeout=4000,
        )

        # 放行迟到的旧版 v1 current/page-1.json，不得倒写 v2 或阻塞收尾
        for r in state_flags['held_v1_current']:
            self._fulfill_static(r, self.site_v1, 'data/channel/current/page-1.json')
        page.wait_for_timeout(200)

        # 必须已完成启动收尾：无 aria-busy、无重试残留、频道为 v2、搜索和刷新均可用
        self.assertIsNone(page.locator('#app').get_attribute('aria-busy'))
        self.assertEqual(page.locator('#hotHost [data-hot-retry]').count(), 0)

        page.locator('.tabbar [data-view="channels"]').click()
        cur_sec = page.locator('.ch-sec[data-ch="current"]')
        self.assertEqual(cur_sec.locator('.feed-row').count(), 6)
        self.assertIn('[v2] 时事新闻 1', cur_sec.inner_text())
        self.assertNotIn('[v1]', cur_sec.inner_text())

        page.locator('#btnSearch').click()
        page.locator('#search-panel.on').wait_for(timeout=3000)
        page.locator('#search-panel [data-search-input]').wait_for(state='visible', timeout=3000)
        page.keyboard.press('Escape')
        page.locator('#search-panel.on').wait_for(state='hidden', timeout=3000)

        meta_before_refresh = state_flags['meta_hits']
        page.locator('#btnRefresh').click()
        page.wait_for_function("() => document.querySelector('#toast')?.textContent.includes('已是最新')", timeout=3000)
        self.assertEqual(state_flags['meta_hits'], meta_before_refresh + 1)

    def test_hung_hot_index_shows_loading_feedback_before_timeout(self):
        """热搜日期索引 hotsearch/index.json 卡住时，已就绪的今日热搜立即可读且显示往日加载提示，超时后清除提示。"""
        def handler(route, rel, _state):
            if rel == 'data/hotsearch/index.json':
                return True
            return False

        page, _state, _ = self._make_page(390, handler=handler, install_clock=True)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)

        page.locator('.tabbar [data-view="hot"]').click()
        page.locator('#view-hot.on').wait_for(timeout=3000)
        page.wait_for_function(
            "() => (document.querySelector('#hotHost')?.textContent || '').includes('正在加载')",
            timeout=3000,
        )
        # 今日热搜数据已到时不得被日期索引阻塞 25s：立即、11s、26s 均可读到 8 条
        self.assertEqual(page.locator('#hotHost .hot-list li').count(), 8)
        self.assertIn('今天-v1热搜 1', page.locator('#hotHost .hot-list li').first.inner_text())

        page.clock.fast_forward(11_000)
        self.assertEqual(page.locator('#hotHost .hot-list li').count(), 8)

        # 超时后降级为仅「今天」并清除日期加载提示，今日热搜保持可读
        page.clock.fast_forward(15_000)
        page.wait_for_function(
            "() => !(document.querySelector('#hotHost')?.textContent || '').includes('正在加载')",
            timeout=3000,
        )
        self.assertEqual(page.locator('#hotHost .hot-list li').count(), 8)
        self.assertIn('今天-v1热搜 1', page.locator('#hotHost .hot-list li').first.inner_text())

    def test_hot_retry_replaces_stale_hot_index_without_overwrite_on_late_timeout_or_response(self):
        """场景 1：旧 meta 与旧 hotsearch/index.json 同时在途，重试拿回 2 个日期后，旧索引超时或迟到均不得覆盖为 1 个日期。"""
        for late_mode in ('timeout', 'late_response'):
            with self.subTest(late_mode=late_mode):
                hold_first = {'meta': True, 'idx': True}
                held_old_idx = []
                idx_hits = {'count': 0}

                def handler(route, rel, _state):
                    if rel == 'data/meta.json' and hold_first['meta']:
                        return True
                    if rel == 'data/hotsearch/index.json':
                        idx_hits['count'] += 1
                        if hold_first['idx']:
                            held_old_idx.append(route)
                            return True
                        route.fulfill(json={
                            'schema': 'rebang.hotsearch-index/1',
                            'dates': [{'date': '2026-12-08'}, {'date': '2026-12-07'}],
                        })
                        return True
                    if rel == 'data/hotsearch/2026-12-07.json':
                        route.fulfill(json=_hot('往日-12-07'))
                        return True
                    return False

                page, _state, _ = self._make_page(390, handler=handler, install_clock=True)
                page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
                page.locator('.tabbar [data-view="hot"]').click()
                page.locator('#view-hot.on').wait_for(timeout=3000)
                self.assertEqual(len(held_old_idx), 1)

                # 9s 时 meta 超时、旧 index.json 仍在途（25s 才超时）
                page.clock.fast_forward(9_000)
                retry_btn = page.locator('#hotHost .load-err button[data-hot-retry]')
                retry_btn.wait_for(state='visible', timeout=3000)

                # 恢复网络并真实点击重试：新索引返回 2 个日期且今日热搜渲染成功
                hold_first['meta'] = False
                hold_first['idx'] = False
                retry_btn.click()
                page.locator('#hotHost .hot-list li').first.wait_for(state='visible', timeout=4000)
                page.wait_for_function(
                    "() => document.querySelectorAll('#hotDates .chip').length === 2",
                    timeout=3000,
                )
                self.assertEqual(idx_hits['count'], 2)

                if late_mode == 'timeout':
                    # 再推进 20s 让旧 index 请求触发 25s 超时
                    page.clock.fast_forward(20_000)
                else:
                    # 旧 index 迟到返回空日期列表，同样不得覆盖新结果
                    held_old_idx[0].fulfill(json={'schema': 'rebang.hotsearch-index/1', 'dates': []})
                    page.wait_for_timeout(150)

                self.assertEqual(page.locator('#hotDates .chip').count(), 2)
                # 切走再切回热搜，缓存中的 hotIndex 依然保留 2 个日期且往日可点
                page.locator('.tabbar [data-view="channels"]').click()
                page.locator('.tabbar [data-view="hot"]').click()
                page.wait_for_timeout(150)
                self.assertEqual(page.locator('#hotDates .chip').count(), 2)
                page.locator('#hotDates [data-hot-day="2026-12-07"]').click()
                page.wait_for_function(
                    "() => (document.querySelector('#hotHost .hot-list li')?.textContent || '').includes('往日-12-07热搜 1')",
                    timeout=3000,
                )

    def test_hot_index_arrival_patches_dates_without_clobbering_provider_or_scroll(self):
        """场景 2：今日热搜已就绪而日期索引卡住时，先可读热搜并支持切榜/滚动；索引迟到后仅补齐日期条，不冲掉榜单与滚动位。"""
        held_idx = []
        idx_hits = {'count': 0}
        multi_hot = {
            'schema': 'rebang.hotsearch/1',
            'generated_at': NOW.isoformat(),
            'providers': [
                {
                    'id': 'baidu',
                    'name': '百度热搜',
                    'status': 'ok',
                    'fetched_at': NOW.isoformat(),
                    'items': [
                        {'rank': i + 1, 'title': f'百度热搜 {i + 1}', 'url': f'https://hot.test/baidu/{i}', 'hot': 1000 - i}
                        for i in range(15)
                    ],
                },
                {
                    'id': 'zhihu',
                    'name': '知乎热榜',
                    'status': 'ok',
                    'fetched_at': NOW.isoformat(),
                    'items': [
                        {'rank': i + 1, 'title': f'知乎热榜 {i + 1}', 'url': f'https://hot.test/zhihu/{i}', 'hot': 900 - i}
                        for i in range(15)
                    ],
                },
            ],
        }

        def handler(route, rel, _state):
            if rel == 'data/hotsearch.json':
                pub = json.loads((self.site_v1 / 'data/meta.json').read_text(encoding='utf-8'))['publication_id']
                route.fulfill(json={**multi_hot, 'publication_id': pub})
                return True
            if rel == 'data/hotsearch/index.json':
                idx_hits['count'] += 1
                held_idx.append(route)
                return True
            if rel == 'data/hotsearch/2026-12-07.json':
                route.fulfill(json=_hot('往日-12-07'))
                return True
            return False

        page, _state, _ = self._make_page(390, handler=handler, install_clock=True)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)

        # 首次点热搜：日期索引卡住时，百度热搜 15 条立即可见，且日期栏带加载提示
        page.locator('.tabbar [data-view="hot"]').click()
        page.locator('#hotHost .hot-list li').first.wait_for(state='visible', timeout=3000)
        self.assertEqual(page.locator('#hotHost .hot-list li').count(), 15)
        self.assertIn('正在加载', page.locator('#hotDates').inner_text())
        self.assertEqual(idx_hits['count'], 1)

        # 索引未到时，用户切换到「知乎」榜并向下滚动
        page.locator('#hotHost [data-hot="zhihu"]').click()
        page.wait_for_function(
            "() => (document.querySelector('#hotHost .hot-list li')?.textContent || '').includes('知乎热榜 1')",
            timeout=3000,
        )
        scrolled = page.evaluate("""() => {
            const sub = document.querySelector('#hotSub');
            sub.scrollTop = 180;
            return sub.scrollTop;
        }""")
        self.assertGreater(scrolled, 100)

        # 11s 后放行日期索引：仅补齐 #hotDates，保留知乎榜、滚动位，无重复请求
        page.clock.fast_forward(11_000)
        held_idx[0].fulfill(json={
            'schema': 'rebang.hotsearch-index/1',
            'dates': [{'date': '2026-12-08'}, {'date': '2026-12-07'}],
        })
        page.wait_for_function(
            "() => document.querySelectorAll('#hotDates .chip').length === 2 && !(document.querySelector('#hotHost')?.textContent || '').includes('正在加载')",
            timeout=3000,
        )
        self.assertEqual(idx_hits['count'], 1)
        self.assertEqual(page.locator('#hotHost [data-hot="zhihu"].on').count(), 1)
        self.assertIn('知乎热榜 1', page.locator('#hotHost .hot-list li').first.inner_text())
        after_scroll = page.evaluate("() => document.querySelector('#hotSub').scrollTop")
        self.assertEqual(after_scroll, scrolled)

        # 补齐的往日日期可正常点击查看
        page.locator('#hotDates [data-hot-day="2026-12-07"]').click()
        page.wait_for_function(
            "() => (document.querySelector('#hotHost .hot-list li')?.textContent || '').includes('往日-12-07热搜 1')",
            timeout=3000,
        )

    def test_refresh_reopen_respects_back_and_new_navigation_while_preserving_idle_reopen(self):
        """换版刷新等待首屏期间：未操作时仍重开原文章；若用户已点返回、切到简报或切到另一篇文章，放行后不得把旧文章重新顶出来。"""
        for action in ('no-action', 'back', 'switch-brief', 'switch-article'):
            with self.subTest(action=action):
                phase = {'v': 1}
                held_current = []

                def handler(route, rel, state):
                    if phase['v'] == 2 and rel == 'data/meta.json':
                        m = json.loads((state['site'] / rel).read_text(encoding='utf-8'))
                        m['built_at'] = '2026-12-08T11:30:00+08:00'
                        route.fulfill(json=m)
                        return True
                    if phase['v'] == 2 and rel == 'data/channel/current/page-1.json' and not held_current:
                        held_current.append(route)
                        return True
                    return False

                page, state, _ = self._make_page(390, handler=handler)
                page.goto('https://rebang.test/index.html')
                page.wait_for_selector('#app:not([aria-busy])', timeout=3000)

                page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
                page.locator('#articleView.on').wait_for(timeout=3000)
                initial_url = page.url
                self.assertIn('#/item/bbc-world', initial_url)

                # 触发换版刷新（仅 built_at 变化），此时 current/page-1.json 被按住
                phase['v'] = 2
                page.locator('#btnRefresh').dispatch_event('click')
                page.wait_for_function("() => true")
                page.wait_for_timeout(150)
                self.assertEqual(len(held_current), 1)

                if action == 'back':
                    page.locator('#btnBack').click()
                    page.locator('#articleView.on').wait_for(state='hidden', timeout=3000)
                elif action == 'switch-brief':
                    page.locator('#btnBack').click()
                    page.locator('#articleView.on').wait_for(state='hidden', timeout=3000)
                    page.locator('.tabbar [data-view="brief"]').click()
                    page.locator('#view-brief.on').wait_for(timeout=3000)
                elif action == 'switch-article':
                    page.evaluate("() => { window.Rebang.openItem('net-interest:v1-0'); }")
                    page.wait_for_function(
                        "() => (document.querySelector('#articleTitle')?.textContent || '').includes('[v1] 财经报道 1')",
                        timeout=3000,
                    )

                # 放行 current/page-1.json
                self._fulfill_static(held_current[0], state['site'], 'data/channel/current/page-1.json')
                page.wait_for_timeout(350)

                if action == 'no-action':
                    self.assertEqual(page.locator('#articleView.on').count(), 1)
                    self.assertEqual(page.url, initial_url)
                    self.assertIn('[v1] 时事新闻 1', page.locator('#articleTitle').inner_text())
                elif action == 'back':
                    self.assertEqual(page.locator('#articleView.on').count(), 0)
                    self.assertNotIn('#/item/', page.url)
                elif action == 'switch-article':
                    self.assertEqual(page.locator('#articleView.on').count(), 1)
                    self.assertIn('net-interest', page.url)
                    self.assertIn('[v1] 财经报道 1', page.locator('#articleTitle').inner_text())
                else:
                    self.assertEqual(page.locator('#articleView.on').count(), 0)
                    self.assertEqual(page.locator('#view-brief.on').count(), 1)
                    self.assertIn('#/brief', page.url)

    def test_hung_first_channel_times_out_and_retry_loads_channel(self):
        """meta 成功但首屏频道 page-1.json 卡住：应限时给出可操作重试，重试成功后完整渲染。"""
        hold_current = {'active': True}

        def handler(route, rel, _state):
            if rel == 'data/channel/current/page-1.json' and hold_current['active']:
                return True
            return False

        page, _state, _ = self._make_page(390, handler=handler, install_clock=True)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        page.locator('#bootLoading').wait_for(state='visible', timeout=3000)

        page.clock.fast_forward(10_000)
        retry_btn = page.locator('.ch-sec[data-ch="current"] .load-err [data-retry="current"]')
        retry_btn.wait_for(state='visible', timeout=3000)
        self.assertFalse(page.locator('#app').get_attribute('aria-busy'))

        hold_current['active'] = False
        retry_btn.click()
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.wait_for(state='visible', timeout=3000)
        self.assertEqual(page.locator('.ch-sec[data-ch="current"] .feed-row').count(), 6)
        self.assertEqual(page.locator('.ch-sec[data-ch="current"] .load-err').count(), 0)

    def test_refresh_version_change_rejects_late_old_background_channel(self):
        """v1 后台频道仍在途时刷新切到 v2：旧版迟到响应不得串入 v2，v2 正常补绘。"""
        held_v1_tools = []
        v1_tools_json = (self.site_v1 / 'data/channel/tools/page-1.json').read_bytes()

        def handler(route, rel, state):
            if rel == 'data/channel/tools/page-1.json' and state['site'] == self.site_v1:
                held_v1_tools.append(route)
                return True
            return False

        page, state, _ = self._make_page(390, handler=handler)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)
        self.assertIn('[v1] 时事新闻 1', page.locator('.ch-sec[data-ch="current"]').inner_text())

        # 切换到 v2 并刷新
        state['site'] = self.site_v2
        page.locator('#btnRefresh').click()
        page.wait_for_function(
            "() => (document.querySelector('.ch-sec[data-ch=\"current\"]')?.textContent || '').includes('[v2] 时事新闻 1')",
            timeout=3000,
        )

        # 释放迟到的 v1 tools 响应
        for r in held_v1_tools:
            r.fulfill(status=200, body=v1_tools_json, content_type='application/json')

        # 切到 tools：必须全部是 v2，不能混入 v1
        page.locator('#chBar [data-ch-pill="tools"]').click()
        tools_sec = page.locator('.ch-sec[data-ch="tools"]')
        page.wait_for_function(
            "() => (document.querySelector('.ch-sec[data-ch=\"tools\"]')?.textContent || '').includes('[v2] 官方博客样本 A')",
            timeout=3000,
        )
        txt = tools_sec.inner_text()
        self.assertIn('[v2] 官方博客样本 A', txt)
        self.assertNotIn('[v1]', txt)
        self.assertEqual(tools_sec.locator('.load-err').count(), 0)

    def test_deep_link_item_opens_while_unrelated_channels_and_hot_are_held(self):
        """深链直达某条目时，不被无关后台频道和热搜卡住。"""
        def handler(route, rel, _state):
            if rel in ('data/channel/tools/page-1.json', 'data/hotsearch.json'):
                return True
            return False

        page, _state, _ = self._make_page(390, handler=handler)
        page.goto('https://rebang.test/index.html#/item/net-interest:v1-0')
        page.wait_for_selector('#app:not([aria-busy])', timeout=3000)
        page.locator('#articleView.on').wait_for(timeout=3000)
        self.assertIn('[v1] 财经报道 1', page.locator('#articleTitle').inner_text())


if __name__ == '__main__':
    unittest.main()
