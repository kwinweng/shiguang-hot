"""item:258 PR-B1（博客宫格逐张精确去重 + 详情页灯箱全文 1 / N 串联）浏览器红队回归测试。

全部使用合成数据，离线回环路由，覆盖全部 7 项核心红队场景（390×844 与 1440×900）。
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

NOW = datetime(2026, 12, 14, 4, 0, tzinfo=timezone.utc)


def _svg(label: str, *, w: int = 800, h: int = 360, bg: str = '#1868DB') -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
        f'<rect width="100%" height="100%" fill="{bg}"/>'
        f'<rect x="20" y="20" width="{w - 40}" height="{h - 40}" rx="12" fill="none" stroke="rgba(255,255,255,0.4)" stroke-width="4"/>'
        f'<text x="48" y="{h // 2 + 10}" fill="#fff" font-size="32" font-family="sans-serif">{label}</text>'
        f'</svg>'
    )


def _blog_post(idx: int, title: str, *, media=None, blocks=None, **extra):
    blogger = {
        'platform': 'blog',
        'handle': 'ruanyf-synth',
        'display_name': '合成技术周刊',
        'avatar': None,
        **(extra.pop('blogger', {})),
    }
    if media is not None:
        blogger['media'] = media
    body_blocks = blocks if blocks is not None else [{'type': 'p', 'text': f'合成博客正文 {idx}'}]
    return {
        'id': f'blog-prb1:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-prb1',
        'source_name': '合成技术周刊',
        'title': title,
        'summary': f'合成摘要 {idx}：用于验证博客宫格精确去重与详情灯箱全文串联。',
        'body': blocks_text(body_blocks),
        'blocks': body_blocks,
        'url': extra.pop('url', f'https://example.test/blog/{idx}'),
        'published_at': (NOW - timedelta(minutes=idx + 1)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': extra.pop('lang', 'zh'),
        'translated': extra.pop('translated', False),
        'blogger': blogger,
        **extra,
    }


def _social_post(platform: str, idx: int, text: str, *, media=None, blocks=None, **extra):
    blogger = {
        'platform': platform,
        'handle': f'{platform}-u',
        'display_name': f'合成{platform}博主',
        'avatar': None,
        'media': media or [],
        **(extra.pop('blogger', {})),
    }
    return {
        'id': f'{platform}-prb1:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': f'{platform}-prb1',
        'source_name': f'合成{platform}博主',
        'title': '',
        'summary': text,
        'body': text,
        'blocks': blocks,
        'url': f'https://example.test/{platform}/{idx}',
        'published_at': (NOW - timedelta(minutes=40 + idx)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': blogger,
        **extra,
    }


def _news(idx: int, title: str, **extra):
    blocks = extra.pop('blocks', [{'type': 'p', 'text': f'合成新闻正文 {idx}'}])
    return {
        'id': f'cna-world:{idx}',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'cna-world',
        'source_name': '合成新闻',
        'title': title,
        'summary': f'合成新闻摘要 {idx}',
        'body': blocks_text(blocks),
        'web_body_source': 'article',
        'blocks': blocks,
        'url': f'https://example.test/news/{idx}',
        'published_at': (NOW - timedelta(minutes=idx + 1)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        **extra,
    }


class ReadingPrB1BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'

        # 合成新闻（含翻译原稿 .art-orig 与破图重试）
        news = [
            _news(
                0,
                '合成译文新闻：排除原稿图与灯箱串联',
                image={'url': 'https://img.test/news-cover.svg', 'width': 400, 'height': 220},
                blocks=[
                    {'type': 'p', 'text': '译文主正文段落一'},
                    {'type': 'img', 'src': 'https://img.test/news-tr-1.svg', 'alt': '译文配图 1'},
                    {'type': 'p', 'text': '译文主正文段落二'},
                    {'type': 'img', 'src': 'https://img.test/news-tr-2.svg', 'alt': '译文配图 2'},
                ],
            ),
            _news(
                1,
                '合成破图恢复新闻：灯箱排除破图并支持重试后回归',
                image={'url': 'https://img.test/brk-cover-ok.svg', 'width': 400, 'height': 220},
                blocks=[
                    {'type': 'p', 'text': '第一段说明文字'},
                    {'type': 'img', 'src': 'https://img.test/brk-retryable.svg', 'alt': '会先破后好的图'},
                    {'type': 'p', 'text': '第二段说明文字'},
                    {'type': 'img', 'src': 'https://img.test/brk-body-ok.svg', 'alt': '正常正文图'},
                ],
            ),
        ]

        # 合成博主帖（覆盖全部 PR-B1 红队样本）
        posts = [
            # 0: 博客全重叠（顶部 4 图与正文 4 图完全一致 -> 隐藏顶部宫格，灯箱 1/4）
            _blog_post(
                0,
                '周刊 423 期（全重叠）：隐藏顶部重复宫格',
                image={'url': 'https://img.test/b0-1.svg'},
                media=[{'type': 'image', 'url': f'https://img.test/b0-{i}.svg'} for i in range(1, 5)],
                blocks=[
                    {'type': 'p', 'text': '这里记录每周值得分享的科技内容，隐藏顶部重复 2x2 宫格后首屏清爽展示正文与原比例配图。'},
                    {'type': 'h', 'level': 2, 'text': '一、核心配图与文字对比'},
                    {'type': 'img', 'src': 'https://img.test/b0-1.svg', 'alt': '配图 1'},
                    {'type': 'p', 'text': '正文第二段。'},
                    {'type': 'img', 'src': 'https://img.test/b0-2.svg', 'alt': '配图 2'},
                    {'type': 'img', 'src': 'https://img.test/b0-3.svg', 'alt': '配图 3'},
                    {'type': 'img', 'src': 'https://img.test/b0-4.svg', 'alt': '配图 4'},
                ],
            ),
            # 1: 博客部分重叠（3 重叠 + 1 独有宽幅图 -> 退化单图 cover 不裁切，灯箱 1/4 贯穿 cover + 3 正文图）
            _blog_post(
                1,
                '博客部分重叠（剩 1 张）：退化单图封面且不裁切',
                image={'url': 'https://img.test/b1-dup1.svg'},
                media=[
                    {'type': 'image', 'url': 'https://img.test/b1-dup1.svg'},
                    {'type': 'image', 'url': 'https://img.test/b1-uniq-wide.svg'},
                    {'type': 'image', 'url': 'https://img.test/b1-dup2.svg'},
                    {'type': 'image', 'url': 'https://img.test/b1-dup3.svg'},
                ],
                blocks=[
                    {'type': 'p', 'text': '正文包含 3 张重叠图，顶部保留 1 张独有宽图作为封面。'},
                    {'type': 'img', 'src': 'https://img.test/b1-dup1.svg', 'alt': '图 1'},
                    {'type': 'img', 'src': 'https://img.test/b1-dup2.svg', 'alt': '图 2'},
                    {'type': 'img', 'src': 'https://img.test/b1-dup3.svg', 'alt': '图 3'},
                ],
            ),
            # 2: 博客部分重叠（2 重叠 + 2 独有 -> 保留 2 图网格，灯箱 1/4 贯穿 2 独有图 + 2 正文图）
            _blog_post(
                2,
                '博客部分重叠（剩 2 张）：保留二图网格并全文串联灯箱',
                media=[
                    {'type': 'image', 'url': 'https://img.test/b2-uniq1.svg'},
                    {'type': 'image', 'url': 'https://img.test/b2-dup1.svg'},
                    {'type': 'image', 'url': 'https://img.test/b2-uniq2.svg'},
                    {'type': 'image', 'url': 'https://img.test/b2-dup2.svg'},
                ],
                blocks=[
                    {'type': 'p', 'text': '正文有两张图与宫格重叠，另有两张独有图保留在顶部二图网格中。'},
                    {'type': 'img', 'src': 'https://img.test/b2-dup1.svg', 'alt': '正文图 1'},
                    {'type': 'img', 'src': 'https://img.test/b2-dup2.svg', 'alt': '正文图 2'},
                ],
            ),
            # 3: 博客 URL 参数差异 + 仅 enclosure 零启发式验证
            _blog_post(
                3,
                '博客参数差异与零启发式：?w=800 绝不误删',
                media=[
                    {'type': 'image', 'url': 'https://img.test/b3-same.svg?w=800'},
                    {'type': 'image', 'url': 'https://img.test/b3-enc.svg'},
                ],
                blocks=[
                    {'type': 'p', 'text': '正文图片无查询参数，顶部两图都应完整保留。'},
                    {'type': 'img', 'src': 'https://img.test/b3-same.svg', 'alt': '原图无参数'},
                ],
            ),
            # 4: 博客含 .orig 原稿图与 .quote 引用图（test_4 通过路由注入原稿/译文双轨 blocks 验证）
            _blog_post(
                4,
                '译文博客排除原稿与引用图',
                media=[{'type': 'image', 'url': 'https://img.test/b4-tr1.svg'}],
                blocks=[
                    {'type': 'p', 'text': '译文正文一段'},
                    {'type': 'img', 'src': 'https://img.test/b4-tr1.svg', 'alt': '主正文图 1'},
                    {'type': 'img', 'src': 'https://img.test/b4-tr2.svg', 'alt': '主正文图 2'},
                ],
                blogger={
                    'quote': {
                        'kind': 'quote',
                        'display_name': '被引用作者',
                        'handle': 'qauthor',
                        'text': '引用区文字',
                        'media': [{'type': 'image', 'url': 'https://img.test/b4-quote-only.svg'}],
                    },
                },
            ),
            # 5: 非博客平台（微博）隔离验证：media 与 blocks 同 URL 时顶部网格不变，列表灯箱 1/3 正常，详情灯箱精确去重串联
            _social_post(
                'weibo',
                0,
                '微博多图与正文共存，验证非博客隔离及列表/详情灯箱',
                media=[
                    {'type': 'image', 'url': 'https://img.test/wb-1.svg'},
                    {'type': 'image', 'url': 'https://img.test/wb-2.svg'},
                    {'type': 'image', 'url': 'https://img.test/wb-3.svg'},
                ],
                blocks=[
                    {'type': 'p', 'text': '微博长文块'},
                    {'type': 'img', 'src': 'https://img.test/wb-1.svg', 'alt': '与宫格重叠的图'},
                    {'type': 'img', 'src': 'https://img.test/wb-body-4.svg', 'alt': '正文额外图'},
                ],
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

    def _open(self, width=390, *, scheme='dark', img_handler=None, page1_mutator=None, blogger_mutator=None):
        mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': 844 if mobile else 900},
            color_scheme=scheme,
            is_mobile=mobile,
            has_touch=mobile,
            timezone_id='Asia/Shanghai',
        )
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
                if img_handler is not None and img_handler(route.request.url, route):
                    return
                name = url.path.lstrip('/')
                if 'wide' in name:
                    body = _svg('UNIQUE WIDE COVER 900x300', w=900, h=300, bg='#197A46')
                else:
                    body = _svg(name, w=800, h=420, bg='#1868DB')
                return route.fulfill(status=200, body=body, content_type='image/svg+xml')
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            path = self.out / rel
            if page1_mutator is not None and rel == 'data/channel/current/page-1.json' and path.is_file():
                doc = json.loads(path.read_text(encoding='utf-8'))
                page1_mutator(doc)
                return route.fulfill(status=200, json=doc)
            if blogger_mutator is not None and rel in (
                'data/bloggers.json',
                'data/blogger/blog/all/page-1.json',
                'data/blogger/rhythm-read/all/page-1.json',
            ) and path.is_file():
                doc = json.loads(path.read_text(encoding='utf-8'))
                blogger_mutator(doc)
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

    def _open_blogger_tab(self, page, rhythm='read'):
        btn = page.locator('.tabbar [data-view="blogger"]')
        if btn.is_visible():
            btn.click()
        else:
            page.locator('.desk-nav [data-desk-view="blogger"]').click()
        page.wait_for_selector('#view-blogger.on #blRhythmTabs')
        if rhythm != 'quick':
            page.locator(f'#blRhythmTabs [data-rhythm="{rhythm}"]').click()
        page.wait_for_selector('#view-blogger.on #blRows .tweet')

    # 红队场景 1：博客全重叠隐藏顶部宫格 + 首图预取同源 + 详情灯箱 1/4 全文串联 + 不增 history
    def test_1_blog_all_overlap_hides_grid_and_chains_full_lightbox(self):
        for width in (390, 1440):
            with self.subTest(width=width):
                page = self._open(width)
                self._open_blogger_tab(page)
                page.locator('#blRows .b-title', has_text='周刊 423 期（全重叠）').click()
                page.wait_for_selector('#articleView.on #articleBody .art-blocks')

                audit = page.evaluate('''() => {
                  const body = document.querySelector('#articleBody');
                  const it = window.Rebang.ctx.localItem('blog-prb1:0');
                  const firstImg = body.querySelector('.art-blocks .b-img img');
                  return {
                    gridCount: body.querySelectorAll('.media-grid').length,
                    coverCount: body.querySelectorAll('img.art-cover, img.cover').length,
                    bimgCount: body.querySelectorAll('.b-img img').length,
                    expectedFirst: window.RebangLib.firstDetailImageUrl(it),
                    actualFirst: firstImg ? firstImg.getAttribute('src') : '',
                  };
                }''')
                self.assertEqual(audit['gridCount'], 0, '全重叠博客必须隐藏顶部宫格')
                self.assertEqual(audit['coverCount'], 0)
                self.assertEqual(audit['bimgCount'], 4)
                self.assertEqual(audit['expectedFirst'], 'https://img.test/b0-1.svg')
                self.assertEqual(audit['actualFirst'], audit['expectedFirst'])

                hist_before = page.evaluate('history.length')
                # 点第 2 张正文图 -> 2 / 4，左右键贯穿全文，Esc 关闭，history.length 不变
                page.locator('#articleBody .b-img img').nth(1).click()
                page.wait_for_selector('#zoomView.on')
                self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '2 / 4')
                self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/b0-2.svg')
                page.keyboard.press('ArrowRight')
                self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '3 / 4')
                self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/b0-3.svg')
                page.keyboard.press('ArrowRight')
                self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '4 / 4')
                page.keyboard.press('ArrowRight')
                self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 4')
                self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/b0-1.svg')
                page.keyboard.press('ArrowLeft')
                self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '4 / 4')
                page.keyboard.press('Escape')
                page.wait_for_selector('#zoomView.on', state='detached')
                self.assertEqual(page.evaluate('history.length'), hist_before, '灯箱不得新增 history 条目')

    # 红队场景 2：博客部分重叠（剩 1 张退化 cover 不裁切 / 剩 2 张保留网格）+ 顶部与正文串联灯箱 1/4
    def test_2_blog_partial_overlap_cover_and_grid_chain_lightbox(self):
        page = self._open(390)
        self._open_blogger_tab(page)

        # 2a. 3 重叠 + 1 独有宽图（900×300，比例 3:1）-> 退化单图 cover，保持 3:1 不裁切成 1:1
        page.locator('#blRows .b-title', has_text='博客部分重叠（剩 1 张）').click()
        page.wait_for_selector('#articleView.on #articleBody img.art-cover')
        page.wait_for_function("() => { const img = document.querySelector('#articleBody img.art-cover'); return Boolean(img && img.complete && img.naturalWidth > 0); }")
        cover_info = page.evaluate('''() => {
          const body = document.querySelector('#articleBody');
          const cover = body.querySelector('img.art-cover');
          const r = cover.getBoundingClientRect();
          const it = window.Rebang.ctx.localItem('blog-prb1:1');
          return {
            gridCount: body.querySelectorAll('.media-grid').length,
            coverSrc: cover.getAttribute('src'),
            expectedFirst: window.RebangLib.firstDetailImageUrl(it),
            ratio: r.width / Math.max(1, r.height),
          };
        }''')
        self.assertEqual(cover_info['gridCount'], 0)
        self.assertEqual(cover_info['coverSrc'], 'https://img.test/b1-uniq-wide.svg')
        self.assertEqual(cover_info['expectedFirst'], 'https://img.test/b1-uniq-wide.svg')
        self.assertGreater(cover_info['ratio'], 2.5, f'单图 cover 不应被宫格 1:1 裁切: {cover_info}')

        # 点单图 cover -> 1 / 4，依次右翻贯通 cover + 正文 3 图
        page.locator('#articleBody img.art-cover').click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 4')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/b1-uniq-wide.svg')
        page.keyboard.press('ArrowRight')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '2 / 4')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/b1-dup1.svg')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

        # 2b. 2 重叠 + 2 独有 -> 顶部 2 图网格，点宫格第 2 张打开 2 / 4（不再被 data-media-list 割裂为 2 / 2）
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        page.locator('#blRows .b-title', has_text='博客部分重叠（剩 2 张）').click()
        page.wait_for_selector('#articleView.on #articleBody .media-grid.n2')
        self.assertEqual(page.locator('#articleBody .media-grid .cell').count(), 2)
        page.locator('#articleBody .media-grid .cell').nth(1).click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '2 / 4')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/b2-uniq2.svg')
        page.keyboard.press('ArrowRight')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '3 / 4')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/b2-dup1.svg')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

    # 红队场景 3：Wave 1 canonicalImageKey 剥离 ?w=800 识别同源重图，仅保留独有 enclosure 图并全文串联灯箱 2 / 2
    def test_3_blog_query_diff_zero_heuristics_preserved(self):
        page = self._open(390)
        self._open_blogger_tab(page)
        page.locator('#blRows .b-title', has_text='博客参数差异与零启发式').click()
        page.wait_for_selector('#articleView.on #articleBody .art-blocks')
        # b3-same.svg?w=800 与正文 b3-same.svg 经 canonicalImageKey 去重，仅保留独有 b3-enc.svg 作单图封面
        self.assertEqual(page.locator('#articleBody .media-grid').count(), 0)
        self.assertEqual(page.locator('#articleBody img.cover').get_attribute('src'), 'https://img.test/b3-enc.svg')
        page.locator('#articleBody .b-img img').first.click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '2 / 2')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/b3-same.svg')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

    # 红队场景 4：严格排除 .art-orig / .orig / .quote 图片（折叠态与展开「看原文」态均绝不混入）
    def test_4_lightbox_excludes_art_orig_orig_and_quote_images(self):
        def inject_art_orig(doc):
            for it in doc.get('items', []):
                if it.get('id') == 'cna-world:0':
                    it.pop('chinese_release', None)
                    it['source_id'] = 'synth-rss'
                    it['lang'] = 'en'
                    it['translated'] = True
                    it['title'] = 'Original English Headline'
                    it['summary'] = 'Original English summary'
                    it['blocks'] = [
                        {'type': 'p', 'text': 'Original English paragraph'},
                        {'type': 'img', 'src': 'https://img.test/news-orig-only.svg', 'alt': 'orig'},
                    ]
                    it['translation'] = {
                        'title': '合成译文新闻：排除原稿图与灯箱串联',
                        'summary': '译文摘要',
                        'label': '机器翻译',
                        'blocks': [
                            {'type': 'p', 'text': '译文主正文段落一'},
                            {'type': 'img', 'src': 'https://img.test/news-tr-1.svg', 'alt': '译文配图 1'},
                            {'type': 'p', 'text': '译文主正文段落二'},
                            {'type': 'img', 'src': 'https://img.test/news-tr-2.svg', 'alt': '译文配图 2'},
                        ],
                    }

        def inject_blog_orig(doc):
            for it in doc.get('items', []):
                if it.get('id') == 'blog-prb1:4':
                    it.pop('chinese_release', None)
                    it['lang'] = 'en'
                    it['translated'] = True
                    it['title'] = 'Original Blog Headline'
                    it['summary'] = 'Original Blog summary'
                    it['blocks'] = [
                        {'type': 'p', 'text': 'Original blog text'},
                        {'type': 'img', 'src': 'https://img.test/b4-orig-hidden.svg', 'alt': '原稿图'},
                    ]
                    it['translation'] = {
                        'title': '译文博客排除原稿与引用图',
                        'summary': '译文摘要',
                        'label': '机器翻译',
                        'blocks': [
                            {'type': 'p', 'text': '译文正文一段'},
                            {'type': 'img', 'src': 'https://img.test/b4-tr1.svg', 'alt': '主正文图 1'},
                            {'type': 'img', 'src': 'https://img.test/b4-tr2.svg', 'alt': '主正文图 2'},
                        ],
                    }

        page = self._open(390, page1_mutator=inject_art_orig, blogger_mutator=inject_blog_orig)
        # 4a. 新闻 .art-orig（切原文隐藏中文正文，切回中文后点正文图验证原稿图绝不混入主正文灯箱）
        page.locator('.feed-row h3', has_text='合成译文新闻：排除原稿图与灯箱串联').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks] .b-img img')
        page.locator('#articleBody [data-art-orig]').click()
        page.wait_for_selector('#articleBody .art-orig.on img')
        self.assertTrue(page.locator('#articleBody [data-blocks]').is_hidden(), '原文态纯切换隐藏中文正文')
        page.locator('#articleBody [data-art-orig]').click()
        page.wait_for_selector('#articleBody [data-blocks] .b-img img')

        page.locator('#articleBody [data-blocks] .b-img img').first.click()
        page.wait_for_selector('#zoomView.on')
        # 主图应为 cover + 2 张译文图 = 3 张，不含 news-orig-only.svg
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '2 / 3')
        seen = []
        for _ in range(3):
            seen.append(page.locator('#zoomStage > img').get_attribute('src'))
            page.keyboard.press('ArrowRight')
        self.assertEqual(
            set(seen),
            {'https://img.test/news-cover.svg', 'https://img.test/news-tr-1.svg', 'https://img.test/news-tr-2.svg'},
        )
        self.assertNotIn('https://img.test/news-orig-only.svg', seen)
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        # 4b. 博客 .orig + .quote（切原文验证纯切换，切回中文后仍绝不混入 b4-orig-hidden.svg 和 b4-quote-only.svg）
        self._open_blogger_tab(page)
        page.locator('#blRows .b-title', has_text='译文博客排除原稿与引用图').click()
        page.wait_for_selector('#articleView.on #articleBody [data-orig]')
        page.locator('#articleBody [data-orig]').click()
        page.wait_for_selector('#articleBody .orig.on img')
        self.assertTrue(page.locator('#articleBody [data-blocks]').is_hidden(), '博客原文态纯切换隐藏中文正文')
        page.locator('#articleBody [data-orig]').click()
        page.wait_for_selector('#articleBody [data-blocks] .b-img img')
        self.assertEqual(page.locator('#articleBody .quote .media-grid img').count(), 1)

        page.locator('#articleBody [data-blocks] .b-img img').first.click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 2')
        seen_blog = []
        for _ in range(2):
            seen_blog.append(page.locator('#zoomStage > img').get_attribute('src'))
            page.keyboard.press('ArrowRight')
        self.assertEqual(seen_blog, ['https://img.test/b4-tr1.svg', 'https://img.test/b4-tr2.svg'])
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

        # 点 .quote 内图片保持独立灯箱（1 / 1），不混入主正文图
        page.locator('#articleBody .quote .media-grid .cell').first.click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 1')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/b4-quote-only.svg')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

    # 红队场景 5：非博客平台隔离 + 列表卡片外层宫格灯箱零回归 + 详情精确去重串联
    def test_5_non_blog_isolation_and_list_card_lightbox_preserved(self):
        page = self._open(390)
        self._open_blogger_tab(page, rhythm='quick')
        wb_card = page.locator('#blRows article[data-id="weibo-prb1:0"]')
        wb_card.scroll_into_view_if_needed()
        # 列表外层宫格仍为 3 图灯箱（1 / 3）
        wb_card.locator('.media-grid .cell').first.click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 3')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

        # 进入微博详情：顶部 3 图宫格保留（非博客不去重），点图灯箱按精确 URL 去重串联为 4 张（wb-1/2/3 + wb-body-4）
        wb_card.locator('.b-text a').click()
        page.wait_for_selector('#articleView.on #articleBody .media-grid.n3')
        self.assertEqual(page.locator('#articleBody .media-grid .cell').count(), 3, '微博顶部宫格不受博客去重影响')
        # 点正文里与宫格第 1 张同 URL 的 wb-1 -> 精准落回 1 / 4
        page.locator('#articleBody [data-blocks] .b-img img').nth(0).click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 4')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/wb-1.svg')
        page.keyboard.press('ArrowLeft')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '4 / 4')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/wb-body-4.svg')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

    # 红队场景 6：PR-A 破图兼容（失败隐藏时不入灯箱、点占位/重试不误开灯箱、重试成功后重新参与 1 / N）
    def test_6_broken_image_excluded_from_lightbox_and_rejoins_after_retry(self):
        attempts = []

        def handler(url, route):
            if 'brk-retryable.svg' in url:
                attempts.append(url)
                if len(attempts) == 1:
                    route.fulfill(status=500, body='')
                else:
                    route.fulfill(status=200, body=_svg('RECOVERED OK', bg='#197A46'), content_type='image/svg+xml')
                return True
            return False

        page = self._open(390, img_handler=handler)
        page.locator('.feed-row h3', has_text='合成破图恢复新闻').click()
        page.wait_for_selector('#articleView.on #articleBody .b-img .img-fallback')

        # 1. 破图态：点正常封面打开灯箱，只有 2 张（cover + brk-body-ok），破图 brk-retryable 不入队
        page.locator('#articleBody img.art-cover').click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 2')
        page.keyboard.press('ArrowRight')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '2 / 2')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/brk-body-ok.svg')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

        # 2. 点击占位标题与重试按钮：不误开灯箱，且重试成功后恢复为正常图片
        fb = page.locator('#articleBody .b-img .img-fallback')
        fb.locator('.img-fallback-title').click()
        self.assertEqual(page.locator('#zoomView.on').count(), 0, '点击破图占位不得误开灯箱')
        fb.locator('[data-img-retry]').click()
        fb.wait_for(state='detached')
        self.assertEqual(page.locator('#zoomView.on').count(), 0, '点击重试按钮不得误开灯箱')

        # 3. 重试恢复后：重新参与 1 / 3 灯箱，点击恢复图精准定位 2 / 3
        page.locator('#articleBody .b-img img').nth(0).click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '2 / 3')
        self.assertEqual(page.locator('#zoomStage > img').get_attribute('src'), 'https://img.test/brk-retryable.svg')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')


if __name__ == '__main__':
    unittest.main()
