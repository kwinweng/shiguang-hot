"""item:258 PR-B2（右下角折叠长文目录）浏览器红队回归测试。

全部使用合成数据，离线回环路由，覆盖全部 8 组红队边界场景（390×844 与 1440×900 深浅双模）。
"""
from __future__ import annotations

import http.server
import json
import mimetypes
import socketserver
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright

from rebang.bloggers.common import blocks_text
from rebang.site import builder

NOW = datetime(2026, 12, 14, 5, 30, tzinfo=timezone.utc)


def _svg(label: str, *, w: int = 800, h: int = 320, bg: str = '#1868DB') -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
        f'<rect width="100%" height="100%" fill="{bg}"/>'
        f'<text x="40" y="{h // 2 + 10}" fill="#fff" font-size="28" font-family="sans-serif">{label}</text>'
        f'</svg>'
    )


def _para(tag: str, min_chars: int = 160) -> str:
    base = (
        f'{tag}：这是一段用于离线红队回归的合成中文长文正文，确保主正文可见字数满足门槛，'
        '并在不同字号档位和双端视口下真实撑开多屏滚动高度，以便检验目录定位、实时坐标计算与滚动高亮。'
    )
    out = base
    while len(out) < min_chars:
        out += '补充说明当前章节的技术背景、实现边界与无障碍约束，避免任何硬编码偏移假设。'
    return out


def _weekly_13_blocks() -> list[dict]:
    """13 节周刊长文（含嵌套 h2/h3、两个重名「核心要点」、正文图与破图），可见字数 > 2600 字。"""
    sections = [
        (2, '一、密码学正在经历怎样的代际切换'),
        (2, '二、科技动态'),
        (3, '1、浏览器全面启用混合后量子密钥交换'),
        (3, '核心要点'),  # 重名 1（index 3）
        (3, '2、为什么不用 Rust 重写 ESLint'),
        (3, '3、开源模型占了 Token 消耗量的 73%'),
        (3, '4、Zig、C、Rust 和 Go 怎么选择？'),
        (2, '三、文章推荐'),
        (3, '5、HTML 的 en-GB 与 en_GB 差异'),
        (3, '核心要点'),  # 重名 2（index 9）
        (2, '四、工具与资源'),
        (3, '6、离线构建与静态阅读器实践'),
        (2, '五、本周一句与结语'),
    ]
    blocks: list[dict] = [
        {'type': 'p', 'text': '导语：这里记录每周值得分享的科技内容，用于验证 13 节长文折叠目录、重名章节精准跳转与深浅双模布局。'},
    ]
    for idx, (level, title) in enumerate(sections):
        blocks.append({'type': 'h', 'level': level, 'text': title})
        blocks.append({'type': 'p', 'text': _para(f'第 {idx + 1} 节（{title}）上段', 130)})
        if idx == 0:
            blocks.append({'type': 'img', 'src': 'https://img.test/weekly-fig-1.svg', 'alt': '后量子握手对比图'})
        elif idx == 4:
            blocks.append({'type': 'img', 'src': 'https://img.test/weekly-fig-2.svg', 'alt': '架构对比图'})
        blocks.append({'type': 'p', 'text': _para(f'第 {idx + 1} 节（{title}）下段', 130)})
    return blocks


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
    body_blocks = blocks if blocks is not None else [{'type': 'p', 'text': f'合成短文正文 {idx}'}]
    return {
        'id': f'blog-prb2:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-prb2',
        'source_name': '合成技术周刊',
        'title': title,
        'summary': f'合成摘要 {idx}：用于验证 PR-B2 长文目录。',
        'body': blocks_text(body_blocks),
        'blocks': body_blocks,
        'url': extra.pop('url', f'https://example.test/blog-prb2/{idx}'),
        'published_at': (NOW - timedelta(minutes=idx + 1)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': extra.pop('lang', 'zh'),
        'translated': extra.pop('translated', False),
        'blogger': blogger,
        **extra,
    }


def _news(idx: int, title: str, *, blocks=None, body=None, **extra):
    has_blocks = blocks is not None
    text_body = body if body is not None else (blocks_text(blocks) if has_blocks else f'合成新闻正文 {idx}')
    return {
        'id': f'cna-world:prb2-{idx}',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'cna-world',
        'source_name': '合成资讯',
        'title': title,
        'summary': f'合成新闻摘要 {idx}',
        'body': text_body,
        'web_body_source': 'article',
        'blocks': blocks,
        'url': f'https://example.test/news-prb2/{idx}',
        'published_at': (NOW - timedelta(minutes=idx + 1)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        **extra,
    }


class ReadingPrB2BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'

        # 0: 13 节周刊长文（同时含重复宫格验证 PR-B1 零回归）
        weekly_blocks = _weekly_13_blocks()
        # 1: <1500 字但有 4 个 h2 -> 静默隐藏
        short_multi_h_blocks = [
            {'type': 'h', 'level': 2, 'text': '短文一'},
            {'type': 'p', 'text': '不到一千五百字的短文第一段。' * 6},
            {'type': 'h', 'level': 2, 'text': '短文二'},
            {'type': 'p', 'text': '不到一千五百字的短文第二段。' * 6},
            {'type': 'h', 'level': 3, 'text': '短文三'},
            {'type': 'p', 'text': '不到一千五百字的短文第三段。' * 6},
        ]
        # 2: >=1500 字但只有 1 个有效 h2（test_1 中再通过路由注入空白 h2/h3 凑数 -> 仍须静默隐藏）
        one_valid_h_blocks = [
            {'type': 'h', 'level': 2, 'text': '唯一有效标题'},
            {'type': 'p', 'text': _para('长段落甲', 850)},
            {'type': 'p', 'text': _para('长段落乙', 850)},
        ]
        # 3: 恶意标题文本 XSS 防御（>=1500 字 + 3 个标题）
        xss_blocks = [
            {'type': 'h', 'level': 2, 'text': '"><img src=x onerror=window.__xss=1>'},
            {'type': 'p', 'text': _para('安全正文一', 820)},
            {'type': 'h', 'level': 3, 'text': '<script>window.__xss=2</script> & 正常字'},
            {'type': 'p', 'text': _para('安全正文二', 820)},
            {'type': 'h', 'level': 2, 'text': "javascript:alert('xss') 常规标题"},
            {'type': 'p', 'text': _para('安全正文三', 200)},
        ]
        # 4: 译文博客（路由注入 .orig 原稿与 .quote 引用同文本标题）
        tr_blog_blocks = [
            {'type': 'h', 'level': 2, 'text': '主正文第一章'},
            {'type': 'p', 'text': _para('主正文第一段', 850)},
            {'type': 'h', 'level': 3, 'text': '主正文第二节'},
            {'type': 'p', 'text': _para('主正文第二段', 850)},
        ]

        posts = [
            _blog_post(
                0,
                '科技爱好者周刊（第 423 期）：13 节长文目录验证',
                image={'url': 'https://img.test/weekly-fig-1.svg'},
                media=[
                    {'type': 'image', 'url': 'https://img.test/weekly-fig-1.svg'},
                    {'type': 'image', 'url': 'https://img.test/weekly-fig-2.svg'},
                ],
                blocks=weekly_blocks,
            ),
            _blog_post(1, '短文多标题：不足 1500 字静默隐藏', blocks=short_multi_h_blocks),
            _blog_post(2, '长文仅一有效标题：含空白标题凑数静默隐藏', blocks=one_valid_h_blocks),
            _blog_post(3, '恶意标题文本：textContent 零 XSS 验证', blocks=xss_blocks),
            _blog_post(
                4,
                '译文博客排除原稿与引用区标题',
                blocks=tr_blog_blocks,
                blogger={
                    'quote': {
                        'kind': 'quote',
                        'display_name': '被引用作者',
                        'handle': 'qauthor',
                        'text': '引用区正文文本',
                    },
                },
            ),
        ]

        news = [
            # 新闻 0：13 节长文（用于列表翻篇与新闻 .art-orig 隔离验证）
            _news(0, '合成长文新闻：13 节目录与原稿隔离', blocks=weekly_blocks),
            # 新闻 1：无 blocks 的纯文本长译文（>=1500 字但无 blocks）-> 静默隐藏
            _news(1, '合成无 blocks 长译文：目录静默隐藏', blocks=None, body=_para('无块纯文本', 1700)),
            # 新闻 2：短新闻（切篇清理验证）
            _news(2, '合成短新闻：切篇自动清理目录', blocks=short_multi_h_blocks),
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

    def _open(self, width=390, *, scheme='dark', page1_mutator=None, blogger_mutator=None):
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
                name = url.path.lstrip('/')
                return route.fulfill(status=200, body=_svg(name), content_type='image/svg+xml')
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

    def _open_blogger_tab(self, page):
        btn = page.locator('.tabbar [data-view="blogger"]')
        if btn.is_visible():
            btn.click()
        else:
            page.locator('.desk-nav [data-desk-view="blogger"]').click()
        page.wait_for_selector('#view-blogger.on #blRhythmTabs')
        page.locator('#blRhythmTabs [data-rhythm="read"]').click()
        page.wait_for_selector('#view-blogger.on #blRows .tweet')

    # 红队 1：不足 1500 字 / 仅 1 有效 h2（含空白 h2 凑数）/ 无 blocks 长译文 -> 目录完全静默隐藏
    def test_1_threshold_gating_silent_hide(self):
        def inject_blank_headings(doc):
            for it in doc.get('items', []):
                if it.get('id') == 'blog-prb2:2':
                    it['blocks'] = [
                        {'type': 'h', 'level': 2, 'text': '唯一有效标题'},
                        {'type': 'p', 'text': _para('长段落甲', 850)},
                        {'type': 'h', 'level': 2, 'text': '   \t\n  '},
                        {'type': 'h', 'level': 3, 'text': ''},
                        {'type': 'p', 'text': _para('长段落乙', 850)},
                    ]

        page = self._open(390, blogger_mutator=inject_blank_headings)
        # 1a. 无 blocks 长译文新闻
        page.locator('.feed-row h3', has_text='合成无 blocks 长译文').click()
        page.wait_for_selector('#articleView.on')
        self.assertTrue(page.locator('#tocBtn').is_hidden(), '无 blocks 文章必须静默隐藏目录')
        self.assertTrue(page.locator('#artToc').evaluate('e => e.hidden'))
        self.assertFalse(page.locator('#articleView').evaluate("el => el.classList.contains('has-toc')"))
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        # 1b. 博主短文（<1500 字，3 标题）与长文仅 1 有效标题（含空白标题）
        self._open_blogger_tab(page)
        for title in ('短文多标题：不足 1500 字静默隐藏', '长文仅一有效标题：含空白标题凑数静默隐藏'):
            page.locator('#blRows .b-title', has_text=title).click()
            page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
            self.assertTrue(page.locator('#tocBtn').is_hidden(), f'{title} 必须静默隐藏目录')
            self.assertTrue(page.locator('#artToc').evaluate('e => e.hidden'))
            self.assertEqual(page.locator('#tocList button').count(), 0)
            self.assertFalse(page.locator('#articleView').evaluate("el => el.classList.contains('has-toc')"))
            page.locator('#btnBack').click()
            page.locator('#articleView').wait_for(state='hidden')

    # 红队 2：13 节周刊（含两个重名「核心要点」与 h2/h3 嵌套）+ Aa 调至 26px 实时重算精准跳转 + 零 hash 污染
    def test_2_duplicate_headings_and_font_resize_live_jump_no_hash_change(self):
        page = self._open(390)
        self._open_blogger_tab(page)
        page.locator('#blRows .b-title', has_text='科技爱好者周刊（第 423 期）').click()
        page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')

        hash_before = page.evaluate('location.hash')
        hist_before = page.evaluate('history.length')
        self.assertEqual(page.locator('#artTocN').inner_text().strip(), '13')

        # 展开目录校验按钮类型（全为 button 无 a[href]）与两个重名项
        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        toc_audit = page.evaluate('''() => {
          const list = document.querySelector('#tocList');
          const btns = [...list.querySelectorAll('button[data-toc-i]')];
          const links = list.querySelectorAll('a');
          return {
            btnCount: btns.length,
            linkCount: links.length,
            dupIndices: btns.filter(b => b.textContent === '核心要点').map(b => Number(b.dataset.tocI)),
          };
        }''')
        self.assertEqual(toc_audit['btnCount'], 13)
        self.assertEqual(toc_audit['linkCount'], 0, '目录项严禁使用 <a>')
        self.assertEqual(toc_audit['dupIndices'], [3, 9])

        # 点击第 1 个「核心要点」(index 3) -> 精准滚动到第 1 个 DOM 节点，面板自动收起
        page.locator('#tocList button[data-toc-i="3"]').click()
        page.wait_for_selector('#tocPanel', state='hidden')
        page.wait_for_function('''() => {
          const hs = [...document.querySelectorAll('#articleBody [data-blocks] h2, #articleBody [data-blocks] h3')];
          const bar = document.querySelector('#artBar').getBoundingClientRect();
          const r = hs[3].getBoundingClientRect();
          return r.top >= bar.bottom + 2 && r.top <= bar.bottom + 24;
        }''')
        scroll_dup1 = page.evaluate('document.querySelector("#articleBody").scrollTop')

        # 点击第 2 个「核心要点」(index 9) -> 精准滚动到第 2 个 DOM 节点（远大于第 1 个位置）
        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#tocList button[data-toc-i="9"]').click()
        page.wait_for_selector('#tocPanel', state='hidden')
        page.wait_for_function('''() => {
          const hs = [...document.querySelectorAll('#articleBody [data-blocks] h2, #articleBody [data-blocks] h3')];
          const bar = document.querySelector('#artBar').getBoundingClientRect();
          const r = hs[9].getBoundingClientRect();
          return r.top >= bar.bottom + 2 && r.top <= bar.bottom + 24;
        }''')
        scroll_dup2 = page.evaluate('document.querySelector("#articleBody").scrollTop')
        self.assertGreater(scroll_dup2, scroll_dup1 + 400, '两个重名标题必须分别跳至不同 DOM 节点')

        # 调大 Aa 至最大档 22px（大幅重排），先滚回顶部，再点第 2 个「核心要点」(index 9)，验证实时重算不被 #artBar 遮挡
        page.locator('#dFont').click()
        page.wait_for_selector('#aaPopover.on #aaFontInc')
        for _ in range(8):
            if page.locator('#aaFontInc').is_disabled():
                break
            page.locator('#aaFontInc').click()
        page.keyboard.press('Escape')
        page.wait_for_selector('#aaPopover.on', state='detached')
        page.evaluate('document.querySelector("#articleBody").scrollTop = 0')

        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#tocList button[data-toc-i="9"]').click()
        page.wait_for_selector('#tocPanel', state='hidden')
        page.wait_for_function('''() => {
          const hs = [...document.querySelectorAll('#articleBody [data-blocks] h2, #articleBody [data-blocks] h3')];
          const bar = document.querySelector('#artBar').getBoundingClientRect();
          const body = document.querySelector('#articleBody').getBoundingClientRect();
          const r = hs[9].getBoundingClientRect();
          return r.top >= Math.max(bar.bottom, body.top) + 2 && r.top <= Math.max(bar.bottom, body.top) + 24;
        }''')
        scroll_dup2_big = page.evaluate('document.querySelector("#articleBody").scrollTop')
        self.assertGreater(scroll_dup2_big, scroll_dup2 + 100, '调大字号至 26px 后目标坐标应实时重算变大')

        # 跳转全程 location.hash 与 history.length 零变化
        self.assertEqual(page.evaluate('location.hash'), hash_before, '跳转前后 location.hash 必须逐字符零变化')
        self.assertEqual(page.evaluate('history.length'), hist_before, '目录跳转严禁新增 history 条目')

    # 红队 3：含 .art-orig / .orig 原稿与 .quote 同文本标题 -> 零标题 id 且目录仅收主正文 [data-blocks]
    def test_3_excludes_orig_and_quote_headings_and_zero_heading_ids(self):
        def inject_news_orig(doc):
            for it in doc.get('items', []):
                if it.get('id') == 'cna-world:prb2-0':
                    it.pop('chinese_release', None)
                    it['source_id'] = 'synth-rss'
                    it['lang'] = 'en'
                    it['translated'] = True
                    it['title'] = 'Original English Long Article'
                    it['summary'] = 'Original English summary'
                    it['blocks'] = [
                        {'type': 'h', 'level': 2, 'text': '原稿独占章节一'},
                        {'type': 'p', 'text': 'Original English paragraph one'},
                        {'type': 'h', 'level': 3, 'text': '核心要点'},
                        {'type': 'p', 'text': 'Original English paragraph two'},
                    ]
                    it['translation'] = {
                        'title': '合成长文新闻：13 节目录与原稿隔离',
                        'summary': '译文摘要',
                        'label': '机器翻译',
                        'blocks': _weekly_13_blocks(),
                    }

        def inject_blog_orig(doc):
            for it in doc.get('items', []):
                if it.get('id') == 'blog-prb2:4':
                    it.pop('chinese_release', None)
                    it['lang'] = 'en'
                    it['translated'] = True
                    it['title'] = 'Original Blog Title'
                    it['summary'] = 'Original Blog summary'
                    it['blocks'] = [
                        {'type': 'h', 'level': 2, 'text': '原稿章节甲'},
                        {'type': 'p', 'text': 'Original blog text'},
                        {'type': 'h', 'level': 3, 'text': '原稿章节乙'},
                    ]
                    it['translation'] = {
                        'title': '译文博客排除原稿与引用区标题',
                        'summary': '译文摘要',
                        'label': '机器翻译',
                        'blocks': [
                            {'type': 'h', 'level': 2, 'text': '主正文第一章'},
                            {'type': 'p', 'text': _para('主正文第一段', 850)},
                            {'type': 'h', 'level': 3, 'text': '主正文第二节'},
                            {'type': 'p', 'text': _para('主正文第二段', 850)},
                        ],
                    }

        page = self._open(390, page1_mutator=inject_news_orig, blogger_mutator=inject_blog_orig)
        # 3a. 新闻 .art-orig
        page.locator('.feed-row h3', has_text='合成长文新闻：13 节目录与原稿隔离').click()
        page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')
        page.locator('#articleBody [data-art-orig]').click()
        page.wait_for_selector('#articleBody .art-orig.on h2')

        news_audit = page.evaluate('''() => {
          const allH = [...document.querySelectorAll('#articleBody h2, #articleBody h3')];
          const withId = allH.filter(h => h.hasAttribute('id')).length;
          const tocTexts = [...document.querySelectorAll('#tocList button')].map(b => b.textContent);
          return {totalH: allH.length, withId, tocTexts};
        }''')
        self.assertGreater(news_audit['totalH'], 13, '页面应同时含主正文与 .art-orig 标题')
        self.assertEqual(news_audit['withId'], 0, '主正文与原稿均严禁写入标题 id')
        self.assertEqual(len(news_audit['tocTexts']), 13)
        self.assertNotIn('原稿独占章节一', news_audit['tocTexts'])

        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        # 3b. 博客 .orig + 注入 .quote 内 [data-blocks] 标题双重隔离验证
        self._open_blogger_tab(page)
        page.locator('#blRows .b-title', has_text='译文博客排除原稿与引用区标题').click()
        page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')
        page.locator('#articleBody [data-orig]').click()
        page.wait_for_selector('#articleBody .orig.on h2')
        blog_audit = page.evaluate('''() => {
          const allH = [...document.querySelectorAll('#articleBody h2, #articleBody h3')];
          const withId = allH.filter(h => h.hasAttribute('id')).length;
          const tocTexts = [...document.querySelectorAll('#tocList button')].map(b => b.textContent);
          return {withId, tocTexts};
        }''')
        self.assertEqual(blog_audit['withId'], 0, '博客主正文与 .orig 均严禁写入标题 id')
        self.assertEqual(blog_audit['tocTexts'], ['主正文第一章', '主正文第二节'])

    # 红队 4：键盘 Esc / ArrowLeft / ArrowRight 拦截 + 焦点恢复 + 点面板外收起
    def test_4_keyboard_escape_arrows_focus_restore_and_outside_click(self):
        page = self._open(1440)
        page.locator('.feed-row h3', has_text='合成长文新闻：13 节目录与原稿隔离').click()
        page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')
        initial_title = page.locator('#articleBody .art-title').inner_text().strip()

        for key in ('Escape', 'ArrowLeft', 'ArrowRight'):
            with self.subTest(key=key):
                page.locator('#btnArtToc').click()
                page.wait_for_selector('#tocPanel:not([hidden])')
                page.keyboard.press(key)
                page.wait_for_selector('#tocPanel', state='hidden')
                self.assertTrue(page.locator('#articleView.on').is_visible(), f'面板展开时按 {key} 绝不得关闭详情')
                self.assertEqual(
                    page.locator('#articleBody .art-title').inner_text().strip(),
                    initial_title,
                    f'面板展开时按 {key} 绝不得翻篇',
                )
                self.assertEqual(
                    page.evaluate('document.activeElement && document.activeElement.id'),
                    'btnArtToc',
                    f'按 {key} 关闭目录后焦点必须回到 #btnArtToc',
                )

        # 点面板内关闭按钮 #tocClose -> 恢复焦点到 #btnArtToc
        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#tocClose').click()
        page.wait_for_selector('#tocPanel', state='hidden')
        self.assertEqual(page.evaluate('document.activeElement && document.activeElement.id'), 'btnArtToc')

        # 点面板外正文区域 -> 收起面板，且不关闭详情
        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#articleBody .art-title').click()
        page.wait_for_selector('#tocPanel', state='hidden')
        self.assertTrue(page.locator('#articleView.on').is_visible())

        # 目录收起后，ArrowRight 正常翻篇，Esc 正常关闭详情
        page.keyboard.press('ArrowRight')
        page.locator('#articleBody .art-title', has_text='合成无 blocks 长译文').wait_for()
        page.keyboard.press('Escape')
        page.locator('#articleView').wait_for(state='hidden')

    # 红队 5：390×844 & 1440×900 深浅双模：浮钮在 .d-dock 上方约 10px、面板限高 <=58% 可滚、桌面 100% 收在 620px 弹窗内、滚动高亮切换
    def test_5_dual_viewport_dual_theme_geometry_and_scroll_spy(self):
        for width in (390, 1440):
            for scheme in ('dark', 'light'):
                with self.subTest(width=width, scheme=scheme):
                    page = self._open(width, scheme=scheme)
                    self._open_blogger_tab(page)
                    page.locator('#blRows .b-title', has_text='科技爱好者周刊（第 423 期）').click()
                    page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')

                    # Wave 1 几何校验：目录按钮集成在顶栏 #artBar，与正文区域 0 重叠，旧右下角压字浮球隐藏
                    fab_geo = page.evaluate('''() => {
                      const av = document.querySelector('#articleView').getBoundingClientRect();
                      const bar = document.querySelector('#artBar').getBoundingClientRect();
                      const body = document.querySelector('#articleBody').getBoundingClientRect();
                      const btn = document.querySelector('#btnArtToc');
                      const r = btn.getBoundingClientRect();
                      const a = getComputedStyle(btn, '::after');
                      const fab = document.querySelector('#tocBtn');
                      const overlapBody = r.right > body.left + 0.5 && r.left < body.right - 0.5 && r.bottom > body.top + 0.5 && r.top < body.bottom - 0.5;
                      return {
                        hitW: Math.max(r.width, parseFloat(a.width) || 0),
                        hitH: Math.max(r.height, parseFloat(a.height) || 0),
                        inArtBar: r.top >= bar.top - 0.5 && r.bottom <= bar.bottom + 0.5 && r.left >= bar.left - 0.5 && r.right <= bar.right + 0.5,
                        overlapBody,
                        fabHidden: !fab || getComputedStyle(fab).display === 'none',
                        avWidth: Math.round(av.width),
                        expanded: btn.getAttribute('aria-expanded'),
                      };
                    }''')
                    self.assertTrue(fab_geo['inArtBar'], f'目录按钮应位于顶栏内: {fab_geo}')
                    self.assertFalse(fab_geo['overlapBody'], f'目录按钮绝不得与正文区域重叠: {fab_geo}')
                    self.assertTrue(fab_geo['fabHidden'], f'旧右下角压字浮球必须隐藏: {fab_geo}')
                    self.assertGreaterEqual(fab_geo['hitW'], 44, fab_geo)
                    self.assertGreaterEqual(fab_geo['hitH'], 44, fab_geo)
                    self.assertEqual(fab_geo['expanded'], 'false')
                    if width == 1440:
                        self.assertGreaterEqual(fab_geo['avWidth'], 700, f'桌面三栏右栏书页应宽于 700px: {fab_geo}')

                    # 展开态几何校验：宽、限高 <= 58%、内部可滚、h3 缩进 > h2、100% 收在弹窗内、三重高亮标记
                    page.locator('#btnArtToc').click()
                    page.wait_for_selector('#tocPanel:not([hidden])')
                    page.wait_for_timeout(180)
                    panel_geo = page.evaluate('''() => {
                      const av = document.querySelector('#articleView').getBoundingClientRect();
                      const bar = document.querySelector('#artBar').getBoundingClientRect();
                      const dock = document.querySelector('#dDock').getBoundingClientRect();
                      const btn = document.querySelector('#btnArtToc');
                      const panel = document.querySelector('#tocPanel');
                      const pR = panel.getBoundingClientRect();
                      const list = document.querySelector('#tocList');
                      const l2 = list.querySelector('.toc-l2');
                      const l3 = list.querySelector('.toc-l3');
                      const active = list.querySelector('.toc-item.is-active');
                      const activeCs = active ? getComputedStyle(active) : null;
                      const beforeCs = active ? getComputedStyle(active, '::before') : null;
                      return {
                        panelW: Math.round(pR.width),
                        panelH: pR.height,
                        avH: av.height,
                        heightRatio: pR.height / av.height,
                        scrollable: list.scrollHeight > list.clientHeight + 2,
                        belowArtBar: pR.top >= bar.bottom - 0.5,
                        aboveDock: dock.height === 0 || pR.bottom <= dock.top + 0.5,
                        insideAv: pR.left >= av.left - 0.5 && pR.right <= av.right + 0.5 && pR.top >= av.top - 0.5 && pR.bottom <= av.bottom + 0.5,
                        l2PadLeft: parseFloat(getComputedStyle(l2).paddingLeft),
                        l3PadLeft: parseFloat(getComputedStyle(l3).paddingLeft),
                        btnExpanded: btn.getAttribute('aria-expanded'),
                        activeCurrent: active ? active.getAttribute('aria-current') : null,
                        activeBg: activeCs ? activeCs.backgroundColor : '',
                        barWidth: beforeCs ? parseFloat(beforeCs.width) : 0,
                      };
                    }''')
                    if width == 390:
                        self.assertLessEqual(panel_geo['panelW'], 312)
                    else:
                        self.assertEqual(panel_geo['panelW'], 320)
                    self.assertLessEqual(panel_geo['heightRatio'], 0.58, f'面板限高须 <= 58%: {panel_geo}')
                    self.assertTrue(panel_geo['scrollable'], f'13 节面板内部必须可纵向滚动: {panel_geo}')
                    self.assertTrue(panel_geo['belowArtBar'], f'面板必须位于顶栏下方: {panel_geo}')
                    self.assertTrue(panel_geo['aboveDock'], f'面板不得撞底栏: {panel_geo}')
                    self.assertTrue(panel_geo['insideAv'], f'面板必须 100% 收在弹窗边界内: {panel_geo}')
                    self.assertGreater(panel_geo['l3PadLeft'], panel_geo['l2PadLeft'], 'h3 须相对 h2 缩进')
                    self.assertEqual(panel_geo['btnExpanded'], 'true')
                    self.assertEqual(panel_geo['activeCurrent'], 'location')
                    self.assertNotEqual(panel_geo['activeBg'], 'rgba(0, 0, 0, 0)')
                    self.assertEqual(panel_geo['barWidth'], 3.0, '当前章节左侧须有 3px 品牌蓝条')

                    # 滚动正文 -> 当前章节高亮随滚动实时切换
                    page.locator('#tocClose').click()
                    page.wait_for_selector('#tocPanel', state='hidden')
                    page.evaluate('''() => {
                      const body = document.querySelector('#articleBody');
                      const hs = [...body.querySelectorAll('[data-blocks] h2, [data-blocks] h3')];
                      const bar = document.querySelector('#artBar').getBoundingClientRect();
                      const bodyR = body.getBoundingClientRect();
                      body.scrollTop = Math.max(0, body.scrollTop + hs[7].getBoundingClientRect().top - Math.max(bar.bottom, bodyR.top) - 4);
                    }''')
                    page.wait_for_function('''() => {
                      const a = document.querySelector('#tocList .toc-item.is-active');
                      return a && a.dataset.tocI === '7';
                    }''')
                    self.assertEqual(page.locator('#tocPos').inner_text().strip(), '8 / 13')

    # 红队 6：恶意标题文本经 textContent 安全渲染零 XSS
    def test_6_malicious_heading_text_zero_xss(self):
        page = self._open(390)
        self._open_blogger_tab(page)
        page.locator('#blRows .b-title', has_text='恶意标题文本：textContent 零 XSS 验证').click()
        page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')
        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')

        audit = page.evaluate('''() => {
          const btns = [...document.querySelectorAll('#tocList button')];
          return {
            xss: window.__xss ?? null,
            texts: btns.map(b => b.textContent),
            childElements: btns.map(b => b.childElementCount),
          };
        }''')
        self.assertIsNone(audit['xss'], '恶意标题文本绝不得触发 XSS')
        self.assertEqual(audit['childElements'], [0, 0, 0], '目录按钮内不得被注入子元素')
        self.assertEqual(audit['texts'][0], '"><img src=x onerror=window.__xss=1>')
        self.assertEqual(audit['texts'][1], '<script>window.__xss=2</script> & 正常字')

    # 红队 7：切篇与关闭详情自动收起清理 + PR-A（6 钮底栏）与 PR-B1（宫格去重/灯箱）零回归
    def test_7_lifecycle_cleanup_and_pra_prb1_non_regression(self):
        page = self._open(390)
        self._open_blogger_tab(page)
        # 打开 13 节周刊（同时有顶部 2 图全重叠验证 PR-B1 宫格去重 + 灯箱 1/2）
        page.locator('#blRows .b-title', has_text='科技爱好者周刊（第 423 期）').click()
        page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')
        self.assertEqual(page.locator('#articleBody .media-grid').count(), 0, 'PR-B1 全重叠宫格去重零回归')
        self.assertEqual(page.locator('#dBar button').count(), 6, 'PR-A 6 钮底栏零回归')

        # 展开目录后点正文图 -> 目录自动收起且灯箱正常打开 1 / 2
        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#articleBody .b-img img').first.click()
        page.wait_for_selector('#zoomView.on')
        self.assertTrue(page.locator('#tocPanel').is_hidden(), '打开灯箱时目录自动收起')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 2')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')

        # 展开目录后点下一条切至短文 -> 目录自动收起、清空并隐藏
        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#dBar [data-nav="1"]').click()
        page.locator('#articleBody .b-title', has_text='短文多标题').wait_for()
        self.assertTrue(page.locator('#btnArtToc').is_hidden(), '切篇至短文后目录必须隐藏')
        self.assertTrue(page.locator('#artToc').evaluate('e => e.hidden'))
        self.assertTrue(page.locator('#tocPanel').is_hidden())
        self.assertEqual(page.locator('#tocList button').count(), 0)

        # 切回长文并展开目录，直接关闭详情 -> MutationObserver 自动收起清理目录
        page.locator('#dBar [data-nav="-1"]').click()
        page.wait_for_selector('#btnArtToc:not([hidden])')
        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        self.assertTrue(page.locator('#btnArtToc').is_hidden(), '关闭详情后目录必须自动收起隐藏')
        self.assertTrue(page.locator('#artToc').evaluate('e => e.hidden'))
        self.assertTrue(page.locator('#tocPanel').is_hidden())
        self.assertEqual(page.locator('#tocList button').count(), 0)
        self.assertFalse(page.locator('#articleView').evaluate("el => el.classList.contains('has-toc')"))

    # 红队 8（item:1021）：点击目录跳转途中图片延迟加载/破图占位撑高正文后，目标小节仍精准对齐顶部；用户主动介入立即放手
    def test_8_toc_jump_realigns_after_delayed_images_and_yields_to_user(self):
        out_dir = Path(self.tmp.name) / 'site_toc_delayed'
        in_dir = Path(self.tmp.name) / 'in_toc_delayed'
        in_dir.mkdir(exist_ok=True)

        gate = threading.Event()
        delays = {
            'fig-1.svg': 0.12,
            'fig-3.svg': 0.42,
            'fig-5.svg': 0.78,
            'broken.svg': 0.48,
        }

        class DelayedSiteHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                req_path = unquote(urlsplit(self.path).path)
                if req_path.startswith('/delayed-img/'):
                    name = req_path.rsplit('/', 1)[-1]
                    if name.startswith('gated-'):
                        gate.wait(timeout=3.0)
                    else:
                        time.sleep(delays.get(name, 0.3))
                    if name == 'broken.svg':
                        self.send_error(404)
                        return
                    body = _svg(name, w=800, h=480).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/svg+xml')
                    self.send_header('Content-Length', str(len(body)))
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    self.wfile.write(body)
                    return
                rel = req_path.lstrip('/') or 'index.html'
                target_file = out_dir / rel
                if not target_file.is_file():
                    self.send_error(404)
                    return
                data = target_file.read_bytes()
                ctype = mimetypes.guess_type(str(target_file))[0] or 'application/octet-stream'
                self.send_response(200)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), DelayedSiteHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def build_delayed_blocks(prefix: str, *, include_broken: bool) -> list[dict]:
            blks: list[dict] = [{'type': 'p', 'text': '导语：用于验证目录跳转过程中图片延迟加载撑高正文后的自动对齐。'}]
            for i in range(10):
                blks.append({'type': 'h', 'level': 2, 'text': f'第 {i + 1} 节：深度解析'})
                blks.append({'type': 'p', 'text': _para(f'第 {i + 1} 节上段', 170)})
                if i in (1, 3, 5):
                    blks.append({'type': 'img', 'src': f'http://127.0.0.1:{port}/delayed-img/{prefix}fig-{i}.svg', 'alt': f'图{i}'})
                if include_broken and i == 6:
                    blks.append({'type': 'img', 'src': f'http://127.0.0.1:{port}/delayed-img/broken.svg', 'alt': '破图'})
                blks.append({'type': 'p', 'text': _para(f'第 {i + 1} 节下段', 170)})
            return blks

        news = [
            _news(10, '合成长文：目录跳转交错延迟图与破图撑高验证', blocks=build_delayed_blocks('', include_broken=True)),
            _news(11, '合成长文：用户主动滚动介入立即放手验证', blocks=build_delayed_blocks('gated-', include_broken=False)),
        ]
        (in_dir / 'ingest.json').write_text(json.dumps({
            'schema': 'rebang.items/1', 'producer': 'ingest', 'generated_at': NOW.isoformat(), 'items': news,
        }), encoding='utf-8')
        (in_dir / 'bloggers.json').write_text(json.dumps({
            'schema': 'rebang.items/1', 'producer': 'bloggers', 'generated_at': NOW.isoformat(), 'items': [],
        }), encoding='utf-8')
        (in_dir / 'hotsearch.json').write_text(json.dumps({
            'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': [],
        }), encoding='utf-8')
        with mock.patch.object(builder, '_run_archive', lambda items, out_d, report: None):
            builder.build(out_dir, in_dir, now=NOW, hot_archive_dir=Path(self.tmp.name) / 'hot_d', brief_archive_dir=Path(self.tmp.name) / 'brief_d')

        for reduced in ('no-preference', 'reduce'):
            with self.subTest(reduced_motion=reduced):
                ctx = self.browser.new_context(
                    viewport={'width': 390, 'height': 844},
                    is_mobile=True,
                    has_touch=True,
                    reduced_motion=reduced,
                    timezone_id='Asia/Shanghai',
                )
                self.addCleanup(ctx.close)
                page = ctx.new_page()
                page.set_default_timeout(5000)
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.goto(f'http://127.0.0.1:{port}/index.html')
                page.wait_for_selector('#app:not([aria-busy])')
                page.locator('h3', has_text='目录跳转交错延迟图与破图撑高验证').click()
                page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')

                page.locator('#btnArtToc').click()
                page.wait_for_selector('#tocPanel:not([hidden])')
                page.locator('#tocList button[data-toc-i="8"]').click()
                page.wait_for_selector('#tocPanel', state='hidden')

                # 等待全部延迟图片加载与破图定高占位完成
                page.wait_for_function('''() => {
                  const imgs = [...document.querySelectorAll('#articleBody .b-img img')];
                  const loaded = imgs.filter(im => !im.hidden && im.complete && im.naturalHeight > 0).length;
                  const fb = document.querySelectorAll('#articleBody .img-fallback').length;
                  return loaded === 3 && fb === 1;
                }''', timeout=5000)
                # 等待滚动位置与目标小节位置明确停稳（连续多帧且至少 150ms 无滚动与位移变化，带上限超时报错）
                page.evaluate('''() => new Promise((resolve, reject) => {
                  const body = document.querySelector('#articleBody');
                  const hs = body ? [...body.querySelectorAll('[data-blocks] h2, [data-blocks] h3')] : [];
                  const target = hs[8];
                  if (!body || !target) {
                    reject(new Error('missing #articleBody or target heading'));
                    return;
                  }
                  const MAX_MS = 4000;
                  const MIN_STABLE_FRAMES = 8;
                  const MIN_STABLE_MS = 150;
                  const startedAt = performance.now();
                  let stableSince = startedAt;
                  let stableFrames = 0;
                  let lastScrollTop = body.scrollTop;
                  let lastTargetTop = target.getBoundingClientRect().top;
                  let lastScrollH = body.scrollHeight;
                  let sawScrollEvent = false;
                  let rafId = 0;
                  const cleanup = () => {
                    if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
                    body.removeEventListener('scroll', onScroll);
                  };
                  const onScroll = () => { sawScrollEvent = true; };
                  body.addEventListener('scroll', onScroll, {passive: true});
                  const tick = (now) => {
                    const st = body.scrollTop;
                    const tt = target.getBoundingClientRect().top;
                    const sh = body.scrollHeight;
                    const moved = sawScrollEvent
                      || Math.abs(st - lastScrollTop) >= 0.1
                      || Math.abs(tt - lastTargetTop) >= 0.1
                      || Math.abs(sh - lastScrollH) >= 0.1;
                    sawScrollEvent = false;
                    if (moved) {
                      lastScrollTop = st;
                      lastTargetTop = tt;
                      lastScrollH = sh;
                      stableSince = now;
                      stableFrames = 0;
                    } else {
                      stableFrames += 1;
                      if (stableFrames >= MIN_STABLE_FRAMES && now - stableSince >= MIN_STABLE_MS) {
                        cleanup();
                        resolve();
                        return;
                      }
                    }
                    if (now - startedAt >= MAX_MS) {
                      cleanup();
                      reject(new Error(`TOC scroll did not settle within ${MAX_MS}ms (scrollTop=${st}, targetTop=${tt})`));
                      return;
                    }
                    rafId = requestAnimationFrame(tick);
                  };
                  rafId = requestAnimationFrame(tick);
                })''')

                audit = page.evaluate('''() => {
                  const body = document.querySelector('#articleBody');
                  const bar = document.querySelector('#artBar').getBoundingClientRect();
                  const bodyR = body.getBoundingClientRect();
                  const topEdge = Math.max(bar.bottom, bodyR.top);
                  const hs = [...body.querySelectorAll('[data-blocks] h2, [data-blocks] h3')];
                  const r = hs[8].getBoundingClientRect();
                  const active = document.querySelector('#tocList .toc-item.is-active');
                  const totalImgH = [...body.querySelectorAll('#articleBody .b-img img:not([hidden]), #articleBody .img-fallback')]
                    .reduce((sum, el) => sum + el.getBoundingClientRect().height, 0);
                  return {
                    offsetErrorPx: Math.round(r.top - (topEdge + 10)),
                    activeIdx: active ? Number(active.dataset.tocI) : -1,
                    totalImgH: Math.round(totalImgH),
                  };
                }''')
                self.assertEqual(errors, [])
                self.assertGreater(audit['totalImgH'], 600, f'上方延迟图与破图占位应显著撑高正文: {audit}')
                self.assertLessEqual(abs(audit['offsetErrorPx']), 4, f'延迟图片撑高后目标小节仍须精准对齐顶部: {audit}')
                self.assertEqual(audit['activeIdx'], 8, f'目标小节目录高亮应保持第 9 节: {audit}')

        # 用户主动介入验证：跳转后立刻手动滚动到顶部，再放行延迟图片，绝不得把用户拉回原目录小节
        gate.clear()
        ctx = self.browser.new_context(
            viewport={'width': 390, 'height': 844},
            reduced_motion='reduce',
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(f'http://127.0.0.1:{port}/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        page.locator('h3', has_text='用户主动滚动介入立即放手验证').click()
        page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')

        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#tocList button[data-toc-i="8"]').click()
        page.wait_for_selector('#tocPanel', state='hidden')

        # 模拟用户主动滚轮介入并滚回近顶部
        page.evaluate('''() => {
          const av = document.querySelector('#articleView');
          const body = document.querySelector('#articleBody');
          av.dispatchEvent(new WheelEvent('wheel', {deltaY: -120, bubbles: true}));
          body.scrollTop = 120;
        }''')
        gate.set()
        page.wait_for_timeout(450)
        final_top = page.evaluate('Math.round(document.querySelector("#articleBody").scrollTop)')
        self.assertEqual(errors, [])
        self.assertLess(final_top, 1000, f'用户主动滚轮介入后延迟图加载绝不得把用户拉回原目标小节: scrollTop={final_top}')

    # 红队 9（#303 过冲回归）：平滑滚动中途提前触发 scrollend 写入 scrollTop 后，合成器残余增量过冲必须被自动拉回顶部
    def test_9_toc_jump_recovers_from_mid_smooth_scrollend_overshoot(self):
        page = self._open(390)
        self._open_blogger_tab(page)
        page.locator('#blRows .b-title', has_text='科技爱好者周刊（第 423 期）').click()
        page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')

        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#tocList button[data-toc-i="3"]').click()
        page.wait_for_selector('#tocPanel', state='hidden')
        page.wait_for_function('''() => {
          const hs = [...document.querySelectorAll('#articleBody [data-blocks] h2, #articleBody [data-blocks] h3')];
          const bar = document.querySelector('#artBar').getBoundingClientRect();
          const r = hs[3].getBoundingClientRect();
          return r.top >= bar.bottom + 2 && r.top <= bar.bottom + 24;
        }''')

        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#tocList button[data-toc-i="9"]').click()
        page.wait_for_selector('#tocPanel', state='hidden')
        # 平滑滚动途中人为派发提前到来的 scrollend（模拟前次残留 scrollend），验证不会永久过冲埋进顶栏
        page.wait_for_timeout(180)
        page.evaluate('document.querySelector("#articleBody").dispatchEvent(new Event("scrollend"))')
        page.wait_for_function('''() => {
          const hs = [...document.querySelectorAll('#articleBody [data-blocks] h2, #articleBody [data-blocks] h3')];
          const bar = document.querySelector('#artBar').getBoundingClientRect();
          const r = hs[9].getBoundingClientRect();
          return r.top >= bar.bottom + 2 && r.top <= bar.bottom + 24;
        }''')
        page.wait_for_timeout(450)
        audit = page.evaluate('''() => {
          const body = document.querySelector('#articleBody');
          const bar = document.querySelector('#artBar').getBoundingClientRect();
          const bodyR = body.getBoundingClientRect();
          const topEdge = Math.max(bar.bottom, bodyR.top);
          const hs = [...body.querySelectorAll('[data-blocks] h2, [data-blocks] h3')];
          const r = hs[9].getBoundingClientRect();
          return {
            scrollTop: Math.round(body.scrollTop),
            offsetErrorPx: Math.round(r.top - (topEdge + 10)),
            passesRange: r.top >= bar.bottom + 2 && r.top <= bar.bottom + 24,
          };
        }''')
        self.assertTrue(audit['passesRange'], f'中途 scrollend 触发后仍须精准停在目标小节顶部: {audit}')
        self.assertLessEqual(abs(audit['offsetErrorPx']), 4, audit)


if __name__ == '__main__':
    unittest.main()
