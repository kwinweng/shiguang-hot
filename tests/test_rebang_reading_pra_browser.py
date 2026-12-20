"""item:258 PR-A（6 钮实底底栏 + 相邻下一篇首图空闲预取 + 破图定高安全重试）浏览器红队回归测试。

全部使用合成数据，离线回环路由，覆盖全部 8 项红队边界场景。
"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright

from rebang.bloggers.common import blocks_text
from rebang.site import builder

NOW = datetime(2026, 12, 14, 2, 30, tzinfo=timezone.utc)
OK_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="320">'
    '<rect width="100%" height="100%" fill="#1868DB"/>'
    '<text x="30" y="170" fill="#fff" font-size="28">SYNTHETIC OK</text>'
    '</svg>'
)


def _blocks_long(img_url: str | None = None, *, extra_img: str | None = None):
    blocks = [{'type': 'h', 'level': 2, 'text': '一、背景与测试段落'}]
    for i in range(1, 14):
        blocks.append({
            'type': 'p',
            'text': f'第 {i} 段合成长文正文，用于验证 390×844 与 1440×900 在 Aa 最大字号档滚动至顶中底时，正文文字与图片矩形与底部工具栏和托盘零相交、栏底绝对无透字。',
        })
        if i == 2 and img_url:
            blocks.append({'type': 'img', 'src': img_url, 'alt': '合成正文配图'})
        if i == 5 and extra_img:
            blocks.append({'type': 'img', 'src': extra_img, 'alt': '合成第二张图'})
    return blocks


def _news(idx: int, title: str, **extra):
    blocks = extra.pop('blocks', _blocks_long())
    return {
        'id': f'cna-world:{idx}',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'cna-world',
        'source_name': '合成资讯',
        'title': title,
        'summary': f'合成摘要 {idx}，用于站内阅读测试。',
        'body': blocks_text(blocks),
        'web_body_source': 'article',
        'blocks': blocks,
        'url': extra.pop('url', f'https://example.test/article/{idx}'),
        'published_at': (NOW - timedelta(minutes=idx + 1)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        **extra,
    }


def _blog_post(idx: int, title: str, **extra):
    blogger = {
        'platform': 'blog',
        'handle': 'demo-blog',
        'display_name': '示例博客',
        'avatar': None,
        **(extra.pop('blogger', {})),
    }
    return {
        'id': f'blog-synth:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-synth',
        'source_name': '示例博客',
        'title': title,
        'summary': f'博主长文摘要 {idx}',
        'body': '',
        'blocks': extra.pop('blocks', _blocks_long()),
        'url': extra.pop('url', f'https://example.test/blog/{idx}'),
        'published_at': (NOW - timedelta(minutes=60 + idx)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': blogger,
        **extra,
    }


class ReadingPrABrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'

        news = [
            # 0: 有封面且与正文首图不同（宽 400 不进 banner，稳居 feed-list 第 0 位）
            _news(
                0,
                '合成第零篇：带封面与正文图',
                image={'url': 'https://img.test/item0-cover.svg?sig=0&v=1', 'width': 400, 'height': 220},
                blocks=_blocks_long('https://img.test/item0-body.svg?sig=0b&v=1'),
            ),
            # 1: 封面与正文首图相同（去重后仅出正文 b-img），用于被 0 预取
            _news(
                1,
                '合成第一篇：封面与正文图去重',
                image={'url': 'https://img.test/item1-hero.svg?sig=1&v=1', 'width': 400, 'height': 220},
                blocks=_blocks_long('https://img.test/item1-hero.svg?sig=1&v=1'),
            ),
            # 2: 无图文章，验证当前篇无图时仍预取下一篇（3）
            _news(2, '合成第二篇：纯文字无图', blocks=_blocks_long(None)),
            # 3: 仅正文带图（列表无缩略图、首屏绝不预加载），作为 2 的下一篇预取目标
            _news(
                3,
                '合成第三篇：无图后的下一篇首图',
                blocks=_blocks_long('https://img.test/item3-body.svg?sig=3&v=1'),
            ),
            # 4: 首图破图（b-img + cover 重试验证），且下一篇 5 有图（验证当前首图 error 后仍预取 5）
            _news(
                4,
                '合成第四篇：破图重试与降级验证',
                image={'url': 'https://img.test/broken-cover.svg?sig=cov&k=1', 'width': 400, 'height': 220},
                blocks=_blocks_long('https://img.test/broken-bimg.svg?sig=bi&k=2'),
                url='https://example.test/origin/4',
            ),
            # 5: 仅正文带图（首屏绝不预加载），作为 4 首图失败后的下一篇预取目标
            _news(
                5,
                '合成第五篇：破图篇之后的下一篇',
                blocks=_blocks_long('https://img.test/item5-body.svg?sig=5&v=1'),
            ),
            # 6 & 7: 正常构建入页，test_7 经路由注入恶意 url/image 载荷验证前端纵深防御
            _news(
                6,
                '合成第六篇：恶意地址防注入',
                image={'url': 'https://img.test/secret-img-token-99?q=%22%3E%3Cimg%20onerror=window.__xss=1%3E', 'width': 400, 'height': 220},
                blocks=_blocks_long('https://img.test/secret-body-token-88?x=%22%3E%3Csvg%20onload=window.__xss=2%3E'),
                url='https://example.test/origin/6',
            ),
            _news(
                7,
                '合成第七篇：非法原文链接兜底',
                image={'url': 'https://img.test/broken-always-7.svg?sig=7', 'width': 400, 'height': 220},
                blocks=_blocks_long(None),
                url='https://example.test/origin/7',
            ),
        ]
        # 额外放一批条目使后续条目落在 page-2（超过单页 30 条），验证非内存条目绝不拉 JSON
        for n in range(8, 36):
            news.append(_news(
                n,
                f'合成翻页占位新闻 {n}',
                image={'url': f'https://img.test/page-item-{n}.svg', 'width': 400, 'height': 220},
                blocks=_blocks_long(None),
            ))

        posts = [
            _blog_post(
                0,
                '博主长文零：带 preview_url 媒体',
                blogger={
                    'media': [{'type': 'image', 'url': 'https://img.test/blog0-full.svg', 'preview_url': 'https://img.test/blog0-prev.svg?p=1&q=2'}],
                },
                blocks=_blocks_long('https://img.test/blog0-body.svg'),
            ),
            _blog_post(
                1,
                '博主长文一：仅正文图',
                blocks=_blocks_long('https://img.test/blog1-body.svg?b=1&c=2'),
            ),
        ]

        (in_dir / 'ingest.json').write_text(json.dumps({
            'schema': 'rebang.items/1',
            'producer': 'ingest',
            'generated_at': NOW.isoformat(),
            'items': news,
        }), encoding='utf-8')
        (in_dir / 'bloggers.json').write_text(json.dumps({
            'schema': 'rebang.items/1',
            'producer': 'bloggers',
            'generated_at': NOW.isoformat(),
            'items': posts,
        }), encoding='utf-8')
        (in_dir / 'hotsearch.json').write_text(json.dumps({
            'schema': 'rebang.hotsearch/1',
            'generated_at': NOW.isoformat(),
            'providers': [{'id': 'baidu', 'name': '百度热搜', 'status': 'ok', 'fetched_at': NOW.isoformat(), 'items': []}],
        }), encoding='utf-8')
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')

        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width=390, *, scheme='dark', init_script=None, img_handler=None, json_tracker=None, img_tracker=None, page1_mutator=None):
        mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': 844 if mobile else 900},
            color_scheme=scheme,
            is_mobile=mobile,
            has_touch=mobile,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        if init_script:
            ctx.add_init_script(init_script)
        page = ctx.new_page()
        page.set_default_timeout(5000)
        page.clock.set_fixed_time(NOW)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                if img_tracker is not None:
                    img_tracker.append(route.request.url)
                if img_handler is not None and img_handler(route.request.url, route):
                    return
                return route.fulfill(status=200, body=OK_SVG, content_type='image/svg+xml')
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            if json_tracker is not None and rel.endswith('.json'):
                json_tracker.append(rel)
            path = self.out / rel
            if page1_mutator is not None and rel == 'data/channel/current/page-1.json' and path.is_file():
                doc = json.loads(path.read_text(encoding='utf-8'))
                page1_mutator(doc)
                return route.fulfill(status=200, json=doc)
            return route.fulfill(
                status=200 if path.is_file() else 404,
                body=path.read_bytes() if path.is_file() else b'',
                content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
            )

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        return page

    # 红队场景 1：390×844 & 1440×900 × 深浅双模 × Aa 最大档多滚动位：零相交、零透字、6 钮尺寸与热区
    def test_1_dock_six_buttons_zero_overlap_and_zero_bleed(self):
        for width in (390, 1440):
            for scheme in ('dark', 'light'):
                with self.subTest(width=width, scheme=scheme):
                    page = self._open(width, scheme=scheme)
                    page.evaluate("document.documentElement.style.setProperty('--rfs', '26px')")
                    page.locator('.feed-row h3', has_text='合成第零篇').click()
                    page.wait_for_selector('#articleView.on #dBar #artNav:not([hidden]) .art-nav-btn')

                    # 校验 6 钮顺序、分隔线、尺寸、圆角、热区 >= 44×44、桌面端与正文 32px 内边距齐平
                    meta = page.evaluate('''() => {
                      const bar = document.querySelector('#dBar');
                      const dock = document.querySelector('#dDock');
                      const body = document.querySelector('#articleBody');
                      const barR = bar.getBoundingClientRect();
                      const dockR = dock.getBoundingClientRect();
                      const bodyR = body.getBoundingClientRect();
                      const bodyCs = getComputedStyle(body);
                      const barCs = getComputedStyle(bar);
                      const btns = [...bar.querySelectorAll('button')];
                      const sep = document.querySelector('#dBarSep');
                      const sepR = sep.getBoundingClientRect();
                      const order = btns.map(b => b.dataset.nav ? `nav:${b.dataset.nav}` : b.id);
                      const hits = btns.filter(b => b.offsetParent !== null).map(b => {
                        const r = b.getBoundingClientRect();
                        const a = getComputedStyle(b, '::after');
                        return {
                          id: b.dataset.nav ? `nav:${b.dataset.nav}` : b.id,
                          hitW: Math.max(r.width, parseFloat(a.width) || 0),
                          hitH: Math.max(r.height, parseFloat(a.height) || 0),
                          label: b.getAttribute('aria-label'),
                        };
                      });
                      const contentLeft = bodyR.left + parseFloat(bodyCs.paddingLeft);
                      const contentRight = bodyR.right - parseFloat(bodyCs.paddingRight);
                      return {
                        order,
                        sepBetweenNavAndFont: sepR.width >= 0.5 && sepR.width <= 1.5 && sepR.left >= btns[1].getBoundingClientRect().right - 2 && sepR.right <= btns[2].getBoundingClientRect().left + 2,
                        barH: Math.round(barR.height),
                        barW: Math.round(barR.width),
                        barRadius: barCs.borderTopLeftRadius,
                        dockSolidBg: getComputedStyle(dock).backgroundColor,
                        dockBorderTop: getComputedStyle(dock).borderTopWidth,
                        hits,
                        cmtHidden: document.querySelector('#dCmt').hidden,
                        leftDelta: Math.abs(barR.left - contentLeft),
                        rightDelta: Math.abs(barR.right - contentRight),
                        prevDisabled: btns[0].disabled,
                        nextDisabled: btns[1].disabled,
                      };
                    }''')
                    self.assertEqual(meta['order'], ['nav:-1', 'nav:1', 'dFont', 'dFav', 'dShare', 'dCmt'])
                    self.assertTrue(meta['cmtHidden'], '无评论文章隐藏空评论按钮')
                    if width < 768:
                        self.assertTrue(meta['sepBetweenNavAndFont'], '移动端 1px 细竖线位于翻篇钮与 Aa 之间')
                        self.assertEqual(meta['barH'], 52)
                    else:
                        self.assertEqual(meta['barH'], 46)
                    self.assertEqual(meta['barRadius'], '16px')
                    self.assertEqual(meta['dockBorderTop'], '1px')
                    self.assertNotEqual(meta['dockSolidBg'], 'rgba(0, 0, 0, 0)')
                    self.assertTrue(meta['prevDisabled'], '首篇上一条禁用')
                    self.assertFalse(meta['nextDisabled'], '首篇下一条可用')
                    self.assertGreaterEqual(len(meta['hits']), 2)
                    for h in meta['hits']:
                        self.assertGreaterEqual(h['hitW'], 44, h)
                        self.assertGreaterEqual(h['hitH'], 44, h)
                        self.assertTrue(h['label'], h)
                    if width == 1440:
                        self.assertLessEqual(abs(meta['leftDelta'] - meta['rightDelta']), 2.0, '桌面端 .d-bar 在右栏书页中居中对称')
                        self.assertGreaterEqual(meta['barW'], 96, f'桌面端紧凑 .d-bar 宽度异常: {meta["barW"]}')

                    # 顶 / 中 / 底三个滚动位置硬断言：正文所有文本行矩形与图片矩形与 .d-dock/.d-bar/翻篇钮零相交，栏底零透字
                    for pos in ('top', 'mid', 'bot'):
                        page.locator('#articleBody').evaluate('''(el, p) => {
                          const max = Math.max(0, el.scrollHeight - el.clientHeight);
                          el.scrollTop = p === 'top' ? 0 : p === 'mid' ? Math.round(max / 2) : max;
                        }''', pos)
                        page.wait_for_timeout(60)
                        check = page.evaluate('''() => {
                          const body = document.querySelector('#articleBody');
                          const bodyR = body.getBoundingClientRect();
                          const dockR = document.querySelector('#dDock').getBoundingClientRect();
                          const barR = document.querySelector('#dBar').getBoundingClientRect();
                          const obstacles = [dockR, barR, ...[...document.querySelectorAll('#dBar .art-nav-btn')].map(b => b.getBoundingClientRect())];
                          const intersects = (a, b) => a.right > b.left + 0.5 && a.left < b.right - 0.5 && a.bottom > b.top + 0.5 && a.top < b.bottom - 0.5;
                          // 正文可视剪裁区必须在 dock 之上，因此任何可见文本行和图片都不可能与 dock/bar 相交
                          const clipBottom = Math.min(bodyR.bottom, innerHeight);
                          const clipTop = Math.max(bodyR.top, 0);
                          let textIntersections = 0, imgIntersections = 0;
                          const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
                          const range = document.createRange();
                          let node;
                          while ((node = walker.nextNode())) {
                            if (!node.nodeValue || !node.nodeValue.trim()) continue;
                            if (!node.parentElement || !node.parentElement.offsetParent) continue;
                            range.selectNodeContents(node);
                            for (const r of range.getClientRects()) {
                              if (r.width < 1 || r.height < 1) continue;
                              const visTop = Math.max(r.top, clipTop);
                              const visBot = Math.min(r.bottom, clipBottom);
                              if (visBot <= visTop) continue;
                              const vis = {left: r.left, right: r.right, top: visTop, bottom: visBot};
                              if (obstacles.some(o => intersects(vis, o))) textIntersections++;
                            }
                          }
                          for (const img of body.querySelectorAll('img')) {
                            if (!img.offsetParent) continue;
                            const r = img.getBoundingClientRect();
                            const visTop = Math.max(r.top, clipTop);
                            const visBot = Math.min(r.bottom, clipBottom);
                            if (visBot <= visTop) continue;
                            const vis = {left: r.left, right: r.right, top: visTop, bottom: visBot};
                            if (obstacles.some(o => intersects(vis, o))) imgIntersections++;
                          }
                          // .d-bar 下方采样：必须落在实际托盘 .d-dock 上，绝不能透出 #articleBody
                          const sampleY = Math.min(dockR.bottom - 2, barR.bottom + 4);
                          const xs = [0.2, 0.4, 0.5, 0.6, 0.8].map(f => dockR.left + dockR.width * f);
                          const bleedHits = xs.filter(x => document.elementFromPoint(x, sampleY)?.closest('#articleBody')).length;
                          return {
                            bodyBottomAboveDock: bodyR.bottom <= dockR.top + 0.5,
                            textIntersections,
                            imgIntersections,
                            bleedHits,
                          };
                        }''')
                        self.assertTrue(check['bodyBottomAboveDock'], (width, scheme, pos, check))
                        self.assertEqual(check['textIntersections'], 0, (width, scheme, pos, check))
                        self.assertEqual(check['imgIntersections'], 0, (width, scheme, pos, check))
                        self.assertEqual(check['bleedHits'], 0, (width, scheme, pos, check))

                    # 键盘快捷键 ArrowRight 翻篇照常生效
                    page.keyboard.press('ArrowRight')
                    page.locator('#articleBody .art-title', has_text='合成第一篇').wait_for()

    # 红队场景 2：saveData === true 跳过预取；无 navigator.connection + 无 rIC（iOS Safari）正常预取 1 张、无 crossOrigin 且去重
    def test_2_prefetch_save_data_and_ios_fallback_no_crossorigin_dedup(self):
        # 2a. saveData === true 跳过预取（打开第 2 篇，其下一篇第 3 篇首图 item3-body.svg 绝不会出现在首页缩略图里）
        reqs_save = []
        save_script = '''
          Object.defineProperty(navigator, 'connection', {configurable: true, value: {saveData: true}});
          window.__imgCtorLog = [];
          const OrigImage = window.Image;
          window.Image = function(...args) {
            const im = new OrigImage(...args);
            const desc = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
            Object.defineProperty(im, 'src', {
              get() { return desc.get.call(this); },
              set(v) { window.__imgCtorLog.push(v); return desc.set.call(this, v); },
            });
            return im;
          };
        '''
        page_save = self._open(390, init_script=save_script, img_tracker=reqs_save)
        page_save.evaluate('window.__imgCtorLog.length = 0')
        reqs_save.clear()
        page_save.locator('.feed-row h3', has_text='合成第二篇').click()
        page_save.wait_for_selector('#articleView.on')
        page_save.wait_for_timeout(450)
        self.assertEqual(page_save.evaluate('window.__imgCtorLog'), [], 'saveData=true 不应构造预取 Image')
        self.assertFalse(any('item3-body.svg' in u for u in reqs_save), f'saveData=true 不应预取下一篇: {reqs_save}')

        # 2b. 无 navigator.connection & 无 requestIdleCallback（iOS Safari 降级 200ms），校验仅预取 1 张、无 crossOrigin、成功去重
        reqs_ios = []
        ios_script = '''
          Object.defineProperty(navigator, 'connection', {configurable: true, value: undefined});
          window.requestIdleCallback = undefined;
          window.cancelIdleCallback = undefined;
          window.__imgCtorLog = [];
          const OrigImage = window.Image;
          window.Image = function(...args) {
            const im = new OrigImage(...args);
            const desc = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
            Object.defineProperty(im, 'src', {
              get() { return desc.get.call(this); },
              set(v) {
                window.__imgCtorLog.push({
                  url: v,
                  crossOrigin: im.crossOrigin,
                  decoding: im.decoding,
                  fetchPriority: 'fetchPriority' in im ? im.fetchPriority : null,
                });
                return desc.set.call(this, v);
              },
            });
            return im;
          };
        '''
        page_ios = self._open(390, init_script=ios_script, img_tracker=reqs_ios)
        reqs_ios.clear()
        page_ios.evaluate('window.__imgCtorLog.length = 0')
        page_ios.locator('.feed-row h3', has_text='合成第零篇').click()
        page_ios.wait_for_selector('#articleView.on')
        page_ios.wait_for_function("() => window.__imgCtorLog.some(x => x.url.includes('item1-hero.svg'))")
        log = page_ios.evaluate('window.__imgCtorLog')
        prefetches = [x for x in log if 'item1-hero.svg' in x['url']]
        self.assertEqual(len(prefetches), 1, f'应严格仅预取 1 张下一篇首图: {log}')
        self.assertEqual(prefetches[0]['url'], 'https://img.test/item1-hero.svg?sig=1&v=1')
        self.assertIsNone(prefetches[0]['crossOrigin'], '严禁设置 crossOrigin')
        self.assertEqual(prefetches[0]['decoding'], 'async')
        self.assertEqual(prefetches[0]['fetchPriority'], 'low')
        self.assertFalse(any('item3-body.svg' in x['url'] for x in log), '不得越级预取更后面的文章')

        # 关掉再重开第零篇：已成功预取的 URL 轻量去重，不再重复发起 new Image()
        page_ios.locator('#btnBack').click()
        page_ios.locator('#articleView').wait_for(state='hidden')
        page_ios.evaluate('window.__imgCtorLog.length = 0')
        page_ios.locator('.feed-row h3', has_text='合成第零篇').click()
        page_ios.wait_for_selector('#articleView.on')
        page_ios.wait_for_timeout(400)
        log2 = page_ios.evaluate('window.__imgCtorLog')
        self.assertEqual([x for x in log2 if 'item1-hero.svg' in x['url']], [], '已成功预取过的同 URL 应去重不重复请求')

    # 红队场景 3：快速连切与关闭文章时，articleGen 立刻取消旧空闲回调，绝不发起过期首图请求
    def test_3_fast_switch_and_close_cancels_stale_prefetch(self):
        reqs = []
        page = self._open(390, img_tracker=reqs)
        page.evaluate('''() => {
          window.__idleQueue = [];
          window.__idleCancelled = [];
          window.__prefetchLog = [];
          let nextId = 1;
          window.requestIdleCallback = (cb) => {
            const id = nextId++;
            window.__idleQueue.push({id, cb});
            return id;
          };
          window.cancelIdleCallback = (id) => {
            window.__idleCancelled.push(id);
            const idx = window.__idleQueue.findIndex(x => x.id === id);
            if (idx >= 0) window.__idleQueue.splice(idx, 1);
          };
          const OrigImage = window.Image;
          window.Image = function(...args) {
            const im = new OrigImage(...args);
            const desc = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
            Object.defineProperty(im, 'src', {
              get() { return desc.get.call(this); },
              set(v) { window.__prefetchLog.push(v); return desc.set.call(this, v); },
            });
            return im;
          };
        }''')
        reqs.clear()

        # 3a. 打开第 2 篇（下一篇第 3 篇仅正文图，不在首页缩略图），等空闲回调入队后立刻关闭文章 -> 必须取消且强制调用旧回调也不发请求
        page.locator('.feed-row h3', has_text='合成第二篇').click()
        page.wait_for_function('() => window.__idleQueue.length === 1')
        stale_cb = page.evaluate('() => { window.__savedCb = window.__idleQueue[0].cb; return window.__idleQueue[0].id; }')
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        page.wait_for_function('(id) => window.__idleCancelled.includes(id)', arg=stale_cb)
        # 即使外部强行触发旧回调，articleGen / articleOpen 守卫也必须拦住
        page.evaluate('() => window.__savedCb()')
        page.wait_for_timeout(150)
        self.assertEqual(page.evaluate('window.__prefetchLog'), [], '关闭文章后绝不能发起任何预取 Image')
        self.assertFalse(any('item3-body.svg' in u for u in reqs), f'关闭文章后绝不能发起过期预取: {reqs}')

        # 3b. 快速连切：打开第 0 篇 -> 切到第 1 篇 -> 切到第 2 篇，旧的 0/1 回调均作废，最终仅预取第 3 篇
        page.locator('.feed-row h3', has_text='合成第零篇').click()
        page.wait_for_function('() => window.__idleQueue.length === 1')
        page.evaluate('() => { window.__stale0 = window.__idleQueue[0].cb; }')
        page.locator('#dBar [data-nav="1"]').click()
        page.locator('#articleBody .art-title', has_text='合成第一篇').wait_for()
        page.locator('#dBar [data-nav="1"]').click()
        page.locator('#articleBody .art-title', has_text='合成第二篇').wait_for()
        page.wait_for_function('() => window.__idleQueue.length === 1')
        reqs.clear()
        page.evaluate('() => { window.__prefetchLog.length = 0; window.__stale0(); const q = window.__idleQueue.splice(0); q.forEach(x => x.cb()); }')
        page.wait_for_timeout(200)
        plog = page.evaluate('window.__prefetchLog')
        self.assertEqual(plog, ['https://img.test/item3-body.svg?sig=3&v=1'], f'应仅预取当前篇(2)的下一篇(3): {plog}')
        self.assertTrue(any('item3-body.svg' in u for u in reqs), f'应发出第 3 篇首图网络预取: {reqs}')
        self.assertFalse(any('item1-hero.svg' in u for u in plog), f'过期代际(0)不得再发起预取: {plog}')

    # 红队场景 4：navList.isCurrent() === false 或下一篇不在内存 items 中时，严禁调用 findItem 或拉 JSON
    def test_4_prefetch_respects_in_memory_and_nav_current_boundary(self):
        json_reqs = []
        img_reqs = []
        page = self._open(390, json_tracker=json_reqs, img_tracker=img_reqs)
        # 校验第 34 篇位于 page-2、尚未进入内存 items
        page.evaluate('''() => {
          if (window.Rebang.ctx.hasLocalItem('cna-world:34')) throw new Error('expected cna-world:34 not in memory');
        }''')
        json_reqs.clear()
        img_reqs.clear()
        page.evaluate('''() => {
          window.Rebang.ctx.openItem('cna-world:0', {
            list: ['cna-world:0', 'cna-world:34'],
          });
        }''')
        page.wait_for_selector('#articleView.on')
        page.wait_for_timeout(450)
        self.assertEqual(json_reqs, [], f'下一篇不在内存时严禁发起任何 JSON 请求: {json_reqs}')
        self.assertFalse(any('page-item-34.svg' in u for u in img_reqs), f'不得预取未在内存中的条目首图: {img_reqs}')

        # 4b. navList.isCurrent() === false 时跳过预取且不拉 JSON
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        json_reqs.clear()
        img_reqs.clear()
        page.evaluate('''() => {
          window.Rebang.ctx.openItem('cna-world:0', {
            searchNav: {ids: ['cna-world:0', 'cna-world:1'], isCurrent: () => false},
          });
        }''')
        page.wait_for_selector('#articleView.on')
        page.wait_for_timeout(450)
        self.assertEqual(json_reqs, [], f'isCurrent()=false 不得拉 JSON: {json_reqs}')
        self.assertFalse(any('item1-hero.svg' in u for u in img_reqs), f'isCurrent()=false 不得预取: {img_reqs}')

    # 红队场景 5：当前篇无图 / 当前篇首图加载失败，仍能进入下一篇 1 张首图空闲预取
    def test_5_prefetch_runs_when_current_has_no_image_or_broken_first_image(self):
        img_reqs = []

        def handler(url, route):
            if 'broken-cover.svg' in url or 'broken-bimg.svg' in url:
                route.fulfill(status=500, body='')
                return True
            return False

        page = self._open(390, img_handler=handler, img_tracker=img_reqs)
        # 5a. 当前篇（第 2 篇）无图 -> 预取第 3 篇首图
        img_reqs.clear()
        page.locator('.feed-row h3', has_text='合成第二篇').click()
        page.wait_for_selector('#articleView.on')
        page.wait_for_timeout(450)
        self.assertTrue(any('item3-body.svg' in u for u in img_reqs), f'当前篇无图仍应预取下一篇: {img_reqs}')

        # 5b. 当前篇（第 4 篇）首图 500 失败 -> 出现破图占位的同时仍预取第 5 篇首图
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        img_reqs.clear()
        page.locator('.feed-row h3', has_text='合成第四篇').click()
        page.wait_for_selector('#articleView.on .img-fallback')
        page.wait_for_timeout(450)
        self.assertTrue(any('item5-body.svg' in u for u in img_reqs), f'当前篇首图失败后仍应预取下一篇: {img_reqs}')

    # 红队场景 6：破图第 1 次失败、第 2 次成功恢复，以及连续 2 次失败锁定无自动循环、原 URL 不加 ?t=
    def test_6_broken_image_retry_recovery_and_max_two_lock(self):
        for width, want_h in ((390, 172), (1440, 184)):
            with self.subTest(width=width):
                bimg_hits = []
                cover_hits = []

                def handler(url, route):
                    if 'broken-bimg.svg' in url:
                        bimg_hits.append(url)
                        # 初次加载失败、第 1 次手动重试失败、第 2 次手动重试成功
                        if len(bimg_hits) <= 2:
                            route.fulfill(status=500, body='')
                        else:
                            route.fulfill(status=200, body=OK_SVG, content_type='image/svg+xml')
                        return True
                    if 'broken-cover.svg' in url:
                        cover_hits.append(url)
                        route.fulfill(status=500, body='')
                        return True
                    return False

                page = self._open(width, img_handler=handler)
                bimg_hits.clear()
                cover_hits.clear()
                page.locator('.feed-row h3', has_text='合成第四篇').click()
                page.wait_for_selector('#articleView.on')

                # 滚动让 b-img 与 cover 都完成首次失败
                page.locator('#articleBody .b-img').scroll_into_view_if_needed()
                cover_fb = page.locator('#articleBody .img-fallback.is-cover')
                bimg_fb = page.locator('#articleBody .b-img .img-fallback')
                cover_fb.wait_for()
                bimg_fb.wait_for()

                # 定高占位与重试按钮热区 >= 44×44
                fb_box = bimg_fb.bounding_box()
                self.assertEqual(round(fb_box['height']), want_h)
                self.assertEqual(bimg_fb.evaluate('e => getComputedStyle(e).borderTopLeftRadius'), '14px')
                retry_btn = bimg_fb.locator('[data-img-retry]')
                btn_box = retry_btn.bounding_box()
                self.assertGreaterEqual(btn_box['width'], 44)
                self.assertGreaterEqual(btn_box['height'], 44)

                # 点击破图占位/重试按钮绝不打开灯箱
                retry_btn.click()
                page.wait_for_function("() => document.querySelector('#articleBody .b-img .img-fallback-desc')?.textContent.includes('还可手动重试 1 次')")
                self.assertEqual(page.locator('#zoomView.on').count(), 0, '点击破图重试不得误开灯箱')
                # 等待 350ms 确认无自动重试循环
                page.wait_for_timeout(350)
                self.assertEqual(len(bimg_hits), 2, f'严禁自动重试循环: {bimg_hits}')

                # 第 2 次手动重试成功恢复原图并移除占位
                bimg_fb.locator('[data-img-retry]').click()
                bimg_fb.wait_for(state='detached')
                self.assertTrue(page.locator('#articleBody .b-img img').is_visible())
                self.assertGreater(page.locator('#articleBody .b-img img').evaluate('e => e.naturalWidth'), 0)
                # 验证每次请求 URL 逐字符一致（无 ?t= 等破缓存参数）
                self.assertEqual(bimg_hits, ['https://img.test/broken-bimg.svg?sig=bi&k=2'] * 3)

                # 封面图（.art-cover）连续 2 次重试均失败 -> 移除重试按钮、提示锁定、显示安全原文链接
                page.locator('#articleBody').evaluate('e => { e.scrollTop = 0; }')
                cover_before_retries = len(cover_hits)
                cover_fb.locator('[data-img-retry]').click()
                page.wait_for_function("() => document.querySelector('#articleBody .img-fallback.is-cover .img-fallback-desc')?.textContent.includes('还可手动重试 1 次')")
                cover_fb.locator('[data-img-retry]').click()
                page.wait_for_function("() => document.querySelector('#articleBody .img-fallback.is-cover .img-fallback-title')?.textContent === '图片仍无法加载 · 已重试 2 次'")
                self.assertEqual(cover_fb.locator('[data-img-retry]').count(), 0, '达上限后移除重试按钮')
                origin_link = cover_fb.locator('a.img-fallback-link')
                self.assertEqual(origin_link.inner_text(), '打开原文查看')
                self.assertEqual(origin_link.get_attribute('href'), 'https://example.test/origin/4')
                self.assertEqual(origin_link.get_attribute('target'), '_blank')
                self.assertEqual(origin_link.get_attribute('rel'), 'noopener noreferrer')
                page.wait_for_timeout(350)
                self.assertEqual(
                    cover_hits[cover_before_retries:],
                    ['https://img.test/broken-cover.svg?sig=cov&k=1'] * 2,
                    '封面图应精确发起 2 次原地址手动重试，零自动循环',
                )
                self.assertTrue(all(u == 'https://img.test/broken-cover.svg?sig=cov&k=1' for u in cover_hits))

    # 红队场景 7：恶意图片 URL / 恶意原文链接下零原图 URL 泄露、零危险 href、零 XSS
    def test_7_malicious_urls_no_leak_no_dangerous_href_no_xss(self):
        def handler(url, route):
            if 'secret-' in url or 'broken-always-7' in url:
                route.fulfill(status=500, body='')
                return True
            return False

        def inject_malicious(doc):
            for it in doc.get('items', []):
                if it.get('id') == 'cna-world:6':
                    it['url'] = 'javascript:alert(1)'
                elif it.get('id') == 'cna-world:7':
                    it['url'] = '"><img src=x onerror=window.__xss=3>'

        page = self._open(390, img_handler=handler, page1_mutator=inject_malicious)
        for title in ('合成第六篇', '合成第七篇'):
            with self.subTest(title=title):
                page.locator('.feed-row h3', has_text=title).click()
                fb = page.locator('#articleBody .img-fallback.is-cover')
                fb.wait_for()
                # 点满 2 次重试进入达上限态，核查链接渲染逻辑
                fb.locator('[data-img-retry]').click()
                page.wait_for_function("() => document.querySelector('#articleBody .img-fallback.is-cover .img-fallback-desc')?.textContent.includes('还可手动重试 1 次')")
                fb.locator('[data-img-retry]').click()
                page.wait_for_function("() => document.querySelector('#articleBody .img-fallback.is-cover .img-fallback-title')?.textContent === '图片仍无法加载 · 已重试 2 次'")

                audit = page.evaluate('''() => {
                  const fbs = [...document.querySelectorAll('#articleBody .img-fallback')];
                  const fbHtml = fbs.map(e => e.outerHTML).join('\\n');
                  const fbText = fbs.map(e => e.textContent).join('\\n');
                  const allLinks = [...document.querySelectorAll('#articleBody a')].map(a => a.getAttribute('href') || '');
                  return {
                    xss: window.__xss || null,
                    fbHtml,
                    fbText,
                    fbLinkCount: document.querySelectorAll('#articleBody .img-fallback a').length,
                    badLinks: allLinks.filter(h => !/^https?:\\/\\//i.test(h)),
                  };
                }''')
                self.assertIsNone(audit['xss'], '绝不触发任何 XSS')
                self.assertNotIn('secret-img-token-99', audit['fbHtml'])
                self.assertNotIn('secret-body-token-88', audit['fbHtml'])
                self.assertNotIn('broken-always-7', audit['fbHtml'])
                self.assertNotIn('img.test', audit['fbText'])
                self.assertEqual(audit['fbLinkCount'], 0, '恶意/非法原文链接不出打开原文入口')
                self.assertEqual(audit['badLinks'], [], f'正文区不得存在危险 href: {audit["badLinks"]}')
                page.locator('#btnBack').click()
                page.locator('#articleView').wait_for(state='hidden')

    # 红队场景 8：浏览器实际渲染首图 img.src 与 RebangLib.firstDetailImageUrl(item) 逐字符一致
    def test_8_first_detail_image_parity_with_rendered_dom(self):
        page = self._open(390)
        # 检查新闻（封面独立 & 封面去重）
        for item_id, title in (('cna-world:0', '合成第零篇'), ('cna-world:1', '合成第一篇')):
            page.locator('.feed-row h3', has_text=title).click()
            page.wait_for_selector('#articleView.on')
            pair = page.evaluate('''id => {
              const it = window.Rebang.ctx.localItem(id);
              const expected = window.RebangLib.firstDetailImageUrl(it);
              const firstImg = [...document.querySelectorAll('#articleBody img.art-cover, #articleBody img.cover, #articleBody .media-grid img, #articleBody .b-img img')]
                .find(img => !img.closest('.art-orig, .orig, .hd, .d-meta, .q-hd, .comment'));
              return {expected, actual: firstImg ? firstImg.getAttribute('src') : ''};
            }''', item_id)
            self.assertEqual(pair['expected'], pair['actual'], (item_id, pair))
            page.locator('#btnBack').click()
            page.locator('#articleView').wait_for(state='hidden')

        # 切到博主精读，检查 blog preview_url || url 与 blog 纯 b-img
        page.locator('.tabbar [data-view="blogger"]').click()
        page.wait_for_selector('#view-blogger.on')
        page.locator('#blRhythmTabs [data-rhythm="read"]').click()
        for item_id, title in (('blog-synth:0', '博主长文零'), ('blog-synth:1', '博主长文一')):
            page.locator('#blRows .b-title', has_text=title).click()
            page.wait_for_selector('#articleView.on')
            pair = page.evaluate('''id => {
              const it = window.Rebang.ctx.localItem(id);
              const expected = window.RebangLib.firstDetailImageUrl(it);
              const firstImg = [...document.querySelectorAll('#articleBody img.art-cover, #articleBody img.cover, #articleBody .media-grid img, #articleBody .b-img img')]
                .find(img => !img.closest('.art-orig, .orig, .hd, .d-meta, .q-hd, .comment'));
              return {expected, actual: firstImg ? firstImg.getAttribute('src') : ''};
            }''', item_id)
            self.assertEqual(pair['expected'], pair['actual'], (item_id, pair))
            page.locator('#btnBack').click()
            page.locator('#articleView').wait_for(state='hidden')


if __name__ == '__main__':
    unittest.main()
