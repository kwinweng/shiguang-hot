"""frontend-v11：手机尺寸（390×844）浏览器实测，离线、合成数据。
覆盖：频道一条长流（一直往下刷、「下一个：…」接下一段、到底「没有更多了」、吸顶标题跟着当前段）、
左右换频道（真触摸滑动，跳到下一频道开头）、banner 内横滑不换频道、两种翻法切换并记住、热搜分家与失败态、
卡片没有横滑动作只有长按菜单（频道/博主/收藏/热搜）、整页正文 + 返回原位置（页面返回与系统返回）、
#/item/<id> 深链、旧 #/more/ 链接跳到长流里那一段、底栏、功能模块注册与收藏槽。"""
import base64
import hashlib
import json
import mimetypes
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import quote, unquote, urlsplit

from rebang.site import builder as site
from tests.rebang_site_testdata import NOW, envelope, health_inputs, hotsearch, site_items
from tests.test_rebang_finance_tables import TABLE, article

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

VIDEO = (Path(__file__).parent / 'fixtures' / 'rebang-tiny.webm').read_bytes()
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M8AAQUBAScY42YAAAAASUVORK5CYII=')
STUB = """
window.Rebang = window.Rebang || {};
window.Rebang._queue = [['favorites', function (el, ctx) {
  window.__ctx = {dataBase: ctx.dataBase, now: !!ctx.now, openItem: typeof ctx.openItem, toast: typeof ctx.toast};
  el.innerHTML = '<div class="sub"><p id="stub-fav">收藏桩</p></div>';
  return {attachButton: function (slot, item) { slot.innerHTML = '<button class="fav" id="stub-fav-btn">收藏这条</button>'; window.__attached = item.id; }};
}]];
"""


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class SiteBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / 'in').mkdir()
        (root / 'in' / 'ingest.json').write_text(json.dumps(envelope(site_items())), encoding='utf-8')
        (root / 'in' / 'hotsearch.json').write_text(json.dumps(hotsearch()), encoding='utf-8')
        cls.out = root / 'site'
        with mock.patch.object(site, '_run_archive', lambda items, out, report: None):
            site.build(cls.out, root / 'in', now=NOW, hot_archive_dir=root / 'hot')
        sources, platforms, health_items = health_inputs()
        health_in = root / 'health-in'
        health_in.mkdir()
        (health_in / 'ingest.json').write_text(json.dumps(dict(envelope(site_items() + health_items, 'ingest'), sources=sources)), encoding='utf-8')
        (health_in / 'bloggers.json').write_text(json.dumps(dict(envelope([], 'bloggers'), platforms=platforms)), encoding='utf-8')
        cls.health_out = root / 'health-site'
        site.build(cls.health_out, health_in, now=NOW, hot_archive_dir=root / 'hot')
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.context = self.browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        if self._testMethodName.startswith('test_health_'):
            self.page.clock.set_fixed_time(NOW)
        self.errors = []
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(self.errors, []))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                return route.fulfill(status=200, body=PNG, content_type='image/png')
            if url.netloc == 'vid.test':
                if url.path == '/missing.webm':
                    return route.fulfill(status=404, body=b'missing', content_type='text/plain')
                return route.fulfill(status=200, body=VIDEO, content_type='video/webm')
            if url.netloc != 'rebang.test':
                return route.abort()
            folder = self.health_out if self._testMethodName.startswith('test_health_') else self.out
            path = folder / (unquote(url.path).lstrip('/') or 'index.html')
            if getattr(self, 'stub_features', False) and unquote(url.path).startswith('/features/'):
                return route.fulfill(status=200, body=b'', content_type='application/javascript')  # 只测桩，不让真模块覆盖
            route.fulfill(status=200 if path.is_file() else 404, body=path.read_bytes() if path.is_file() else b'missing',
                          content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')
        self.page_route = serve
        self.page.route('**/*', serve)

    def open(self, hash=''):
        self.page.goto('https://rebang.test/index.html' + hash)
        self.page.wait_for_selector('#app:not([aria-busy])')
        self.page.wait_for_timeout(150)

    def swipe(self, x0, y0, x1, y1, steps=8, *, cancel=False):
        cdp = self.context.new_cdp_session(self.page)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x0, 'y': y0}]})
        for i in range(1, steps + 1):
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [
                {'x': x0 + (x1 - x0) * i / steps, 'y': y0 + (y1 - y0) * i / steps}]})
            self.page.wait_for_timeout(16)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchCancel' if cancel else 'touchEnd', 'touchPoints': []})
        self.page.wait_for_timeout(500)

    def channel_index(self):
        """当前在看第几个频道（吸顶标题那一段）"""
        self.page.wait_for_timeout(80)
        return self.page.locator('#channelRoot').evaluate("e => [...e.querySelectorAll(':scope > .ch-sec')].findIndex(s => s.dataset.ch === e.dataset.cur)")

    def section_top(self, slug):
        # 方案 M：频道胶囊条吸顶在 #channelRoot 里，段落开头对齐到胶囊条下沿（扣掉胶囊条高度）
        return self.page.evaluate(f"""(() => {{ const r = document.querySelector('#channelRoot'), s = r.querySelector('.ch-sec[data-ch="{slug}"]');
          const bar = document.querySelector('#chBar');
          return Math.round(s.getBoundingClientRect().top - r.getBoundingClientRect().top - (bar ? bar.offsetHeight : 0)); }})()""")

    def scroll_to_end(self, sel, rounds=60):
        for _ in range(rounds):
            self.page.locator(sel).evaluate('e => e.scrollTop = e.scrollHeight')
            self.page.wait_for_timeout(120)
            if self.page.evaluate(f"[...document.querySelectorAll('{sel} [data-end=all]')].some(e => !e.closest('[hidden]'))"):
                self.page.locator(sel).evaluate('e => e.scrollTop = e.scrollHeight')
                self.page.wait_for_timeout(120)
                return True
        return False

    def long_press(self, locator):
        box = locator.bounding_box()
        x, y = box['x'] + min(40, box['width'] / 2), box['y'] + min(30, box['height'] / 2)
        cdp = self.context.new_cdp_session(self.page)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
        self.page.wait_for_timeout(650)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        self.page.wait_for_timeout(350)   # 松手后 250ms 内的补发点击会被吞掉

    # 2026-12-10：原「来源健康」页并进「设置 → 订阅管理」（只读）。顶栏红点数字换成齿轮，首页不再提示异常；
    # 下面的样本把原来针对来源健康页的边界（深链、懒加载、坏数据、时间未知、过期）搬到订阅管理上。
    RANK = {'login_expired': 0, 'failed': 1, 'unavailable': 1, 'stale': 2, 'empty': 3, 'not_configured': 3, 'unknown': 3, 'disabled': 4, 'ok': 5}

    def subs_dialog(self):
        dialog = self.page.get_by_role('dialog', name='订阅管理')
        dialog.locator('.sub-group').first.wait_for(timeout=3000)
        return dialog

    def test_health_deep_link_renders_sorted_sources_at_mobile_width(self):
        with self.page.expect_request('**/data/health.json*'):
            self.open('#/health')
        dialog = self.subs_dialog()
        self.assertEqual(urlsplit(self.page.url).fragment, '/subscriptions', '旧入口改指订阅管理')
        for group in ('sources', 'bloggers'):
            statuses = dialog.locator(f'[data-sub-group={group}] .sub-row').evaluate_all('rows => rows.map(r => r.dataset.status)')
            self.assertTrue(statuses)
            ranks = [self.RANK[s] for s in statuses]
            self.assertEqual(ranks, sorted(ranks), f'{group}：异常排前面')
        first_blogger = dialog.locator('[data-sub-group=bloggers] .sub-row').first
        self.assertIn('登录失效', first_blogger.inner_text())
        self.assertIn('微博', first_blogger.inner_text())
        self.assertEqual(first_blogger.locator('.health-age').inner_text(), '2 天前')
        self.assertIn('2026年11月13日 15:00', first_blogger.locator('.health-age').get_attribute('title'))
        self.assertLessEqual(dialog.evaluate('e => e.scrollWidth'), 390)
        dialog.get_by_role('button', name='返回').click()
        dialog.wait_for(state='hidden')
        self.assertEqual(self.page.locator('.tabbar button').count(), 5)
        self.assertEqual(urlsplit(self.page.url).fragment, '')
        self.page.go_forward()
        dialog.wait_for()
        self.page.keyboard.press('Escape')
        dialog.wait_for(state='hidden')

    def test_health_channel_entry_opens_counted_groups_and_filters_sources(self):
        requested = []
        self.page.on('request', lambda request: requested.append(request.url))
        self.open()
        entry = self.page.get_by_role('link', name='设置', exact=True)
        self.assertTrue(entry.is_visible())
        self.assertEqual(entry.get_attribute('href'), '#/settings')
        self.assertEqual(entry.inner_text().strip(), '', '没有红点和数字')
        self.assertNotIn('暂时取不到', self.page.locator('#channelRoot').inner_text(), '首页不再放异常横条')
        self.assertFalse(any('/data/health.json' in url for url in requested))
        entry.tap()
        settings = self.page.get_by_role('dialog', name='设置')
        settings.get_by_role('button', name='订阅管理', exact=False).tap()
        dialog = self.subs_dialog()
        snapshot = json.loads((self.health_out / 'data/health.json').read_text())
        sources = [r for r in snapshot['sources'] if r.get('group') != '博主']
        accounts = sum(len(r.get('accounts') or [None]) for r in snapshot['sources'] if r.get('group') == '博主')
        self.assertEqual(dialog.locator('[data-sub-group=sources] .sub-row').count(), len(sources))
        self.assertEqual(dialog.locator('[data-sub-group=bloggers] .sub-row').count(), accounts)
        self.assertIn(f'{len(sources)} 个来源 · {accounts} 个博主', dialog.locator('#healthStamp').inner_text())
        self.assertEqual(dialog.locator('.health-stats, [data-health-filter]').count(), 0, '旧统计卡和健康筛选属性不再出现在订阅管理')
        pills = dialog.locator('[data-sub-filter]').evaluate_all(
            'els => els.map(e => [e.dataset.subFilter, Number(e.querySelector(".sub-filter-count").textContent), e.getAttribute("aria-pressed")])'
        )
        all_rows = dialog.locator('.sub-row').evaluate_all('rows => rows.map(r => r.dataset.status)')
        issue_total = sum(1 for s in all_rows if s not in ('ok', 'empty', 'disabled'))
        empty_total = sum(1 for s in all_rows if s == 'empty')
        ok_total = sum(1 for s in all_rows if s == 'ok')
        disabled_total = sum(1 for s in all_rows if s == 'disabled')
        expected_pills = [['all', len(sources) + accounts, 'true'], ['issue', issue_total, 'false']]
        if empty_total:
            expected_pills.append(['empty', empty_total, 'false'])
        expected_pills.append(['ok', ok_total, 'false'])
        if disabled_total:
            expected_pills.append(['disabled', disabled_total, 'false'])
        self.assertEqual(pills, expected_pills)
        self.assertEqual(issue_total + empty_total + ok_total + disabled_total, len(sources) + accounts)
        bad_sum = sum(int(t.split()[0]) for t in dialog.locator('.sub-bad').all_inner_texts())
        self.assertEqual(bad_sum, issue_total, '分组异常计数之和与异常·断更胶囊计数一致')
        dialog.get_by_role('button', name='返回').tap()
        settings.wait_for()
        settings.get_by_role('button', name='返回').tap()
        settings.wait_for(state='hidden')
        self.assertTrue(entry.is_visible())

    def test_health_entry_remains_available_when_summary_is_missing_or_all_healthy(self):
        for summary in (None, {'total': 8, 'issues': 0}, {'total': 8, 'issues': 8}):
            with self.subTest(summary=summary):
                def serve_meta(route):
                    meta = json.loads((self.health_out / 'data/meta.json').read_text())
                    meta['health_summary'] = summary
                    route.fulfill(json=meta)

                self.page.route('**/data/meta.json*', serve_meta)
                self.open()
                entry = self.page.get_by_role('link', name='设置', exact=True)
                self.assertTrue(entry.is_visible())
                self.assertEqual(entry.inner_text().strip(), '')
                self.page.unroute('**/data/meta.json*', serve_meta)

    def test_health_all_normal_shows_only_normal_sources(self):
        snapshot = json.loads((self.health_out / 'data/health.json').read_text())
        snapshot['sources'] = [row for row in snapshot['sources'] if row['status'] == 'ok' and not row.get('accounts')]
        self.page.route('**/data/health.json*', lambda route: route.fulfill(json=snapshot))
        self.page.route('**/data/meta.json*', lambda route: route.fulfill(json={**json.loads((self.health_out / 'data/meta.json').read_text()),
            'channels': [{**c, 'unavailable': []} for c in json.loads((self.health_out / 'data/meta.json').read_text())['channels']]}))
        self.open('#/subscriptions')
        dialog = self.subs_dialog()
        total = len(snapshot['sources'])
        self.assertEqual(dialog.locator('[data-sub-filter=all] .sub-filter-count').inner_text(), str(total))
        self.assertEqual(dialog.locator('[data-sub-filter=issue] .sub-filter-count').inner_text(), '0')
        self.assertEqual(dialog.locator('[data-sub-filter=ok] .sub-filter-count').inner_text(), str(total))
        self.assertEqual(dialog.locator('.sub-bad').count(), 0)
        self.assertEqual(dialog.locator('.sub-row[data-status=ok]').count(), total)
        self.assertIn('还没有订阅博主。', dialog.inner_text())
        dialog.locator('[data-sub-filter=issue]').click()
        empty_ok = dialog.locator('[data-sub-empty=no-issues]')
        empty_ok.wait_for()
        self.assertIn('当前没有异常或断更的订阅', empty_ok.inner_text())
        self.assertNotIn('没有匹配', empty_ok.inner_text())
        dialog.locator('[data-sub-reset]').click()
        self.assertEqual(dialog.locator('[data-sub-filter=all]').get_attribute('aria-pressed'), 'true')
        self.assertEqual(dialog.locator('.sub-row[data-status=ok]').count(), total)

    def test_health_stale_snapshot_uses_wall_clock_in_entry_and_dialog(self):
        payload = json.loads((self.health_out / 'data/health.json').read_text())
        payload['sources'] = [row for row in payload['sources'] if row['status'] == 'ok']
        self.page.route('**/data/health.json*', lambda route: route.fulfill(json=payload))
        self.page.clock.set_fixed_time(NOW + timedelta(hours=4))
        self.open()
        entry = self.page.get_by_role('link', name='设置', exact=True)
        self.assertEqual(entry.inner_text().strip(), '', '过期也不在首页提示')
        entry.tap()
        self.page.get_by_role('dialog', name='设置').get_by_role('button', name='订阅管理', exact=False).tap()
        dialog = self.subs_dialog()
        dialog.get_by_text('数据已过期', exact=False).first.wait_for()
        self.assertIn('这份状态不是最新的', dialog.inner_text())
        self.assertIn('5 小时前', dialog.inner_text())

    def test_health_damaged_snapshot_keeps_visible_rows(self):
        payload = json.loads((self.health_out / 'data/health.json').read_text())
        payload['sources'].append(None)
        weibo = next(row for row in payload['sources'] if row and row['id'] == 'weibo')
        weibo['accounts'].append(None)
        x = next(row for row in payload['sources'] if row and row['id'] == 'x')
        x['accounts'] = 'damaged'
        self.page.route('**/data/health.json*', lambda route: route.fulfill(json=payload))
        self.open('#/health')
        dialog = self.subs_dialog()
        dialog.get_by_text('部分数据缺损', exact=False).wait_for(timeout=3000)
        names = dialog.locator('[data-sub-group=bloggers] .sub-name').all_text_contents()
        self.assertEqual(sum(1 for r in weibo['accounts'] if r), sum(1 for row in dialog.locator('[data-sub-group=bloggers] .sub-row').all_inner_texts() if '微博' in row))
        self.assertIn('X', names, 'accounts 坏掉的平台按一整行显示')
        self.assertIn('BBC World', dialog.locator('[data-sub-group=sources] .sub-name').all_text_contents())

    def test_health_exact_time_is_visible_on_focus_and_tap(self):
        self.open('#/health')
        time = self.page.locator('.health-age:visible').first
        time.wait_for()
        time.focus()
        content = lambda: time.evaluate("e => getComputedStyle(e, '::after').content")
        self.assertIn('2026年11月13日 15:00', content())
        time.blur()
        self.assertEqual(content(), 'none')
        time.tap()
        self.assertIn('北京时间', content())

    def test_health_dialog_respects_standalone_app_height(self):
        self.open('#/health')
        dialog = self.page.locator('#healthView')
        dialog.wait_for()
        self.page.evaluate("""() => {
          document.documentElement.classList.add('app-fullscreen');
          document.documentElement.style.setProperty('--app-h', '900px');
        }""")
        self.assertEqual(dialog.evaluate('el => el.getBoundingClientRect().height'), 900)

    def test_health_open_dashboard_and_entry_age_past_three_hours(self):
        self.page.clock.install(time=NOW)
        snapshot = json.loads((self.health_out / 'data/health.json').read_text())
        snapshot['sources'] = [row for row in snapshot['sources'] if row['status'] == 'ok']
        self.page.route('**/data/health.json*', lambda route: route.fulfill(json=snapshot))
        self.open('#/subscriptions')
        self.subs_dialog()
        stamp = self.page.locator('#healthStamp')
        self.assertIn('检查于', stamp.inner_text())
        self.assertNotIn('已过期', stamp.inner_text())
        self.page.clock.fast_forward(3 * 3600 * 1000 + 61000)
        self.page.wait_for_function("document.querySelector('#healthStamp').textContent.includes('已过期')", timeout=2500)

    def test_health_invalid_timestamp_never_claims_everything_is_healthy(self):
        snapshot = json.loads((self.health_out / 'data/health.json').read_text())
        snapshot['generated_at'] = {'toString': None}
        snapshot['sources'] = [row for row in snapshot['sources'] if row['status'] == 'ok']
        self.page.route('**/data/health.json*', lambda route: route.fulfill(json=snapshot))
        self.open('#/subscriptions')
        dialog = self.subs_dialog()
        self.page.locator('#healthStamp').get_by_text('检查时间未知', exact=False).wait_for(timeout=2500)
        self.assertIn('这份状态不是最新的', dialog.inner_text())
        self.assertNotIn('全部正常', dialog.inner_text())

    def test_health_bad_built_at_does_not_break_boot_or_claim_healthy(self):
        # 坏对象会让 new Date() 抛错；缺时区的字符串不能当作新鲜。首页照常出内容，齿轮照常在
        for built_at in ({'toString': None}, '2026-11-15T10:00:00'):
            with self.subTest(built_at=built_at):
                meta = json.loads((self.health_out / 'data/meta.json').read_text())
                meta['built_at'] = built_at
                meta['health_summary'] = {'total': 1, 'issues': 0}
                self.page.route('**/data/meta.json*', (lambda body: lambda route: route.fulfill(json=body))(meta))
                self.open()
                self.assertTrue(self.page.locator('#channelRoot > .ch-sec').count())
                self.assertTrue(self.page.locator('#settingsEntry').is_visible())
                self.assertEqual(self.page.locator('#refreshed').count(), 0)

    def test_health_keeps_valid_rows_when_source_and_account_fields_are_damaged(self):
        snapshot = json.loads((self.health_out / 'data/health.json').read_text())
        platform = next(row for row in snapshot['sources'] if row.get('accounts'))
        platform['accounts'].append({'name': '损坏账号', 'status': 'ok', 'reason': {'toString': None}})
        snapshot['sources'].append({'name': '损坏来源', 'status': 'ok', 'group': 1, 'reason': {'toString': None}})
        self.page.route('**/data/health.json*', lambda route: route.fulfill(json=snapshot))
        self.open('#/health')
        dialog = self.subs_dialog()
        dialog.get_by_text('部分数据缺损。', exact=True).wait_for(timeout=2500)
        self.assertEqual(dialog.get_by_text('部分数据缺损。', exact=True).count(), 1)
        names = dialog.locator('.sub-name').all_text_contents()
        self.assertIn(platform['accounts'][0]['name'], names)
        self.assertNotIn('损坏来源', names)
        self.assertNotIn('损坏账号', names)

    def test_health_diagnostics_link_is_lazy_and_handles_fetch_failure(self):
        requested = []
        self.page.on('request', lambda request: requested.append(request.url))
        self.open()
        self.assertFalse(any('/data/health.json' in url for url in requested))
        self.page.route('**/data/health.json*', lambda route: route.fulfill(status=404))
        self.page.locator('#channelRoot').evaluate('el => el.scrollTop = 240')
        title = self.page.locator('#chName').bounding_box()
        cdp = self.context.new_cdp_session(self.page)
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [
            {'x': title['x'] + title['width'] / 2, 'y': title['y'] + title['height'] / 2}]})
        link = self.page.get_by_role('link', name='订阅管理')
        self.page.wait_for_timeout(2000)
        link.wait_for()
        cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
        self.assertEqual(self.page.locator('#chName').get_attribute('aria-expanded'), None, '标题不再开下拉')
        self.assertEqual(self.page.locator('#drop').count(), 0)
        link.click()
        self.page.get_by_text('订阅状态暂时加载不出来。').wait_for()
        self.assertEqual(urlsplit(self.page.url).fragment, '/subscriptions')
        self.assertEqual(self.page.locator('meta[name="robots"]').get_attribute('content'), 'noindex,nofollow')

    def test_health_sub_filters_red_team_full_contract(self):
        """PR-1 红队①-⑧：9 种状态统一口径、低频 ok 博主不误报、disabled 仅全部可见、AND 搜索与刷新保态、双空态、零存储/hash/请求、双宽双模热区≥44与零溢出。"""
        base_time = NOW - timedelta(hours=2)
        low_freq_time = NOW - timedelta(days=220)
        synthetic_health = {
            'schema': 'rebang.source-health/1',
            'generated_at': NOW.isoformat(),
            'sources': [
                {'id': 'src-ok', 'name': 'Alpha 正常源', 'group': '时事', 'status': 'ok', 'last_ok_at': base_time.isoformat()},
                {'id': 'guardian-world', 'name': 'Guardian 已停用', 'group': '时事', 'status': 'disabled', 'last_ok_at': base_time.isoformat()},
                {'id': 'src-login', 'name': 'Alpha 登录失效源', 'group': '时事', 'status': 'login_expired', 'reason': '需要重新认证', 'issue_since': (NOW - timedelta(hours=10)).isoformat(), 'last_ok_at': base_time.isoformat()},
                {'id': 'src-fail', 'name': 'Beta 失败源', 'group': '财经', 'status': 'failed', 'reason': 'http_503', 'issue_since': (NOW - timedelta(hours=8)).isoformat(), 'last_ok_at': base_time.isoformat()},
                {'id': 'src-stale', 'name': 'Alpha 断更源', 'group': '科技与 AI', 'status': 'stale', 'reason': '超过 48 小时未更新', 'issue_since': (NOW - timedelta(hours=50)).isoformat(), 'last_ok_at': (NOW - timedelta(hours=50)).isoformat()},
                {'id': 'src-empty', 'name': 'Gamma 无新稿源', 'group': '数码', 'status': 'empty', 'reason': '14 天无新稿', 'last_ok_at': (NOW - timedelta(days=15)).isoformat()},
                {'id': 'src-nc', 'name': 'Delta 未配置源', 'group': '工具与项目', 'status': 'not_configured', 'last_ok_at': None},
                {'id': 'src-unk', 'name': 'Epsilon 未知源', 'group': '时事', 'status': 'future_unknown_state', 'last_ok_at': base_time.isoformat()},
                {'id': 'blog', 'name': '博客', 'group': '博主', 'status': 'ok', 'accounts': [
                    {'id': 'blog-lowfreq', 'name': 'Alpha 低频好博主', 'group': '博客', 'status': 'ok', 'last_ok_at': low_freq_time.isoformat()},
                    {'id': 'blog-stale', 'name': 'Alpha 断更博主', 'group': '博客', 'status': 'stale', 'reason': '超过 48 小时未更新', 'issue_since': (NOW - timedelta(hours=60)).isoformat(), 'last_ok_at': (NOW - timedelta(hours=60)).isoformat()},
                    {'id': 'blog-disabled', 'name': 'Beta 停用博主', 'group': '博客', 'status': 'disabled', 'last_ok_at': base_time.isoformat()},
                ]},
            ],
        }
        meta_base = json.loads((self.health_out / 'data/meta.json').read_text(encoding='utf-8'))
        # 故意注入顶层 31 项口径的 health_summary.issues=31，验证前端绝不使用该口径
        meta_base['health_summary'] = {'total': 31, 'issues': 31}
        meta_base['channels'] = [{**c, 'unavailable': [{'id': 'src-unavail', 'name': 'Alpha 暂时取不到源'}] if i == 0 else []}
                                 for i, c in enumerate(meta_base['channels'])]

        net_requests = []
        self.page.on('request', lambda req: net_requests.append(req.url))
        self.page.route('**/data/health.json*', lambda route: route.fulfill(json=synthetic_health))
        self.page.route('**/data/meta.json*', lambda route: route.fulfill(json=meta_base))

        self.open('#/subscriptions')
        dialog = self.subs_dialog()
        self.assertEqual(dialog.locator('.health-stats, [data-health-filter]').count(), 0)
        group = dialog.locator('.sub-filters[role="group"]')
        self.assertTrue(group.get_attribute('aria-label'))
        # 胶囊置于 #subQuery 下方
        query_box = dialog.locator('#subQuery').bounding_box()
        filters_box = group.bounding_box()
        self.assertGreaterEqual(filters_box['y'], query_box['y'] + query_box['height'] - 1)

        # 12 条订阅：7 真实异常 + 1 无新稿（独立分流）+ 2 正常（含低频 220 天博主）+ 2 disabled（独立分流），全部计数严格等于各分组之和
        pills = dialog.locator('[data-sub-filter]').evaluate_all(
            'els => els.map(e => [e.tagName, e.type, e.dataset.subFilter, e.querySelector(".sub-filter-count").textContent, e.getAttribute("aria-pressed")])'
        )
        self.assertEqual(pills, [
            ['BUTTON', 'button', 'all', '12', 'true'],
            ['BUTTON', 'button', 'issue', '7', 'false'],
            ['BUTTON', 'button', 'empty', '1', 'false'],
            ['BUTTON', 'button', 'ok', '2', 'false'],
            ['BUTTON', 'button', 'disabled', '2', 'false'],
        ])
        bad_sum = sum(int(t.split()[0]) for t in dialog.locator('.sub-bad').all_inner_texts())
        self.assertEqual(bad_sum, 7, '组标题异常总数必须严格等于异常·断更胶囊计数 M=7')

        # 切换到异常·断更前记录网络、storage、hash 基线（排除启动期首屏图片尺寸测量 500ms 防抖异步写入的 rebang-v11-img-sizes）
        read_sub_storage = '() => Object.fromEntries(Object.entries(localStorage).filter(([k]) => k !== "rebang-v11-img-sizes"))'
        before_storage = self.page.evaluate(read_sub_storage)
        before_hash = self.page.evaluate('() => location.hash')
        req_count_before = len(net_requests)

        # 键盘焦点 + Enter 触发「异常·断更」
        issue_btn = dialog.locator('[data-sub-filter=issue]')
        issue_btn.focus()
        self.page.keyboard.press('Enter')
        self.assertEqual(issue_btn.get_attribute('aria-pressed'), 'true')
        self.assertEqual(dialog.locator('[data-sub-filter=all]').get_attribute('aria-pressed'), 'false')
        issue_names = dialog.locator('.sub-name').all_text_contents()
        self.assertEqual(len(issue_names), 7)
        for must_have in ('Alpha 登录失效源', 'Beta 失败源', 'Alpha 暂时取不到源', 'Alpha 断更源',
                          'Delta 未配置源', 'Epsilon 未知源', 'Alpha 断更博主'):
            self.assertIn(must_have, issue_names)
        for must_exclude in ('Alpha 正常源', 'Alpha 低频好博主', 'Gamma 无新稿源', 'Guardian 已停用', 'Beta 停用博主'):
            self.assertNotIn(must_exclude, issue_names)

        # 切换「无新稿」与「已停用」独立胶囊
        dialog.locator('[data-sub-filter=empty]').click()
        self.assertEqual(dialog.locator('.sub-name').all_text_contents(), ['Gamma 无新稿源'])
        dialog.locator('[data-sub-filter=disabled]').click()
        self.assertEqual(sorted(dialog.locator('.sub-name').all_text_contents()), ['Beta 停用博主', 'Guardian 已停用'])

        # 切换「正常」：低频 ok 博主在列，disabled 不在列
        dialog.locator('[data-sub-filter=ok]').click()
        self.assertEqual(sorted(dialog.locator('.sub-name').all_text_contents()), ['Alpha 低频好博主', 'Alpha 正常源'])

        # 异常·断更 + #subQuery AND 组合，且胶囊数字固定为 12 / 7 / 1 / 2 / 2 不跳变
        issue_btn.click()
        dialog.locator('#subQuery').fill('Alpha')
        and_names = dialog.locator('.sub-name').all_text_contents()
        self.assertEqual(sorted(and_names), ['Alpha 断更博主', 'Alpha 断更源', 'Alpha 暂时取不到源', 'Alpha 登录失效源'])
        self.assertEqual(dialog.locator('[data-sub-filter] .sub-filter-count').all_inner_texts(), ['12', '7', '1', '2', '2'])

        # 零 localStorage 写入、零 hash 变化、零额外网络请求
        self.assertEqual(self.page.evaluate(read_sub_storage), before_storage)
        self.assertEqual(self.page.evaluate('() => location.hash'), before_hash)
        self.assertEqual(len(net_requests), req_count_before)

        # 触发 doRefresh（点顶栏刷新钮）后，paintSubscriptions() 重绘必须保留当前胶囊态与 #subQuery
        with self.page.expect_request('**/data/meta.json*'):
            self.page.evaluate('() => document.querySelector("#btnRefresh").click()')
        self.page.wait_for_timeout(200)
        self.assertEqual(dialog.locator('[data-sub-filter=issue]').get_attribute('aria-pressed'), 'true', '刷新后胶囊态不丢')
        self.assertEqual(dialog.locator('#subQuery').input_value(), 'Alpha', '刷新后搜索词不丢')
        self.assertEqual(sorted(dialog.locator('.sub-name').all_text_contents()),
                         ['Alpha 断更博主', 'Alpha 断更源', 'Alpha 暂时取不到源', 'Alpha 登录失效源'])

        # 异常 + 无命中关键词 -> 显示「没有匹配的订阅」+ 一键清空筛选与搜索（热区 >=44x44）
        dialog.locator('#subQuery').fill('完全不存在的订阅名')
        empty_nomatch = dialog.locator('[data-sub-empty=no-match]')
        empty_nomatch.wait_for()
        self.assertIn('没有匹配的订阅', empty_nomatch.inner_text())
        self.assertNotIn('当前没有异常或断更的订阅', empty_nomatch.inner_text())
        reset_box = dialog.locator('[data-sub-reset]').bounding_box()
        self.assertGreaterEqual(reset_box['width'], 44)
        self.assertGreaterEqual(reset_box['height'], 44)
        dialog.locator('[data-sub-reset]').click()
        self.assertEqual(dialog.locator('[data-sub-filter=all]').get_attribute('aria-pressed'), 'true')
        self.assertEqual(dialog.locator('#subQuery').input_value(), '')
        self.assertEqual(dialog.locator('.sub-row').count(), 12)

        # 390x844 与 1440x900 × 深/浅双模：所有胶囊与重置钮热区 >=44x44 且零横向溢出
        for scheme in ('dark', 'light'):
            for width, height in ((390, 844), (1440, 900)):
                with self.subTest(scheme=scheme, width=width):
                    ctx = self.browser.new_context(viewport={'width': width, 'height': height}, color_scheme=scheme,
                                                   is_mobile=(width < 960), has_touch=(width < 960))
                    self.addCleanup(ctx.close)
                    p = ctx.new_page()
                    p.clock.set_fixed_time(NOW)
                    errs = []
                    p.on('pageerror', lambda e: errs.append(str(e)))
                    p.route('**/*', self.page_route)
                    p.route('**/data/health.json*', lambda route: route.fulfill(json=synthetic_health))
                    p.route('**/data/meta.json*', lambda route: route.fulfill(json=meta_base))
                    p.goto('https://rebang.test/index.html#/subscriptions')
                    p.wait_for_selector('#healthView[open] .sub-filters')
                    body = p.locator('#healthBody')
                    self.assertLessEqual(body.evaluate('e => e.scrollWidth'), body.evaluate('e => e.clientWidth'))
                    for sel in ('[data-sub-filter=all]', '[data-sub-filter=issue]', '[data-sub-filter=ok]'):
                        box = p.locator(sel).bounding_box()
                        self.assertGreaterEqual(box['width'], 44, f'{scheme} {width} {sel} width')
                        self.assertGreaterEqual(box['height'], 44, f'{scheme} {width} {sel} height')
                    p.locator('[data-sub-filter=issue]').click()
                    p.locator('#subQuery').fill('无命中词')
                    rbox = p.locator('[data-sub-reset]').bounding_box()
                    self.assertGreaterEqual(rbox['width'], 44)
                    self.assertGreaterEqual(rbox['height'], 44)
                    self.assertLessEqual(body.evaluate('e => e.scrollWidth'), body.evaluate('e => e.clientWidth'))
                    self.assertEqual(errs, [])


    def test_channel_title_switcher_and_navigation(self):
        self.open()
        # 2026-12-10：标题不再开下拉（频道列表、翻法开关、刷新时间都去掉）；胶囊写频道总条数
        self.assertEqual(self.page.get_by_role('heading', name='时事', exact=True).count(), 1)
        self.assertEqual(self.page.locator('#chName').inner_text(), '时事')
        self.assertEqual(self.page.locator('#chBar .ch-pill.on span').first.inner_text(), '时事')
        self.assertEqual(self.page.locator('#chBar .ch-pill.on .ch-n').inner_text(), '71')
        self.assertEqual(self.page.locator('.ch-sec[data-ch=current] .desc').text_content(), '国内外正在发生的事 · 71 条')
        self.assertEqual(self.page.locator('#when, .logo, .brand img').count(), 0)
        self.page.locator('#chName').click()
        self.assertEqual(self.page.locator('#drop, #dropList, #refreshed').count(), 0)
        self.page.locator('#chBar [data-ch-pill=finance]').tap()
        self.assertEqual(self.page.locator('#chName').inner_text(), '财经')
        self.assertEqual(self.page.locator('#chBar .ch-pill.on span').first.inner_text(), '财经')
        self.assertEqual(self.page.locator('#chBar [data-ch-pill=world]').count(), 0, '环球频道已并入时事')
        self.assertEqual(self.page.locator('.see-more, [data-see], #moreView').count(), 0, '「查看更多」入口和整页都去掉了')
        self.assertEqual([t.strip() for t in self.page.locator('.tabbar button').all_inner_texts()], ['频道', '博主', '简报', '热搜', '收藏'])
        self.assertEqual(self.page.locator('#view-history').count(), 0, '历史页已改为热搜页')
        for mount in ('#view-hot', '#view-favorites', '#search-panel'):
            self.assertEqual(self.page.locator(mount).count(), 1)

    def test_channel_title_shrinks_on_scroll_and_remains_interactive(self):
        # v2 工作台顶栏固定高度，不随滚动抖动，滚动后标题与频道条仍可交互
        self.open()
        root = self.page.locator('#channelRoot')
        before_h = self.page.locator('.top').evaluate('e => e.getBoundingClientRect().height')
        root.evaluate('el => el.scrollTop = 240')
        after_h = self.page.locator('.top').evaluate('e => e.getBoundingClientRect().height')
        self.assertEqual(after_h, before_h)
        self.assertLessEqual(after_h, 130)
        self.assertEqual(self.page.locator('#chName').inner_text(), '时事')
        self.assertTrue(self.page.locator('#chBar').is_visible(), '滚动后胶囊条仍吸顶可点')
        root.evaluate('el => el.scrollTop = 0')

    def test_swipe_changes_channel_but_banner_swipe_does_not(self):
        self.open()
        self.swipe(330, 700, 40, 690)
        self.assertEqual(self.channel_index(), 1)
        self.assertEqual(self.section_top('finance'), 0, '左滑跳到下一个频道的开头')
        self.swipe(40, 700, 340, 705)
        self.assertEqual(self.channel_index(), 0)
        self.assertEqual(self.section_top('current'), 0)
        # v2 无重卡流将原 banner 条目并入频道列表顶部，移除 200px 大图横滑容器
        self.assertEqual(self.page.locator('.ch-sec[data-ch=current] .banner-rail').count(), 0)
        self.assertGreaterEqual(self.page.locator('.ch-sec[data-ch=current] .feed-row').count(), 35)

    def test_hotsearch_view_tabs_and_failure_state(self):
        # 2026-11-15 21:26：热搜从时事频道移到底栏「热搜」页，频道里不再有热搜块
        self.open()
        self.assertEqual(self.page.locator('#channelRoot .hot').count(), 0)
        self.page.locator('.tabbar [data-view=hot]').click()
        hot = self.page.locator('#view-hot .hot')
        hot.wait_for()
        self.assertEqual(hot.locator('[role=tab] b').all_inner_texts(), ['百度', '知乎', 'B站'])
        self.assertEqual(hot.locator('.hot-list li').count(), 12, '热搜页直接列全部')
        self.assertEqual(self.page.locator('#hotHost [data-end=hot]').inner_text(), '没有更多了')  # DESIGN 第 6 节列表到底
        self.assertEqual(self.page.locator('#hotDates .chip').all_inner_texts(), ['今天'])
        hot.locator('[data-hot=zhihu]').click()
        self.assertIn('暂时取不到', self.page.locator('#view-hot .hot-empty').inner_text())

    def test_a2_cover_click_opens_article_and_summary_visible(self):
        self.open()
        row = self.page.locator('.ch-sec[data-ch=current] .feed-row:not(.noimg):not(.is-lead):not(.is-grid-card)').first
        row.wait_for()
        # v3 瑞士锐报：常规行右侧 72×72 直角小方图与正文并排，有图行照样显示摘要
        box = row.locator('.thumb').bounding_box()
        h3_box = row.locator('h3').bounding_box()
        self.assertGreater(box['x'], h3_box['x'], 'v3 常规列表配图统一在右侧 72×72 小方图')
        self.assertAlmostEqual(box['width'], 72, delta=2)
        self.assertAlmostEqual(box['height'], 72, delta=2)
        sum_el = row.locator('.sum')
        self.assertEqual(sum_el.count(), 1, '有图的行照样渲染摘要')
        self.assertTrue(sum_el.is_visible())
        row.locator('h3').click()
        self.page.locator('#articleBody').wait_for()
        self.page.locator('#btnBack').click()
        noimg_sum = self.page.locator('.ch-sec[data-ch=current] .feed-row.noimg .sum').first
        self.assertTrue(noimg_sum.is_visible(), '无图卡片继续显示摘要')

    def test_list_word_count_matches_pending_article_at_narrow_width(self):
        def with_pending_article(route):
            path = self.out / 'data/channel/current/page-1.json'
            data = json.loads(path.read_text(encoding='utf-8'))
            # Exercise a legacy cached page; this rendition is no longer emitted by the builder.
            data['items'][0].pop('chinese_release', None)
            data['items'][0].update(
                source_id='bbc-world', kind='news', lang='en', title='English headline',
                summary='English preview', body='Original article. ' * 30, blocks=[],
                image={'url': 'https://img.test/rss.png', 'width': 64, 'height': 64},
                translated=True, translation={
                    'title': '中文标题', 'summary': '中文摘要。', 'summary_source': 'English preview',
                },
            )
            route.fulfill(json=data)

        self.page.set_viewport_size({'width': 320, 'height': 844})
        self.page.route('**/data/channel/current/page-1.json*', with_pending_article)
        self.open()
        row = self.page.locator('.ch-sec[data-ch=current] .feed-row[data-id="cna-world:5"]')
        count = row.locator('.word-count')
        self.assertEqual(count.inner_text(), '约 9 字 · 原文约 495 字，译文未好')
        self.assertTrue(count.evaluate('el => el.scrollWidth <= el.clientWidth + 1'))
        row.locator('h3').click()
        self.assertEqual(self.page.locator('#articleBody .art-title').inner_text(), '中文标题')
        self.assertEqual(self.page.locator('#articleBody .art-text').inner_text(), '中文摘要。')

    def inject_rows(self, items, width=390):
        self.page.set_viewport_size({'width': width, 'height': 844})
        self.page.evaluate("""items => { const list = document.querySelector('.ch-sec[data-ch=current] .feed-list');
          list.insertAdjacentHTML('afterbegin', '<div class="chunk" id="a2probe">' + items.map(RebangLib.feedRowHTML).join('') + '</div>'); }""", items)
        self.page.wait_for_timeout(100)

    def test_a2_layout_meta_right_no_clip_no_upscale_no_overflow(self):
        self.open()
        base = {'kind': 'news', 'channel': 'current', 'source_id': 'cna-world', 'source_name': 'CNA International', 'url': 'https://example.test/x/1',
                'published_at': '2026-11-15T11:00:00Z', 'lang': 'zh', 'translated': False}
        self.inject_rows([
            dict(base, id='a2:cover', title='通报', summary='短。', image={'url': 'https://img.test/c.png', 'width': 800, 'height': 450}),
            dict(base, id='a2:small', title='很长的一个标题用来占位很长的一个标题', summary='短。', image={'url': 'https://img.test/s.png', 'width': 32, 'height': 32}),
            dict(base, id='a2:long', title='长串', summary='校验码 ' + 'a' * 64, image=None),
        ], width=320)
        cover = self.page.locator('#a2probe .feed-row[data-id="a2:cover"]')
        main_box = cover.locator('.f-main').bounding_box()
        when = cover.locator('.f-meta .when').bounding_box()
        self.assertGreater(when['x'] + when['width'], main_box['x'] + main_box['width'] - 12, '短文行的时间靠主内容区右侧')
        small = self.page.locator('#a2probe .feed-row[data-id="a2:small"]')
        small.evaluate("e => e.classList.add('read')")
        meta = small.locator('.f-meta')
        clipped = meta.evaluate("""m => { const r = m.getBoundingClientRect(); const w = m.querySelector('.when').getBoundingClientRect();
          return m.scrollWidth > m.clientWidth + 1 || w.right > r.right + 1; }""")
        self.assertFalse(clipped, '320px 屏上小图行的时间和「已读」不被裁掉')
        self.assertEqual(small.locator('.thumb img').evaluate('i => getComputedStyle(i).objectFit'), 'scale-down', '已知偏小的图不放大')
        self.inject_rows([dict(base, id='a2:smallvid', title='小视频', summary='短。', image={'url': 'https://img.test/v.png', 'width': 64, 'height': 64}, tg={'media': [{'type': 'video'}]})], width=320)
        self.assertEqual(self.page.locator('#a2probe .feed-row[data-id="a2:smallvid"] .thumb img').first.evaluate('i => getComputedStyle(i).objectFit'), 'scale-down', '偏小的视频封面也不放大')
        long_row = self.page.locator('#a2probe .feed-row[data-id="a2:long"]')
        sum_box = long_row.locator('.sum').bounding_box()
        self.assertLessEqual(sum_box['x'] + sum_box['width'], long_row.bounding_box()['x'] + long_row.bounding_box()['width'] + 1)
        self.assertLessEqual(long_row.locator('.sum').evaluate('e => e.scrollWidth - e.clientWidth'), 1, '连续长串换行，不溢出')
        self.assertEqual(cover.locator('.f-meta .src-mark').inner_text(), 'C', '来源首字微标')
        bar = self.page.locator('.tabbar').bounding_box()
        self.assertTrue(bar['x'] >= 0 and bar['x'] + bar['width'] <= 320, '底栏悬浮胶囊居中落在视口内')
        self.assertGreaterEqual(self.page.locator('#channelRoot').evaluate('e => parseFloat(getComputedStyle(e).paddingBottom)'), 60, '滚动区底部留出悬浮底栏安全余量')

    def test_unsized_images_use_measured_pixels_and_never_shift_visible_cards(self):
        """数据不带宽高：按量到的真实像素选大图 / 右侧小图；加载慢的图到了以后，视口里的卡片不动。"""
        def svg(w, h):
            return f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}"><rect width="100%" height="100%" fill="teal"/></svg>'
        sizes = {'big': (830, 468), 'low': (240, 135), 'avatar': (60, 60), 'slow': (1200, 675)}
        kinds = ['big', 'low', 'avatar', 'slow'] + ['big', 'low'] * 13

        for width, height in ((1280, 900), (390, 844)):
            with self.subTest(width=width):
                held = []

                def patch(route):
                    url = urlsplit(route.request.url)
                    if url.netloc == 'size.test':
                        kind = url.path.strip('/').split('-')[0]
                        if kind == 'slow' and not held_open['go']:
                            held.append(route)
                            return None
                        return route.fulfill(status=200, body=svg(*sizes[kind]), content_type='image/svg+xml')
                    if url.netloc == 'rebang.test' and url.path.endswith('/channel/current/page-1.json'):
                        data = json.loads((self.out / unquote(url.path).lstrip('/')).read_text(encoding='utf-8'))
                        for n, item in enumerate(data['items']):
                            item.pop('tg', None)
                            item['image'] = {'url': f'https://size.test/{kinds[n % len(kinds)]}-{n}'}
                        return route.fulfill(status=200, body=json.dumps(data), content_type='application/json')
                    return self.page_route(route)

                held_open = {'go': False}
                ctx = self.browser.new_context(viewport={'width': width, 'height': height})
                self.addCleanup(ctx.close)
                page = ctx.new_page()
                page.on('pageerror', lambda e: self.errors.append(str(e)))
                page.route('**/*', patch)
                page.goto('https://rebang.test/index.html')
                page.wait_for_selector('#app:not([aria-busy])')
                page.evaluate("document.querySelectorAll('.banner-wrap').forEach(e => e.remove())")
                page.wait_for_timeout(400)
                rows = page.locator('.ch-sec[data-ch=current] .feed-row')
                # v3 瑞士锐报：常规行右侧 72×72 定高直角方图，慢图加载不造成视口卡片跳动
                p1_row0 = page.locator('.ch-sec[data-ch=current] .feed-row[data-id="cna-world:5"]')
                p1_row2 = page.locator('.ch-sec[data-ch=current] .feed-row[data-id="cna-world:7"]')
                self.assertNotIn('cover', p1_row0.get_attribute('class').split(), 'v3 常规行不渲染 200px 大横图卡片')
                tbox = p1_row0.locator('.thumb').bounding_box()
                self.assertAlmostEqual(tbox['width'], 72, delta=2)
                self.assertAlmostEqual(tbox['height'], 72, delta=2)
                p1_row2.scroll_into_view_if_needed()
                p1_row2.locator('.thumb.tiny').wait_for(timeout=3000)
                self.assertIn('tiny', p1_row2.locator('.thumb').get_attribute('class').split())
                rows.nth(8).evaluate("e => e.scrollIntoView({block: 'center'})")
                page.wait_for_timeout(200)
                tops = "[...document.querySelectorAll('.ch-sec[data-ch=current] .feed-row')].slice(5, 10).map(e => Math.round(e.getBoundingClientRect().top))"
                before = page.evaluate(tops)
                held_open['go'] = True
                self.assertTrue(held)
                for route in held:
                    route.fulfill(status=200, body=svg(*sizes['slow']), content_type='image/svg+xml')
                page.wait_for_timeout(400)
                self.assertEqual(page.evaluate(tops), before, '图到了以后视口里的卡片不跳')
                upscaled = page.evaluate("""[...document.querySelectorAll('.ch-sec[data-ch=current] .feed-row .thumb img')].filter(i => i.naturalWidth
                  && getComputedStyle(i).objectFit !== 'scale-down' && i.clientWidth > i.naturalWidth).length""")
                self.assertEqual(upscaled, 0, '没有图片被拉大')

    def test_a2_rss_cover_with_text_blocks_still_zoomable_in_article(self):
        """列表点大图进详情；正文 blocks 里没有图时，详情要补上封面，否则就再也放大不了。"""
        def patch(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'rebang.test' and url.path.endswith('/channel/current/page-1.json'):
                data = json.loads((self.out / unquote(url.path).lstrip('/')).read_text(encoding='utf-8'))
                first = data['items'][0]
                first.pop('tg', None); first.pop('quote', None)
                first['image'] = {'url': 'https://img.test/rss.png', 'width': 800, 'height': 400}
                first['blocks'] = [{'type': 'p', 'text': '只有文字的正文。'}]
                return route.fulfill(status=200, body=json.dumps(data), content_type='application/json')
            return self.page_route(route)
        self.page.unroute('**/*')
        self.page.route('**/*', patch)
        self.open()
        row = self.page.locator('.ch-sec[data-ch=current] .feed-row:has(img[src="https://img.test/rss.png"])').first
        row.locator('h3').click()
        self.page.locator('#articleBody .art-blocks').wait_for()
        self.assertEqual(self.page.locator('#articleBody img.cover[data-zoom="https://img.test/rss.png"]').count(), 1, '详情里有封面可放大')

    def test_a2_article_cover_kept_unless_same_image_in_blocks(self):
        """正文图没存下来、或正文里是别的图：详情照样放列表大图；正文里已有同一张图才不重复。"""
        cases = [([{'type': 'img', 'missing': True}, {'type': 'p', 'text': '文字'}], 1),
                 ([{'type': 'img', 'src': 'https://img.test/other.png'}, {'type': 'p', 'text': '文字'}], 1),
                 ([{'type': 'img', 'src': 'https://img.test/rss.png'}, {'type': 'p', 'text': '文字'}], 0)]
        for blocks, want in cases:
            with self.subTest(blocks=blocks[0]):
                def make(blocks):
                  def patch(route):
                    url = urlsplit(route.request.url)
                    if url.netloc == 'rebang.test' and url.path.endswith('/channel/current/page-1.json'):
                        data = json.loads((self.out / unquote(url.path).lstrip('/')).read_text(encoding='utf-8'))
                        first = data['items'][0]
                        first.pop('tg', None); first.pop('quote', None)
                        first['image'] = {'url': 'https://img.test/rss.png', 'width': 800, 'height': 400}
                        first['blocks'] = blocks
                        return route.fulfill(status=200, body=json.dumps(data), content_type='application/json')
                    return self.page_route(route)
                  return patch
                self.page.unroute('**/*')
                self.page.route('**/*', make(blocks))
                self.open()
                self.page.locator('.ch-sec[data-ch=current] .feed-row:has(img[src="https://img.test/rss.png"])').first.locator('h3').click()
                self.page.locator('#articleBody .art-blocks').wait_for()
                self.assertEqual(self.page.locator('#articleBody img.cover').count(), want)
                self.page.goto('about:blank')

    def test_feed_cards_and_infinite_load_to_end(self):
        self.open()
        page = self.page.locator('.ch-sec[data-ch=current]')
        # v4 L1 单源上限 ≤6/30：page-1 为 6 条 cna-world + 1 条 bbc-world = 7 条（+5 条 banner），视口内触发续载 page-2（30 条）= 42 条
        self.assertEqual(page.locator('.feed-row').count(), 42)
        # 5 条 banner 并入列表顶部 + page-1/page-2 中有图项
        self.assertGreaterEqual(page.locator('.feed-row:not(.noimg)').count(), 8, '所有有图条目均显示右侧小方图')
        self.assertEqual(page.locator('.feed-row[data-id="cna-world:8"]:not(.noimg)').count(), 1)
        self.assertIn('这条没有正文摘要', page.locator('.feed-row[data-id="cna-world:9"]').inner_text(), '无图且无摘要才显示占位句')
        self.assertTrue(self.page.locator('.ch-sec[data-ch=finance]').evaluate('e => e.hidden'), '时事没加载完之前，下一个频道不露出来')
        self.assertTrue(self.scroll_to_end('#channelRoot'))
        self.assertEqual(page.locator('.feed-row').count(), 71)
        self.assertEqual(page.locator('.feed-foot').inner_text().strip(), '下一个：财经', '一个频道刷完接下一个，中间一条细分隔')
        names = self.page.locator('#channelRoot > .ch-sec').evaluate_all('es => es.map(e => [e.dataset.ch, e.hidden, e.querySelector(".feed-foot").innerText.trim()])')
        self.assertEqual([n[0] for n in names], ['current', 'finance', 'tech-ai', 'digital', 'tools'])
        self.assertTrue(all(not n[1] for n in names), names)
        self.assertEqual([n[2] for n in names][1:], ['下一个：科技与 AI', '下一个：数码', '下一个：工具与项目', '没有更多了'])
        self.assertEqual(self.channel_index(), 4, '到底时吸顶标题是最后一个频道')
        self.assertEqual(self.page.locator('#channelRoot [data-end=all]').count(), 1)

    def test_header_follows_scrolled_channel(self):
        self.open()
        self.scroll_to_end('#channelRoot')
        for slug, name in (('tech-ai', '科技与 AI'), ('finance', '财经'), ('current', '时事')):
            self.page.evaluate(f"""(() => {{ const r = document.querySelector('#channelRoot'), s = r.querySelector('.ch-sec[data-ch="{slug}"]');
              r.scrollTop += s.getBoundingClientRect().top - r.getBoundingClientRect().top + 40; }})()""")
            self.page.wait_for_timeout(150)
            self.assertEqual(self.page.locator('#channelRoot').get_attribute('data-cur'), slug)
            self.assertEqual(self.page.locator('#chName').inner_text(), name, 'v16：顶栏频道名跟着当前这一段变')

    def test_article_full_page_and_back_restores_channel_and_scroll(self):
        self.open()
        self.scroll_to_end('#channelRoot')   # 并入时事的 bbc-world:1 排在时事最后（页 3）
        self.page.locator('.ch-sec[data-ch=current] .feed-row[data-id="bbc-world:1"]').click()
        self.assertIn('机器翻译', self.page.locator('#articleBody').inner_text())
        self.assertIn('合成中文正文', self.page.locator('#articleBody').inner_text())
        self.assertNotIn('正文待译', self.page.locator('#articleBody').inner_text())
        self.page.locator('#btnBack').click()
        self.page.wait_for_timeout(300)
        self.assertEqual(self.channel_index(), 0, '返回后回到刚才的时事位置')
        current = self.page.locator('#channelRoot')
        current.evaluate('e => e.scrollTop = 900')
        self.page.wait_for_timeout(300)
        row = self.page.locator('.ch-sec[data-ch=current] .feed-row').nth(12)
        row.evaluate('e => e.scrollIntoView({block: "center"})')   # v16 底栏悬浮在内容上，别让点击点落在底栏下面
        self.page.wait_for_timeout(200)
        before = current.evaluate('e => e.scrollTop')
        self.assertGreater(before, 500)
        row_id = row.get_attribute('data-id')
        row.click()
        self.assertTrue(self.page.locator('#articleView').is_visible())
        self.assertEqual(self.page.evaluate('location.hash'), '#/item/' + row_id.replace(':', '%3A'))
        self.page.go_back()  # 系统返回 / 手势返回
        self.page.wait_for_timeout(300)
        self.assertFalse(self.page.locator('#articleView').is_visible())
        self.assertEqual((self.channel_index(), current.evaluate('e => e.scrollTop')), (0, before))

    def test_finance_table_touch_scroll_keeps_article_navigation(self):
        extra_headers = '<th>一月</th><th>二月</th><th>三月</th>'
        extra_cells = '<td>10 元</td><td>20 元</td><td>30 元</td>'
        wide_html = TABLE.replace('<th>备注</th>', '<th>备注</th>' + extra_headers)
        for cell in ('<td></td>', '<td>待结算</td>'):
            wide_html = wide_html.replace(cell + '</tr>', cell + extra_cells + '</tr>')
        wide = article(wide_html)
        narrow = article(url=wide['url'] + '-narrow')
        narrow.update(id='chattymoney:2', title='窄表合成报道',
                      published_at=(NOW - timedelta(minutes=5)).isoformat())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inbox = root / 'in'
            inbox.mkdir()
            (inbox / 'ingest.json').write_text(json.dumps(envelope([wide, narrow])), encoding='utf-8')
            self.out = root / 'site'
            with mock.patch.object(site, '_run_archive'):
                site.build(self.out, inbox, now=NOW, hot_archive_dir=None, brief_archive_dir=None)
            self.open()
            self.page.locator('.feed-row[data-id="chattymoney:1"]').click()
            box = self.page.locator('.b-table-scroll')
            body = self.page.locator('#articleBody')
            table_hash = '#/item/chattymoney%3A1'
            narrow_hash = '#/item/chattymoney%3A2'

            def table_y():
                box.evaluate('e => e.scrollIntoView({block: "center"})')
                bounds = box.bounding_box()
                return bounds['y'] + bounds['height'] / 2

            y = table_y()
            self.assertGreater(box.evaluate('e => e.scrollWidth - e.clientWidth'), 0)
            self.swipe(330, y, 55, y)
            self.assertEqual(self.page.evaluate('location.hash'), table_hash)
            self.assertGreater(box.evaluate('e => e.scrollLeft'), 0)
            if not box.evaluate('e => e.scrollLeft + e.clientWidth >= e.scrollWidth - 1'):
                self.swipe(330, y, 55, y)
            self.assertTrue(box.evaluate('''e => [...e.querySelectorAll('tbody tr')].every(row =>
                row.lastElementChild.getBoundingClientRect().right <= e.getBoundingClientRect().right + 1)'''))
            self.assertEqual(self.page.evaluate('document.documentElement.scrollWidth'), 390)

            at_right = box.evaluate('e => e.scrollLeft')
            self.swipe(55, y, 330, y)
            self.assertLess(box.evaluate('e => e.scrollLeft'), at_right)
            self.assertEqual(self.page.evaluate('location.hash'), table_hash)

            before = body.evaluate('e => e.scrollTop')
            self.swipe(190, y, 190, y + 145)
            self.assertLess(body.evaluate('e => e.scrollTop'), before)
            self.assertEqual(self.page.evaluate('location.hash'), table_hash)

            body.evaluate('e => e.scrollTop = 0')
            self.swipe(330, 270, 55, 270)
            self.page.wait_for_function('hash => location.hash === hash', arg=narrow_hash)
            self.assertEqual(box.evaluate('e => e.scrollWidth - e.clientWidth'), 0)
            y = table_y()
            self.swipe(55, y, 330, y)
            self.page.wait_for_function('hash => location.hash === hash', arg=table_hash)

            y = table_y()
            self.swipe(20, y, 200, y)
            self.page.locator('#articleView').wait_for(state='hidden')

    def test_desktop_article_dismissal_returns_to_the_same_list_position(self):
        desktop = self.browser.new_context(viewport={'width': 1440, 'height': 900})
        self.addCleanup(desktop.close)
        page = desktop.new_page()
        page.route('**/*', self.page_route)
        page.on('pageerror', lambda e: self.errors.append(str(e)))
        page.set_default_timeout(3000)
        root = page.locator('#channelRoot')
        row = root.locator('.ch-sec[data-ch=current] .feed-row').nth(12)
        article = page.locator('#articleView')
        for method in ('button', 'escape', 'left-nav-switch'):
            with self.subTest(method=method):
                page.goto('https://rebang.test/index.html')
                page.wait_for_selector('#app:not([aria-busy])')
                list_url = page.url
                row.evaluate('e => e.scrollIntoView({block: "center"})')
                before = root.evaluate('e => e.scrollTop')
                self.assertGreater(before, 0)
                row.click()
                article.wait_for(state='visible')
                page.wait_for_url('**#/item/*', timeout=3000)
                # v2 桌面三栏原地阅读：打开文章时中栏滚动位不丢失
                self.assertEqual(root.evaluate('e => e.scrollTop'), before)
                if method == 'button':
                    close = article.get_by_role('button', name='关闭详情')
                    self.assertTrue(close.is_visible(), '桌面详情缺少可见的关闭按钮')
                    self.assertGreater(close.bounding_box()['x'], article.get_by_role('button', name='更多').bounding_box()['x'])
                    close.click()
                    page.wait_for_url(list_url)
                    article.wait_for(state='hidden')
                    page.wait_for_function('y => document.querySelector("#channelRoot").scrollTop === y', arg=before)
                elif method == 'escape':
                    page.keyboard.press('Escape')
                    page.wait_for_url(list_url)
                    article.wait_for(state='hidden')
                    page.wait_for_function('y => document.querySelector("#channelRoot").scrollTop === y', arg=before)
                else:
                    # 桌面三栏：左栏导航位于右栏书页外侧，直接点击可平滑切视图
                    hot = page.locator('[data-desk-view="hot"]').bounding_box()
                    bounds = article.bounding_box()
                    self.assertLess(hot['x'] + hot['width'], bounds['x'],
                                    f'桌面左栏应位于右栏阅读器左侧: hot={hot}, bounds={bounds}')
                    page.locator('[data-desk-view="hot"]').click()
                    self.assertEqual(page.locator('#app').get_attribute('data-tab'), 'hot')
                    article.wait_for(state='hidden')

    def test_narrow_mobile_article_header_keeps_all_three_controls_usable(self):
        self.page.set_viewport_size({'width': 320, 'height': 640})
        self.open('#/item/cna-world%3A69')
        article = self.page.locator('#articleView.on')
        bar = article.locator('#artBar')
        # 手机竖屏已有 ← 返回键时隐藏右侧冗余 ✕ 关闭键（Wave 1），其余控件热区 >=44px 且零溢出
        self.assertFalse(bar.locator('#btnArtClose').is_visible(), '手机端顶栏隐藏冗余关闭 X')
        right = 0
        for name in ('返回', '更多'):
            button = bar.get_by_role('button', name=name)
            self.assertTrue(button.is_visible(), name)
            bounds = button.bounding_box()
            self.assertGreaterEqual(bounds['x'], right)
            self.assertGreaterEqual(bounds['width'], 36)  # DESIGN 第 5 节：顶栏按钮 36×36，热区补到 44
            self.assertGreaterEqual(button.evaluate("e => parseFloat(getComputedStyle(e, '::after').width)"), 44)
            right = bounds['x'] + bounds['width']
            self.assertLessEqual(right, 320)
        bar.get_by_role('button', name='返回').tap()
        self.page.wait_for_url('https://rebang.test/index.html')
        article.wait_for(state='hidden')

    def test_deep_link_opens_item_on_a_later_page(self):
        self.open('#/item/cna-world%3A69')
        self.page.wait_for_selector('#articleView.on')
        self.assertIn('current 合成标题 69', self.page.locator('#articleBody').inner_text())
        self.page.go_back()
        self.page.wait_for_timeout(300)
        self.assertFalse(self.page.locator('#articleView').is_visible())
        self.assertEqual(self.page.locator('#channelRoot > .ch-sec').count(), 5)

    def test_old_more_links_jump_into_the_feed(self):
        self.open('#/more/ch%3Afinance')
        self.page.wait_for_timeout(300)
        self.assertEqual(self.page.locator('#channelRoot').get_attribute('data-cur'), 'finance')
        self.assertEqual(self.section_top('finance'), 0)
        self.open('#/more/ch%3Aworld')   # 2026-11-28 环球并入时事：旧「环球」链接落到时事
        self.page.wait_for_timeout(300)
        self.assertEqual(self.page.locator('#channelRoot').get_attribute('data-cur'), 'current')
        self.open('#/more/bl%3Ax%3Aall')
        self.page.wait_for_selector('#view-blogger.on #bloggerList .tweet')
        self.assertEqual(self.page.locator('#bloggerList').get_attribute('data-plat'), 'x')

    def test_deep_link_in_already_open_tab(self):
        self.open()
        self.page.locator('#channelRoot').evaluate('e => e.scrollTop = 400')
        self.page.evaluate("location.hash = '#/item/cna-world%3A69'")
        self.page.wait_for_selector('#articleView.on')
        self.assertIn('current 合成标题 69', self.page.locator('#articleBody').inner_text())
        self.page.locator('#btnBack').click()
        self.page.wait_for_timeout(400)
        self.assertFalse(self.page.locator('#articleView').is_visible())
        self.assertEqual(self.page.locator('#channelRoot').evaluate('e => e.scrollTop'), 400)

    def test_cards_have_no_swipe_actions_only_long_press_menu(self):
        """2026-11-16 22:47 阿欢：去掉左滑收藏 / 右滑分享；收藏、分享一律长按弹菜单（频道/博主/收藏/热搜一致）"""
        self.open()
        row = self.page.locator('.ch-sec[data-ch=current] .feed-row').nth(1)
        row.scroll_into_view_if_needed()
        box = row.bounding_box()
        y = box['y'] + box['height'] / 2
        # 2026-12-10 起只有「左右滑换频道」一种翻法：卡片上横滑换频道，不收藏也不分享
        self.swipe(box['x'] + box['width'] - 10, y, box['x'] + 10, y)    # 左滑 → 下一个频道
        self.swipe(box['x'] + 10, y, box['x'] + box['width'] - 10, y)    # 右滑 → 回到时事
        self.assertEqual(self.channel_index(), 0)
        row.scroll_into_view_if_needed()
        self.assertEqual(self.page.evaluate("localStorage.getItem('rebang.favorites.v1')"), None, '横滑不再收藏')
        self.assertEqual(self.page.locator('.swiping, [data-swipe]').count(), 0)
        self.assertFalse(self.page.locator('#cardMenu').evaluate('e => e.classList.contains("on")'))
        # 频道：长按 → 菜单 → 收藏
        self.long_press(row)
        self.assertTrue(self.page.locator('#cardMenu.on').is_visible())
        self.assertEqual(self.page.locator('#cardMenu [data-menu]').all_inner_texts()[:3], ['收藏', '分享', '复制链接'])
        self.page.locator('#cardMenu [data-menu=fav]').click()
        self.assertEqual(len(self.page.evaluate("RebangFavorites.load()")), 1)
        # 博主
        self.page.locator('.tabbar [data-view=blogger]').click()
        tweet = self.page.locator('#bloggerList .tweet').first
        tweet.wait_for()
        self.long_press(tweet.locator('.b-text'))
        self.assertTrue(self.page.locator('#cardMenu.on').is_visible())
        self.page.locator('#cardMenu [data-menu=cancel]').click()
        # 热搜：长按一行也是同一个菜单，收藏进本机
        self.page.locator('.tabbar [data-view=hot]').click()
        li = self.page.locator('#view-hot .hot-list li').first
        li.wait_for()
        self.assertEqual(self.page.locator('#app').evaluate('e => e.scrollTop'), 0, '整个外壳不会被挪位（面板藏在屏外不撑出滚动）')
        self.long_press(li)
        self.assertTrue(self.page.locator('#cardMenu.on').is_visible())
        self.page.locator('#cardMenu [data-menu=fav]').click()
        self.assertEqual(len(self.page.evaluate("RebangFavorites.load()")), 2)
        self.assertTrue(self.page.locator('#view-hot').evaluate('e => e.classList.contains("on")'), '长按松手不会打开外链')
        # 收藏：长按同样出菜单
        self.page.locator('.tabbar [data-view=favorites]').click()
        fav = self.page.locator('[data-favorites-list] [data-item-id]').first
        fav.wait_for()
        # 首次进收藏页会探测私人收藏接口，有结果后整表重绘一次；等它画完再长按，免得量到刚被换掉的行
        self.page.wait_for_function("RebangFavVault.getSharedClient().availability !== 'unknown'")
        self.assertNotIn('左滑', self.page.locator('#view-favorites').inner_text())
        self.long_press(fav)
        self.assertTrue(self.page.locator('#cardMenu.on').is_visible())

    def test_favorites_infinite_scroll_to_end(self):
        self.open()
        self.page.evaluate("""RebangFavorites.save(Array.from({length: 75}, (_, i) => ({id: 'fav-' + i, title: '收藏 ' + i, source_name: '测试'})))""")
        self.page.locator('.tabbar [data-view=favorites]').click()
        rows = self.page.locator('[data-favorites-list] [data-item-id]')
        rows.first.wait_for()
        self.assertEqual(rows.count(), 30)
        for _ in range(8):
            self.page.locator('#view-favorites .rebang-favorites').evaluate('e => e.scrollTop = e.scrollHeight')
            self.page.wait_for_timeout(150)
        self.assertEqual(rows.count(), 75)
        self.assertEqual(self.page.locator('#view-favorites [data-end=favorites]').inner_text(), '没有更多了')

    def test_feature_queue_ctx_and_favorite_slot_only_in_article(self):
        self.stub_features = True
        self.page.add_init_script(STUB)
        self.open()
        self.assertEqual(self.page.locator('.ch-sec [data-favorite-button], .ch-sec .fav').count(), 0, '列表里没有收藏按钮')
        self.page.locator('.tabbar [data-view=favorites]').click()
        self.assertEqual(self.page.locator('#stub-fav').inner_text(), '收藏桩')
        self.assertEqual(self.page.evaluate('window.__ctx'), {'dataBase': 'data', 'now': True, 'openItem': 'function', 'toast': 'function'})
        self.page.locator('.tabbar [data-view=channels]').click()
        self.page.locator('.ch-sec[data-ch=current] .feed-row').first.click()
        self.assertEqual(self.page.locator('#articleBody #stub-fav-btn').count(), 1)
        self.assertEqual(self.page.evaluate('window.__attached'), 'cna-world:0')
        self.page.locator('#btnBack').click()

    def test_cached_pre_merge_id_index_still_opens_old_world_article(self):
        """合并前的旧 id-index 指向已取消的 channel/world/…：重新取一份新索引，旧文章链接照样能打开。"""
        served = {'n': 0}

        def patch(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'rebang.test' and url.path.endswith('/id-index.json') and served['n'] == 0:
                served['n'] += 1
                data = json.loads((self.out / unquote(url.path).lstrip('/')).read_text(encoding='utf-8'))
                data['cna-world:69'] = 'channel/world/page-1.json'
                return route.fulfill(status=200, body=json.dumps(data), content_type='application/json')
            if url.netloc == 'rebang.test' and '/data/channel/world/' in url.path:
                served['world'] = served.get('world', 0) + 1  # 旧目录可能卡住或是旧译文：根本不该去读
                return route.fulfill(status=200, content_type='application/json', body=json.dumps({'items': [
                    {'id': 'cna-world:69', 'kind': 'news', 'channel': 'world', 'source_id': 'cna-world',
                     'title': '合并前的旧译文', 'summary': '旧', 'url': 'https://example.com/old'}]}))
            return self.page_route(route)
        self.page.unroute('**/*')
        self.page.route('**/*', patch)
        self.open('#/item/cna-world%3A69')
        self.page.wait_for_selector('#articleView.on')
        self.assertIn('current 合成正文 69', self.page.locator('#articleBody').inner_text())
        self.assertNotIn('合并前的旧译文', self.page.locator('#articleBody').inner_text())
        self.assertEqual(served['n'], 1)
        self.assertEqual(served.get('world', 0), 0)

    def serve_bbc_proof(self, index, decision, intercept, *,
                        original='https://www.bbc.co.uk/news/articles/c8wy5p4gdnwvo'):
        old_id = f'bbc-world:{original}#0'
        raw = json.dumps(index).encode()
        meta = json.loads((self.out / 'data/meta.json').read_text(encoding='utf-8'))
        meta['legacy_bbc'] = {'schema': 'rebang.legacy-bbc/1', 'index_sha256': hashlib.sha256(raw).hexdigest(),
                              'decisions': {old_id: decision}}
        external = []

        def patch(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'www.bbc.co.uk' and route.request.is_navigation_request():
                external.append(route.request.url)
                return route.fulfill(body='BBC original (offline stub)')
            if url.netloc == 'rebang.test':
                if url.path == '/data/meta.json':
                    return route.fulfill(json=meta)
                if intercept(route, url.path, raw):
                    return
            return self.page_route(route)

        self.page.unroute('**/*')
        self.page.route('**/*', patch)
        return '#/item/' + quote(old_id, safe=''), external

    def test_verified_retired_bbc_deep_link_opens_original(self):
        original = 'https://www.bbc.co.uk/news/articles/c8wy5p4gdnwvo'
        def intercept(route, path, raw):
            if path == '/data/id-index.json':
                route.fulfill(body=raw)
                return True
        link, external = self.serve_bbc_proof({'other:1': 'meta.json'}, {'retired': original}, intercept)
        self.page.goto('https://rebang.test/index.html' + link)
        self.page.wait_for_url(original, timeout=7000)
        self.assertEqual(external, [original])

    def test_renumbered_bbc_detail_rechecks_mapping_after_refresh(self):
        original = 'https://www.bbc.co.uk/news/articles/ckp80jyz6dl8o'
        target = 'bbc-world:1'
        path = '/data/channel/current/page-999.json'
        source = json.loads((self.out / 'data/meta.json').read_text())
        pages = [json.loads(f.read_text())['items'] for f in (self.out / 'data/channel/current').glob('page-*.json')]
        item = next(row for row in [row for rows in pages for row in rows] +
                    [row for ch in source['channels'] for row in ch['banner']] if row['id'] == target)
        state = {'publication_id': source['publication_id'], 'title': '合成旧编号报道'}
        reads, delayed = [], []

        def intercept(route, requested, raw):
            if requested == '/data/id-index.json':
                route.fulfill(body=raw)
                return True
            if requested == path:
                reads.append(state['publication_id'])
                article = {**item, 'url': original, 'title': state['title'],
                           'translation': {**item['translation'], 'title': state['title']}}
                payload = {'publication_id': state['publication_id'], 'items': [article]}
                if state['publication_id'] == 'next':
                    delayed.append((route, payload))
                else:
                    route.fulfill(json=payload)
                return True

        link, external = self.serve_bbc_proof({target: path.removeprefix('/data/')}, {'article': target}, intercept,
                                              original=original)
        self.open(link)
        self.page.locator('#articleView.on #articleTitle').get_by_text('合成旧编号报道', exact=True).wait_for()
        def refresh_meta(route):
            old_id = original + '#0'
            raw = json.dumps({target: path.removeprefix('/data/')}).encode()
            route.fulfill(json={**source, 'publication_id': state['publication_id'], 'channels': [],
                                'legacy_bbc': {'schema': 'rebang.legacy-bbc/1',
                                               'index_sha256': hashlib.sha256(raw).hexdigest(),
                                               'decisions': {'bbc-world:' + old_id: {'article': target}}}})

        self.page.route('**/data/meta.json*', refresh_meta)
        state.update(publication_id='next', title='合成新版本报道')
        with self.page.expect_request('**' + path + '*'):
            self.page.evaluate("document.querySelector('#btnRefresh').click()")
        self.page.locator('#articleTitle').get_by_text('正在加载…', exact=True).wait_for()
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        self.page.get_by_text('没有新内容，已是最新。', exact=False).wait_for()
        delayed[0][0].fulfill(json=delayed[0][1])
        self.page.locator('#articleView.on #articleTitle').get_by_text('合成新版本报道', exact=True).wait_for(timeout=2000)
        self.assertEqual(reads, [source['publication_id'], 'next'])
        self.assertEqual(external, [])

    def test_missing_renumbered_bbc_id_cannot_be_marked_retired_by_metadata(self):
        original = 'https://www.bbc.co.uk/news/articles/ckp80jyz6dl8o'

        def intercept(route, path, raw):
            if path == '/data/id-index.json':
                route.fulfill(body=raw)
                return True

        link, external = self.serve_bbc_proof({'other:1': 'meta.json'}, {'retired': original}, intercept,
                                              original=original)
        self.open(link)
        self.page.get_by_text('本期已下架 · 打开原文', exact=True).wait_for(timeout=2000)
        self.assertEqual(external, [])

    def test_unknown_bbc_id_cannot_be_added_by_release_metadata(self):
        original = 'https://www.bbc.co.uk/news/articles/notoneofthe15'

        def intercept(route, path, raw):
            if path == '/data/id-index.json':
                route.fulfill(body=raw)
                return True
        link, external = self.serve_bbc_proof({'other:1': 'meta.json'}, {'retired': original}, intercept,
                                              original=original)
        self.open(link)
        self.page.get_by_text('本期已下架 · 打开原文', exact=True).wait_for(timeout=2000)
        self.assertEqual(external, [])

    def test_bbc_page_503_does_not_use_bad_retry_or_redirect(self):
        original = 'https://www.bbc.co.uk/news/articles/c8wy5p4gdnwvo'
        old_id = f'bbc-world:{original}#0'
        hits = []

        def intercept(route, path, raw):
            if path == '/data/id-index.json':
                hits.append('index')
                route.fulfill(body=raw if hits == ['index'] else b'{"error":"index unavailable"}')
                return True
            if path == '/data/channel/current/page-999.json':
                hits.append('503')
                route.fulfill(status=503)
                return True
        link, external = self.serve_bbc_proof({old_id: 'channel/current/page-999.json'}, {'retired': original}, intercept)
        self.open(link)
        self.page.get_by_text('本期已下架 · 打开原文', exact=True).wait_for()
        self.assertEqual(hits, ['index', '503'])
        self.assertEqual(external, [])

    def test_bbc_rejects_bad_or_incomplete_index_even_with_retirement_marker(self):
        original = 'https://www.bbc.co.uk/news/articles/c8wy5p4gdnwvo'
        cases = (
            b'{"error":"index unavailable"}',
            b'{}',
            b'<html>503</html>',
            b'{',
        )
        for corrupt in cases:
            with self.subTest(corrupt=corrupt):
                hits = []

                def intercept(route, path, raw):
                    if path == '/data/id-index.json':
                        hits.append('index')
                        route.fulfill(body=corrupt)
                        return True
                link, external = self.serve_bbc_proof({'other:1': 'meta.json'}, {'retired': original}, intercept)
                # Reset to about:blank so self.open(link) always runs a fresh deep-link boot
                # with meta.legacy_bbc loaded (avoiding a same-document popstate race against boot()).
                self.page.goto('about:blank')
                self.open(link)
                self.page.get_by_text('本期已下架 · 打开原文', exact=True).wait_for()
                self.assertEqual(hits, ['index'])
                self.assertEqual(external, [])

    def test_stale_lookup_cannot_redirect_newer_indexed_bbc_link(self):
        original = 'https://www.bbc.co.uk/news/articles/c8wy5p4gdnwvo'
        old_id = f'bbc-world:{original}#0'
        pending = []
        indexed = {'old:lookup': 'channel/current/page-998.json', old_id: 'channel/current/page-999.json'}

        def intercept(route, path, raw):
            if path == '/data/id-index.json' and not pending:
                pending.append(route)
                return True
            if path == '/data/id-index.json':
                route.fulfill(body=raw)
                return True
            if path == '/data/channel/current/page-999.json':
                pending.append(route)
                return True
        link, external = self.serve_bbc_proof(indexed, {'retired': original}, intercept)
        self.open('#/item/old%3Alookup')
        self.page.evaluate('(hash) => location.hash = hash', link)
        for _ in range(100):
            if len(pending) >= 2:
                break
            self.page.wait_for_timeout(10)
        self.assertEqual(len(pending), 2)
        with self.page.expect_request('**/data/channel/current/page-998.json*'):
            pending[0].fulfill(json={'old:lookup': indexed['old:lookup']})
        pending[1].fulfill(status=503)
        self.page.get_by_text('本期已下架 · 打开原文', exact=True).wait_for()
        self.assertEqual(external, [])

    def check_stale_id_index_is_refetched(self, missing):
        """旧索引指向的分页里已经没有这条（合并后条目挪了页）：重取新索引，仍在新站的文章链接照样能打开。"""
        served = {'n': 0}

        def patch(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'rebang.test' and url.path.endswith('/id-index.json') and served['n'] == 0:
                served['n'] += 1
                data = json.loads((self.out / unquote(url.path).lstrip('/')).read_text(encoding='utf-8'))
                if missing:
                    del data['cna-world:69']
                else:
                    data['cna-world:69'] = 'channel/current/page-1.json'
                return route.fulfill(status=200, body=json.dumps(data), content_type='application/json')
            return self.page_route(route)
        self.page.unroute('**/*')
        self.page.route('**/*', patch)
        self.open('#/item/cna-world%3A69')
        self.page.wait_for_selector('#articleView.on')
        self.assertIn('current 合成标题 69', self.page.locator('#articleBody').inner_text())

    def test_stale_id_index_pointing_at_wrong_page_is_refetched(self):
        self.check_stale_id_index_is_refetched(False)

    def test_stale_id_index_missing_current_item_is_refetched(self):
        self.check_stale_id_index_is_refetched(True)

    def test_cold_channel_retries_version_mismatch_without_cached_copy(self):
        path = '/data/channel/current/page-1.json'
        calls = []
        stale = json.loads((self.out / path.lstrip('/')).read_text())
        stale['publication_id'] = 'previous'

        def serve(route):
            calls.append(route.request.url)
            if 't=' in route.request.url:
                route.fallback()
            else:
                route.fulfill(json=stale)

        self.page.route('**' + path + '*', serve)
        self.open()
        self.page.locator('.ch-sec[data-ch=current] .feed-row').first.wait_for(timeout=2000)
        self.assertEqual(len(calls), 2)

    def serve_pre_merge_then_current(self):
        """先给一份合并前的旧 meta（环球还在第 2 位），刷新后给合并后的新 meta。记录 meta 请求地址。"""
        state = {'old': True, 'meta_urls': []}
        real = json.loads((self.out / 'data/meta.json').read_text(encoding='utf-8'))
        old = json.loads(json.dumps(real))
        old['channels'].insert(1, {'slug': 'world', 'name': '环球', 'order': 2, 'desc': '', 'sources': [], 'banner': [],
                                   'total': 0, 'feed_total': 0, 'pages': 1, 'unavailable': [], 'source_platforms': {}})
        newer = dict(real, built_at=(NOW + timedelta(hours=1)).isoformat())
        first = json.loads((self.out / 'data/channel/current/page-1.json').read_text(encoding='utf-8'))['items']
        old_rows = [dict(it, id=f'bbc-world:old-{n}', channel='world') for n, it in enumerate(first[:12])]
        old['channels'][1].update(total=len(old_rows), feed_total=len(old_rows))

        def patch(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'rebang.test' and url.path.endswith('/data/meta.json'):
                state['meta_urls'].append(route.request.url)
                body = old if state['old'] else newer
                return route.fulfill(status=200, body=json.dumps(body), content_type='application/json')
            if url.netloc == 'rebang.test' and url.path.endswith('/search-index.json'):
                return route.fulfill(status=200, content_type='application/json', body=json.dumps({
                    'schema': 'rebang.search-index/1', 'publication_id': real.get('publication_id'),
                    'timezone': 'Asia/Shanghai', 'generated_at': NOW.isoformat(),
                    'entries': [{'id': 'cna-world:3', 'kind': 'news', 'channel': 'current', 'source_id': 'cna-world',
                                 'source_name': '竹新社', 'title': '搜索换版用例', 'summary': '搜索换版用例摘要',
                                 'published_at': NOW.isoformat(), 'lang': 'zh', 'translated': False,
                                 'display_title': '搜索换版用例', 'display_summary': '搜索换版用例摘要', 'image': None}]}))
            if url.netloc == 'rebang.test' and url.path.endswith('/data/channel/world/page-1.json'):
                return route.fulfill(status=200, content_type='application/json', body=json.dumps(
                    {'schema': 'rebang.page/1', 'publication_id': real.get('publication_id'), 'channel': 'world', 'page': 1, 'pages': 1, 'total': len(old_rows),
                     'has_more': False, 'items': old_rows}))
            return self.page_route(route)
        self.page.unroute('**/*')
        self.page.route('**/*', patch)
        return state

    def test_boot_reads_meta_without_browser_cache_20261128(self):
        state = self.serve_pre_merge_then_current()
        state['old'] = False
        self.open()
        self.assertIn('t=', state['meta_urls'][0], '冷启动的 meta 不用浏览器缓存，免得露出旧「环球」')
        self.assertEqual(self.page.locator('#chBar').get_by_text('环球').count(), 0, '频道胶囊里也没有环球')
        self.assertEqual(self.page.locator('#chBar [data-ch-pill]').evaluate_all('es => es.map(e => e.dataset.chPill)'),
                         ['current', 'finance', 'tech-ai', 'digital', 'tools'])

    def test_menu_opened_before_refresh_still_jumps_to_picked_channel_20261128(self):
        state = self.serve_pre_merge_then_current()
        self.open()
        self.assertEqual(self.page.locator('#channelRoot > .ch-sec').count(), 6)
        state['old'] = False
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        self.page.wait_for_function("document.querySelectorAll('#channelRoot > .ch-sec').length === 5")
        self.page.locator('#chBar [data-ch-pill="finance"]').click()   # 2026-12-10 下拉去掉后，刷新后点胶囊照样跳对
        self.page.wait_for_timeout(300)
        self.assertEqual(self.page.locator('#channelRoot').get_attribute('data-cur'), 'finance')

    def test_article_open_across_refresh_returns_to_same_channel_20261128(self):
        state = self.serve_pre_merge_then_current()
        self.open('#/more/ch%3Afinance')
        self.page.wait_for_timeout(300)
        self.assertEqual(self.page.locator('#channelRoot').get_attribute('data-cur'), 'finance')
        self.page.locator('.ch-sec[data-ch=finance] .feed-row').first.click()
        self.page.wait_for_selector('#articleView.on')
        state['old'] = False
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        self.page.wait_for_function("document.querySelectorAll('#channelRoot > .ch-sec').length === 5")
        self.page.locator('#btnBack').click()
        self.page.wait_for_timeout(400)
        self.assertEqual(self.page.locator('#channelRoot').get_attribute('data-cur'), 'finance')
        self.assertEqual(self.section_top('finance'), 0)

    def test_search_result_open_across_refresh_returns_to_search_20261128(self):
        state = self.serve_pre_merge_then_current()
        self.open()
        self.page.locator('#btnSearch').click()
        self.page.locator('#search-panel input').fill('搜索换版用例')
        self.page.locator('#search-panel [data-search-hit]').first.wait_for()
        self.page.locator('#search-panel [data-search-hit]').first.click()
        self.page.wait_for_selector('#articleView.on')
        state['old'] = False
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        self.page.wait_for_function("document.querySelectorAll('#channelRoot > .ch-sec').length === 5")
        self.page.locator('#btnBack').click()
        self.page.wait_for_timeout(400)
        self.assertTrue(self.page.locator('#search-panel').evaluate("e => e.classList.contains('on')"), '换版后返回仍回到搜索结果')
        self.assertEqual(self.page.locator('#search-panel input').input_value(), '搜索换版用例')
        self.assertGreater(self.page.locator('#search-panel [data-search-hit]').count(), 0)

    def test_old_world_link_from_another_channel_lands_on_current_20261128(self):
        self.open('#/more/ch%3Afinance')
        self.page.wait_for_timeout(300)
        self.assertEqual(self.page.locator('#channelRoot').get_attribute('data-cur'), 'finance')
        self.page.evaluate("location.hash = '#/more/ch%3Aworld'")
        self.page.wait_for_timeout(400)
        self.assertEqual(self.page.locator('#channelRoot').get_attribute('data-cur'), 'current')

    def test_published_web_news_opens_on_full_chinese_translation(self):
        self.open('#/item/bbc-world%3A1')
        body = self.page.locator('#articleBody')
        body.get_by_text('合成中文正文', exact=False).wait_for()
        self.assertIn('合成译文标题', body.inner_text())
        original = 'This is the original English news article.'
        self.assertNotIn(original, body.inner_text())
        self.assertNotIn('正文待译', body.inner_text())
        self.assertNotIn(original, body.inner_html())

    def test_search_detail_navigation_crosses_unrendered_batches(self):
        meta = json.loads((self.out / 'data/meta.json').read_text())
        entries = [{'id': f'cna-world:{i}', 'title': f'合成导航 {i}'} for i in range(47)]
        self.page.route('**/data/search-index.json*', lambda route: route.fulfill(json={
            'schema': 'rebang.search-index/1', 'publication_id': meta['publication_id'],
            'entries': entries[:20] + [entries[19]] + entries[20:],
        }))
        self.open()
        self.page.locator('#btnSearch').click()
        self.page.locator('#q').fill('合成导航')
        rows = self.page.locator('[data-search-hit]')
        rows.first.wait_for()
        self.assertLessEqual(rows.count(), 20)
        nav = self.page.locator('#artNav')
        previous = nav.locator('[data-nav="-1"]')
        following = nav.locator('[data-nav="1"]')

        def check_position(position, index):
            self.page.wait_for_function("p => document.querySelector('.art-nav-pos')?.textContent === p", arg=f'{position} / 47')
            self.assertTrue(self.page.url.endswith(f'cna-world%3A{index}'), self.page.url)

        rows.first.click()
        check_position(1, 0)
        self.assertTrue(previous.is_disabled())
        self.page.locator('#btnBack').click()
        self.page.wait_for_function("!location.hash")
        rows.nth(19).click()
        check_position(20, 19)
        self.assertFalse(following.is_disabled())
        following.click()
        check_position(21, 20)
        self.assertEqual(rows.count(), 20)
        previous.click()
        check_position(20, 19)
        self.page.locator('#btnBack').click()
        self.page.wait_for_function("!location.hash")
        for _ in range(2):
            self.page.locator('[data-search-more]').click()
        rows.last.click()
        check_position(47, 46)
        self.assertTrue(following.is_disabled())
        previous.click()
        check_position(46, 45)

    def test_search_detail_navigation_does_not_reuse_closed_changed_or_old_version_results(self):
        meta = json.loads((self.out / 'data/meta.json').read_text())
        entries = [{'id': f'cna-world:{i}', 'title': f'合成导航 {"甲" if i == 0 else "乙"}'} for i in range(3)]
        self.page.route('**/data/meta.json*', lambda route: route.fulfill(json=meta))
        self.page.route('**/data/search-index.json*', lambda route: route.fulfill(json={
            'schema': 'rebang.search-index/1', 'publication_id': meta['publication_id'], 'entries': entries,
        }))
        self.open()
        self.page.locator('#btnSearch').click()
        query = self.page.locator('#q')
        query.fill('合成导航')
        first = self.page.locator('[data-search-hit="cna-world:0"]')
        nav = self.page.locator('#artNav')
        first.click()
        nav.get_by_text('1 / 3').wait_for()
        self.page.locator('#btnBack').click()
        self.page.wait_for_function("!location.hash")
        query.fill('甲')
        self.page.go_forward()
        self.page.locator('#articleView.on').wait_for()
        self.assertTrue(nav.is_hidden(), '浏览器前进不能恢复旧查询的序列')
        self.page.locator('#btnBack').click()
        self.page.wait_for_function("!location.hash")
        query.fill('合成导航')
        first.click()
        nav.get_by_text('1 / 3').wait_for()
        self.page.locator('#btnBack').click()
        self.page.wait_for_function("!location.hash")
        self.page.locator('[data-search-close]').click()
        self.page.locator('#btnSearch').click()
        query.fill('合成导航')
        self.page.go_forward()
        self.page.locator('#articleView.on').wait_for()
        self.assertTrue(nav.is_hidden(), '重开相同关键词也不是原查询')
        self.page.locator('#btnBack').click()
        self.page.wait_for_function("!location.hash")
        first.click()
        nav.get_by_text('1 / 3').wait_for()
        entries[:] = [entries[2], entries[0]]
        meta['built_at'] = (NOW + timedelta(minutes=1)).isoformat()
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        nav.wait_for(state='hidden')
        self.page.locator('#articleBody').get_by_text('current 合成正文 0').wait_for()
        self.page.locator('#btnBack').click()
        self.page.wait_for_function("!location.hash")
        first.click()
        nav.get_by_text('2 / 2').wait_for()
        self.assertTrue(nav.locator('[data-nav="1"]').is_disabled())

    def test_channel_detail_navigation_still_uses_its_rendered_list(self):
        self.open()
        cards = self.page.locator('.ch-sec[data-ch="current"] .feed-list [data-id]')
        cards.first.wait_for()
        card = cards.nth(1)
        ids = card.evaluate("el => [...new Set([...el.closest('.feed-list').querySelectorAll('[data-id]')].map(el => el.dataset.id))]")
        self.assertGreater(len(ids), 2)
        card.click()
        nav = self.page.locator('#artNav')
        nav.get_by_text(f'2 / {len(ids)}').wait_for()
        nav.locator('[data-nav="1"]').click()
        nav.get_by_text(f'3 / {len(ids)}').wait_for()
        self.assertTrue(self.page.url.endswith(quote(ids[2], safe='')), self.page.url)

    def test_search_index_is_lazy_and_reused_on_same_publication(self):
        meta = json.loads((self.out / 'data/meta.json').read_text())
        published = {'schema': 'rebang.search-index/1', 'publication_id': meta['publication_id'], 'entries': []}
        calls = []

        def serve(route):
            calls.append(route)

        self.page.route('**/data/meta.json*', lambda route: route.fulfill(json=meta))
        self.page.route('**/data/search-index.json*', serve)
        self.open('#/item/cna-world%3A3')
        self.page.locator('#articleView.on').wait_for()
        self.assertEqual(len(calls), 0, '详情深链不应该预拉搜索索引')
        self.page.locator('#btnBack').click()
        refresh = "document.querySelector('#btnRefresh').click()"
        unchanged = self.page.get_by_text('没有新内容，已是最新。', exact=False)
        self.page.evaluate(refresh)
        unchanged.wait_for()
        self.assertEqual(len(calls), 0, '从未打开搜索时同版刷新也不取索引')
        with self.page.expect_request('**/data/search-index.json*'):
            self.page.locator('#btnSearch').click()
        self.page.locator('#q').fill('合成搜索词')
        self.page.locator('[data-search-loading]').wait_for()
        with self.page.expect_response('**/data/meta.json*'):
            self.page.evaluate(refresh)
        calls[0].fulfill(json=published)
        self.page.locator('[data-search-empty]').wait_for()
        with self.page.expect_response('**/data/meta.json*'):
            self.page.evaluate(refresh)
        unchanged.wait_for()
        self.page.locator('[data-search-close]').click()
        self.page.locator('#btnSearch').click()
        self.page.locator('#q').fill('合成搜索词')
        self.page.locator('[data-search-empty]').wait_for()
        self.assertEqual(len(calls), 1, '在途请求和有效的空索引都可以复用')

    def test_search_index_recovers_after_same_publication_http_failure(self):
        meta = json.loads((self.out / 'data/meta.json').read_text())
        calls = []

        def serve(route):
            calls.append(route.request.url)
            if len(calls) == 1:
                return route.fulfill(status=503)
            route.fulfill(json={'schema': 'rebang.search-index/1', 'publication_id': meta['publication_id'],
                                'entries': [{'id': 'cna-world:3', 'title': '合成恢复搜索'}]})

        self.page.route('**/data/search-index.json*', serve)
        self.open()
        self.page.locator('#btnSearch').click()
        self.page.locator('#q').fill('合成恢复搜索')
        self.page.locator('[data-search-empty]').wait_for()
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        self.page.locator('[data-search-hit="cna-world:3"]').wait_for()
        self.assertEqual(len(calls), 2)

    def test_search_index_late_old_response_cannot_replace_current_results(self):
        meta = json.loads((self.out / 'data/meta.json').read_text())
        previous = meta['publication_id']
        held = []
        previous_url = f'**/data/search-index.json?publication={previous}'
        current_url = '**/data/search-index.json?publication=next-publication'
        self.page.route('**/data/meta.json*', lambda route: route.fulfill(json=meta))
        self.page.route(previous_url, lambda route: held.append(route))
        self.page.route(current_url, lambda route: route.fulfill(json={
            'schema': 'rebang.search-index/1', 'publication_id': 'next-publication',
            'entries': [{'id': 'current:1', 'title': '合成并发搜索'}]}))
        self.open()
        with self.page.expect_request(previous_url):
            self.page.locator('#btnSearch').click()
        self.page.locator('#q').fill('合成并发搜索')
        meta['publication_id'] = 'next-publication'
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        self.page.locator('[data-search-hit="current:1"]').wait_for()
        with self.page.expect_request_finished(lambda request: request.url == held[0].request.url):
            held[0].fulfill(json={'schema': 'rebang.search-index/1', 'publication_id': previous,
                                  'entries': [{'id': 'old:1', 'title': '合成并发搜索'}]})
        self.page.locator('#q').fill('并发搜索')
        self.assertEqual(self.page.locator('[data-search-hit]').evaluate_all('rows => rows.map(row => row.dataset.searchHit)'),
                         ['current:1'])

    def test_search_and_favorites_require_current_publication(self):
        removed, held, ready = 'bbc-world:archived-1', 'bbc-world:held-1', 'cna-world:3'
        records = [{'id': ident, 'kind': 'news', 'title': '合成发布样本', 'summary': '旧收藏正文'}
                   for ident in (removed, held, ready)]
        meta = json.loads((self.out / 'data/meta.json').read_text())
        index = {'schema': 'rebang.search-index/1', 'publication_id': 'previous', 'entries': records}
        self.page.route('**/data/search-index.json*', lambda route: route.fulfill(json=index))
        saved = [{**record, 'title': 'Stale original headline'} for record in records]
        self.page.add_init_script(f"localStorage.setItem('rebang.favorites.v1', {json.dumps(json.dumps(saved))})")
        self.open()
        self.page.locator('#btnSearch').click()
        self.page.locator('#search-panel input').fill('合成发布样本')
        self.page.locator('[data-search-empty]').wait_for()
        self.assertEqual(self.page.locator('[data-search-hit]').count(), 0)

        index.update(publication_id=meta.get('publication_id'), entries=records[-1:])
        self.open()
        self.page.locator('#btnSearch').click()
        self.page.locator('#search-panel input').fill('合成发布样本')
        self.page.locator(f'[data-search-hit="{ready}"]').click()
        self.page.locator('#articleView.on').wait_for()
        self.assertNotIn('旧收藏正文', self.page.locator('#articleBody').inner_text())
        self.page.locator('#btnBack').click()
        self.page.locator('[data-search-close]').click()
        self.page.locator('.tabbar [data-view=favorites]').click()
        for ident in (removed, held):
            row = self.page.locator(f'[data-favorites-list] [data-item-id="{ident}"]')
            row.locator('[data-fav-state-copy]').get_by_text('本期已下架', exact=False).wait_for()
            self.assertNotIn('旧收藏正文', row.inner_text())
            self.assertNotIn('Stale original headline', row.inner_text())
            self.open('#/item/' + quote(ident, safe=''))
            self.page.wait_for_function("document.querySelector('#toast').textContent.includes('本期已下架')")
            self.assertFalse(self.page.locator('#articleView.on').count())
            self.page.locator('.tabbar [data-view=favorites]').click()
        self.page.locator(f'[data-favorites-list] [data-item-id="{ready}"]').click()
        self.page.locator('#articleView.on').wait_for()
        self.assertEqual(self.page.evaluate('RebangFavorites.load().length'), 3)

    def test_same_publication_refresh_keeps_inflight_hot_recovery(self):
        data = json.loads((self.out / 'data/hotsearch.json').read_text())
        held = []
        recovering = False

        def serve(route):
            if recovering:
                held.append(route)
            else:
                route.fulfill(status=503)

        self.page.route('**/data/hotsearch.json*', serve)
        self.open()
        self.page.locator('.tabbar [data-view=hot]').click()
        self.page.locator('#hotHost').get_by_text('热搜暂时没加载出来', exact=False).wait_for(timeout=2000)
        recovering = True
        refresh = "document.querySelector('#btnRefresh').click()"
        with self.page.expect_request('**/data/hotsearch.json*'):
            self.page.evaluate(refresh)
        with self.page.expect_response('**/data/meta.json*'):
            self.page.evaluate(refresh)
        self.page.get_by_text('没有新内容，已是最新。', exact=False).wait_for()
        held[0].fulfill(json=data)
        self.page.locator('#hotHost .hot-list li').first.wait_for(timeout=2000)
        self.assertEqual(len(held), 1)

    def test_hot_recovery_repaints_when_next_meta_check_fails(self):
        data = json.loads((self.out / 'data/hotsearch.json').read_text())
        held_hot, held_meta = [], []
        self.page.route('**/data/hotsearch.json*', lambda route: route.fulfill(status=503))
        self.open()
        self.page.locator('.tabbar [data-view=hot]').click()
        self.page.locator('#hotHost').get_by_text('热搜暂时没加载出来', exact=False).wait_for(timeout=2000)
        self.page.route('**/data/hotsearch.json*', lambda route: held_hot.append(route))
        refresh = "document.querySelector('#btnRefresh').click()"
        with self.page.expect_request('**/data/hotsearch.json*'):
            self.page.evaluate(refresh)
        self.page.route('**/data/meta.json*', lambda route: held_meta.append(route))
        with self.page.expect_request('**/data/meta.json*'):
            self.page.evaluate(refresh)
        held_hot[0].fulfill(json=data)
        held_meta[0].fulfill(status=503)
        self.page.get_by_text('刷新失败，网络或站点暂时连不上。', exact=True).wait_for()
        self.page.locator('#hotHost .hot-list li').first.wait_for(timeout=2000)

    def test_hot_favorite_recovers_after_same_publication_refresh(self):
        data = json.loads((self.out / 'data/hotsearch.json').read_text())
        publication = data['publication_id']
        entry = data['providers'][0]['items'][0]
        data['publication_id'] = 'previous'
        self.page.route('**/data/hotsearch.json*', lambda route: route.fulfill(json=data))
        self.open()
        self.page.evaluate("""url => {
            let hash = 0;
            for (const c of url) hash = (hash * 31 + c.charCodeAt(0)) >>> 0;
            RebangFavorites.add({id: 'hot-' + hash.toString(36), title: '旧热搜标题', url});
        }""", entry['url'])
        self.page.locator('.tabbar [data-view=favorites]').click()
        self.page.locator('[data-favorites-list] [data-fav-state-copy]').get_by_text('本期已下架', exact=False).wait_for()
        data['publication_id'] = publication
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        row = self.page.locator('[data-favorites-list] [data-item-id]')
        row.get_by_text(entry['title'], exact=True).click(timeout=2000)
        self.page.locator('#articleView.on').wait_for()
        self.assertIn(entry['title'], self.page.locator('#articleTitle').inner_text())

    def test_refresh_rejects_old_detail_page_and_search_index(self):
        meta = json.loads((self.out / 'data/meta.json').read_text())
        ready = 'cna-world:3'
        index = {'schema': 'rebang.search-index/1', 'publication_id': meta['publication_id'],
                 'entries': [{'id': ready, 'kind': 'news', 'title': '合成站内搜索'}]}
        self.page.route('**/data/meta.json*', lambda route: route.fulfill(json=meta))
        self.page.route('**/data/search-index.json*', lambda route: route.fulfill(json=index))
        self.open()
        self.page.locator('#btnSearch').click()
        self.page.locator('#q').fill('合成站内搜索')
        self.page.locator(f'[data-search-hit="{ready}"]').click()
        self.page.locator('#articleView.on').wait_for()
        # CDN mixes a newer meta and older search, id-index and detail pages.
        meta['publication_id'] = 'next-publication'
        for channel in meta['channels']:
            channel['banner'] = []
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        self.page.locator('#articleView.on').wait_for(state='hidden')
        self.assertEqual(self.page.locator('#articleBody').inner_text(), '')
        self.page.locator('#search-panel.on [data-search-empty]').wait_for()
        self.assertEqual(self.page.locator('[data-search-hit]').count(), 0)

        index['publication_id'] = meta['publication_id']
        self.page.evaluate("document.querySelector('#btnRefresh').click()")
        self.page.locator(f'[data-search-hit="{ready}"]').wait_for(timeout=2000)

    def built_at(self):
        return json.loads((self.out / 'data' / 'meta.json').read_text())['built_at']

    @staticmethod
    def server_order(rows):
        """与 rebang.site.builder.merge_items 相同：先按 id 升序，再稳定地按发布时间倒序。"""
        return sorted(sorted(rows, key=lambda r: str(r['id'])), key=site._sort_key, reverse=True)

    def blogger_fixture(self, x_count=34, weibo_count=34, same_time=False, built_at=None, *, platform_counts=None, spread_handles=False):
        """发布格式的合成分页（发布端排序、site.paginate 切页），各平台同名同 handle，含跨页重复。"""
        built_at = built_at or self.built_at()
        paths = {}
        platforms, preview, ids = [], [], {}
        counts = platform_counts or [('x', 'X', x_count), ('weibo', '微博', weibo_count)]
        for offset, (platform, name, count) in enumerate(counts):
            rows = []
            for n in range(count):
                handle = f'h{n % 3}' if spread_handles else ('other' if n == 4 else 'shared')
                post_id = f'{platform}:{n:02}'
                rows.append(dict(id=post_id, kind='post', title='', summary=f'{name} 合成帖子 {n}',
                                 published_at=(NOW if same_time else NOW - timedelta(minutes=2*n + offset if n != 2 else 4)).isoformat(),
                                 blogger=dict(platform=platform, handle=handle, display_name=handle,
                                              avatar='https://img.test/avatar.png' if n == 0 else None)))
            if rows:
                rows[0].update(lang='en', translated=True, body='Original text',
                               translation=dict(summary='合成译文', body='合成译文', label='机器翻译'))
                rows[0]['blogger']['quote'] = dict(display_name='引用作者', text='合成引用')
            accounts = [dict(key=f'h-{handle}', handle=handle, name=handle,
                             total=sum(r['blogger']['handle'] == handle for r in rows)) for handle in ['shared', 'other']]
            platforms.append(dict(id=platform, name=name, icon=f'icons/{platform}.svg', count=count,
                                  connected=bool(count), accounts=accounts))
            preview.extend(rows[:1])
            for key, selected in [('all', rows), *[(a['key'], [r for r in rows if r['blogger']['handle'] == a['handle']]) for a in accounts]]:
                pages = site.paginate(self.server_order(selected))
                if len(pages) > 1:
                    pages[1]['items'].insert(0, pages[0]['items'][-1])
                for page in pages:
                    path = f'blogger/{platform}/{key}/page-{page["page"]}.json'
                    paths[path] = dict(page, schema='rebang.page/1', platform=platform, key=key, built_at=built_at)
                    if key == 'all':
                        ids.update((it['id'], path) for it in page['items'])
        # 同一合成发布内，索引、每个分页与 meta 使用同一版本；合流次序来自建站端。
        meta = json.loads((self.out / 'data/meta.json').read_text())
        revision = f'fixture-{x_count}-{weibo_count}-{same_time}-{built_at}'
        all_rows = {row['id']: row for path, page in paths.items() if '/all/' in path for row in page['items']}
        for rank, row in enumerate(self.server_order(all_rows.values())):
            row['feed_order'] = rank
        for page in paths.values():
            page['blogger_revision'] = revision
        paths['meta.json'] = dict(meta, built_at=built_at, blogger_revision=revision)
        paths['bloggers.json'] = dict(platforms=platforms, items=preview, built_at=built_at, blogger_revision=revision)
        paths['id-index.json'] = ids
        return paths

    def use_blogger_fixture(self, data, intercept=None):
        def serve(route):
            key = urlsplit(route.request.url).path.removeprefix('/data/')
            if intercept and intercept(route, key):
                return
            if key in data:
                route.fulfill(json=data[key])
            else:
                route.fallback()
        self.page.route('https://rebang.test/data/**', serve)

    def open_blogger(self):
        self.open()
        self.page.locator('.tabbar [data-view=blogger]').click()

    def blogger_ids(self):
        return self.page.locator('#bloggerList .tweet').evaluate_all('es => es.map(e => e.dataset.id)')

    def open_blogger_swipe_fixture(self):
        data = self.blogger_fixture(platform_counts=[('telegram', '电报', 6), ('x', 'X', 18), ('blog', '博客', 6)])
        data['blogger/x/all/page-1.json']['items'][0]['blogger']['media'] = [
            {'type': 'image', 'url': f'https://img.test/p{n}.png'} for n in range(2)
        ]
        self.use_blogger_fixture(data)
        self.open_blogger()
        self.select_blogger_platform('x')

    def expand_blogger_streaks(self):
        loc = self.page.locator('#blRows [data-streak-toggle][aria-expanded="false"]')
        if loc.count() == 0:
            return
        while loc.count() > 0:
            loc.first.click()
        self.page.locator('#view-blogger .sub').evaluate('e => e.scrollTop = 0')

    def click_blogger_platform(self, platform):
        self.page.locator('#btnBlFilter').click()
        self.page.locator(f'#actSheet.on [data-filter-plat="{platform}"]').wait_for(state='visible')
        self.page.locator(f'#actSheet [data-filter-plat="{platform}"]').click()
        self.page.wait_for_selector('#actSheet.on', state='detached')

    def select_blogger_platform(self, platform):
        self.click_blogger_platform(platform)
        self.page.wait_for_selector('#bloggerList .tweet, #bloggerList .bl-streak-bar')
        self.expand_blogger_streaks()
        self.page.locator(f'#bloggerList .tweet[data-id="{platform}:00"]').wait_for()

    def assert_blogger_platform(self, platform):
        self.assertEqual(self.page.locator('#bloggerList').get_attribute('data-plat'), platform)
        if platform == 'all' or self.page.locator('#blProfile').is_visible():
            self.assertTrue(self.page.locator('#blActiveFilter').is_hidden())
        else:
            self.assertTrue(self.page.locator('#blActiveFilter').is_visible())

    def test_blogger_swipe_selects_one_neighbor_and_matches_click(self):
        self.open_blogger_swipe_fixture()
        # 双端统一按 orderBloggerPlatforms 排序：all -> x -> telegram -> blog
        self.select_blogger_platform('telegram')
        for platform, x0, x1 in [('blog', 340, 44), ('x', 44, 340)]:
            with self.subTest(platform=platform):
                self.select_blogger_platform(platform)
                clicked_ids = self.blogger_ids()
                self.assertEqual(clicked_ids, [f'{platform}:{n:02}' for n in range(len(clicked_ids))])
                self.select_blogger_platform('telegram')
                self.swipe(x0, 180, x1, 180)
                self.assert_blogger_platform(platform)
                self.assertEqual(self.blogger_ids(), clicked_ids)
                self.assertFalse(self.page.locator('#articleView').is_visible())

    def test_blogger_swipe_traverses_empty_platform_in_both_directions(self):
        self.use_blogger_fixture(self.blogger_fixture(platform_counts=[
            ('x', 'X', 6), ('telegram', '电报', 0), ('blog', '博客', 6),
        ]))
        self.open_blogger()
        # 排序为 all -> x -> telegram(空) -> blog
        for start, end, x0, x1 in [('x', 'blog', 322, 63), ('blog', 'x', 63, 322)]:
            with self.subTest(start=start):
                self.select_blogger_platform(start)
                self.swipe(x0, 180, x1, 180)
                self.assert_blogger_platform('telegram')
                self.assertTrue(self.page.locator('#bloggerList .empty-plat').is_visible())
                self.assertEqual(self.blogger_ids(), [])
                self.assertTrue(self.page.evaluate(
                    'x => document.elementFromPoint(x, 435).matches("#view-blogger .sub")', x0))
                self.swipe(x0, 435, x1, 435)
                self.assert_blogger_platform(end)
                self.assertEqual(self.blogger_ids(), [f'{end}:{n:02}' for n in range(6)])

    def test_blogger_platform_chips_scroll_without_switching_platform(self):
        # Wave 2 废除溢出重灰药丸 #platChips：验证 44px 顶栏零溢出，且打开/关闭筛选抽屉不误切换平台
        self.use_blogger_fixture(self.blogger_fixture(platform_counts=[
            ('telegram', '电报', 6), ('x', 'X', 6), ('blog', '博客', 6), ('jike', '即刻', 0),
            ('weibo', '微博', 0), ('wechat', '公众号', 0), ('youtube', '油管', 0),
        ]))
        self.open_blogger()
        self.select_blogger_platform('x')
        self.assertEqual(self.page.locator('.bl-chip').count(), 0)
        self.assertLessEqual(self.page.locator('#blTopBar').evaluate('e => e.scrollWidth'), 390)
        self.page.locator('#btnBlFilter').click()
        self.page.locator('#actSheet.on [data-filter-plat]').first.wait_for(state='visible')
        self.page.locator('#actSheet [data-act="x"]').click()
        self.page.wait_for_selector('#actSheet.on', state='detached')
        self.assert_blogger_platform('x')

    def test_blogger_swipe_stops_at_first_and_last_chip(self):
        self.open_blogger_swipe_fixture()
        self.click_blogger_platform('all')
        self.page.locator('#bloggerList .tweet, #bloggerList .bl-streak-bar').first.wait_for()
        self.swipe(45, 180, 340, 180)
        self.assert_blogger_platform('all')
        self.select_blogger_platform('blog')
        self.swipe(340, 180, 45, 180)
        self.assert_blogger_platform('blog')

    def test_blogger_steep_diagonal_swipe_still_scrolls_the_list(self):
        self.open_blogger_swipe_fixture()
        self.swipe(225, 565, 115, 235)
        self.assert_blogger_platform('x')
        self.assertGreater(self.page.locator('#view-blogger .sub').evaluate('e => e.scrollTop'), 0)

    def test_blogger_short_or_cancelled_swipe_does_not_select(self):
        self.open_blogger_swipe_fixture()
        self.swipe(225, 180, 170, 180)
        self.assert_blogger_platform('x')
        self.swipe(225, 180, 85, 180, cancel=True)
        self.assert_blogger_platform('x')
        self.assertFalse(self.page.locator('#articleView').is_visible())

    def test_blogger_long_press_still_opens_card_menu(self):
        self.open_blogger_swipe_fixture()
        self.long_press(self.page.locator('#bloggerList .tweet .b-text').first)
        self.assertTrue(self.page.locator('#cardMenu.on').is_visible())
        self.assert_blogger_platform('x')

    def test_blogger_gallery_keeps_its_own_swipe(self):
        self.open_blogger_swipe_fixture()
        cell = self.page.locator('#bloggerList .media-grid .cell').first
        box = cell.bounding_box()
        y = box['y'] + box['height'] / 2
        self.swipe(box['x'] + 30, y, 300, y)
        self.assert_blogger_platform('x')
        cell.tap()
        self.page.locator('#zoomView.on').wait_for()
        self.assertEqual(self.page.locator('#zoomCount').inner_text(), '1 / 2')
        self.swipe(300, 400, 80, 400)
        self.assertEqual(self.page.locator('#zoomCount').inner_text(), '2 / 2')
        self.assert_blogger_platform('x')

    def test_blogger_platform_swipe_leaves_screen_edge_touch_unclaimed(self):
        self.open_blogger_swipe_fixture()
        self.page.evaluate("""window.edgeMoves = [];
            window.addEventListener('touchmove', e => window.edgeMoves.push(e.defaultPrevented));""")
        for x0, x1 in [(12, 250), (378, 140)]:
            self.swipe(x0, 180, x1, 180)
            self.assert_blogger_platform('x')
        moves = self.page.evaluate('window.edgeMoves')
        self.assertTrue(moves)
        self.assertFalse(any(moves))

    def test_blogger_account_and_article_back_keep_the_platform(self):
        self.open_blogger_swipe_fixture()
        # 统一排序 all -> x -> telegram -> blog，先切到 telegram 再左滑进 blog
        self.select_blogger_platform('telegram')
        self.swipe(320, 180, 70, 180)
        self.assert_blogger_platform('blog')
        first = self.page.locator('#bloggerList .tweet[data-id="blog:00"]')
        first.locator('.bl-name').tap()
        profile = self.page.locator('#blProfile')
        profile.get_by_text('shared', exact=True).wait_for()
        self.swipe(80, 255, 310, 255)
        self.assertTrue(profile.is_visible())
        self.assert_blogger_platform('blog')
        first.locator('[data-bl-item]').tap()
        self.page.locator('#articleView.on').wait_for()
        self.swipe(12, 300, 230, 300)
        self.page.locator('#articleView').wait_for(state='hidden')
        self.assertTrue(profile.is_visible())
        self.page.locator('[data-bl-back]').tap()
        self.assertFalse(profile.is_visible())
        self.assert_blogger_platform('blog')

    def test_blogger_all_merges_pages_in_stable_order_without_repeats(self):
        data = self.blogger_fixture()
        self.use_blogger_fixture(data)
        self.open_blogger()
        self.page.locator('#bloggerList .tweet').first.wait_for()
        self.assert_blogger_platform('all')
        # x:02 与 weibo:02 同一时刻：按发布端规则 ID 升序
        self.assertEqual(self.blogger_ids()[:8], ['x:00', 'weibo:00', 'x:01', 'weibo:01', 'weibo:02', 'x:02', 'x:03', 'weibo:03'])
        self.assertTrue(self.scroll_to_end('#view-blogger .sub'))
        ordered = [r['id'] for r in self.server_order(
            [r for k, v in data.items() if k.endswith('/all/page-1.json') or k.endswith('/all/page-2.json') for r in v['items']])]
        ordered = list(dict.fromkeys(ordered))
        self.assertEqual(self.blogger_ids(), ordered)
        self.click_blogger_platform('weibo')
        self.page.locator('#bloggerList .tweet, #bloggerList .bl-streak-bar').first.wait_for()
        self.assertTrue(self.scroll_to_end('#view-blogger .sub'))
        self.assertEqual(self.blogger_ids(), [x for x in ordered if x.startswith('weibo:')])

    def test_blogger_profile_article_navigation_and_390px_themes(self):
        self.use_blogger_fixture(self.blogger_fixture())
        self.open_blogger()
        first = self.page.locator('#bloggerList .tweet').first
        first.wait_for()
        for theme, bg in [('light', 'rgb(255, 255, 255)'), ('dark', 'rgb(11, 13, 16)')]:
            self.page.emulate_media(color_scheme=theme)
            self.assertEqual(self.page.locator('#blTopBar').evaluate('e => getComputedStyle(e).backgroundColor'), bg)
            self.assertEqual(self.page.locator('#view-blogger .sub').evaluate('e => [e.clientWidth, e.scrollWidth]'), [390, 390])
            # v3 瑞士锐报：左列 54px 等宽时间轴 + 28px 直角头像，右列正文与配图齐整对齐
            av = first.locator('.bl-avatar').bounding_box()
            self.assertAlmostEqual(av['width'], 28.0, delta=0.5)
            self.assertLess(av['x'] + av['width'], first.locator('.bl-content').bounding_box()['x'] + 1)
            self.assertTrue(first.locator('.bl-tcol .bl-hm').is_visible())
            self.assertTrue(self.page.locator('.tabbar').is_visible())
        # 列表卡只标「译」，不再挂「看原文」；原文对照留在详情页
        self.assertEqual(first.locator('[data-orig]').count(), 0)
        self.assertEqual(first.locator('.bl-who-r .mt-badge').inner_text(), '译')
        self.assertNotIn('Original text', first.inner_text())
        self.assertIn('合成引用', first.inner_text())
        first.locator('[data-bl-menu]').tap()
        self.assertTrue(self.page.locator('#cardMenu.on').is_visible())
        self.assertEqual(urlsplit(self.page.url).fragment, '')
        self.page.locator('#cardMenu [data-menu=cancel]').tap()
        first.locator('.bl-face').tap()
        self.page.locator('#blProfile').get_by_text('推特', exact=True).wait_for()
        self.page.locator('#bloggerList .tweet').first.wait_for()
        self.assertTrue(all(x.startswith('x:') for x in self.blogger_ids()))
        self.assertNotIn('x:04', self.blogger_ids())
        self.page.locator('[data-bl-back]').click()
        self.select_blogger_platform('weibo')
        self.page.locator('#bloggerList .tweet[data-id="weibo:00"] .bl-name').tap()
        self.page.locator('#blProfile').get_by_text('微博', exact=True).wait_for()
        self.assertTrue(self.scroll_to_end('#view-blogger .sub'))
        self.assertEqual(self.blogger_ids(), [f'weibo:{n:02}' for n in range(34) if n != 4])
        scroller = self.page.locator('#view-blogger .sub')
        target = self.page.locator('#bloggerList .tweet[data-id="weibo:31"] [data-bl-item]')
        target.scroll_into_view_if_needed()
        before = scroller.evaluate('e => e.scrollTop')
        self.assertGreater(before, 0)
        # v2.1 详情解耦：短微博帖点击原地展开，不进整页书页阅读器
        target.tap()
        self.page.locator('#bloggerList .tweet[data-id="weibo:31"] [data-inline-detail]').wait_for()
        self.assertFalse(self.page.locator('#articleView').evaluate('e => e.classList.contains("on")'))
        self.page.locator('#bloggerList .tweet[data-id="weibo:31"] [data-inline-collapse]').click()
        # 深链进入详情并返回后，仍精确恢复滚动位与个人页/平台选中态
        self.page.evaluate("() => { location.hash = '#/item/weibo%3A31'; }")
        self.page.locator('#articleView.on').wait_for()
        self.assertEqual(unquote(urlsplit(self.page.url).fragment), '/item/weibo:31')
        self.page.go_back()
        self.page.locator('#articleView.on').wait_for(state='hidden')
        self.page.wait_for_function('(y) => document.querySelector("#view-blogger .sub").scrollTop === y', arg=before)
        self.assertTrue(self.page.locator('#blProfile').get_by_text('微博', exact=True).is_visible())
        self.assertEqual(self.page.locator('#bloggerList').get_attribute('data-plat'), 'weibo')
        self.page.locator('[data-bl-back]').click()
        self.assert_blogger_platform('weibo')
        self.open('#/item/weibo%3A31')
        self.page.locator('#articleView.on').wait_for()
        self.assertIn('微博 合成帖子 31', self.page.locator('#articleBody').inner_text())

    def test_blogger_pending_request_cannot_replace_another_filter(self):
        data = self.blogger_fixture()
        pending = []

        def delay(route, key):
            if key == 'blogger/x/all/page-1.json' and not pending:
                pending.append(route)
                return True
            return False

        self.use_blogger_fixture(data, delay)
        with self.page.expect_request('**/blogger/x/all/page-1.json'):
            self.open_blogger()
        self.click_blogger_platform('weibo')
        self.page.locator('#bloggerList .tweet, #bloggerList .bl-streak-bar').first.wait_for()
        with self.page.expect_response('**/blogger/x/all/page-1.json'):
            pending[0].fulfill(json=data['blogger/x/all/page-1.json'])
        self.assertTrue(self.scroll_to_end('#view-blogger .sub'))
        self.assertEqual(self.blogger_ids(), [f'weibo:{n:02}' for n in range(34)])
        self.click_blogger_platform('all')
        self.page.locator('#bloggerList .tweet[data-id="x:00"]').wait_for()

    def test_blogger_old_page_cannot_reappear_after_refresh_and_missing_x(self):
        data = self.blogger_fixture()
        pending = []

        def delay(route, key):
            if key == 'blogger/x/all/page-1.json' and not pending:
                pending.append(route)
                return True
            return False

        self.use_blogger_fixture(data, delay)
        with self.page.expect_request('**/blogger/x/all/page-1.json'):
            self.open_blogger()
        old = data['blogger/x/all/page-1.json']
        newer = (NOW + timedelta(days=1)).isoformat()
        data.update(self.blogger_fixture(x_count=0, weibo_count=3, built_at=newer))
        self.swipe(160, 200, 160, 420)
        self.page.locator('#bloggerList [data-end=all]').wait_for()
        with self.page.expect_response('**/blogger/x/all/page-1.json'):
            pending[0].fulfill(json=old)
        self.page.wait_for_function("document.querySelector('#toast').textContent.includes('已更新')")
        self.assertEqual(self.blogger_ids(), ['weibo:00', 'weibo:01', 'weibo:02'])
        self.click_blogger_platform('x')
        self.assertTrue(self.page.locator('#bloggerList .empty-plat').is_visible())
        self.assertEqual(self.blogger_ids(), [])
        self.click_blogger_platform('all')
        self.assertEqual(self.blogger_ids(), ['weibo:00', 'weibo:01', 'weibo:02'])

    def test_blogger_failed_page_retries_without_skipping_or_repeating_rows(self):
        data = self.blogger_fixture()
        failures = []

        def fail_once(route, key):
            if key == 'blogger/x/all/page-2.json' and not failures:
                failures.append(key)
                route.fulfill(status=503, body='unavailable')
                return True
            return False

        self.use_blogger_fixture(data, fail_once)
        self.open_blogger()
        scroller = self.page.locator('#view-blogger .sub')
        self.page.locator('#bloggerList .tweet').first.wait_for()
        scroller.evaluate('e => e.scrollTop = e.scrollHeight')
        retry = self.page.locator('#blFoot [data-bl-retry]')
        retry.wait_for()
        before = self.blogger_ids()
        self.assertTrue(before)
        retry.click()
        self.assertTrue(self.scroll_to_end('#view-blogger .sub'))
        after = self.blogger_ids()
        self.assertEqual(after[:len(before)], before)
        self.assertEqual(after[4:6], ['weibo:02', 'x:02'])
        self.assertEqual(sorted(after), sorted(f'{platform}:{n:02}' for n in range(34) for platform in ('x', 'weibo')))
        self.assertEqual(len(after), len(set(after)))

    def test_blogger_same_time_posts_follow_build_order_across_pages(self):
        data = self.blogger_fixture(x_count=31, weibo_count=0, same_time=True)
        for page in (1, 2):   # 只看发布端真实切页，不加人为的跨页重复
            data[f'blogger/x/all/page-{page}.json']['items'] = [
                r for r in data[f'blogger/x/all/page-{page}.json']['items'] if page == 1 or r['id'] == 'x:30']
        self.use_blogger_fixture(data)
        self.open_blogger()
        self.page.locator('#bloggerList .tweet, #bloggerList .bl-streak-bar').first.wait_for()
        self.assertTrue(self.scroll_to_end('#view-blogger .sub'))
        expected = [r['id'] for p in (1, 2) for r in data[f'blogger/x/all/page-{p}.json']['items']]
        self.assertEqual(expected[:2], ['x:00', 'x:01'])
        self.assertEqual(self.blogger_ids(), expected)

    def test_blogger_page_from_newer_build_stops_instead_of_mixing(self):
        data = self.blogger_fixture()
        self.use_blogger_fixture(data)
        self.open_blogger()
        self.page.locator('#bloggerList .tweet').first.wait_for()
        first = self.blogger_ids()
        newer = (NOW + timedelta(hours=1)).isoformat()
        # 读完第一页后网站换版：新版在队首插了一条，后面的页整体后移
        new_data = self.blogger_fixture(built_at=newer)
        for key, page in new_data.items():
            if key.startswith('blogger/') and key.endswith('page-2.json'):
                page['items'].insert(0, dict(page['items'][0], id=page['items'][0]['id'] + '-new'))
        data.update({k: v for k, v in new_data.items() if k.startswith('blogger/')})
        self.page.locator('#view-blogger .sub').evaluate('e => e.scrollTop = e.scrollHeight')
        prompt = self.page.locator('#blFoot [data-bl-refresh]')
        prompt.wait_for()
        old_first_pages = {r['id'] for k, v in self.blogger_fixture().items()
                           if k.startswith('blogger/') and '/all/page-1.json' in k for r in v['items']}
        shown = self.blogger_ids()
        self.assertEqual(shown[:len(first)], first)
        self.assertTrue(set(shown) <= old_first_pages, '新版分页不混进旧版列表')
        data.update(new_data)
        prompt.click()
        self.page.wait_for_function("document.querySelector('#toast').textContent.includes('已更新')")
        self.page.locator('#bloggerList .tweet').first.wait_for()
        self.assertTrue(self.scroll_to_end('#view-blogger .sub'))
        ids = self.blogger_ids()
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 68 + 2)

    def test_blogger_open_before_first_meta_waits_for_snapshot(self):
        data, held = self.blogger_fixture(0, 2), []

        def hold(route, key):
            if key == 'meta.json' and not held:
                held.append(route)
                return True
            return False

        self.use_blogger_fixture(data, hold)
        with self.page.expect_request(lambda r: urlsplit(r.url).path.endswith('/data/meta.json')):
            self.page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        self.page.locator('.tabbar [data-view=blogger]').click()
        held[0].fulfill(json=data['meta.json'])
        self.page.wait_for_selector('#app:not([aria-busy])')
        self.page.locator('#blFoot [data-end=all], #blFoot .load-err').wait_for(timeout=3000)
        self.assertEqual(self.blogger_ids(), ['weibo:00', 'weibo:01'])

    def test_blogger_recovery_reopens_unrendered_deep_link_from_new_package(self):
        self.check_blogger_detail_across_recovery(hold_first=False)

    def test_blogger_recovery_rejects_late_old_detail_page(self):
        self.check_blogger_detail_across_recovery(hold_first=True)

    def check_blogger_detail_across_recovery(self, *, hold_first):
        old = self.blogger_fixture(3, 40, spread_handles=True)
        new = self.blogger_fixture(3, 40, built_at=(NOW + timedelta(hours=1)).isoformat(), spread_handles=True)
        item_id = 'weibo:37'
        deep_link = '#/item/weibo%3A37'
        detail = old['id-index.json'][item_id]
        self.assertEqual(detail, 'blogger/weibo/all/page-2.json')
        for label, package in [('A', old), ('B', new)]:
            row = next(row for row in package[detail]['items'] if row['id'] == item_id)
            row['body'] = f'{label} 包正文 {item_id}'
        data, held, requests = dict(old), [], []

        def record(route, key):
            requests.append((key, urlsplit(route.request.url).query))
            if hold_first and key == detail and not held:
                held.append(route)
                return True

        self.use_blogger_fixture(data, record)
        body = self.page.locator('#articleBody')
        if hold_first:
            self.open()
            with self.page.expect_request(f'**/{detail}'):
                self.page.evaluate('hash => location.hash = hash', deep_link)
        else:
            self.open(deep_link)
            body.get_by_text(f'A 包正文 {item_id}', exact=True).wait_for(timeout=3000)
            self.page.locator('#btnBack').tap()
            self.page.locator('#articleView').wait_for(state='hidden')
        channel_item = self.page.evaluate("Rebang.ctx.localItem('cna-world:0')")
        self.assertEqual(channel_item['kind'], 'news')
        data.update(new)
        self.page.locator('.tabbar [data-view=blogger]').tap()
        self.select_blogger_platform('x')
        self.assertNotIn(item_id, self.blogger_ids())
        self.assertEqual(sum(key == 'meta.json' for key, _ in requests), 2)
        self.assertEqual(self.page.evaluate("Rebang.ctx.localItem('cna-world:0')"), channel_item)
        if hold_first:
            with self.page.expect_response(f'**/{detail}'):
                held[0].fulfill(json=old[detail])
            self.page.wait_for_load_state('networkidle')
            self.assertIsNone(self.page.evaluate('id => Rebang.ctx.localItem(id)', item_id))
            self.assertTrue(self.page.locator('#articleView').is_hidden())
            self.page.evaluate("history.replaceState({home: true}, '', location.pathname)")
        self.page.evaluate('hash => location.hash = hash', deep_link)
        self.page.locator('#articleView.on').wait_for(timeout=3000)
        self.assertIn(f'B 包正文 {item_id}', body.inner_text(), requests)
        self.assertEqual([bool(query) for key, query in requests if key == detail], [False, True])
        self.assertEqual(sum(key == 'id-index.json' for key, _ in requests), 2)

    def test_blogger_invalid_built_at_can_retry_then_recover_once(self):
        old = self.blogger_fixture(3, 0)
        new = self.blogger_fixture(3, 0, built_at=(NOW + timedelta(hours=1)).isoformat())
        data = {**old, 'bloggers.json': dict(old['bloggers.json'], built_at='not-a-timestamp')}
        requests = []

        def record(route, key):
            if key in ('meta.json', 'bloggers.json'):
                requests.append((key, bool(urlsplit(route.request.url).query)))

        self.use_blogger_fixture(data, record)
        self.open_blogger()
        foot = self.page.locator('#blFoot')
        foot.locator('.load-err').wait_for(timeout=3000)
        self.assertIn('没加载出来。', foot.inner_text(), requests)
        self.assertEqual(requests, [('meta.json', True), ('bloggers.json', False)])
        foot.locator('[data-bl-retry]').tap()
        foot.locator('.load-err').wait_for(timeout=3000)
        self.assertEqual(requests, [('meta.json', True), ('bloggers.json', False), ('bloggers.json', True)])
        data.update(new)
        foot.locator('[data-bl-retry]').tap()
        foot.locator('[data-end=all]').wait_for(timeout=3000)
        self.assertEqual(requests, [('meta.json', True), ('bloggers.json', False), ('bloggers.json', True),
                                    ('bloggers.json', True), ('meta.json', True), ('bloggers.json', True)])
        self.assertEqual(self.blogger_ids(), ['x:00', 'x:01', 'x:02'])

    def test_blogger_old_home_recovers_once_then_opens_new_platforms_and_account(self):
        platforms = [('weibo', '微博', 3), ('wechat', '公众号', 3), ('youtube', '油管', 3)]
        old = self.blogger_fixture(platform_counts=platforms)
        new = self.blogger_fixture(platform_counts=platforms, built_at=(NOW + timedelta(hours=1)).isoformat())
        new['meta.json']['publication_id'] = 'synthetic-publication-b'
        for doc in new.values():
            for row in doc.get('items', []):
                row['summary'] = 'B 包帖子'
        data, requested = dict(old), []

        def record(route, key):
            requested.append((key, urlsplit(route.request.url).query))

        self.use_blogger_fixture(data, record)
        self.open()
        origin = self.page.evaluate('performance.timeOrigin')
        data.update(new)
        self.page.locator('.tabbar [data-view=blogger]').tap()
        for platform, _name, _count in platforms:
            self.select_blogger_platform(platform)
            self.assert_blogger_platform(platform)
            self.assertIn('B 包帖子', self.page.locator('#blRows .tweet').nth(1).inner_text())
        self.page.locator('#blRows .bl-name').first.tap()
        self.page.locator('#blProfile h2').wait_for()
        self.page.locator('#blFoot [data-end=all]').wait_for()
        self.assertTrue(any(key == 'blogger/youtube/h-shared/page-1.json' and query for key, query in requested))
        self.page.locator('[data-bl-back]').tap()
        self.assert_blogger_platform('youtube')
        self.assertEqual(self.page.evaluate('performance.timeOrigin'), origin)
        self.assertEqual(sum(key == 'meta.json' for key, _ in requested), 2)
        self.assertEqual([bool(query) for key, query in requested if key == 'bloggers.json'], [False, True])

    def test_blogger_recovery_respects_account_back_platform_and_late_page(self):
        platforms = [('x', 'X', 4), ('weibo', '微博', 4), ('youtube', '油管', 4)]
        old = self.blogger_fixture(platform_counts=platforms)
        new = self.blogger_fixture(platform_counts=platforms, built_at=(NOW + timedelta(hours=1)).isoformat())
        for doc in new.values():
            for row in doc.get('items', []):
                row['summary'] = 'B 包帖子'
        data, account_page, recovery_meta = dict(old), [], []
        request_count = 0

        def hold(route, key):
            nonlocal request_count
            if key == 'meta.json':
                request_count += 1
                if request_count == 2:
                    recovery_meta.append(route)
                    return True
            if key == 'blogger/x/h-shared/page-1.json':
                account_page.append(route)
                return True

        self.use_blogger_fixture(data, hold)
        self.open_blogger()
        self.select_blogger_platform('x')
        with self.page.expect_request('**/blogger/x/h-shared/page-1.json'):
            self.page.locator('#blRows .bl-name').first.tap()
        self.page.locator('[data-bl-back]').tap()
        data.update(new)
        with self.page.expect_request('**/meta.json?*'):
            self.click_blogger_platform('weibo')
        self.click_blogger_platform('x')
        self.expand_blogger_streaks()
        self.page.locator('#blRows .bl-name').first.tap()
        self.page.locator('[data-bl-back]').tap()
        self.click_blogger_platform('youtube')
        self.page.locator('.tabbar [data-view=channels]').tap()
        self.page.locator('.tabbar [data-view=blogger]').tap()
        recovery_meta[0].fulfill(json=new['meta.json'])
        self.page.get_by_text('B 包帖子', exact=True).first.wait_for()
        account_page[0].fulfill(json=old['blogger/x/h-shared/page-1.json'])
        self.page.wait_for_load_state('networkidle')
        self.assert_blogger_platform('youtube')
        self.assertTrue(self.page.locator('#blProfile').is_hidden())
        self.assertEqual(self.blogger_ids(), [f'youtube:{i:02}' for i in range(4)])
        self.assertEqual(request_count, 2)

    def test_blogger_recovery_reloads_the_selected_account(self):
        old = self.blogger_fixture(3, 0)
        new = self.blogger_fixture(3, 0, built_at=(NOW + timedelta(hours=1)).isoformat())
        data = dict(old)
        self.use_blogger_fixture(data)
        self.open_blogger()
        self.select_blogger_platform('x')
        data.update(new)
        key = 'blogger/x/h-shared/page-1.json'
        with self.page.expect_request(f'**/{key}?*'):
            self.page.locator('#blRows .bl-name').first.tap()
        self.page.locator('#blFoot [data-end=all]').wait_for()
        self.assertEqual(self.page.locator('#blProfile h2').inner_text(), 'shared')
        self.assert_blogger_platform('x')
        self.page.locator('[data-bl-back]').tap()
        self.assertTrue(self.page.locator('#blProfile').is_hidden())

    def test_blogger_persistent_mismatch_stops_then_manual_refresh_shows_real_empty(self):
        old = self.blogger_fixture(0, 2)
        new = self.blogger_fixture(0, 2, built_at=(NOW + timedelta(hours=1)).isoformat())
        data, requested = dict(old), []

        def record(route, key):
            requested.append(key)

        self.use_blogger_fixture(data, record)
        self.open()
        data['meta.json'] = new['meta.json']
        data['blogger/weibo/all/page-1.json'] = new['blogger/weibo/all/page-1.json']
        self.page.locator('.tabbar [data-view=blogger]').tap()
        foot = self.page.locator('#blFoot')
        foot.get_by_text('博主数据版本不一致。', exact=False).wait_for()
        self.click_blogger_platform('weibo')
        self.click_blogger_platform('x')
        self.page.wait_for_load_state('networkidle')
        self.assertEqual(requested.count('meta.json'), 2)
        self.assertTrue(foot.locator('.empty-plat').is_hidden())
        data.update(new)
        foot.locator('[data-bl-refresh]').tap()
        foot.locator('.empty-plat').wait_for()
        self.assert_blogger_platform('x')
        self.assertEqual(self.blogger_ids(), [])
        self.assertEqual(requested.count('meta.json'), 3)

    def test_blogger_offline_after_confirmed_mismatch_can_manually_recover(self):
        data = self.blogger_fixture(3, 0)
        new = self.blogger_fixture(3, 0, built_at=(NOW + timedelta(hours=1)).isoformat())
        self.page.add_init_script("Object.defineProperty(navigator, 'onLine', {get: () => !window.testOffline})")
        requested = []

        def offline(route, key):
            requested.append(key)
            if key == 'meta.json' and requested.count(key) == 2:
                self.page.evaluate('window.testOffline = true')
                route.abort('internetdisconnected')
                return True

        self.use_blogger_fixture(data, offline)
        self.open()
        data.update(new)
        self.page.locator('.tabbar [data-view=blogger]').tap()
        foot = self.page.locator('#blFoot')
        foot.get_by_text('网络断开了。', exact=False).wait_for()
        self.assertEqual(requested.count('meta.json'), 2)
        self.assertTrue(foot.locator('.empty-plat').is_hidden())
        self.page.evaluate('window.testOffline = false')
        foot.locator('[data-bl-refresh]').tap()
        foot.locator('[data-end=all]').wait_for()
        self.assertEqual(self.blogger_ids(), ['x:00', 'x:01', 'x:02'])
        self.assertEqual(requested.count('meta.json'), 3)

    def test_blogger_unversioned_index_does_not_trigger_recovery(self):
        data = self.blogger_fixture(3, 0)
        del data['bloggers.json']['blogger_revision']
        requested = []

        def record(route, key):
            requested.append(key)

        self.use_blogger_fixture(data, record)
        self.open_blogger()
        self.page.locator('#blFoot').get_by_text('没加载出来。', exact=False).wait_for()
        self.assertEqual(requested.count('meta.json'), 1)
        self.assertEqual(requested.count('bloggers.json'), 1)

    def test_blogger_pull_during_boot_does_not_leave_refreshing(self):
        meta = json.loads((self.out / 'data/meta.json').read_text())
        held = []
        self.page.route('**/data/meta.json*', lambda route: held.append(route))
        ptr = self.page.locator('#ptr')
        for first_status in (200, 503):
            with self.subTest(first_status=first_status):
                held.clear()
                with self.page.expect_request(lambda r: urlsplit(r.url).path.endswith('/data/meta.json')):
                    self.page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
                self.page.locator('.tabbar [data-view=blogger]').tap()
                self.swipe(160, 200, 160, 420)
                self.assertEqual(len(held), 1, '首屏未就绪，不发第二个请求')
                shown_while_busy = ptr.is_visible()
                held[0].fulfill(status=first_status, json=meta)
                self.page.wait_for_selector('#app:not([aria-busy])')
                self.assertTrue(ptr.is_hidden(), f'首屏结束后仍显示：{ptr.text_content()}')
                self.assertFalse(shown_while_busy, '没开始刷新，不应显示正在刷新')

                # 无论首读成功还是失败，下一次真正的下拉都应只刷新一次，结束后收起提示。
                with self.page.expect_request('**/data/meta.json?*', timeout=3000):
                    self.swipe(160, 200, 160, 420)
                self.assertEqual(len(held), 2)
                self.assertTrue(self.page.locator('#ptr.spin').is_visible())
                held[1].fulfill(json=meta)
                ptr.wait_for(state='hidden', timeout=3000)
                self.page.locator('#bloggerList .tweet').first.wait_for(timeout=3000)

    def test_blogger_old_empty_index_cannot_hide_new_platform(self):
        # 同一秒重新建站也不能把旧索引的「0 条」当成新版本已结束。
        data = self.blogger_fixture(0, 2)
        current = data['bloggers.json']
        data['bloggers.json'] = self.blogger_fixture(0, 0)['bloggers.json']
        self.use_blogger_fixture(data)
        self.open_blogger()
        foot = self.page.locator('#blFoot')
        foot.locator('.empty-plat, .load-err').wait_for()
        self.assertEqual(foot.locator('.empty-plat').count(), 0, '错版索引不是空平台')
        self.assertEqual(self.page.locator('#blRows .tweet').count(), 0)
        data['bloggers.json'] = current
        foot.locator('[data-bl-refresh]').click()
        foot.locator('[data-end=all]').wait_for()
        self.assertEqual(self.blogger_ids(), ['weibo:00', 'weibo:01'])
        self.page.locator('#bloggerList .bl-name').first.click()
        foot.locator('[data-end=all]').wait_for()
        self.assertEqual(self.blogger_ids(), ['weibo:00', 'weibo:01'])

    def test_blogger_deep_link_does_not_remember_stale_index_or_page(self):
        for path in ('bloggers.json', 'blogger/x/all/page-1.json'):
            with self.subTest(path=path):
                data = self.blogger_fixture(1, 0)
                data['id-index.json'] = {'x:00': path}
                data[path] = dict(data[path], blogger_revision='stale')
                self.use_blogger_fixture(data)
                # 直接打开新文档，不沿用上一子用例已经载入的 id-index。
                self.page.goto('about:blank')
                with self.page.expect_request(f'**/data/{path}*'):
                    self.open('#/item/x%3A00')
                self.page.wait_for_function(
                    "document.querySelector('#articleView').classList.contains('on')"
                    " || document.querySelector('#toast').textContent.includes('暂时没连上 · 重试')"
                )
                self.assertEqual(self.page.locator('#articleView.on').count(), 0, path)
                self.assertEqual(urlsplit(self.page.url).fragment, '')

    def test_blogger_older_refresh_response_cannot_reauthorize_old_page(self):
        old = self.blogger_fixture(39, 0, spread_handles=True)
        current = self.blogger_fixture(40, 0, built_at=(NOW + timedelta(hours=1)).isoformat(), spread_handles=True)
        held, requests = [], []
        data = dict(old)

        def hold_first_refresh(route, key):
            if key == 'meta.json' and requests and not held:
                held.append(route)
                return True
            return False

        self.use_blogger_fixture(data, hold_first_refresh)
        self.open_blogger()
        self.page.locator('#bloggerList .tweet, #bloggerList .bl-streak-bar').first.wait_for()
        requests.append(True)
        with self.page.expect_request('**/data/meta.json*'):
            self.swipe(160, 200, 160, 420)
        data.update(current)
        self.swipe(160, 200, 160, 420)
        self.page.wait_for_function("document.querySelector('#toast').textContent.includes('有新内容')")
        self.page.locator('#bloggerList .tweet, #bloggerList .bl-streak-bar').first.wait_for()
        with self.page.expect_response('**/data/meta.json*'):
            held[0].fulfill(json=old['meta.json'])
        self.page.wait_for_load_state('networkidle')
        # B 首页后端返回了 A 末页。若旧刷新覆盖 meta，这一页就会错误地被接受。
        path = 'blogger/x/all/page-2.json'
        data[path] = old[path]
        self.page.locator('#view-blogger .sub').evaluate('e => e.scrollTop = e.scrollHeight')
        self.page.locator('#blFoot .load-err, #blFoot [data-end=all]').wait_for()
        self.assertNotIn('x:38', self.blogger_ids(), 'B 首页后不得出现 A 的末页')
        self.assertTrue(self.page.locator('#blFoot [data-bl-refresh]').is_visible())
        data[path] = current[path]
        self.page.locator('#blFoot [data-bl-refresh]').click()
        self.assertTrue(self.scroll_to_end('#view-blogger .sub'))
        self.assertEqual(self.blogger_ids(), [f'x:{n:02}' for n in range(40)])

    def test_blogger_vanished_page_recovers_from_footer(self):
        data = self.blogger_fixture(39, 0)
        current = self.blogger_fixture(0, 3, built_at=(NOW + timedelta(hours=1)).isoformat())
        missing = []

        def switch_at_last_page(route, key):
            if key == 'blogger/x/all/page-2.json':
                missing.append(key)
                data.clear()
                data.update(current)
                route.fulfill(status=404, body='gone')
                return True
            return False

        self.use_blogger_fixture(data, switch_at_last_page)
        self.open_blogger()
        self.page.locator('#bloggerList .tweet, #bloggerList .bl-streak-bar').first.wait_for()
        self.page.locator('#view-blogger .sub').evaluate('e => e.scrollTop = e.scrollHeight')
        foot = self.page.locator('#blFoot')
        foot.locator('.load-err').wait_for()
        self.assertEqual(foot.locator('[data-bl-refresh]').count(), 1, '消失的页不能只有再试一次')
        foot.locator('[data-bl-refresh]').click()
        foot.locator('[data-end=all]').wait_for()
        self.assertEqual(missing, ['blogger/x/all/page-2.json'])
        self.assertEqual(self.blogger_ids(), ['weibo:00', 'weibo:01', 'weibo:02'])

    def test_blogger_submillisecond_order_across_platforms(self):
        data = self.blogger_fixture(1, 1)
        for row in data['bloggers.json']['items']:
            row['published_at'] = ('2026-11-15T10:00:00.000002+08:00' if row['id'] == 'x:00'
                                   else '2026-11-15T02:00:00.000001Z')
        self.use_blogger_fixture(data)
        self.open_blogger()
        self.page.locator('#blFoot [data-end=all]').wait_for()
        self.assertEqual(self.blogger_ids(), ['x:00', 'weibo:00'])

    def test_blogger_filter_change_cancels_slow_article_lookup(self):
        held = []

        def hold(route, key):
            if key == 'id-index.json' and not held:
                held.append(route)
                return True
            return False

        self.use_blogger_fixture({}, hold)
        self.open_blogger()
        self.page.locator('#bloggerList .tweet').first.wait_for()
        with self.page.expect_request('**/data/id-index.json*'):
            self.page.evaluate("location.hash = '#/item/cna-world%3A69'")
        self.click_blogger_platform('weibo')
        self.assert_blogger_platform('weibo')
        held[0].fallback()
        self.page.wait_for_timeout(400)
        self.assertEqual(self.page.locator('#articleView.on').count(), 0, '换了筛选后，慢回来的正文不再打开')
        self.assertEqual(urlsplit(self.page.url).fragment, '')
        self.assert_blogger_platform('weibo')

    def test_blogger_empty_all_has_no_post_page_requests(self):
        data = self.blogger_fixture(x_count=0, weibo_count=0)
        self.use_blogger_fixture(data)
        pages = []
        self.page.on('request', lambda r: pages.append(r.url) if '/data/blogger/' in r.url else None)
        self.open_blogger()
        self.page.locator('#bloggerList .empty-plat').wait_for()
        self.assertEqual(self.blogger_ids(), [])
        self.assertEqual(pages, [])

    def test_blogger_empty_platform_filter_excludes_other_platform_cards(self):
        self.open()
        self.page.locator('.tabbar [data-view=blogger]').click()
        cards = self.page.locator('#bloggerList .tweet')
        cards.first.wait_for()
        self.click_blogger_platform('weibo')
        self.page.locator('#bloggerList .empty-plat').get_by_text('微博', exact=False).wait_for()
        self.assertEqual(cards.count(), 0)

    def test_blogger_name_opens_person_feed_instead_of_article(self):
        self.open()
        self.page.locator('.tabbar [data-view=blogger]').click()
        cards = self.page.locator('#bloggerList .tweet')
        cards.first.wait_for()
        self.page.locator('#bloggerList .tweet[data-id="x-dotey:0"] .bl-name').click()
        self.page.locator('#blProfile:not([hidden])').wait_for()
        self.page.locator('#bloggerList [data-end=all]').wait_for()
        self.assertEqual(urlsplit(self.page.url).fragment, '')
        self.assertEqual(cards.evaluate_all('es => es.map(e => e.dataset.id)'), ['x-dotey:0'])

    def test_blogger_tab_real_empty_states(self):
        self.open()
        self.page.locator('.tabbar [data-view=blogger]').click()
        self.page.wait_for_selector('#bloggerList [data-end=all]')
        # 默认落「快刷」节奏 Tab（短社交），切「精读」可见长文；单平台切微博显示诚实空态
        self.assertGreaterEqual(self.page.locator('#bloggerList .tweet').count(), 1)
        self.page.locator('#btnBlFilter').click()
        self.page.locator('#actSheet.on [data-filter-plat="weibo"]').wait_for(state='visible')
        self.assertEqual(self.page.locator('#actSheet [data-filter-plat="zhihu"]').count(), 0)
        self.page.locator('#actSheet [data-filter-plat="weibo"]').click()
        self.page.wait_for_selector('#actSheet.on', state='detached')
        self.assertIn('还没有成功抓取过', self.page.locator('#bloggerList .empty-plat').inner_text())
        self.assert_blogger_platform('weibo')

    def test_v16_read_grey_font_sheets_and_no_red_ring(self):
        """2026-11-16 23:43 阿欢批 v16：读过变灰、详情字号可调、评论/分享底部半屏、博主 X 头像不加红圈"""
        self.open()
        row = self.page.locator('.ch-sec[data-ch=current] .feed-row').nth(1)
        rid = row.get_attribute('data-id')
        h3 = row.locator('h3')
        unread = h3.evaluate('e => getComputedStyle(e).color')
        row.click()
        self.page.wait_for_selector('#articleView.on')
        size = lambda: self.page.locator('#articleBody .art-text, #articleBody .t-body').first.evaluate('e => parseFloat(getComputedStyle(e).fontSize)')
        self.assertEqual(size(), 17)
        self.page.locator('#dFont').click()
        self.page.wait_for_selector('#aaPopover.on #aaFontInc')
        for _ in range(8):
            if self.page.locator('#aaFontInc').is_disabled():
                break
            self.page.locator('#aaFontInc').click()
        self.assertEqual(size(), 22)
        self.page.keyboard.press('Escape')
        self.page.wait_for_selector('#aaPopover.on', state='detached')
        self.assertTrue(self.page.locator('#dCmt').is_hidden(), '无公开评论文章隐藏空评论按钮')
        self.page.locator('#dShare').click()
        self.assertEqual(self.page.locator('#actSheet [data-act]').all_inner_texts()[:2], ['系统分享', '复制链接'])
        self.page.keyboard.press('Escape')
        self.page.locator('#btnBack').click()
        self.page.wait_for_timeout(300)
        row = self.page.locator(f'.ch-sec[data-ch=current] .feed-row[data-id="{rid}"]')
        self.assertTrue(row.evaluate('e => e.classList.contains("read")'), '读过的标记 read')
        self.assertNotEqual(row.locator('h3').evaluate('e => getComputedStyle(e).color'), unread, '读过变灰')
        self.page.reload()
        self.page.wait_for_selector('#app:not([aria-busy])')
        self.assertTrue(self.page.locator(f'.feed-row[data-id="{rid}"]').evaluate('e => e.classList.contains("read")'), '刷新后仍是已读')
        self.assertEqual(self.page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--rfs').trim()"), '22px', '字号记住')
        # 博主：筛选抽屉里选中的 X 平台图标不加红圈
        self.page.locator('.tabbar [data-view=blogger]').click()
        self.page.locator('#btnBlFilter').click()
        x = self.page.locator('#actSheet.on [data-filter-plat="x"]')
        x.wait_for(state='visible')
        on = x.locator('.pl.plat-ico')
        ring = on.evaluate("e => { const s = getComputedStyle(e); return [s.borderTopWidth, s.borderTopStyle, s.outlineStyle, s.boxShadow]; }")
        self.assertTrue(ring[0] == '0px' or ring[1] == 'none', ring)
        self.assertEqual(ring[2], 'none', ring)
        self.assertNotIn('rgb(2', ring[3].replace('rgba(0, 0, 0', ''), ring)
        self.assertEqual(self.page.locator('#actSheet [data-filter-plat="all"]').inner_text().strip(), '全部')
        self.page.locator('#actSheet [data-act="x"]').click()

    def video_state(self):
        return self.page.evaluate('''() => { const v = document.querySelector('#zoomStage video'); if (!v) return null;
          return {paused: v.paused, muted: v.muted, controls: v.controls, loop: v.loop, poster: v.poster, t: v.currentTime, rs: v.readyState}; }''')

    def test_video_player_mixed_media_swipe_and_error_fallback(self):
        self.open()
        self.page.locator('.tabbar [data-view=blogger]').click()
        card = self.page.locator('#bloggerList .tweet[data-id="x-dotey:0"]')
        card.wait_for()
        # 样页 A：帖内正文下面多格显示全部媒体（最多 4 格），点哪格从哪格开始看，不进正文
        grid = card.locator('.media-grid')
        self.assertEqual(card.locator('.thumb').count(), 0)
        self.assertEqual(grid.locator('.cell').count(), 3)
        self.assertLess(card.locator('.b-text').bounding_box()['y'], grid.bounding_box()['y'], '媒体在正文下面')
        self.assertLessEqual(grid.bounding_box()['width'], card.bounding_box()['width'] - 28, '多格在卡片内容宽度内排布')
        self.assertEqual(grid.evaluate("g => getComputedStyle(g).gridTemplateColumns.split(' ').length"), 3, '三格一行紧凑排布')
        grid.locator('.cell').nth(1).tap()
        self.page.wait_for_selector('#zoomView.on #zoomStage video')
        self.assertEqual(urlsplit(self.page.url).fragment, '', '点媒体不进正文')
        self.assertEqual(self.page.locator('#articleView.on').count(), 0)
        self.assertEqual(self.page.get_attribute('#zoomView', 'aria-label'), '查看图片和视频')
        self.assertEqual(self.page.inner_text('#zoomCount'), '2 / 3')
        s = self.video_state()
        self.assertTrue(s['controls'] and s['paused'] and not s['muted'] and s['poster'].endswith('/v1.png'), s)   # 不自动出声
        box = self.page.locator('#zoomStage video').bounding_box()
        cdp = self.context.new_cdp_session(self.page)
        for _ in range(2):   # 点在视频中间：不关闭查看器
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': box['x'] + box['width'] / 2, 'y': box['y'] + box['height'] / 2}]})
            cdp.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
            self.page.wait_for_timeout(200)
        self.assertTrue(self.page.is_visible('#zoomView'))
        self.page.evaluate("document.querySelector('#zoomStage video').play()")
        self.page.wait_for_function("(() => { const v = document.querySelector('#zoomStage video'); return v && v.currentTime > 0.3 && v.readyState >= 2; })()", timeout=8000)
        self.page.evaluate("window.__v = document.querySelector('#zoomStage video')")
        self.swipe(300, 400, 80, 400)   # 左滑到 GIF
        self.assertEqual(self.page.inner_text('#zoomCount'), '3 / 3')
        self.assertTrue(self.page.evaluate('window.__v.paused'))   # 离开即暂停
        self.page.wait_for_function("(() => { const v = document.querySelector('#zoomStage video'); return v && !v.paused && v.currentTime > 0.2; })()", timeout=8000)
        s = self.video_state()
        self.assertTrue(s['muted'] and s['loop'] and not s['controls'], s)
        self.swipe(300, 400, 80, 400)   # 循环到第一张图
        self.assertEqual(self.page.inner_text('#zoomCount'), '1 / 3')
        self.assertEqual(self.page.locator('#zoomStage > img').count(), 1)
        self.page.locator('#zoomClose').tap()
        self.assertFalse(self.page.is_visible('#zoomView'))
        # 坏地址：保留封面，给原帖链接
        bad = self.page.locator('#bloggerList .tweet[data-id="x-simonw:1"] .media-grid .cell.is-vid')
        bad.scroll_into_view_if_needed()
        bad.tap()
        self.page.wait_for_selector('#zoomStage .zoom-fail a')
        self.assertEqual(self.page.get_attribute('#zoomStage .zoom-fail a', 'href'), 'https://x.com/simonw/status/1')
        self.assertEqual(self.page.locator('#zoomStage .zoom-fail img').count(), 1)
        # 普通图片：点一下仍然关闭
        self.page.locator('#zoomClose').tap()

    def test_telegram_article_plays_video_opens_photo_and_links_unsupported(self):
        self.open('#/item/tnews365%3A8')
        article = self.page.locator('#articleView.on #articleBody')
        self.assertEqual(article.get_by_text('在电报查看无法内播的视频').get_attribute('href'), 'https://t.me/tnews365/8')
        article.locator('.media-grid .cell.is-vid').tap()
        video = self.page.locator('#zoomStage video')
        video.evaluate('v => v.play()')
        self.page.wait_for_function("document.querySelector('#zoomStage video').currentTime > 0.3")
        self.page.locator('#zoomNext').tap()
        self.assertEqual(self.page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/p0.png')
        self.page.wait_for_function("document.querySelector('#zoomStage > img').naturalWidth > 0")

    def test_zoom_bar_buttons_do_not_close_viewer_on_touch(self):
        self.open()
        self.page.locator('.tabbar [data-view=blogger]').click()
        self.page.locator('#bloggerList .tweet[data-id="x-dotey:0"] .cell').first.tap()
        self.page.wait_for_selector('#zoomView.on #zoomStage > img')
        self.page.locator('#zoomNext').tap()
        self.assertTrue(self.page.is_visible('#zoomView'))
        self.assertEqual(self.page.inner_text('#zoomCount'), '2 / 3')

    def test_tab_switch_keeps_channel_scroll_and_hidden_views_are_inert(self):
        self.open()
        current = self.page.locator('#channelRoot')
        current.evaluate('e => e.scrollTop = 700')
        self.page.wait_for_timeout(100)
        before = current.evaluate('e => e.scrollTop')
        self.page.locator('.tabbar [data-view=hot]').tap()
        self.assertFalse(self.page.locator('#view-channels').is_visible())
        self.assertEqual(self.page.locator('#view-channels').evaluate('e => getComputedStyle(e).pointerEvents'), 'none')
        self.page.locator('.tabbar [data-view=channels]').tap()
        self.assertTrue(self.page.locator('#view-channels').is_visible())
        self.assertEqual(current.evaluate('e => e.scrollTop'), before)

    def test_one_icon_set_iconfont_everywhere(self):
        # v2（item:677 e9755）：功能图标全部内联 Lucide 24×24、stroke-width="1.6"、round 端点线性 SVG；平台标志只走 .pl 微标
        self.open()
        self.page.locator('.tabbar [data-view=blogger]').click()
        self.page.wait_for_selector('#bloggerList .tweet')
        stray = self.page.evaluate("[...document.querySelectorAll('svg')].filter(s => !s.classList.contains('ico') && !s.parentElement.classList.contains('pl')).map(s => s.outerHTML.slice(0, 80))")
        self.assertEqual(stray, [])
        self.assertGreater(self.page.locator('svg.ico').count(), 10)
        self.assertGreater(self.page.locator('svg.ch-ico').count(), 4)
        self.page.locator('#btnBlFilter').click()
        self.page.locator('#actSheet.on [data-filter-plat]').first.wait_for(state='visible')
        self.assertGreater(self.page.locator('#actSheet [data-filter-plat] .pl').count(), 1)
        self.page.locator('#actSheet [data-act="x"]').click()
        bad = self.page.evaluate("""() => [...document.querySelectorAll('svg.ico')]
            .filter(s => s.getAttribute('viewBox') !== '0 0 24 24'
                || s.getAttribute('fill') !== 'none'
                || s.getAttribute('stroke') !== 'currentColor'
                || s.getAttribute('stroke-width') !== '1.6'
                || s.getAttribute('stroke-linecap') !== 'round'
                || s.getAttribute('stroke-linejoin') !== 'round'
                || /#[0-9a-fA-F]{3,8}/.test(s.outerHTML))
            .map(s => s.outerHTML.slice(0, 100))""")
        self.assertEqual(bad, [])

    def test_refresh_icon_does_not_spin_backwards(self):
        self.open()
        svg = self.page.locator('#btnRefresh svg')
        self.assertEqual(svg.evaluate('e => getComputedStyle(e).transitionDuration'), '0s')   # 平时没有过渡：去掉 .spin 不会倒转
        self.page.locator('#btnRefresh').click()
        self.assertEqual(svg.evaluate('e => getComputedStyle(e).transitionDuration'), '0.28s')

    def test_reduced_motion_zeroes_durations(self):
        ctx = self.browser.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True, reduced_motion='reduce')
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.route('**/*', self.page_route)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        self.assertEqual(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--duration-slow').trim()"), '0ms')

    def test_bento_tall_article_image_does_not_overlap_text(self):
        self.page.set_viewport_size({'width': 1024, 'height': 900})
        self.open()
        self.page.locator('.ch-sec[data-ch=current] .feed-row').first.click()
        body = self.page.locator('#articleView.on #articleBody')
        body.evaluate('''e => e.insertAdjacentHTML('beforeend', '<div class="art-blocks"><figure class="b-img"><img src="https://img.test/tall.svg"></figure><p>图后文字</p></div>')''')
        self.page.locator('.art-blocks .b-img img[src$="tall.svg"]').evaluate('''async img => {
            img.src = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="300"></svg>');
            await img.decode();
        }''')
        image, paragraph = body.locator('.art-blocks').last.evaluate('''e => [
            e.querySelector('img').getBoundingClientRect().bottom,
            e.querySelector('p').getBoundingClientRect().top]''')
        self.assertLessEqual(image, paragraph)

    def test_bento_escape_closes_zoom_then_article(self):
        self.open()
        self.page.locator('.ch-sec[data-ch=current] .feed-row:not(.noimg) h3').first.click()
        self.page.locator('#articleBody img[data-zoom]').first.click()
        self.page.wait_for_selector('#zoomView.on')
        self.page.keyboard.press('Escape')
        self.assertEqual(self.page.locator('#zoomView.on').count(), 0)
        self.assertEqual(self.page.locator('#articleView.on').count(), 1)
        self.page.keyboard.press('Escape')
        self.assertEqual(self.page.locator('#articleView.on').count(), 0)

    def test_bento_search_shortcut_preserves_search_under_article(self):
        self.page.set_viewport_size({'width': 1024, 'height': 900})
        self.serve_pre_merge_then_current()
        self.open()
        self.page.keyboard.press('Control+k')
        query = self.page.locator('#q')
        query.fill('搜索换版用例')
        self.page.locator('#search-panel [data-search-hit]').first.click()
        self.page.wait_for_selector('#articleView.on')
        for shortcut in ('Control+k', 'Meta+k'):
            self.page.keyboard.press(shortcut)
            self.assertEqual(query.input_value(), '搜索换版用例')
            self.assertFalse(query.evaluate('el => document.activeElement === el'))
        self.page.keyboard.press('Escape')
        self.assertTrue(query.is_visible())
        self.assertEqual(query.input_value(), '搜索换版用例')

    def test_bento_search_button_cannot_reset_a_query_behind_article(self):
        self.page.set_viewport_size({'width': 1440, 'height': 900})
        self.serve_pre_merge_then_current()
        self.open()
        button = self.page.locator('#btnSearch')
        button.click()
        query = self.page.locator('#q')
        query.fill('搜索换版用例')
        hits = self.page.locator('#search-panel [data-search-hit]')
        hits.first.click()
        self.page.wait_for_selector('#articleView.on')
        button.click()
        self.assertEqual(query.input_value(), '搜索换版用例')
        self.assertEqual(self.page.locator('#search-panel.on').count(), 0)
        self.page.keyboard.press('Escape')
        hits.first.wait_for()
        self.page.keyboard.press('Control+k')
        self.assertEqual(query.input_value(), '搜索换版用例')
        self.assertTrue(hits.first.is_visible())

    def test_bento_short_screen_can_collapse_and_scroll_hero_sources(self):
        for width, height in ((320, 540), (382, 618), (402, 874)):
            with self.subTest(width=width, height=height):
                self.page.set_viewport_size({'width': width, 'height': height})
                self.open()
                card = self.page.locator('.ch-sec[data-ch=current] .feed-row').first
                card.evaluate('''el => {
                    el.querySelector('.dup')?.remove();
                    el.insertAdjacentHTML('beforeend', RebangLib.dupHTML({
                        merged: Array.from({length: 8}, (_, i) => ({id: 'other:' + i,
                            source_id: 'other-' + i, source_name: '合成来源 ' + i, title: '合成标题 ' + i}))
                    }));
                }''')
                toggle = card.locator('[data-dup-toggle]')
                toggle.click()
                self.assertTrue(toggle.evaluate('''e => {
                    const b = e.getBoundingClientRect();
                    return e.contains(document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2));
                }'''), '展开后的收起按钮必须仍可点击')
                sources = card.locator('.dup-list')
                self.assertGreater(sources.evaluate('e => e.clientHeight'), 0)
                toggle.click()
                self.assertEqual(toggle.get_attribute('aria-expanded'), 'false')

    def test_channel_first_screen_has_no_hot_block_and_rail_keeps_hot_state(self):
        # 方案 M 差距 2：频道首屏 100% 还给新闻流，不再有首屏热搜导流块；热搜只走左轨 / 底栏专属入口，往返保留所选榜单
        self.page.set_viewport_size({'width': 1440, 'height': 900})
        day = (NOW - timedelta(days=1)).date().isoformat()
        self.page.route('**/data/hotsearch/index.json*', lambda route: route.fulfill(json={'dates': [{'date': day}]}))
        self.page.route(f'**/data/hotsearch/{day}.json*', lambda route: route.fulfill(json=hotsearch()))
        self.open()
        self.assertEqual(self.page.locator('.bento-hot, [data-go-hot]').count(), 0)
        first = self.page.locator('#channelRoot .ch-sec[data-ch=current] > :not(.desc):not([hidden])').first
        self.assertTrue(first.evaluate("e => e.matches('.banner-wrap, .feed, .note')"), '首屏第一块就是新闻内容')
        self.page.locator('.desk-nav [data-desk-view=hot]').click()
        self.page.locator('#view-hot [data-hot=zhihu]').click()
        self.page.locator('.desk-nav [data-desk-view=channels]').click()
        self.page.locator('.desk-nav [data-desk-view=hot]').click()
        self.page.wait_for_selector('#view-hot.on')
        self.assertEqual(self.page.locator('#view-hot [data-hot].on').get_attribute('data-hot'), 'zhihu')

    def test_bento_hero_keeps_expanded_source_names_visible(self):
        self.open()
        self.page.locator('.ch-sec[data-ch=current] .feed-row').first.evaluate('''el => {
            el.insertAdjacentHTML('beforeend', RebangLib.dupHTML({
                merged: [{id: 'other:1', source_id: 'other', source_name: '合成来源', title: '合成标题'}]
            }));
        }''')
        card = self.page.locator('.ch-sec[data-ch=current] .feed-row').first
        for width in (390, 744, 1440):
            self.page.set_viewport_size({'width': width, 'height': 900})
            card.locator('[data-dup-toggle]').click()
            self.assertTrue(card.locator('.dup-row .src').is_visible(), f'{width}px 应保留来源名')
            card.locator('[data-dup-toggle]').click()

    def test_v17_bento_dawn_multidevice_pills_and_shortcuts(self):
        # 1. 手机端（402×874 与 382×618）：横滑频道胶囊点击直切，无横向溢出
        for w, h in ((402, 874), (382, 618)):
            self.page.set_viewport_size({'width': w, 'height': h})
            self.open()
            pills = self.page.locator('#chBar [data-ch-pill]')
            self.assertEqual(pills.count(), 5)
            self.assertEqual(self.page.locator('#chBar .ch-pill.on').get_attribute('data-ch-pill'), 'current')
            pills.nth(1).click()
            self.page.wait_for_timeout(150)
            self.assertEqual(self.page.locator('#channelRoot').get_attribute('data-cur'), 'finance')
            self.assertEqual(self.page.locator('#chBar .ch-pill.on').get_attribute('data-ch-pill'), 'finance')
            self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), w)
        # 2. 折叠展开竖屏（669×902）与 iPad mini（744×1133）：手机单列流零溢出
        for w, h in ((669, 902), (744, 1133)):
            self.page.set_viewport_size({'width': w, 'height': h})
            self.open()
            self.assertGreaterEqual(self.page.locator('#app').bounding_box()['width'], w - 1)
            self.assertEqual(self.page.locator('.bento-hot').count(), 0, '首屏不再有热搜块')
            first_row = self.page.locator('.ch-sec[data-ch=current] .feed-row').first.bounding_box()
            self.assertLessEqual(first_row['width'], w)
            self.assertLessEqual(self.page.evaluate('document.documentElement.scrollWidth'), w)
        # 3. 桌面端（1440×900）：左栏 232px + 中栏 344px + 右栏 1fr 书页 + 快捷键
        self.page.set_viewport_size({'width': 1440, 'height': 900})
        self.open()
        self.assertGreaterEqual(self.page.locator('#app').bounding_box()['width'], 1438)
        self.assertTrue(self.page.locator('#paneNav').is_visible())
        self.assertAlmostEqual(self.page.locator('#paneNav').bounding_box()['width'], 232.0, delta=2.0)
        self.assertTrue(self.page.locator('.desk-nav').is_visible())
        self.assertFalse(self.page.locator('.tabbar').is_visible())
        self.assertEqual(self.page.locator('.bento-hot').count(), 0, '首屏不再有热搜块')
        first_desk_row = self.page.locator('.ch-sec[data-ch=current] .feed-row').first.bounding_box()
        self.assertAlmostEqual(first_desk_row['width'], 343.0, delta=3.0)
        self.page.locator('.desk-nav [data-desk-view=hot]').click()
        self.assertTrue(self.page.locator('#view-hot').evaluate('e => e.classList.contains("on")'))
        self.page.locator('.desk-nav [data-desk-view=channels]').click()
        self.page.locator('.ch-sec[data-ch=current] .feed-row').first.click()
        self.page.wait_for_selector('#articleView.on')
        self.page.keyboard.press('Escape')
        self.page.wait_for_timeout(200)
        self.assertFalse(self.page.locator('#articleView').evaluate('e => e.classList.contains("on")'))
        self.page.keyboard.press('Control+k')
        self.page.wait_for_selector('#search-panel.on')

    def test_touch_targets_44px_and_no_overlap_across_viewports(self):
        """4 视口（桌面 / 折叠展开 / 常规手机 / 折叠外屏）深浅双模下，热区 ≥44×44px 且相邻零重叠。"""
        check_js = """() => {
            const visible = el => {
                if (!el) return false;
                const r = el.getBoundingClientRect();
                const cs = getComputedStyle(el);
                return r.width > 0 && r.height > 0 && cs.display !== 'none' && cs.visibility !== 'hidden';
            };
            const hitBox = el => {
                const r = el.getBoundingClientRect();
                const cs = getComputedStyle(el, '::after');
                const w = parseFloat(cs.width) || 0;
                const h = parseFloat(cs.height) || 0;
                const cx = r.left + r.width / 2;
                const cy = r.top + r.height / 2;
                return {
                    hasAfter: cs.content !== 'none',
                    bg: cs.backgroundColor,
                    w, h,
                    hostW: r.width, hostH: r.height,
                    left: cx - w / 2, right: cx + w / 2,
                    top: cy - h / 2, bottom: cy + h / 2,
                };
            };
            const top = ['#settingsEntry', '#btnRefresh', '#btnMarkAllRead', '#btnThemeMob']
                .map(sel => {
                    const el = document.querySelector(sel);
                    return visible(el) ? { sel, ...hitBox(el) } : null;
                }).filter(Boolean);
            const tabs = Array.from(document.querySelectorAll('.tabbar button'))
                .filter(visible)
                .map((el, i) => ({ sel: `.tabbar button[${i}]`, ...hitBox(el) }));
            const overlaps = [];
            const pairCheck = arr => {
                for (let i = 0; i < arr.length; i++) {
                    for (let j = i + 1; j < arr.length; j++) {
                        const ox = Math.min(arr[i].right, arr[j].right) - Math.max(arr[i].left, arr[j].left);
                        const oy = Math.min(arr[i].bottom, arr[j].bottom) - Math.max(arr[i].top, arr[j].top);
                        if (ox > 0.5 && oy > 0.5) overlaps.push([arr[i].sel, arr[j].sel, ox, oy]);
                    }
                }
            };
            pairCheck(top);
            pairCheck(tabs);
            return {
                overflowX: document.documentElement.scrollWidth > window.innerWidth,
                top, tabs, overlaps,
            };
        }"""
        for w, h in ((1280, 800), (669, 840), (390, 844), (390, 660)):
            for scheme in ('light', 'dark'):
                with self.subTest(width=w, height=h, scheme=scheme):
                    self.page.emulate_media(color_scheme=scheme)
                    self.page.set_viewport_size({'width': w, 'height': h})
                    self.open()
                    res = self.page.evaluate(check_js)
                    self.assertFalse(res['overflowX'], f'{w}×{h} {scheme} 不得横向溢出')
                    self.assertEqual(res['overlaps'], [], f'{w}×{h} {scheme} 热区存在重叠: {res["overlaps"]}')
                    self.assertGreaterEqual(len(res['top']), 2)
                    for t in res['top'] + res['tabs']:
                        self.assertTrue(t['hasAfter'], f'{t["sel"]} 缺少 ::after 触控热区')
                        self.assertEqual(t['bg'], 'rgba(0, 0, 0, 0)', f'{t["sel"]} ::after 必须透明')
                        self.assertGreaterEqual(t['w'], 43.9, f'{t["sel"]} 热区宽度不足 44px: {t["w"]}')
                        self.assertGreaterEqual(t['h'], 43.9, f'{t["sel"]} 热区高度不足 44px: {t["h"]}')
                    if w < 768:
                        self.assertEqual(len(res['tabs']), 5)
                        for tb in res['tabs']:
                            self.assertGreaterEqual(tb['hostH'], 44.0)


if __name__ == '__main__':
    unittest.main()
