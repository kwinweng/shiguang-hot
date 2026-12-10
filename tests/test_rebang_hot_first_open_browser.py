"""热搜页「打开就是今天」的浏览器回归样本，全部用合成数据。

2026-12-10 线上：#view-hot 外层挂着 data-hot-day="now"，点击委托按 closest('[data-hot-day]') 找日期，
点热搜页任何非链接处（空白、抓取时间那行、名次数字、到底提示）都被当成「选了 now 这天」，
去拉 hotsearch/now.json → 404 →「这天没有存下热搜」、日期一个都不亮，切走再回来也一直这样。

边界：首次打开、点空白/说明/名次/到底提示、切到别的页再回来、今天没数据、只有往日、
日期列表为空、带奇怪 hash 直接进站，390 / 1280。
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
TODAY = '2026-12-08'
NOT_SAVED = '这天没有存下热搜'


def _hot(prefix, n=12):
    return {'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': [
        {'id': 'baidu', 'name': '百度热搜', 'status': 'ok', 'fetched_at': NOW.isoformat(),
         'items': [{'rank': i + 1, 'title': f'{prefix}热搜 {i + 1}', 'url': f'https://hot.test/{prefix}/{i}', 'hot': 1000 - i}
                   for i in range(n)]}]}


class HotFirstOpenBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'
        news = [{'id': f'bbc-world:{n}', 'kind': 'news', 'channel': 'current', 'source_id': 'bbc-world', 'source_name': 'BBC World',
                 'title': f'合成新闻 {n}', 'summary': '合成摘要。', 'url': f'https://example.test/n/{n}',
                 'published_at': f'2026-12-08T02:{20 - n:02d}:00Z', 'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False}
                for n in range(5)]
        (in_dir / 'ingest.json').write_text(json.dumps({'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(),
                                                        'items': news}), encoding='utf-8')
        (in_dir / 'hotsearch.json').write_text(json.dumps(_hot('今天')), encoding='utf-8')
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width, *, dates=(TODAY, '2026-12-07'), current='ok', hash_=''):
        """dates=None：index.json 404；current='empty' 今天 0 个来源，'fail' hotsearch.json 500。"""
        mobile = width < 600
        ctx = self.browser.new_context(viewport={'width': width, 'height': 844 if mobile else 900},
                                       is_mobile=mobile, has_touch=mobile, timezone_id='Asia/Shanghai')
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(5000)
        page.clock.set_fixed_time(NOW)
        errors, asked = [], []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            if rel.startswith('data/hotsearch'):
                asked.append(rel)
            if rel == 'data/hotsearch.json' and current == 'empty':
                return route.fulfill(json={'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': []})
            if rel == 'data/hotsearch.json' and current == 'fail':
                return route.fulfill(status=500, body='')
            if rel == 'data/hotsearch/index.json':
                if dates is None:
                    return route.fulfill(status=404, body='')
                return route.fulfill(json={'schema': 'rebang.hotsearch-index/1', 'dates': [{'date': d} for d in dates]})
            if rel.startswith('data/hotsearch/') and rel.endswith('.json'):
                day = rel.rsplit('/', 1)[1][:-5]
                if dates and day in dates:
                    return route.fulfill(json=_hot(day))
                return route.fulfill(status=404, body='')
            path = self.out / rel
            route.fulfill(status=200 if path.is_file() else 404, body=path.read_bytes() if path.is_file() else b'',
                          content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html' + hash_)
        page.wait_for_selector('#app:not([aria-busy])')
        page.asked = asked
        return page

    def _tab(self, page, view):
        mobile = page.viewport_size['width'] < 960
        page.locator(f'.tabbar [data-view={view}]' if mobile else f'.desk-nav [data-desk-view={view}]').click()
        page.wait_for_selector(f'#view-{view}.on')

    def _state(self, page):
        page.wait_for_function("() => document.querySelector('#hotDates') && !document.querySelector('#hotHost').textContent.includes('正在加载')")
        page.wait_for_timeout(150)  # 换日期时 fetch 落地后才重画，留一拍
        return page.evaluate("""() => ({
            on: [...document.querySelectorAll('#hotDates .chip.on')].map(e => e.textContent),
            rows: document.querySelectorAll('#hotHost .hot-list li').length,
            first: document.querySelector('#hotHost .hot-list li a')?.textContent || '',
            text: document.querySelector('#hotHost').textContent})""")

    def _assert_today(self, page, rows=12):
        st = self._state(page)
        self.assertEqual(st['on'], ['今天'], '「今天」要亮着')
        self.assertNotIn(NOT_SAVED, st['text'])
        self.assertEqual(st['rows'], rows)
        if rows:
            self.assertIn('今天热搜 1', st['first'])
        return st

    def test_first_open_selects_today_and_renders_list(self):
        for width in (390, 1280):
            with self.subTest(width=width):
                page = self._open(width)
                self._tab(page, 'hot')
                self._assert_today(page)
                self.assertFalse(page.evaluate("document.querySelector('#view-hot').hasAttribute('data-hot-day')"),
                                 '外层容器不能挂 data-hot-day')

    def test_clicking_non_link_spots_keeps_today(self):
        """线上根因：点空白、抓取时间说明、名次数字、到底提示，都不能把日期换成别的。"""
        for width in (390, 1280):
            with self.subTest(width=width):
                page = self._open(width)
                self._tab(page, 'hot')
                self._assert_today(page)
                for target in ('#hotHost', '#hotSub', '#view-hot', '#hotHost .hot-note', '#hotHost .hot-top',
                               '#hotHost .hot-list li', '#hotHost [data-end]'):
                    loc = page.locator(target).first
                    self.assertEqual(loc.count(), 1, target)
                    loc.dispatch_event('click')
                    page.wait_for_timeout(100)
                    self._assert_today(page)
                self.assertFalse(any('/now.json' in a for a in page.asked), page.asked)

    def test_reopen_after_other_views_shows_today(self):
        for width in (390, 1280):
            with self.subTest(width=width):
                page = self._open(width)
                self._tab(page, 'hot')
                self._assert_today(page)
                page.locator('#hotHost').dispatch_event('click')
                for view in ('channels', 'blogger', 'favorites'):
                    self._tab(page, view)
                    self._tab(page, 'hot')
                    self._assert_today(page)

    def test_today_has_no_data(self):
        for current in ('empty', 'fail'):
            with self.subTest(current=current):
                page = self._open(390, current=current)
                self._tab(page, 'hot')
                st = self._assert_today(page, rows=0)
                self.assertIn('热搜暂时没加载出来', st['text'])

    def test_only_older_days_and_switch_back_to_today(self):
        page = self._open(1280, dates=('2026-12-07', '2026-12-06'))
        self._tab(page, 'hot')
        self._assert_today(page)
        page.locator('#hotDates [data-hot-day="2026-12-07"]').click()
        page.wait_for_function("() => document.querySelector('#hotDates .chip.on')?.textContent === '12月7日'")
        st = self._state(page)
        self.assertEqual(st['rows'], 12)
        self.assertIn('2026-12-07热搜 1', st['first'])
        page.locator('#hotHost').dispatch_event('click')  # 点空白也不丢「往日」这一天
        self.assertEqual(self._state(page)['on'], ['12月7日'])
        page.locator('#hotDates [data-hot-day=""]').click()
        self._assert_today(page)

    def test_empty_or_missing_date_list(self):
        for dates in ((), None):
            with self.subTest(dates=dates):
                page = self._open(390, dates=dates)
                self._tab(page, 'hot')
                self._assert_today(page)
                self.assertEqual(page.locator('#hotDates .chip').count(), 1, '只剩「今天」一个日期')

    def test_reload_and_odd_hash_go_straight_to_today(self):
        for hash_ in ('#/hot', '#/now', '#/'):
            with self.subTest(hash_=hash_):
                page = self._open(390, hash_=hash_)
                self._tab(page, 'hot')
                self._assert_today(page)
                page.locator('#hotHost').dispatch_event('click')
                page.reload()
                page.wait_for_selector('#app:not([aria-busy])')
                self._tab(page, 'hot')
                self._assert_today(page)


if __name__ == '__main__':
    unittest.main()
