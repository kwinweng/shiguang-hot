"""2026-12-10 竖屏底栏、长按菜单、顶栏收敛与「设置 → 订阅管理」的浏览器红队样本，全部用合成数据。

边界：折叠屏内屏 626×890 主屏幕 app（视口报短 + screen 尺寸对不上）、iPad 竖屏 834×1194、390 手机、1280 桌面；
长按在卡片四角和屏幕边上、菜单必须贴着手指并留在屏幕里；标题点了不再有下拉；某频道 0 条；
全部来源都失败、没有博主、超长名字；旧 #/health 入口改指订阅管理；以前存过「只上下刷」也照常左右滑换频道；深浅两套，控制台 0 报错。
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

NOW = datetime(2026, 12, 10, 4, 0, tzinfo=timezone.utc)
IMG = '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="675"><rect width="100%" height="100%" fill="#888"/></svg>'
LONG = '名字特别特别长的来源' * 12


def _news(n, channel='current'):
    return {'id': f'bbc-world:{channel}:{n}', 'kind': 'news', 'channel': channel, 'source_id': 'bbc-world', 'source_name': 'BBC World',
            'title': f'{channel} 合成新闻 {n}', 'summary': '合成摘要，测试用。', 'body': '合成正文。\n\n' * 5,
            'url': f'https://example.test/{channel}/{n}', 'published_at': f'2026-12-10T03:{50 - n:02d}:00Z',
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False}


def _health(sources):
    return {'schema': 'rebang.source-health/1', 'generated_at': NOW.isoformat(), 'sources': sources}


def _src(sid, status, **extra):
    return {'id': sid, 'name': sid, 'group': '时事', 'status': status, 'last_ok_at': '2026-12-10T02:00:00Z', **extra}


ALL_FAILING = _health([_src('bbc-world', 'failed', reason='网络异常 http_503'), _src('dw-world', 'login_expired'),
                       _src(LONG, 'stale', name=LONG, reason='超过 48 小时未更新采集数据')])
WITH_BLOGGERS = _health([_src('bbc-world', 'ok'), {
    'id': 'weibo', 'name': '微博', 'group': '博主', 'status': 'login_expired', 'accounts': [
        {'id': 'weibo-1', 'name': '合成博主甲', 'group': '微博', 'status': 'login_expired', 'reason': '微博需要重新登录',
         'last_ok_at': '2026-12-08T02:00:00Z'},
        {'id': 'weibo-2', 'name': LONG, 'group': '微博', 'status': 'ok', 'last_ok_at': '2026-12-10T03:00:00Z'}]}])

# 折叠屏内屏主屏幕 app：视口只有 792 高，实际屏幕 890；screen 报的是外屏尺寸，只有 outer 尺寸对得上
FOLD = {'insets': {'top': 74, 'bottom': 24}, 'screen': {'screenW': 466, 'screenH': 678, 'outerW': 626, 'outerH': 890}}


class PortraitSettingsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'
        items = [_news(n) for n in range(12)] + [_news(n, 'finance') for n in range(3)]   # 其余频道 0 条
        (in_dir / 'ingest.json').write_text(json.dumps({'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(),
                                                        'items': items}), encoding='utf-8')
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width, height, *, scheme='light', health=None, standalone=None, mode=None, unavailable=None,
              path='index.html', delayed_snapshot=None):
        mobile = width < 960
        ctx = self.browser.new_context(viewport={'width': width, 'height': height}, color_scheme=scheme,
                                       is_mobile=mobile, has_touch=mobile, timezone_id='Asia/Shanghai')
        self.addCleanup(ctx.close)
        if standalone:
            ctx.add_init_script(f"""Object.defineProperty(navigator, 'standalone', {{get: () => true}});
                window.__rebangTestInsets = {json.dumps(standalone['insets'])}; window.__rebangTestScreen = {json.dumps(standalone['screen'])};""")
        if mode:
            ctx.add_init_script(f"localStorage.setItem('rebang-v11-mode', {json.dumps(mode)});")
        page = ctx.new_page()
        if delayed_snapshot:
            page.add_init_script(f"""const originalFetch = window.fetch;
                const gate = new Promise(resolve => {{ window.releaseSnapshot = resolve; }});
                window.fetch = async (...args) => {{
                    const response = await originalFetch(...args);
                    if (new URL(args[0], location.href).pathname === '/data/{delayed_snapshot}.json') await gate;
                    return response;
                }};""")
        page.set_default_timeout(5000)
        page.clock.set_fixed_time(NOW)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('console', lambda m: errors.append(f'{m.text} {m.location.get("url", "")}') if m.type == 'error' else None)
        self.addCleanup(lambda: self.assertEqual(errors, []))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.fulfill(body=IMG, content_type='image/svg+xml')
            rel = unquote(url.path).lstrip('/') or 'index.html'
            if rel == 'data/search-index.json':   # 这份合成构建不生成搜索索引，给一份空的
                meta = json.loads((self.out / 'data/meta.json').read_text(encoding='utf-8'))
                return route.fulfill(json={'schema': 'rebang.search-index/1', 'publication_id': meta['publication_id'], 'entries': []})
            if health is not None and rel == 'data/health.json':
                return route.fulfill(json=health)
            if unavailable is not None and rel == 'data/meta.json':
                meta = json.loads((self.out / rel).read_text(encoding='utf-8'))
                meta['channels'][0]['unavailable'] = unavailable
                return route.fulfill(json=meta)
            p = self.out / rel
            route.fulfill(status=200 if p.is_file() else 404, body=p.read_bytes() if p.is_file() else b'',
                          content_type=mimetypes.guess_type(str(p))[0] or 'application/octet-stream')

        ctx.route('**/*', serve)
        page.goto(f'https://rebang.test/{path}')
        if delayed_snapshot != 'meta':
            page.wait_for_selector('#app:not([aria-busy])')
        return page

    def _rect(self, page, sel):
        return page.locator(sel).first.evaluate('e => { const b = e.getBoundingClientRect(); return {l: b.left, t: b.top, r: b.right, b: b.bottom}; }')

    def _long_press(self, page, x, y):
        cdp = page.context.new_cdp_session(page)
        try:
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
            page.wait_for_selector('#cardMenu.on')
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        finally:
            cdp.detach()
        page.wait_for_timeout(280)
        page.wait_for_function(
            "() => { const b = document.querySelector('#cardMenu.on .box'); if (!b) return false; const s = getComputedStyle(b); return parseFloat(s.opacity) > 0.99 && s.transform === 'none'; }"
        )

    # ---------- 1. 手机竖屏底栏贴底（<768px）；平板 ≥768px 走双栏抽屉 ----------
    def test_tabbar_flush_bottom_portrait_sizes(self):
        for w, h in ((626, 890), (390, 844)):
            with self.subTest(size=f'{w}x{h}'):
                page = self._open(w, h)
                self.assertEqual(round(self._rect(page, '.tabbar')['b']), h)
        tablet = self._open(834, 1194)
        self.assertFalse(tablet.locator('.tabbar').is_visible())
        self.assertTrue(tablet.locator('#btnExpandNav').is_visible())

    def test_foldable_standalone_short_viewport_fills_screen(self):
        page = self._open(626, 792, standalone=FOLD)
        self.assertEqual(page.evaluate("document.documentElement.style.getPropertyValue('--app-h')"), '890px')
        self.assertEqual(round(self._rect(page, '#app')['b']), 890)
        self.assertEqual(round(self._rect(page, '.tabbar')['b']), 890, '底栏贴到真屏幕底，不浮在半空')

    # ---------- 2. 长按菜单贴着手指、留在屏幕里 ----------
    def test_long_press_menu_near_finger_and_inside_screen(self):
        for w, h, standalone in ((626, 890, None), (390, 844, None), (626, 792, FOLD)):
            page = self._open(w, h, standalone=standalone)
            app = self._rect(page, '#app')
            card = self._rect(page, '.feed-row')
            for name, (x, y) in {'左上': (card['l'] + 8, card['t'] + 8), '右侧偏下': (card['r'] - 24, card['t'] + 60),
                                 '屏幕右边': (w - 3, card['t'] + 30)}.items():
                with self.subTest(size=f'{w}x{h}', fold=bool(standalone), at=name):
                    self._long_press(page, x, y)
                    box = self._rect(page, '#cardMenu .box')
                    self.assertGreaterEqual(box['l'], 11); self.assertLessEqual(box['r'], w - 11)
                    self.assertGreaterEqual(box['t'], app['t'] + 11); self.assertLessEqual(box['b'], app['b'] - 11)
                    gap = max(box['t'] - y, y - box['b'], 0)
                    self.assertLessEqual(gap, 16, f'菜单离手指 {gap}px')
                    self.assertLessEqual(max(box['l'] - x, x - box['r'], 0), 12, '横向盖住手指那一列（贴边时最多让出 12px 页边）')
                    page.locator('#cardMenu [data-menu=cancel]').tap()
                    page.wait_for_selector('#cardMenu', state='hidden')

    def test_long_press_near_bottom_flips_menu_above(self):
        page = self._open(626, 890)
        last = page.locator('.feed-row').nth(3)
        last.scroll_into_view_if_needed()
        b = self._rect(page, '.tabbar')
        y = b['t'] - 20
        self._long_press(page, 300, y)
        box = self._rect(page, '#cardMenu .box')
        self.assertLess(box['b'], y, '放不下就翻到手指上面')
        self.assertGreaterEqual(box['t'], 11)

    def test_long_press_menu_shrinks_then_grows_with_viewport(self):
        page = self._open(626, 890)
        page.locator('.feed-row').nth(3).scroll_into_view_if_needed()
        self._long_press(page, 300, self._rect(page, '.tabbar')['t'] - 20)
        cancel = page.locator('#cardMenu [data-menu=cancel]')
        for height in (200, 329):
            # 先注入模拟安全区再改视口：页面只在 resize 后 60ms 重排一次，样式晚到就不会再算
            page.add_style_tag(content=f'body > div[style*="safe-area-inset-top"] {{padding-top: 24px !important; padding-bottom: {height // 10}px !important}}')
            page.set_viewport_size({'width': 626, 'height': height})
            page.wait_for_function("(h) => document.querySelector('#cardMenu .box').style.maxHeight === h", arg=f'{height - 48 - height // 10}px')
            box = self._rect(page, '#cardMenu .box')
            self.assertGreaterEqual(box['t'], 35)
            self.assertLessEqual(box['b'], height - 11 - height // 10)
            cancel.scroll_into_view_if_needed()
            button = cancel.bounding_box()
            self.assertGreaterEqual(button['height'], 44)
            self.assertGreaterEqual(button['y'], box['t'])
            self.assertLessEqual(button['y'] + button['height'], box['b'])
        cancel.tap()
        page.wait_for_selector('#cardMenu', state='hidden')

    # ---------- 3–7. 顶栏收敛 ----------
    def test_title_has_no_dropdown_but_keeps_diag_long_press(self):
        page = self._open(626, 890)
        self.assertEqual(page.locator('#drop, #dropMask, #modeLR, #modeUD, #refreshed, .chev').count(), 0)
        page.locator('#chName').tap()
        self.assertEqual(page.locator('[role=listbox]').count(), 0)
        b = self._rect(page, '#chName')
        page.dispatch_event('#chName', 'pointerdown', {'isPrimary': True, 'button': 0, 'clientX': b['l'] + 5, 'clientY': b['t'] + 5})
        page.wait_for_selector('#diagBox', state='visible')
        page.dispatch_event('#chName', 'pointerup', {'isPrimary': True})
        self.assertTrue(page.locator('#diagBox').is_visible(), '长按标题 1 秒仍能开诊断')
        self.assertEqual(page.locator('#diagBox a').get_attribute('href'), '#/subscriptions')

    def test_pills_show_totals_including_zero_channel(self):
        page = self._open(390, 844)
        pills = page.locator('.ch-pill')
        texts = [t.replace('\n', ' ').strip() for t in pills.all_inner_texts()]
        meta = json.loads((self.out / 'data/meta.json').read_text(encoding='utf-8'))
        want = [f"{c['name']} {c['total']}" for c in meta['channels']]
        self.assertEqual([' '.join(t.split()) for t in texts], [' '.join(w.split()) for w in want])
        self.assertIn('0', texts[-1], '0 条的频道也写 0')
        self.assertEqual(pills.first.get_attribute('aria-label'), f"{meta['channels'][0]['name']}，{meta['channels'][0]['total']} 条")

    def test_home_has_no_brief_banner_no_unavailable_note_and_brief_tab_stays(self):
        page = self._open(626, 890, unavailable=[{'id': 'bbc-world', 'name': 'BBC World', 'status': 'not_fetched'}])
        self.assertEqual(page.locator('#briefEntrySlot, .brief-entry').count(), 0)
        self.assertNotIn('暂时取不到', page.locator('#channelRoot').inner_text())
        self.assertEqual(page.locator('.tabbar [data-view=brief]').inner_text(), '简报')

    def test_search_is_magnifier_and_cmd_k_still_opens(self):
        for w in (626, 1280):
            with self.subTest(width=w):
                page = self._open(w, 890)
                svg = page.locator('#btnSearch svg.ico-search')
                self.assertTrue(svg.is_visible())
                self.assertEqual(page.locator('#btnSearch').evaluate("e => getComputedStyle(e, '::before').content"), 'none')
                page.keyboard.press('Meta+k')
                page.wait_for_selector('#search-panel.on')

    def test_gear_replaces_issue_badge_even_when_sources_fail(self):
        page = self._open(626, 890, health=ALL_FAILING)
        entry = page.locator('#settingsEntry')
        self.assertEqual(entry.get_attribute('aria-label'), '设置')
        self.assertTrue(entry.locator('svg.ico-settings').is_visible())
        self.assertEqual(page.locator('.health-entry, .health-entry-dot, .health-entry-count').count(), 0)
        self.assertEqual(entry.inner_text().strip(), '', '没有红点和数字')

    def test_stored_vertical_mode_is_ignored_swipe_changes_channel(self):
        page = self._open(390, 844, mode='ud')
        self.assertTrue(page.locator('#channelRoot').evaluate("e => e.classList.contains('lr')"))
        self.assertIsNone(page.evaluate("localStorage.getItem('rebang-v11-mode')"))
        cdp = page.context.new_cdp_session(page)
        try:
            y = self._rect(page, '.feed-row')['t'] + 40
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': 330, 'y': y}]})
            for x in range(320, 140, -20):
                cdp.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': x, 'y': y}]})
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        finally:
            cdp.detach()
        page.wait_for_function("document.querySelector('.ch-pill.on')?.dataset.chPill !== 'current'")

    # ---------- 8. 设置 → 订阅管理 ----------
    def test_settings_to_subscriptions_light_dark_three_widths(self):
        for scheme in ('light', 'dark'):
            for w, h in ((390, 844), (626, 890), (1280, 800)):
                with self.subTest(scheme=scheme, width=w):
                    page = self._open(w, h, scheme=scheme, health=WITH_BLOGGERS)
                    if w < 768:
                        page.locator('#settingsEntry').click()
                        page.wait_for_selector('#healthView[open][data-page=settings]')
                        self.assertEqual(page.locator('#healthTitle').inner_text(), '设置')
                        self.assertTrue(page.evaluate('location.hash') == '#/settings')
                        page.locator('[data-open-subs]').click()
                    else:
                        page.locator('#navSubsBtn').click()
                    page.wait_for_selector('.sub-group[data-sub-group=bloggers] .sub-row')
                    self.assertEqual(page.locator('#healthTitle').inner_text(), '订阅管理')
                    bloggers = page.locator('[data-sub-group=bloggers] .sub-row')
                    self.assertEqual(bloggers.first.locator('.sub-name').inner_text(), '合成博主甲', '异常排前面')
                    self.assertIn('登录失效', bloggers.first.inner_text())
                    self.assertIn('微博', bloggers.first.inner_text())
                    body = page.locator('#healthBody')
                    self.assertLessEqual(body.evaluate('e => e.scrollWidth - e.clientWidth'), 0, '超长名字不撑出横向滚动')
                    if w < 768:
                        page.locator('#healthBack').click()
                        page.wait_for_selector('#healthView[open][data-page=settings]')
                    page.locator('#healthBack').click()
                    page.wait_for_selector('#healthView:not([open])', state='attached')

    def test_all_failing_and_no_bloggers(self):
        page = self._open(626, 890, health=ALL_FAILING, path='index.html#/subscriptions')
        page.wait_for_selector('#healthView[open] .sub-group')
        self.assertEqual(page.locator('[data-sub-filter=all] .sub-filter-count').inner_text(), '3')
        self.assertEqual(page.locator('[data-sub-filter=issue] .sub-filter-count').inner_text(), '3')
        self.assertEqual(page.locator('[data-sub-filter=ok] .sub-filter-count').inner_text(), '0')
        self.assertIn('还没有订阅博主。', page.locator('[data-sub-group=bloggers]').inner_text())
        self.assertIn('网络异常 http_503', page.locator('[data-sub-group=sources]').inner_text())

    def test_old_health_link_opens_subscriptions(self):
        page = self._open(390, 844, health=WITH_BLOGGERS, path='index.html#/health')
        page.wait_for_selector('#healthView[open][data-page=subs] .sub-group')
        self.assertEqual(page.evaluate('location.hash'), '#/subscriptions')
        page.keyboard.press('Escape')
        page.wait_for_selector('#healthView:not([open])', state='attached')

    def test_health_deep_link_merges_both_snapshot_orders(self):
        unavailable = [{'id': 'bbc-world', 'name': '备用名称'},
                       {'id': 'not-in-health', 'name': '只在频道里的来源'},
                       {'name': '没有 ID 的来源'}]
        for delayed in ('meta', 'health'):
            with self.subTest(delayed=delayed):
                health = WITH_BLOGGERS if delayed == 'meta' else _health([])
                page = self._open(626, 890, health=health, unavailable=unavailable,
                                  path='index.html#/health', delayed_snapshot=delayed)
                sources = page.locator('[data-sub-group=sources] .sub-row')
                if delayed == 'meta':
                    sources.filter(has_text='bbc-world').wait_for()
                    self.assertEqual(sources.count(), 1)
                else:
                    self.assertIn('正在加载', page.locator('#healthBody').inner_text())
                page.evaluate('releaseSnapshot()')
                only_meta = sources.filter(has_text='只在频道里的来源')
                only_meta.wait_for()
                self.assertEqual(sources.count(), 3)
                for name in ('只在频道里的来源', '没有 ID 的来源'):
                    row = sources.filter(has_text=name)
                    self.assertIn('时事', row.inner_text())
                    self.assertEqual(row.get_attribute('data-status'), 'unavailable')
                matched_name = 'bbc-world' if delayed == 'meta' else '备用名称'
                self.assertEqual(sources.filter(has_text=matched_name).get_attribute('data-status'), 'unavailable')
                self.assertIn('3 个来源', page.locator('#healthStamp').inner_text())


if __name__ == '__main__':
    unittest.main()
