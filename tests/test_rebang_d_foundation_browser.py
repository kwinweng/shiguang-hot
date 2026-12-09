"""D「醒目饱满」第一笔的浏览器红队样本，全部用合成数据。

边界：数黑体加载失败（断网）、字库外的频道名、超长标题、芯片选中后平台色块取反色、
没有图标的新平台、热搜三家平台图标、底栏 / 左轨 52×32 选中胶囊，390 / 1440 深浅双模。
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
LONG = '超长标题' + '欧洲央行宣布维持利率不变并暗示明年可能进一步放宽货币政策' * 6
PLATS = (('telegram', 'tnews365'), ('x', 'karpathy'), ('blog', 'ruanyifeng'), ('jike', 'j1'), ('weibo', 'linfcstmr'),
         ('wechat', 'MacTalk'), ('youtube', 'yt1'))


def _news(n, title, channel='current'):
    return {'id': f'bbc-world:{n}', 'kind': 'news', 'channel': channel, 'source_id': 'bbc-world', 'source_name': 'BBC World',
            'title': title, 'summary': '合成摘要。', 'body': '合成正文。\n\n' * 5, 'url': f'https://example.test/n/{n}',
            'published_at': f'2026-12-08T02:{20 - n:02d}:00Z', 'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False}


def _post(n, platform, handle):
    return {'id': f'{platform}-p:{n}', 'kind': 'post', 'channel': None, 'source_id': f'{platform}-p', 'source_name': '合成博主',
            'title': '', 'summary': f'合成帖子 {n}。', 'body': f'合成帖子 {n}。', 'url': f'https://example.test/p/{n}',
            'published_at': f'2026-12-08T01:{40 - n:02d}:00Z', 'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False,
            'blogger': {'platform': platform, 'handle': handle, 'display_name': f'合成博主{n}', 'avatar': None}}


class DFoundationBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'
        news = [_news(0, LONG)] + [_news(n, f'合成新闻 {n}') for n in range(1, 5)] + [_news(9, '科技合成新闻', 'tech-ai')]
        posts = [_post(i, *PLATS[i]) for i in range(len(PLATS))]
        for name, producer, items in (('ingest', 'ingest', news), ('bloggers', 'bloggers', posts)):
            (in_dir / f'{name}.json').write_text(json.dumps({'schema': 'rebang.items/1', 'producer': producer,
                                                             'generated_at': NOW.isoformat(), 'items': items}), encoding='utf-8')
        row = lambda p, i: {'rank': i + 1, 'title': f'合成热搜 {i}', 'url': f'https://example.test/{p}/{i}', 'hot_score': 100 - i}
        (in_dir / 'hotsearch.json').write_text(json.dumps({'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': [
            {'id': pid, 'name': name, 'status': 'ok', 'fetched_at': NOW.isoformat(), 'items': [row(pid, i) for i in range(3)]}
            for pid, name in (('baidu', '百度热搜'), ('zhihu', '知乎热榜'), ('bilibili', 'B 站热搜'))]}), encoding='utf-8')
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width, *, scheme='dark', font_ok=True, extra_platform=None):
        mobile = width < 600
        ctx = self.browser.new_context(viewport={'width': width, 'height': 844 if mobile else 900}, color_scheme=scheme,
                                       is_mobile=mobile, has_touch=mobile, timezone_id='Asia/Shanghai')
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(5000)
        page.clock.set_fixed_time(NOW)
        errors, font_hits = [], []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            if rel.startswith('fonts/'):
                font_hits.append(f'{rel}?{url.query}')
                if not font_ok:
                    return route.abort('internetdisconnected')
            path = self.out / rel
            body = path.read_bytes() if path.is_file() else b''
            if extra_platform and rel == 'data/bloggers.json':
                data = json.loads(body)
                data['platforms'].append(extra_platform)
                body = json.dumps(data).encode()
            route.fulfill(status=200 if path.is_file() else 404, body=body,
                          content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        page.font_hits = font_hits
        return page

    def _tab(self, page, view):
        mobile = page.viewport_size['width'] < 960
        page.locator(f'.tabbar [data-view={view}]' if mobile else f'.desk-nav [data-desk-view={view}]').click()
        page.wait_for_selector(f'#view-{view}.on')

    def test_shuhei_loads_from_build_and_titles_use_it(self):
        page = self._open(390)
        self.assertTrue(page.evaluate("document.fonts.load('700 24px ShuHei').then(f => f.length === 1)"))
        self.assertRegex(page.font_hits[0], r'^fonts/shuhei\.woff2\?v=[0-9a-f]{10}$', '构建产物里带版本号的字体能加载')
        title = page.locator('.brand-site')
        self.assertTrue(title.evaluate("e => getComputedStyle(e).fontFamily.startsWith('ShuHei')"))
        self.assertEqual(title.evaluate('e => getComputedStyle(e).fontSize'), '24px')
        # 数黑体不进正文、摘要、按钮
        self.assertEqual(page.locator('.feed-row .sh, button.sh, .sum.sh').count(), 0)

    def test_font_failure_falls_back_to_system_bold(self):
        for scheme in ('dark', 'light'):
            with self.subTest(scheme=scheme):
                page = self._open(390, scheme=scheme, font_ok=False)
                page.wait_for_function("document.fonts.status === 'loaded'")
                self.assertFalse(page.evaluate("document.fonts.check('700 24px ShuHei')"))
                title = page.locator('.brand-site')
                self.assertEqual(title.evaluate('e => getComputedStyle(e).fontWeight'), '700', '断网时标题是系统粗体')
                box = title.bounding_box()
                self.assertGreater(box['width'], 60)
                self.assertGreater(box['height'], 20)
                self.assertTrue(page.font_hits, '字体请求确实被拦下')

    def test_out_of_subset_title_is_whole_system_bold(self):
        page = self._open(390)
        self._tab(page, 'blogger')
        name = page.locator('#chName')
        self.assertEqual((name.inner_text(), name.get_attribute('class')), ('博主', 'chname sh'))
        self._tab(page, 'channels')
        page.locator('#chBar [data-ch-pill="tech-ai"]').click()
        page.wait_for_function("document.querySelector('#chName').textContent === '科技与 AI'")
        self.assertEqual(name.get_attribute('class'), 'chname sh-off', '字库外的「科技与 AI」整段不套数黑体')
        self.assertEqual(name.evaluate('e => getComputedStyle(e).fontWeight'), '700')
        self.assertFalse(name.evaluate("e => getComputedStyle(e).fontFamily.includes('ShuHei')"))

    def test_long_title_clamps_without_overflow(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self._open(width)
                h3 = page.locator('.feed-row h3', has_text='超长标题').first
                self.assertEqual(h3.evaluate('e => getComputedStyle(e).fontWeight'), '700')
                self.assertEqual(h3.evaluate('e => getComputedStyle(e).fontSize'), '17px')
                self.assertLessEqual(h3.bounding_box()['height'], 25 * 3 + 1, '最多 3 行')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)

    def test_selected_chip_inverts_platform_tile(self):
        # 浅色下推特是黑色块，选中后芯片变黑，图标换成白色块；深色反过来
        for scheme, normal, selected in (('light', 'rgb(20, 22, 26)', 'rgb(243, 245, 248)'), ('dark', 'rgb(243, 245, 248)', 'rgb(20, 22, 26)')):
            with self.subTest(scheme=scheme):
                page = self._open(390, scheme=scheme)
                self._tab(page, 'blogger')
                tile = page.locator('#platChips [data-plat=x] .pl')
                self.assertEqual(tile.evaluate('e => getComputedStyle(e).backgroundColor'), normal)
                self.assertEqual(tile.bounding_box()['width'], 20)
                page.locator('#platChips [data-plat=x]').click()
                page.wait_for_selector('#platChips [data-plat=x].on')
                self.assertEqual(tile.evaluate('e => getComputedStyle(e).backgroundColor'), selected)
                chip_bg = page.locator('#platChips [data-plat=x]').evaluate('e => getComputedStyle(e).backgroundColor')
                self.assertNotEqual(chip_bg, selected, '色块和芯片底色分得开')
                # 7 个平台芯片、头像角标都有图标
                self.assertEqual(page.locator('#platChips .bl-chip .pl').count(), 7)
                self.assertEqual(page.locator('#platChips [data-plat=all] .pl').count(), 0, '「全部」不带图标')
                badge = page.locator('#blRows .ch-badge').first
                self.assertEqual((badge.bounding_box()['width'], badge.evaluate('e => getComputedStyle(e).borderRadius')), (18, '50%'))

    def test_unknown_platform_shows_text_only(self):
        extra = {'id': 'mastodon', 'name': '长毛象', 'login': False, 'icon': 'icons/mastodon.svg', 'connected': False, 'count': 0,
                 'status': None, 'reason': None, 'last_ok_at': None, 'accounts': []}
        page = self._open(390, extra_platform=extra)
        self._tab(page, 'blogger')
        chip = page.locator('#platChips [data-plat=mastodon]')
        self.assertEqual(chip.inner_text().strip(), '长毛象')
        self.assertEqual(chip.locator('.pl, svg, img').count(), 0)
        chip.click()
        page.wait_for_selector('#platChips [data-plat=mastodon].on')
        page.locator('#chBtn').click()
        drop = page.locator('#dropList [data-drop-plat=mastodon]')
        self.assertEqual(drop.locator('.pl, svg.plat-ico').count(), 0)

    def test_hot_tabs_have_platform_icons(self):
        for scheme in ('dark', 'light'):
            with self.subTest(scheme=scheme):
                page = self._open(390, scheme=scheme)
                self._tab(page, 'hot')
                page.wait_for_selector('.hot-tabs .pl')
                tiles = page.locator('.hot-tabs .pl')
                self.assertEqual(tiles.evaluate_all('els => els.map(e => e.dataset.pl)'), ['baidu', 'zhihu', 'bilibili'])
                self.assertEqual({(b['width'], b['height']) for b in (tiles.nth(i).bounding_box() for i in range(3))}, {(18, 18)})

    def test_any_brief_topic_is_system_bold(self):
        # 主题名由模型每天现写：哪怕每个字都在数黑体字库里，也统一用系统粗体
        topics = ('收藏', '热搜 2026', 'AI 与工程实践', '𠮷😀')
        page = self._open(390)
        got = page.evaluate("""topics => {
          const item = {item_id: 'a:1', source_type: 'blogger', author: '甲', platform: '微博', platform_id: 'weibo',
            published_at: '2026-12-08T01:00:00Z', title_zh: '题', summary_zh: '要点', url: 'https://example.test/1'};
          const doc = {schema: 'rebang.brief/1', timezone: 'Asia/Shanghai', short_lead: '导语', date: '2026-12-08', generated_at: '2026-12-08T06:08:00+08:00', overview: '总览', channels: [],
            groups: topics.map((name, i) => ({id: 'g' + i, name, items: [item]}))};
          const index = {schema: 'rebang.brief-index/1', timezone: 'Asia/Shanghai', today: '2026-12-08', latest_date: '2026-12-08', dates: [{date: '2026-12-08', has_data: true}]};
          const box = document.createElement('div');
          box.innerHTML = RebangBrief.briefHTML(index, doc, '2026-12-08');
          document.body.append(box);
          return [...box.querySelectorAll('.topic-bar h3')].map(e => {
            const s = getComputedStyle(e); return [e.textContent, s.fontFamily.includes('ShuHei'), Number(s.fontWeight) >= 700]; });
        }""", list(topics))
        self.assertEqual(got, [[t, False, True] for t in topics])

    def test_stale_warning_does_not_cover_rail_icon(self):
        page = self._open(1440)
        page.clock.set_fixed_time(datetime(2026, 12, 9, 12, tzinfo=timezone.utc))
        page.reload()
        page.wait_for_selector('#healthEntry.is-warn')
        icon = page.locator('.health-entry-ico').bounding_box()
        text = page.locator('.health-entry-count').bounding_box()
        rail = page.locator('#top').bounding_box()
        self.assertGreaterEqual(text['y'], icon['y'] + icon['height'])
        self.assertGreaterEqual(text['x'], rail['x'])
        self.assertLessEqual(text['x'] + text['width'], rail['x'] + rail['width'])

    def test_smallest_reading_size_keeps_13px_floor(self):
        page = self._open(390)
        sizes = page.evaluate("""() => {
          document.documentElement.style.setProperty('--rfs', '14px');
          const box = document.createElement('div'); box.className = 'article-body';
          box.innerHTML = '<div class="quote"><div class="t-body">引</div></div><div class="comment"><div class="t-body">评</div></div><div class="orig on">原</div><p class="q-text">文</p>';
          document.body.append(box);
          return [...box.querySelectorAll('.t-body, .orig, .q-text')].map(e => parseFloat(getComputedStyle(e).fontSize));
        }""")
        self.assertGreaterEqual(min(sizes), 13)

    def test_selected_nav_is_blue_capsule(self):
        for width, sel in ((390, '.tabbar button.on'), (1440, '.desk-nav button.on')):
            for scheme in ('dark', 'light'):
                with self.subTest(width=width, scheme=scheme):
                    page = self._open(width, scheme=scheme)
                    on = page.locator(sel)
                    svg = on.locator('svg')
                    box = svg.bounding_box()
                    self.assertEqual((box['width'], box['height']), (52, 32))
                    primary = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--primary').trim()")
                    rgb = page.evaluate('c => { const d = document.createElement("i"); d.style.color = c; document.body.append(d); const v = getComputedStyle(d).color; d.remove(); return v; }', primary)
                    self.assertEqual(on.evaluate('e => getComputedStyle(e).color'), rgb)
                    self.assertNotEqual(svg.evaluate('e => getComputedStyle(e).backgroundColor'), 'rgba(0, 0, 0, 0)')
                    off = page.locator(sel.replace('.on', ':not(.on)')).first.locator('svg')
                    self.assertEqual(off.evaluate('e => getComputedStyle(e).backgroundColor'), 'rgba(0, 0, 0, 0)')


if __name__ == '__main__':
    unittest.main()
