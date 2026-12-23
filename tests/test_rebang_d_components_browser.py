"""D「醒目饱满」第二笔（组件形态）的浏览器红队样本，全部用合成数据。

边界：3 行以上的超长标题、没有图、竖长图、0 条热搜、全部来源正常、某天简报没生成、
文章详情滚到底不被「浮条 + 上一条/下一条」挡住、收藏切换时底块和 aria-label 跟着变、
空状态和列表到底，390 / 1440 深浅双模。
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
TALL = '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="900"><rect width="100%" height="100%" fill="#888"/></svg>'


def _news(n, title, **extra):
    return {'id': f'bbc-world:{n}', 'kind': 'news', 'channel': 'current', 'source_id': 'bbc-world', 'source_name': 'BBC World',
            'title': title, 'summary': '合成摘要，用来看两行摘要。' * 4, 'body': '合成正文段落，用来把详情撑长。\n\n' * 30,
            'url': f'https://example.test/n/{n}', 'published_at': f'2026-12-08T02:{20 - n:02d}:00Z',
            'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, **extra}


def _brief(day_ok):
    item = {'item_id': 'bbc-world:1', 'source_type': 'blogger', 'author': '甲', 'platform': '微博', 'platform_id': 'weibo',
            'published_at': '2026-12-08T01:00:00Z', 'title_zh': '题', 'summary_zh': '要点', 'url': 'https://example.test/b'}
    doc = {'schema': 'rebang.brief/1', 'date': '2026-12-07', 'timezone': 'Asia/Shanghai', 'generated_at': '2026-12-07T06:08:00+08:00',
           'model': 'synthetic', 'read_minutes': 2, 'short_lead': '导语', 'overview': '总览。',
           'groups': [{'id': 'a', 'name': '收藏', 'items': [item]}], 'channels': []}
    index = {'schema': 'rebang.brief-index/1', 'timezone': 'Asia/Shanghai', 'today': '2026-12-08', 'latest_date': '2026-12-07',
             'degraded': not day_ok, 'dates': [{'date': '2026-12-08', 'has_data': day_ok}, {'date': '2026-12-07', 'has_data': True}],
             'latest': {'date': '2026-12-07', 'generated_at': '2026-12-07T06:08:00+08:00', 'short_lead': '导语', 'blogger_count': 1,
                        'channel_count': 0, 'read_minutes': 2}}
    return index, doc


class DComponentsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'
        news = [_news(0, LONG), _news(1, '没有图的新闻'), _news(2, '竖长图新闻', image={'url': 'https://img.test/tall.svg', 'width': 300, 'height': 900})]
        news += [_news(n, f'合成新闻 {n}') for n in range(3, 8)]
        (in_dir / 'ingest.json').write_text(json.dumps({'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(),
                                                        'items': news}), encoding='utf-8')
        (in_dir / 'hotsearch.json').write_text(json.dumps({'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': [
            {'id': 'baidu', 'name': '百度热搜', 'status': 'ok', 'fetched_at': NOW.isoformat(), 'items': []}]}), encoding='utf-8')
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width, *, scheme='light', health=None, brief_ok=True, meta_fail=False):
        mobile = width < 600
        ctx = self.browser.new_context(viewport={'width': width, 'height': 844 if mobile else 900}, color_scheme=scheme,
                                       is_mobile=mobile, has_touch=mobile, timezone_id='Asia/Shanghai')
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(5000)
        page.clock.set_fixed_time(NOW)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        index, doc = _brief(brief_ok)

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                return route.fulfill(body=TALL, content_type='image/svg+xml')
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            if meta_fail and rel == 'data/meta.json':
                return route.fulfill(status=500, body='')
            if rel == 'data/search-index.json':   # 这份合成构建跳过了 _run_archive，不生成搜索索引；给合法 200 空索引
                meta = json.loads((self.out / 'data/meta.json').read_text(encoding='utf-8'))
                return route.fulfill(json={'schema': 'rebang.search-index/1', 'publication_id': meta['publication_id'], 'entries': []})
            if rel == 'data/brief/index.json':
                return route.fulfill(json=index)
            if rel.startswith('data/brief/'):
                return route.fulfill(json=doc)
            if health is not None and rel == 'data/health.json':
                return route.fulfill(json=health)
            if health is not None and rel == 'data/meta.json':
                meta = json.loads((self.out / rel).read_text(encoding='utf-8'))
                bad = sum(r['status'] in ('failed', 'login_expired', 'stale') for r in health['sources'])
                meta['health_summary'] = {'total': len(health['sources']), 'issues': bad}
                return route.fulfill(json=meta)
            path = self.out / rel
            route.fulfill(status=200 if path.is_file() else 404, body=path.read_bytes() if path.is_file() else b'',
                          content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream')

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        return page

    def _tab(self, page, view):
        mobile = page.viewport_size['width'] < 960
        page.locator(f'.tabbar [data-view={view}]' if mobile else f'.desk-nav [data-desk-view={view}]').click()
        page.wait_for_selector(f'#view-{view}.on')

    def box(self, locator):
        return locator.evaluate('e => { const b = e.getBoundingClientRect(); const s = getComputedStyle(e); return [b.width, b.height, s.borderTopLeftRadius]; }')

    def test_news_card_shape_long_title_no_image_tall_image(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self._open(width)
                card = page.locator('.feed-row', has_text='超长标题').first
                self.assertEqual(card.evaluate('e => getComputedStyle(e).borderTopLeftRadius'), '0px')
                h3 = card.locator('h3')
                is_lead = card.evaluate('e => e.classList.contains("is-lead")')
                self.assertLessEqual(h3.bounding_box()['height'], (30 * 3 + 2) if is_lead else (22 * 2 + 2), '超长标题受行数上限约束')
                self.assertTrue(h3.evaluate('e => e.scrollHeight > e.clientHeight'), '样本确实触发省略截断')
                noimg = page.locator('.feed-row.noimg', has_text='没有图的新闻')
                self.assertEqual(noimg.locator('.thumb').count(), 0)
                tall_row = page.locator('.feed-row', has_text='竖长图新闻')
                if tall_row.locator('.thumb').count() > 0 and tall_row.locator('.thumb').is_visible():
                    tall = tall_row.locator('.thumb')
                    self.assertEqual(self.box(tall)[:2], [72, 72], '竖长图裁进右侧 72×72 直角小方图，不撑高列表')
                    self.assertEqual(self.box(tall)[2], '0px')
                else:
                    self.assertLess(tall_row.bounding_box()['height'], 180, '竖长图卡片不撑高列表')
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), width)

    def test_card_favorite_badge_and_label_follow_state(self):
        for scheme in ('light', 'dark'):
            with self.subTest(scheme=scheme):
                page = self._open(390, scheme=scheme)
                page.locator('.feed-row h3', has_text='没有图的新闻').click()
                page.wait_for_selector('#articleView.on')
                fav = page.locator('#dFav')
                self.assertEqual(fav.evaluate('e => getComputedStyle(e).backgroundColor'), 'rgba(0, 0, 0, 0)', '没收藏时没有底块')
                fav.click()
                page.wait_for_timeout(300)
                self.assertEqual(fav.get_attribute('aria-pressed'), 'true')
                self.assertEqual(fav.get_attribute('aria-label'), '取消收藏')
                self.assertEqual(self.box(fav), [40, 40, '0px'])
                self.assertNotEqual(fav.evaluate('e => getComputedStyle(e).backgroundColor'), 'rgba(0, 0, 0, 0)')
                fav.click()
                page.mouse.move(2, 2)
                page.wait_for_timeout(300)
                self.assertEqual((fav.get_attribute('aria-pressed'), fav.get_attribute('aria-label')), ('false', '收藏'))
                self.assertEqual(fav.evaluate('e => getComputedStyle(e).backgroundColor'), 'rgba(0, 0, 0, 0)')

    def test_detail_bar_favorite_badge(self):
        page = self._open(390)
        page.locator('.feed-row h3', has_text='没有图的新闻').click()
        page.wait_for_selector('#articleView.on')
        self.assertEqual(page.locator('#artCh').inner_text(), 'BBC World', '顶栏中间写来源名')
        btn = page.locator('#dFav')
        btn.click()
        page.wait_for_timeout(300)
        self.assertEqual((btn.get_attribute('aria-pressed'), btn.get_attribute('aria-label')), ('true', '取消收藏'))
        self.assertEqual(self.box(btn), [40, 40, '0px'])
        btn.click()
        page.wait_for_timeout(300)
        self.assertEqual(btn.get_attribute('aria-label'), '收藏')
        self.assertEqual(btn.evaluate('e => getComputedStyle(e).backgroundColor'), 'rgba(0, 0, 0, 0)')

    def test_detail_last_line_clears_bar_and_nav(self):
        for width in (390, 1440):
            for size in (14, 26):
                with self.subTest(width=width, font=size):
                    page = self._open(width)
                    page.evaluate(f"document.documentElement.style.setProperty('--rfs', '{size}px')")
                    page.locator('.feed-row h3', has_text='合成新闻 4').click()
                    page.wait_for_selector('#articleView.on #dBar #artNav:not([hidden]) .art-nav-btn')
                    page.locator('#articleBody').evaluate('e => { e.scrollTop = e.scrollHeight; }')
                    page.wait_for_timeout(100)
                    got = page.evaluate('''() => {
                      const body = document.querySelector('#articleBody').getBoundingClientRect();
                      const ps = [...document.querySelectorAll('#articleBody p, #articleBody .d-src')].filter(e => e.offsetParent);
                      const last = ps[ps.length - 1].getBoundingClientRect().bottom;
                      const dock = document.querySelector('#dDock').getBoundingClientRect();
                      const bar = document.querySelector('#dBar').getBoundingClientRect();
                      const nav = document.querySelector('#dBar #artNav .art-nav-btn').getBoundingClientRect();
                      const barStyle = getComputedStyle(document.querySelector('#dBar'));
                      return {
                        last, bodyBottom: body.bottom, dockTop: dock.top, barTop: bar.top, barBottom: bar.bottom,
                        barH: Math.round(bar.height), barRadius: barStyle.borderTopLeftRadius,
                        navInBar: nav.top >= bar.top && nav.bottom <= bar.bottom && nav.left >= bar.left && nav.right <= bar.right,
                      };
                    }''')
                    self.assertLessEqual(got['bodyBottom'], got['dockTop'] + 0.5, '正文滚区完全落在实底托盘上方')
                    self.assertLessEqual(got['last'], got['dockTop'], '最后一行在实底托盘与 6 钮底栏之上')
                    self.assertTrue(got['navInBar'], '上下篇翻篇钮已并入 .d-bar 内部')
                    self.assertEqual(got['barH'], 46 if width >= 768 else 52)
                    self.assertEqual(got['barRadius'], '0px')

    def test_zero_hot_items_has_no_list_or_end(self):
        page = self._open(390)
        self._tab(page, 'hot')
        page.locator('#hotHost .hot-empty').wait_for()
        self.assertEqual(page.locator('#hotHost .hot-list, #hotHost [data-end]').count(), 0)
        self.assertEqual(page.locator('#hotHost .pin-rk').count(), 0, '没有数据就不出置顶')

    def test_all_sources_ok_hides_health_capsule_and_counts_real_values(self):
        rows = [{'id': f's{i}', 'name': f'来源 {i}', 'status': 'ok', 'group': '时事'} for i in range(5)]
        health = {'schema': 'rebang.source-health/1', 'generated_at': NOW.isoformat(), 'sources': rows}
        page = self._open(390, health=health)
        self.assertEqual(page.locator('#settingsEntry').inner_text().strip(), '', '顶栏只有齿轮，不显示数字')
        page.locator('#settingsEntry').click()
        page.locator('[data-open-subs]').click()
        page.locator('#healthBody .sub-filters').wait_for()
        pills = page.locator('[data-sub-filter]').evaluate_all(
            'els => els.map(e => [e.dataset.subFilter, e.querySelector(".sub-filter-count").textContent, e.getAttribute("aria-pressed")])'
        )
        self.assertEqual(pills, [['all', '5', 'true'], ['issue', '0', 'false'], ['ok', '5', 'false']])
        marks = page.locator('.sub-row .health-mark').evaluate_all('els => els.map(e => [e.dataset.tone, e.querySelector("svg").getAttribute("class")])')
        self.assertEqual({tuple(m) for m in marks}, {('ok', 'ico ico-ok')})

    def test_health_tones_have_distinct_shapes(self):
        rows = [{'id': 'a', 'name': 'A', 'status': 'failed'}, {'id': 'b', 'name': 'B', 'status': 'stale'},
                {'id': 'c', 'name': 'C', 'status': 'empty'}, {'id': 'd', 'name': 'D', 'status': 'ok'}]
        page = self._open(1440, health={'schema': 'rebang.source-health/1', 'generated_at': NOW.isoformat(), 'sources': rows})
        page.locator('#navSubsBtn').click()
        page.locator('#healthBody .sub-filters').wait_for()
        icons = page.evaluate('''() => [...document.querySelectorAll('#healthBody .health-mark')].map(e => [e.dataset.tone, e.querySelector('svg').getAttribute('class')])''')
        self.assertEqual(icons, [['bad', 'ico ico-fail'], ['warn', 'ico ico-warn'], ['other', 'ico ico-history'], ['ok', 'ico ico-ok']],
                         '排序：需处理 → 变慢 → 其他 → 正常，每类图标形状不同')

    def test_missing_brief_day_and_topic_system_bold(self):
        page = self._open(390, brief_ok=False)
        self._tab(page, 'brief')
        page.locator('#view-brief .overview-card').wait_for()
        chip = page.locator('[data-brief-date="2026-12-08"]')
        self.assertTrue(chip.is_disabled(), '没生成的那天不可点')
        self.assertEqual(page.locator('#briefDegraded').count(), 1)
        self.assertEqual(page.locator('.ov-day').inner_text(), '07')
        self.assertEqual(page.locator('.ov-day').evaluate('e => getComputedStyle(e).fontSize'), '44px')
        # 主题名「收藏」每个字都在数黑体字库里，也用系统粗体
        h3 = page.locator('.topic-bar h3')
        self.assertFalse(h3.evaluate("e => getComputedStyle(e).fontFamily.includes('ShuHei')"))
        self.assertEqual((h3.evaluate('e => getComputedStyle(e).fontSize'), h3.evaluate('e => getComputedStyle(e).fontWeight')), ('18px', '800'))

    def test_search_empty_state_and_clear(self):
        page = self._open(390)
        page.locator('#btnSearch').click()
        page.locator('[data-search-input]').fill('完全不存在的词')
        empty = page.locator('#search-panel [data-search-empty]')
        empty.wait_for()
        self.assertIn('没找到相关内容', empty.inner_text())
        page.locator('[data-search-clear]').click()
        self.assertEqual(page.locator('[data-search-input]').input_value(), '')
        self.assertTrue(page.locator('[data-search-input]').evaluate('e => e === document.activeElement'))

    def test_boot_failure_shows_error_state_and_retry(self):
        page = self._open(390, meta_fail=True)
        state = page.locator('#channelRoot [data-empty="error"]')
        state.wait_for()
        self.assertIn('没加载出来', state.inner_text())
        self.assertEqual(state.locator('button').bounding_box()['height'], 44)


if __name__ == '__main__':
    unittest.main()
