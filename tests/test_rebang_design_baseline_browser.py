"""界面设计底线 7 处改动的浏览器回归，全部用合成数据。

边界样本：超长无空格标题、只有 1 条热搜、空主题与空简报、站内已没有的条目、没有热评的帖子、
收藏增删来回、重点与普通焦点图、390 / 1440 宽深浅双模。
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
LONG = 'SuperLongUnbrokenTitle' * 12
SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="675"><rect width="100%" height="100%" fill="#fff"/></svg>'
OLD_COPY = ('站内详情', '原链直达', '补位', '频道重点速览', '独立紧凑列表', '整点管线', '返回频道流', '今日总览', '✦', '→')

# 可见文字的字号与对比度；背景含图片或渐变的跳过，禁用的日期不算
AUDIT = '''() => {
  const cv = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
  const px = s => { cv.clearRect(0,0,1,1); cv.fillStyle = s; cv.fillRect(0,0,1,1); const d = cv.getImageData(0,0,1,1).data; return [d[0],d[1],d[2],d[3]/255]; };
  const mix = (a, b) => [0,1,2].map(i => a[i]*a[3] + b[i]*(1-a[3]));
  const lum = c => { const f = c.map(v => { v /= 255; return v <= .03928 ? v/12.92 : ((v+.055)/1.055)**2.4; }); return .2126*f[0]+.7152*f[1]+.0722*f[2]; };
  const small = [], faint = []; let n = 0;
  for (const e of document.querySelectorAll('body *')) {
    const text = [...e.childNodes].filter(x => x.nodeType === 3).map(x => x.textContent.trim()).join('');
    if (!text || !e.checkVisibility({visibilityProperty: true, opacityProperty: true}) || e.closest(':disabled')) continue;
    const b = e.getBoundingClientRect();
    if (b.width < 3 || b.height < 3 || b.bottom < 0 || b.top > innerHeight || b.right < 0 || b.left > innerWidth) continue;
    n++;
    // D 方案：最小 13px，只有底栏文字和「译」角标允许 11（DESIGN.md 第 3 节）
    const cs = getComputedStyle(e), size = parseFloat(cs.fontSize), badge = e.matches('.tabbar b, .mt-badge');
    if (size < (badge ? 11 : 13)) small.push([e.className || e.tagName, size, text.slice(0, 12)]);
    const layers = []; let skip = false;
    for (let x = e; x; x = x.parentElement) { const q = getComputedStyle(x); if (q.backgroundImage !== 'none') skip = true; const p = px(q.backgroundColor); layers.push(p); if (p[3] > .99) break; }
    if (skip || e.closest('.hero, .banner-wrap')) continue;
    let bg = [255,255,255]; for (const p of layers.reverse()) bg = mix(p, bg);
    const l = [lum(mix(px(cs.color), bg)), lum(bg)].sort((a, b) => b - a), c = (l[0]+.05)/(l[1]+.05);
    if (c < 4.5) faint.push([e.className || e.tagName, c.toFixed(2), text.slice(0, 12)]);
  }
  return {n, small, faint, overflow: document.documentElement.scrollWidth > innerWidth};
}'''


def _news(n, title, **extra):
    return {
        'id': f'bbc-world:{n}', 'kind': 'news', 'channel': 'current', 'source_id': 'bbc-world', 'source_name': 'BBC World',
        'title': title, 'summary': '合成摘要，用来看层级。', 'body': '合成正文，用来把页面撑长。\n\n' * 30,
        'url': f'https://example.test/news/{n}', 'published_at': f'2026-12-08T02:{20 - n:02d}:00Z',
        'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False, **extra,
    }


def _post(n, **blogger):
    return {
        'id': f'weibo-x:{n}', 'kind': 'post', 'channel': None, 'source_id': 'weibo-x', 'source_name': '陈栖迟',
        'title': '', 'summary': f'合成帖子 {n}。', 'body': f'合成帖子 {n}。', 'url': f'https://example.test/post/{n}',
        'published_at': f'2026-12-08T01:{40 - n:02d}:00Z', 'fetched_at': NOW.isoformat(), 'lang': 'zh', 'translated': False,
        'blogger': {'platform': 'weibo', 'handle': '1000001', 'display_name': '陈栖迟', 'avatar': None,
                    'metrics': {'reply': 2, 'repost': 1, 'like': 9}, **blogger},
    }


def _brief_item(item_id, title):
    return {'item_id': item_id, 'source_type': 'blogger', 'author': '陈栖迟', 'platform': '微博', 'platform_id': 'weibo',
            'published_at': '2026-12-08T01:00:00Z', 'title_zh': title, 'summary_zh': '合成要点。', 'url': f'https://example.test/out/{item_id[-1]}'}


BRIEF = {
    'schema': 'rebang.brief/1', 'date': '2026-12-08', 'timezone': 'Asia/Shanghai', 'generated_at': '2026-12-08T06:08:00+08:00',
    'model': 'synthetic', 'read_minutes': 2, 'short_lead': '合成导语。', 'overview': '合成总览第一句。合成总览第二句。',
    'groups': [
        {'id': 'a', 'name': '工具与工程', 'items': [_brief_item('weibo-x:1', '站内还有的条目'), _brief_item('gone:9', '站内已经没有的条目')]},
        {'id': 'b', 'name': '产品与生活', 'items': [_brief_item('weibo-x:2', LONG)]},
        {'id': 'c', 'name': '空主题', 'items': []},
    ],
    'channels': [{**_brief_item(f'bbc-world:{n}', f'频道条目 {n}'), 'source_type': 'channel', 'channel': '时事', 'source_name': 'BBC World'} for n in (1, 2)],
}
BRIEF_INDEX = {
    'schema': 'rebang.brief-index/1', 'timezone': 'Asia/Shanghai', 'today': '2026-12-08', 'latest_date': '2026-12-08', 'degraded': False,
    'dates': [{'date': '2026-12-08', 'has_data': True}, {'date': '2026-12-07', 'has_data': False}],
    'latest': {'date': '2026-12-08', 'generated_at': '2026-12-08T06:08:00+08:00', 'short_lead': '合成导语。', 'blogger_count': 3, 'channel_count': 2, 'read_minutes': 2},
}


class DesignBaselineBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'
        image = {'url': 'https://img.test/a.svg', 'width': 1200, 'height': 675}
        news = [_news(0, '普通焦点图', image=image), _news(1, '第二张焦点图', image=image), _news(2, LONG)]
        news += [_news(n, f'合成新闻 {n}') for n in range(3, 9)]
        hot = {'display_name': '知微见著', 'handle': 'a', 'like': 186, 'is_hot': True, 'text': '合成热评。', 'published_at': '2026-12-08T01:50:00Z'}
        posts = [_post(1, comments=[hot, {**hot, 'display_name': '极客早茶', 'is_hot': False, 'like': 3}]), _post(2)]
        row = lambda p, i, title: {'rank': i + 1, 'title': title, 'url': f'https://example.test/{p}/{i}', 'hot_score': 4900000 - i * 1000}
        boards = {
            'baidu': ('百度热搜', [row('baidu', i, f'合成热搜 {i}') for i in range(20)]),
            'zhihu': ('知乎热榜', [row('zhihu', 0, '只有一条')]),
            'bilibili': ('B 站热搜', [row('bilibili', 0, LONG), row('bilibili', 1, '第二条')]),
        }
        for name, producer, items in (('ingest', 'ingest', news), ('bloggers', 'bloggers', posts)):
            (in_dir / f'{name}.json').write_text(json.dumps({'schema': 'rebang.items/1', 'producer': producer, 'generated_at': NOW.isoformat(), 'items': items}), encoding='utf-8')
        (in_dir / 'hotsearch.json').write_text(json.dumps({'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': [
            {'id': pid, 'name': name, 'status': 'ok', 'fetched_at': NOW.isoformat(), 'items': items} for pid, (name, items) in boards.items()]}), encoding='utf-8')
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width, *, scheme='light', brief=BRIEF):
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

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                return route.fulfill(body=SVG, content_type='image/svg+xml')
            if url.netloc == 'example.test':
                return route.fulfill(body='外站', content_type='text/html; charset=utf-8')
            if url.netloc != 'rebang.test':
                return route.abort()
            if url.path.endswith('/brief/index.json'):
                return route.fulfill(json=BRIEF_INDEX)
            if url.path.endswith('/brief/2026-12-08.json'):
                return route.fulfill(json=brief)
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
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

    def _css(self, locator, prop):
        return locator.evaluate('(e, p) => getComputedStyle(e)[p]', prop)

    def test_hot_list_is_one_card_with_tappable_rows(self):
        page = self._open(1440)
        self._tab(page, 'hot')
        rows = page.locator('#view-hot .hot-list li')
        rows.first.wait_for()
        self.assertEqual(rows.count(), 20)
        self.assertEqual(page.locator('#view-hot .hot-list').count(), 1)
        self.assertEqual(self._css(page.locator('.hot-list'), 'borderTopLeftRadius'), '18px')  # D 方案卡片圆角 18
        self.assertNotEqual(self._css(page.locator('.hot-list'), 'boxShadow'), 'none')
        for prop, want in (('boxShadow', 'none'), ('borderLeftWidth', '0px'), ('borderTopWidth', '1px'), ('backgroundColor', 'rgba(0, 0, 0, 0)')):
            self.assertEqual(self._css(rows.nth(3), prop), want, prop)
        boxes = rows.evaluate_all('els => els.map(e => { const b = e.getBoundingClientRect(); return [b.height, b.bottom]; })')
        self.assertGreaterEqual(min(h for h, _ in boxes), 44)
        # D 方案行高 52（DESIGN 第 5 节），1440×900 首屏能完整看到 13 条以上
        self.assertGreaterEqual(sum(bottom <= 900 for _, bottom in boxes), 13)
        self.assertEqual(set(rows.locator('a').evaluate_all('els => els.slice(0, 12).map(a => Math.round(a.getBoundingClientRect().height))')), {52})
        # D 方案（DESIGN 第 5、9 节）：排名用数黑体，前三品牌蓝、其余弱文字色，取代 PR #175 的「前三不用蓝色」
        self.assertEqual(self._css(rows.nth(1).locator('.rk'), 'color'), 'rgb(24, 104, 219)')
        self.assertNotEqual(self._css(rows.nth(4).locator('.rk'), 'color'), 'rgb(24, 104, 219)')
        self.assertTrue(rows.nth(1).locator('.rk').evaluate("e => getComputedStyle(e).fontFamily.startsWith('ShuHei')"))
        with page.expect_popup() as popup:
            rows.nth(1).locator('a').click()
        self.assertEqual(popup.value.url, 'https://example.test/baidu/1')

    def test_hot_single_row_and_long_title_at_390(self):
        page = self._open(390)
        self._tab(page, 'hot')
        rows = page.locator('#view-hot .hot-list li')
        page.locator('[data-hot=zhihu]').click()
        page.wait_for_function("() => document.querySelectorAll('#view-hot .hot-list li').length === 1")
        self.assertGreaterEqual(rows.first.bounding_box()['height'], 44)
        page.locator('[data-hot=bilibili]').click()
        page.wait_for_function("() => document.querySelectorAll('#view-hot .hot-list li').length === 2")
        self.assertTrue(rows.first.evaluate('e => e.scrollWidth <= e.clientWidth'), '超长标题换行，不被卡片裁掉')
        label = rows.first.locator('.lbl').bounding_box()
        card = page.locator('.hot-list').bounding_box()
        self.assertLessEqual(label['x'] + label['width'], card['x'] + card['width'])

    def test_brief_groups_copy_and_item_clicks(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self._open(width)
                self.assertEqual(page.locator('#briefEntry').count(), 0)   # 2026-12-10：首页不放简报横条
                self._tab(page, 'brief')
                view = page.locator('#view-brief')
                view.locator('.overview-card').wait_for()
                text = view.inner_text()
                for old in (*OLD_COPY, '空主题'):
                    self.assertNotIn(old, text)
                self.assertEqual(view.locator('.brief-cards').count(), 2, '空主题不留空卡')
                self.assertEqual(view.locator('.channel-list').count(), 1)
                # DESIGN 第 9 节：简报条目各自成卡（圆角 18、四边 1px 描边、卡片阴影），不再一组一卡；仍没有左侧彩条
                for sel in ('.brief-card', '.channel-row'):
                    self.assertNotEqual(self._css(view.locator(sel).first, 'boxShadow'), 'none')
                    self.assertEqual(self._css(view.locator(sel).first, 'borderLeftWidth'), '1px')
                    self.assertEqual(self._css(view.locator(sel).first, 'borderTopWidth'), '1px')
                    self.assertEqual(self._css(view.locator(sel).first, 'borderTopLeftRadius'), '18px')
                self.assertTrue(view.locator('.brief-card').nth(2).evaluate('e => e.scrollWidth <= e.clientWidth'))
                self.assertEqual(view.locator('.brief-action-hint').all_inner_texts(), ['打开原文'])
                view.locator('.brief-card').first.click()
                page.wait_for_selector('#articleView.on')
                page.locator('#btnBack').click()
                page.locator('#articleView').wait_for(state='hidden')
                with page.expect_popup() as popup:
                    view.locator('[data-brief-item="gone:9"]').click()
                self.assertEqual(popup.value.url, 'https://example.test/out/9')
                view.locator('.channel-row').first.click()
                page.wait_for_selector('#articleView.on')

    def test_empty_brief_keeps_overview_and_back_button(self):
        page = self._open(390, brief={**BRIEF, 'groups': [], 'channels': []})
        self._tab(page, 'brief')
        page.locator('.overview-card').wait_for()
        self.assertEqual(page.locator('#view-brief :is(.brief-cards, .channel-list, .tier-head)').count(), 0)
        page.locator('#briefBackToChannels').click()
        page.wait_for_selector('#view-channels.on')

    def test_type_scale_contrast_and_bar_heights(self):
        for width in (390, 1440):
            for scheme in ('light', 'dark'):
                page = self._open(width, scheme=scheme)
                for view in ('channels', 'blogger', 'hot', 'brief', 'favorites'):
                    with self.subTest(width=width, scheme=scheme, view=view):
                        self._tab(page, view)
                        page.mouse.move(2, 2)
                        page.wait_for_timeout(350)
                        got = page.evaluate(AUDIT)
                        self.assertGreater(got['n'], 3)
                        self.assertEqual((got['small'], got['faint'], got['overflow']), ([], [], False))
                if width == 390:
                    self.assertEqual(page.locator('.tabbar').bounding_box()['height'], 56)
                    self._tab(page, 'channels')
                    self.assertEqual(page.locator('#chBar').bounding_box()['height'], 50)  # D 方案芯片高 34 + 上下各 8

    def test_hero_label_only_for_highlight(self):
        page = self._open(390)
        normal = page.locator('.hero', has_text='普通焦点图')
        self.assertEqual(normal.locator('.hero-kicker').count(), 0)
        # 构建端只给多源印证的条目打 highlight，这里直接渲染带标记的一张
        marked = page.evaluate('''() => {
          const box = document.createElement('div');
          box.innerHTML = RebangLib.bannerHTML('current', [{id: 'x:1', title: '重点焦点图', summary: '', source_name: 'BBC World', image: {url: 'https://img.test/a.svg'}, highlight: true}]);
          return [...box.querySelectorAll('.hero-kicker')].map(e => e.textContent);
        }''')
        self.assertEqual(marked, ['重点'])
        self.assertIn('linear-gradient', self._css(normal.locator('.cap'), 'backgroundImage'))
        self.assertNotIn('✦', page.content())
        self.assertNotIn('→', page.locator('#view-channels').inner_text())

    def test_favorites_empty_state_round_trip(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self._open(width)
                self._tab(page, 'favorites')
                view = page.locator('#view-favorites')
                empty, note = view.locator('[data-favorites-empty]'), view.locator('[data-favorites-note]')
                self.assertIn('还没有收藏', empty.inner_text())
                self.assertEqual(view.inner_text().count('点卡片右下角收藏按钮'), 1)
                self.assertFalse(note.is_visible())
                button = view.get_by_role('button', name='去看看频道')  # DESIGN 第 6 节按钮文案
                self.assertEqual(button.bounding_box()['height'], 44)
                button.click()
                page.wait_for_selector('#view-channels.on')
                page.locator('.feed-row [data-card-fav]').first.click()
                self._tab(page, 'favorites')
                self.assertEqual(empty.count(), 0)
                self.assertTrue(note.is_visible())
                page.evaluate("RebangFavorites.load().forEach(x => RebangFavorites.remove(x.id))")
                self._tab(page, 'channels')
                self._tab(page, 'favorites')
                self.assertTrue(empty.is_visible())
                self.assertFalse(note.is_visible())

    def test_hot_comment_has_even_borders(self):
        page = self._open(390)
        self._tab(page, 'blogger')
        bar = page.locator('.hot-cmt')
        # .cv 启用内容可见性优化时，浏览器可能短暂跳过已插入的子树。
        page.wait_for_function("""() => document.querySelector('#blRows .chunk.cv .hot-cmt .hc-tag')
            ?.checkVisibility({contentVisibilityAuto: true, visibilityProperty: true, opacityProperty: true})""")
        self.assertEqual(bar.count(), 1, '没有热评的帖子不出热评条')
        sides = 'e => { const s = getComputedStyle(e); return ["Top","Right","Bottom","Left"].map(d => s[`border${d}Width`] + s[`border${d}Color`]); }'
        self.assertEqual(len(set(bar.evaluate(sides))), 1)
        self.assertIn('热评', bar.inner_text())
        bar.click()
        hot = page.locator('#actSheet.on .comment.is-hot')
        hot.wait_for()
        self.assertEqual(len(set(hot.evaluate(sides))), 1)
        self.assertNotEqual(self._css(hot, 'backgroundColor'), self._css(page.locator('#actSheet .comment:not(.is-hot)').first, 'backgroundColor'))

    def test_article_position_is_for_screen_readers_only(self):
        page = self._open(390)
        page.locator('.feed-row h3').nth(1).click()
        page.wait_for_selector('#articleView.on')
        pos = page.locator('.art-nav-pos')
        self.assertRegex(pos.text_content(), r'^\d+ / \d+$')
        page.locator('#articleBody').evaluate('e => { e.scrollTop = 200; }')
        self.assertLessEqual(pos.bounding_box()['width'], 1)
        self.assertIn('inset(50%)', self._css(pos, 'clipPath'))
        # 实底托盘正上方一整行都是正文，且 .d-bar 下方由 .d-dock 封死无正文透出
        self.assertTrue(page.evaluate('''() => {
          const dock = document.querySelector('#dDock').getBoundingClientRect();
          const bar = document.querySelector('.d-bar').getBoundingClientRect();
          const aboveY = dock.top - 12;
          const belowY = Math.min(dock.bottom - 2, bar.bottom + 4);
          const aboveOk = [60, 130, 195, 260, 330].every(x => document.elementFromPoint(x, aboveY)?.closest('#articleBody'));
          const belowOk = [60, 130, 195, 260, 330].every(x => !document.elementFromPoint(x, belowY)?.closest('#articleBody'));
          return aboveOk && belowOk;
        }'''))
        before = pos.text_content()
        page.locator('.art-nav-btn[data-nav="1"]').click()
        page.wait_for_function("p => document.querySelector('.art-nav-pos')?.textContent !== p", arg=before)


if __name__ == '__main__':
    unittest.main()
