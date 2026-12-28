"""item:258 PR-B3（篇内块级阅读位置记忆 · 本机跨进程最多 20 篇）浏览器红队回归测试。

全部使用合成数据，离线回环路由，覆盖全部 8 组红队边界场景（390×844 与 1440×900 深浅双模）。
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

NOW = datetime(2026, 12, 14, 6, 30, tzinfo=timezone.utc)
READ_POS_KEY = 'rebang_read_pos_v1'


def _svg(label: str, *, w: int = 800, h: int = 320, bg: str = '#1868DB') -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
        f'<rect width="100%" height="100%" fill="{bg}"/>'
        f'<text x="40" y="{h // 2 + 10}" fill="#fff" font-size="28" font-family="sans-serif">{label}</text>'
        f'</svg>'
    )


def _para(tag: str, min_chars: int = 160) -> str:
    base = (
        f'{tag}：这是一段用于 PR-B3 阅读位置记忆红队回归的合成中文长文正文，确保主正文有多屏高度，'
        '并在不同字号档位、懒加载配图与双端视口下稳定验证块级定位锚点与目录同步。'
    )
    out = base
    while len(out) < min_chars:
        out += '补充说明块级锚点不依赖百分比、本机跨进程最多保留二十篇并在读完后自动清除。'
    return out


def _weekly_blocks(tag: str = '主长文') -> list[dict]:
    """10 节带 h2/h3 与插图的长文，可见字数 > 2400 字，兼顾 PR-B2 目录与 PR-B3 块级定位验证。"""
    sections = [
        (2, '一、总体架构与块级锚点'),
        (2, '二、存储边界与异常兜底'),
        (3, '2.1 私密模式与配额超限降级'),
        (3, '2.2 脏 JSON 与非法字段清理'),
        (2, '三、字号重排与懒加载图'),
        (3, '3.1 调大字号不跳位'),
        (3, '3.2 无固有宽高图片稳定回位'),
        (2, '四、连续翻篇与完成清除'),
        (3, '4.1 翻篇默认从头开始读'),
        (2, '五、结语与全链路验收'),
    ]
    blocks: list[dict] = [
        {'type': 'p', 'text': f'{tag}导语：用于验证退出重开、整页刷新、Aa 调字号、LRU 淘汰与目录高亮同步。'},
    ]
    for idx, (level, title) in enumerate(sections):
        blocks.append({'type': 'h', 'level': level, 'text': title})
        blocks.append({'type': 'p', 'text': _para(f'{tag}第 {idx + 1} 节上段（{title}）', 135)})
        if idx == 0:
            blocks.append({'type': 'img', 'src': 'https://img.test/prb3-fig-1.svg', 'alt': '块级锚点示意图'})
        elif idx == 2:
            blocks.append({'type': 'img', 'src': 'https://img.test/prb3-fig-2.svg', 'alt': '字号重排对比图'})
        blocks.append({'type': 'p', 'text': _para(f'{tag}第 {idx + 1} 节下段（{title}）', 135)})
    return blocks


def _blog_post(idx: int, title: str, *, media=None, blocks=None, body=None, **extra):
    blogger = {
        'platform': 'blog',
        'handle': 'prb3-synth',
        'display_name': '合成周刊',
        'avatar': None,
        **(extra.pop('blogger', {})),
    }
    if media is not None:
        blogger['media'] = media
    body_text = body if body is not None else (blocks_text(blocks) if blocks is not None else f'合成短文 {idx}')
    return {
        'id': f'blog-prb3:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-prb3',
        'source_name': '合成周刊',
        'title': title,
        'summary': f'合成摘要 {idx}：PR-B3 阅读位置记忆回归样本。',
        'body': body_text,
        'blocks': blocks,
        'url': extra.pop('url', f'https://example.test/blog-prb3/{idx}'),
        'published_at': (NOW - timedelta(minutes=idx + 1)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': blogger,
        **extra,
    }


def _news(idx: int, title: str, *, blocks=None, body=None, **extra):
    text_body = body if body is not None else (blocks_text(blocks) if blocks is not None else f'合成新闻正文 {idx}')
    return {
        'id': f'cna-world:prb3-{idx}',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'cna-world',
        'source_name': '合成资讯',
        'title': title,
        'summary': f'合成新闻摘要 {idx}',
        'body': text_body,
        'web_body_source': 'article',
        'blocks': blocks,
        'url': f'https://example.test/news-prb3/{idx}',
        'published_at': (NOW - timedelta(minutes=idx + 1)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        **extra,
    }


class ReadingPrB3BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'

        weekly = _weekly_blocks('周刊主文')
        second_long = _weekly_blocks('第二篇长文')
        short_blocks = [
            {'type': 'p', 'text': '这是一篇不足一屏的极短合成文章，不应写入阅读位置记忆。'},
        ]
        # 无 [data-blocks] 纯文本多段落长文（\n 分段 -> 多个 <p>）
        plain_p_long = '\n'.join([_para(f'纯文本段落 {i:02d}', 150) for i in range(1, 22)])
        # 无 [data-blocks] 且无 <p> 的纯文本长博（t-body 内使用 <br>）
        plain_tbody_long = '\n'.join([_para(f'纯文本博主长帖 {i:02d}', 140) for i in range(1, 20)])

        posts = [
            _blog_post(
                0,
                '周刊长文 A：退出刷新与调字号回位验证',
                image={'url': 'https://img.test/prb3-fig-1.svg'},
                media=[
                    {'type': 'image', 'url': 'https://img.test/prb3-fig-1.svg'},
                    {'type': 'image', 'url': 'https://img.test/prb3-fig-2.svg'},
                ],
                blocks=weekly,
            ),
            _blog_post(1, '周刊长文 B：连续翻篇从头读验证', blocks=second_long),
            _blog_post(2, '极短文章 C：不足一屏不写记录', blocks=short_blocks),
            _blog_post(3, '无块纯文本长博 D：scrollTop 安全退化验证', blocks=None, body=plain_tbody_long),
        ]

        news = [
            _news(0, '长文新闻 0：块级回位与目录联动', blocks=weekly),
            _news(1, '纯文本多段长文新闻 1：无 data-blocks 降级 p 锚点', blocks=None, body=plain_p_long),
            _news(2, '短新闻 2：不足一屏清理验证', blocks=short_blocks),
        ]
        # 额外生成 22 篇新闻用于真实浏览器 LRU 20 篇淘汰验证（总计 25 篇）
        for i in range(3, 25):
            news.append(_news(i, f'LRU 验证长文 {i:02d}', blocks=_weekly_blocks(f'LRU-{i:02d}')))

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

    def _open(self, width=390, *, scheme='dark', init_script=None, broken_img=None):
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
        page.set_default_timeout(6000)
        page.clock.set_fixed_time(NOW)
        page_errors = []
        console_errors = []
        page.on('pageerror', lambda e: page_errors.append(str(e)))
        page.on(
            'console',
            lambda m: console_errors.append(m.text)
            if m.type == 'error' and not (broken_img and '404 (Not Found)' in m.text)
            else None,
        )
        self.addCleanup(lambda: self.assertEqual(page_errors, [], f'pageerror: {page_errors}'))
        self.addCleanup(lambda: self.assertEqual(console_errors, [], f'console.error: {console_errors}'))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                name = url.path.lstrip('/')
                if broken_img and name == broken_img:
                    return route.fulfill(status=404, body=b'', content_type='text/plain')
                return route.fulfill(status=200, body=_svg(name), content_type='image/svg+xml')
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            path = self.out / rel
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

    def _first_visible_block_info(self, page):
        return page.evaluate('''() => {
          const body = document.querySelector('#articleBody');
          const bodyR = body.getBoundingClientRect();
          const blocks = [...body.querySelectorAll('[data-blocks] > *')].filter(el => !el.closest('.art-orig, .orig, .quote'));
          for (let i = 0; i < blocks.length; i++) {
            const r = blocks[i].getBoundingClientRect();
            if (r.bottom > bodyR.top + 1) {
              return {
                index: i,
                tag: blocks[i].tagName,
                text: (blocks[i].textContent || '').trim().slice(0, 48),
                offsetPx: Math.round(r.top - bodyR.top),
                scrollTop: Math.round(body.scrollTop),
              };
            }
          }
          return null;
        }''')

    def _scroll_to_block(self, page, block_idx: int, extra_offset: int = 0):
        align_js = '''([idx, extra]) => {
          const body = document.querySelector('#articleBody');
          const blocks = [...body.querySelectorAll('[data-blocks] > *')].filter(el => !el.closest('.art-orig, .orig, .quote'));
          const target = blocks[idx];
          const bodyR = body.getBoundingClientRect();
          const r = target.getBoundingClientRect();
          body.scrollTop = Math.max(0, Math.round(body.scrollTop + (r.top - bodyR.top) + extra));
          body.dispatchEvent(new Event('scroll'));
        }'''
        page.evaluate(align_js, [block_idx, extra_offset])
        page.wait_for_timeout(80)
        page.evaluate(align_js, [block_idx, extra_offset])
        page.wait_for_timeout(60)

    def _read_store(self, page):
        return page.evaluate(f'''() => {{
          const raw = localStorage.getItem('{READ_POS_KEY}');
          return raw ? JSON.parse(raw) : null;
        }}''')

    def _wait_read_pos_settled(self, page):
        # 等 initArticleReadPos 对目标块之前的待解码图片完成全部重定位回调，避免撞上「图片已定高但 load 回调尚未跑」的瞬间
        page.wait_for_function("() => !document.querySelector('#articleBody')?.dataset.readPosSettling")

    # 红队 1：退出重开 & 整页刷新停在 #/item/<id>：精准恢复到滚动前顶部可见的同一段落块
    def test_1_close_reopen_and_full_reload_restore_exact_block(self):
        page = self._open(390, scheme='dark')
        self._open_blogger_tab(page)
        page.locator('#blRows .b-title', has_text='周刊长文 A').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')

        # 滚到第 14 个子块（带 24px 块内滚出偏移）
        self._scroll_to_block(page, 14, extra_offset=24)
        before = self._first_visible_block_info(page)
        self.assertEqual(before['index'], 14)

        # 退出文章 -> MutationObserver 立刻落盘，无需等节流计时器
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        stored = self._read_store(page)
        self.assertIsNotNone(stored)
        self.assertIn('blog-prb3:0', stored)
        self.assertEqual(stored['blog-prb3:0']['kind'], 'block')
        self.assertEqual(stored['blog-prb3:0']['blockIndex'], 14)

        # 1a. 从列表重开同一篇 -> 精准回位到同一可见块
        page.locator('#blRows .b-title', has_text='周刊长文 A').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._wait_read_pos_settled(page)
        after_reopen = self._first_visible_block_info(page)
        self.assertEqual(after_reopen['index'], before['index'])
        self.assertEqual(after_reopen['text'], before['text'])
        self.assertLessEqual(abs(after_reopen['offsetPx'] - before['offsetPx']), 4)

        # 1b. 整页刷新停在 #/item/<id> -> 跨进程 reload 后精准回位到同一可见块
        self.assertIn('#/item/', page.evaluate('location.hash'))
        page.reload()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._wait_read_pos_settled(page)
        after_reload = self._first_visible_block_info(page)
        self.assertEqual(after_reload['index'], before['index'])
        self.assertEqual(after_reload['text'], before['text'])
        self.assertLessEqual(abs(after_reload['offsetPx'] - before['offsetPx']), 4)

    # 红队 2：Aa 调大字号（16px -> 26px）后重开仍精准落回同一可见段落块，且 PR-B2 目录高亮节同步准确（双端双模）
    def test_2_font_resize_16_to_26_preserves_block_and_toc_sync_dual_viewport(self):
        for width, scheme in ((390, 'dark'), (390, 'light'), (1440, 'dark'), (1440, 'light')):
            with self.subTest(width=width, scheme=scheme):
                page = self._open(width, scheme=scheme)
                self._open_blogger_tab(page)
                page.locator('#blRows .b-title', has_text='周刊长文 A').click()
                page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')

                # 先设为最小档 15px
                aa_btn = '#btnArtAa' if width >= 768 else '#dFont'
                page.locator(aa_btn).click()
                page.wait_for_selector('#aaPopover.on #aaFontDec')
                for _ in range(8):
                    if page.locator('#aaFontDec').is_disabled():
                        break
                    page.locator('#aaFontDec').click()
                page.keyboard.press('Escape')
                page.wait_for_selector('#aaPopover.on', state='detached')

                # 滚动至「三、字号重排与懒加载图」对应标题块（找出其真实 blockIndex 与 TOC 下标）
                target_meta = page.evaluate('''() => {
                  const body = document.querySelector('#articleBody');
                  const blocks = [...body.querySelectorAll('[data-blocks] > *')].filter(el => !el.closest('.art-orig, .orig, .quote'));
                  const idx = blocks.findIndex(el => el.tagName === 'H2' && el.textContent.includes('三、字号重排与懒加载图'));
                  const bodyR = body.getBoundingClientRect();
                  const r = blocks[idx].getBoundingClientRect();
                  body.scrollTop = Math.max(0, Math.round(body.scrollTop + (r.top - bodyR.top) - 6));
                  body.dispatchEvent(new Event('scroll'));
                  return {blockIndex: idx, scrollTop16: Math.round(body.scrollTop)};
                }''')
                page.wait_for_timeout(120)
                before = self._first_visible_block_info(page)
                self.assertEqual(before['index'], target_meta['blockIndex'])

                # 改字号至最大档 22px 后退出重开，确认重排后总高大幅增大但仍落回同一块
                page.locator(aa_btn).click()
                page.wait_for_selector('#aaPopover.on #aaFontInc')
                for _ in range(10):
                    if page.locator('#aaFontInc').is_disabled():
                        break
                    page.locator('#aaFontInc').click()
                page.keyboard.press('Escape')
                page.wait_for_selector('#aaPopover.on', state='detached')
                page.locator('#btnBack').click()
                page.locator('#articleView').wait_for(state='hidden')

                page.locator('#blRows .b-title', has_text='周刊长文 A').click()
                page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')
                self._wait_read_pos_settled(page)

                after = self._first_visible_block_info(page)
                self.assertEqual(after['index'], target_meta['blockIndex'], f'26px 重排后必须仍落回同一块: {after}')
                self.assertIn('三、字号重排与懒加载图', after['text'])
                self.assertGreater(after['scrollTop'], target_meta['scrollTop16'] + 150, '26px 重排后 scrollTop 必须随块位置自适应增大')

                # 核对 PR-B2 长文目录高亮节已立即同步到「三、字号重排与懒加载图」（第 5 节，index=4）
                toc_active = page.evaluate('''() => {
                  const a = document.querySelector('#tocList .toc-item.is-active');
                  return {
                    idx: a ? Number(a.dataset.tocI) : -1,
                    text: a ? a.textContent.trim() : '',
                    pos: document.querySelector('#tocPos')?.textContent?.trim() || '',
                  };
                }''')
                self.assertEqual(toc_active['idx'], 4, f'目录高亮节应同步至 index=4: {toc_active}')
                self.assertIn('三、字号重排与懒加载图', toc_active['text'])
                self.assertEqual(toc_active['pos'], '5 / 10')

    # 红队 3：读至 >= 95% / 文末自动清除记录，重开回到顶部 scrollTop === 0
    def test_3_finished_95_percent_clears_record_and_reopens_at_top(self):
        page = self._open(390)
        page.locator('.feed-row h3', has_text='长文新闻 0').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')

        # 先滚到中段确认写入
        self._scroll_to_block(page, 10)
        page.wait_for_timeout(280)
        stored_mid = self._read_store(page)
        self.assertIn('cna-world:prb3-0', stored_mid)

        # 继续滚至 >= 96% 文末
        page.evaluate('''() => {
          const body = document.querySelector('#articleBody');
          body.scrollTop = Math.ceil(body.scrollHeight * 0.96 - body.clientHeight);
          body.dispatchEvent(new Event('scroll'));
        }''')
        page.wait_for_timeout(280)
        stored_done = self._read_store(page)
        self.assertNotIn('cna-world:prb3-0', stored_done or {}, '读至 >=95% 必须自动删除该篇记录')

        # 退出再重开 -> 回到顶部 scrollTop === 0
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        page.locator('.feed-row h3', has_text='长文新闻 0').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        page.wait_for_timeout(80)
        self.assertEqual(page.evaluate('document.querySelector("#articleBody").scrollTop'), 0)

    # 红队 4：滚回顶部 <= 20px 与短文不足一屏：不写无效记录，旧记录被清除
    def test_4_near_top_and_short_article_do_not_persist_and_clear_stale(self):
        page = self._open(390)
        # 4a. 长文先存中段，再滚回 <= 20px（12px）后退出 -> 旧记录必须被清除
        page.locator('.feed-row h3', has_text='长文新闻 0').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._scroll_to_block(page, 12)
        page.wait_for_timeout(260)
        self.assertIn('cna-world:prb3-0', self._read_store(page) or {})

        page.evaluate('''() => {
          const body = document.querySelector('#articleBody');
          body.scrollTop = 12;
          body.dispatchEvent(new Event('scroll'));
        }''')
        page.wait_for_timeout(60)
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        self.assertNotIn('cna-world:prb3-0', self._read_store(page) or {}, '滚回 <=20px 必须清除旧记录')

        # 4b. 短文不足一屏：预置一条旧记录后打开，应自动清除且不写新记录
        page.evaluate(f'''() => {{
          localStorage.setItem('{READ_POS_KEY}', JSON.stringify({{
            'cna-world:prb3-2': {{kind: 'block', source: 'blocks', blockIndex: 0, offsetPx: -50, updatedAt: 1000}}
          }}));
        }}''')
        page.locator('.feed-row h3', has_text='短新闻 2').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        page.wait_for_timeout(80)
        self.assertNotIn('cna-world:prb3-2', self._read_store(page) or {}, '短文不足一屏打开时必须清除残留旧记录')
        self.assertEqual(page.evaluate('document.querySelector("#articleBody").scrollTop'), 0)
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        self.assertNotIn('cna-world:prb3-2', self._read_store(page) or {})

    # 红队 5：step() 连续翻篇从头读（点 </> 与键盘切文进入存过中段位置的文章均从 scrollTop === 0 开始读）
    def test_5_step_navigation_starts_from_top_even_with_saved_position(self):
        page = self._open(1440)
        self._open_blogger_tab(page)

        # 先把「周刊长文 B」滚到中段并退出落盘
        page.locator('#blRows .b-title', has_text='周刊长文 B').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._scroll_to_block(page, 12)
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        self.assertIn('blog-prb3:1', self._read_store(page) or {})

        # 打开「周刊长文 A」，待首图解码定高后滚到第 8 块再点底部「下一条」按钮 step(1) 切到「周刊长文 B」
        page.locator('#blRows .b-title', has_text='周刊长文 A').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        page.wait_for_function("() => { const im = document.querySelector('#articleBody .b-img img'); return !im || im.complete; }")
        self._scroll_to_block(page, 8)
        page.locator('#dBar [data-nav="1"]').click()
        page.locator('#articleBody .b-title', has_text='周刊长文 B').wait_for()
        page.wait_for_timeout(100)

        # 切到长文 B 必须从顶部开始读，且前一篇长文 A 的中段位置已被切篇前补存
        self.assertEqual(page.evaluate('document.querySelector("#articleBody").scrollTop'), 0, '点击 > 翻篇必须从顶部开始读')
        stored = self._read_store(page) or {}
        self.assertIn('blog-prb3:0', stored, '切篇前必须补存前一篇阅读位置')
        self.assertEqual(stored['blog-prb3:0']['blockIndex'], 8)

        # 再按键盘 ArrowLeft 切回「周刊长文 A」-> 键盘翻篇也走 step(-1)，默认从顶部开始读
        page.keyboard.press('ArrowLeft')
        page.locator('#articleBody .b-title', has_text='周刊长文 A').wait_for()
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate('document.querySelector("#articleBody").scrollTop'), 0, '键盘 ArrowLeft 翻篇也必须从顶部开始读')

        # 退出后从列表重开「周刊长文 B」-> 恢复到先前保存的第 12 块
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')
        page.locator('#blRows .b-title', has_text='周刊长文 B').click()
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._wait_read_pos_settled(page)
        restored_b = self._first_visible_block_info(page)
        self.assertEqual(restored_b['index'], 12)

    # 红队 6：LRU 最多 20 篇淘汰（真实浏览器写满 20 篇，第 21 篇淘汰第 1 篇，刷新既有篇新近度不被淘汰）
    def test_6_lru_20_cap_and_recency_refresh_in_browser(self):
        page = self._open(1440)
        # 连续打开 20 篇新闻（prb3-3 .. prb3-22）并滚至中段落盘
        for idx in range(3, 23):
            item_id = f'cna-world:prb3-{idx}'
            page.evaluate('id => window.Rebang.openItem(id)', item_id)
            page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
            self._scroll_to_block(page, 8)
            page.locator('#btnBack').click()
            page.locator('#articleView').wait_for(state='hidden')

        store_20 = self._read_store(page)
        self.assertEqual(len(store_20), 20)
        self.assertIn('cna-world:prb3-3', store_20)
        self.assertIn('cna-world:prb3-22', store_20)

        # 写入第 21 篇（prb3-23）-> 自动淘汰最旧的 prb3-3
        page.evaluate("window.Rebang.openItem('cna-world:prb3-23')")
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._scroll_to_block(page, 9)
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        store_21 = self._read_store(page)
        self.assertEqual(len(store_21), 20, '超过 20 篇必须保持 <= 20')
        self.assertNotIn('cna-world:prb3-3', store_21, '最旧第 1 篇必须被淘汰')
        self.assertIn('cna-world:prb3-4', store_21)
        self.assertIn('cna-world:prb3-23', store_21)

        # 刷新当前最旧篇 prb3-4 的阅读位置后再写第 22 篇（prb3-24）-> 应淘汰 prb3-5，保留 prb3-4
        page.evaluate("window.Rebang.openItem('cna-world:prb3-4')")
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._scroll_to_block(page, 11)
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        page.evaluate("window.Rebang.openItem('cna-world:prb3-24')")
        page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._scroll_to_block(page, 10)
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        store_22 = self._read_store(page)
        self.assertEqual(len(store_22), 20)
        self.assertIn('cna-world:prb3-4', store_22, '更新既有篇目应刷新其新近度')
        self.assertEqual(store_22['cna-world:prb3-4']['blockIndex'], 11)
        self.assertNotIn('cna-world:prb3-5', store_22, '次旧篇目 prb3-5 应被淘汰')
        self.assertIn('cna-world:prb3-24', store_22)

    # 红队 7：极端存储故障安全降级（QuotaExceededError / SecurityError / 脏 JSON）零控制台报错
    def test_7_storage_errors_and_corrupt_json_graceful_degradation(self):
        # 7a. 脏 JSON 四连测
        for bad_payload in ('{bad', 'null', '[]', '{"blog-prb3:0":{"blockIndex":-3,"offsetPx":"NaN"}}'):
            with self.subTest(bad_payload=bad_payload):
                page = self._open(
                    390,
                    init_script=f"try {{ localStorage.setItem('{READ_POS_KEY}', {json.dumps(bad_payload)}); }} catch (e) {{}}",
                )
                self._open_blogger_tab(page)
                page.locator('#blRows .b-title', has_text='周刊长文 A').click()
                page.wait_for_selector('#articleView.on #articleBody [data-blocks]')
                self.assertEqual(page.evaluate('document.querySelector("#articleBody").scrollTop'), 0)
                self._scroll_to_block(page, 9)
                page.locator('#btnBack').click()
                page.locator('#articleView').wait_for(state='hidden')
                # 正常滚动落盘后脏值被覆盖为合法结构
                repaired = self._read_store(page)
                self.assertEqual(repaired['blog-prb3:0']['blockIndex'], 9)

        # 7b. localStorage.setItem 抛 QuotaExceededError
        quota_script = f'''
          (() => {{
            const origSet = Storage.prototype.setItem;
            Storage.prototype.setItem = function (k, v) {{
              if (k === '{READ_POS_KEY}') {{
                const err = new DOMException('Quota exceeded', 'QuotaExceededError');
                throw err;
              }}
              return origSet.call(this, k, v);
            }};
          }})();
        '''
        page_q = self._open(390, init_script=quota_script)
        self._open_blogger_tab(page_q)
        page_q.locator('#blRows .b-title', has_text='周刊长文 A').click()
        page_q.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._scroll_to_block(page_q, 10)
        page_q.wait_for_timeout(260)
        page_q.locator('#btnBack').click()
        page_q.locator('#articleView').wait_for(state='hidden')

        # 7c. localStorage.getItem 抛 SecurityError（私密/禁用存储场景）
        sec_script = f'''
          (() => {{
            const origGet = Storage.prototype.getItem;
            const origSet = Storage.prototype.setItem;
            Storage.prototype.getItem = function (k) {{
              if (k === '{READ_POS_KEY}') throw new DOMException('Access denied', 'SecurityError');
              return origGet.call(this, k);
            }};
            Storage.prototype.setItem = function (k, v) {{
              if (k === '{READ_POS_KEY}') throw new DOMException('Access denied', 'SecurityError');
              return origSet.call(this, k, v);
            }};
          }})();
        '''
        page_s = self._open(390, init_script=sec_script)
        self._open_blogger_tab(page_s)
        page_s.locator('#blRows .b-title', has_text='周刊长文 A').click()
        page_s.wait_for_selector('#articleView.on #articleBody [data-blocks]')
        self._scroll_to_block(page_s, 10)
        page_s.wait_for_timeout(260)
        page_s.locator('#btnBack').click()
        page_s.locator('#articleView').wait_for(state='hidden')

    # 红队 8：无 [data-blocks] 纯文本长文降级（<p> 与 scrollTop）+ PR-A / PR-B1 / PR-B2 全链路零回归
    def test_8_non_blocks_fallback_and_full_pra_prb1_prb2_non_regression(self):
        # 8a. 纯文本多段新闻（无 data-blocks -> 降级主正文 <p> 块级定位）
        page = self._open(390, broken_img='prb3-fig-2.svg')
        page.locator('.feed-row h3', has_text='纯文本多段长文新闻 1').click()
        page.wait_for_selector('#articleView.on #articleBody .art-text p')
        self.assertEqual(page.locator('#articleBody [data-blocks]').count(), 0)

        p_before = page.evaluate('''() => {
          const body = document.querySelector('#articleBody');
          const ps = [...body.querySelectorAll('.art-text p')];
          const bodyR = body.getBoundingClientRect();
          const r = ps[8].getBoundingClientRect();
          body.scrollTop = Math.max(0, Math.round(body.scrollTop + (r.top - bodyR.top) + 18));
          body.dispatchEvent(new Event('scroll'));
          return {count: ps.length, text: ps[8].textContent.trim().slice(0, 32)};
        }''')
        page.wait_for_timeout(80)
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        stored_p = self._read_store(page) or {}
        self.assertEqual(stored_p['cna-world:prb3-1']['kind'], 'block')
        self.assertEqual(stored_p['cna-world:prb3-1']['source'], 'p')
        self.assertEqual(stored_p['cna-world:prb3-1']['blockIndex'], 8)

        page.locator('.feed-row h3', has_text='纯文本多段长文新闻 1').click()
        page.wait_for_selector('#articleView.on #articleBody .art-text p')
        page.wait_for_timeout(100)
        p_after = page.evaluate('''() => {
          const body = document.querySelector('#articleBody');
          const bodyR = body.getBoundingClientRect();
          const ps = [...body.querySelectorAll('.art-text p')];
          for (let i = 0; i < ps.length; i++) {
            const r = ps[i].getBoundingClientRect();
            if (r.bottom > bodyR.top + 1) return {index: i, text: ps[i].textContent.trim().slice(0, 32)};
          }
          return null;
        }''')
        self.assertEqual(p_after['index'], 8)
        self.assertEqual(p_after['text'], p_before['text'])
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        # 8b. 无 [data-blocks] 且无 <p> 的纯文本长博（.t-body）-> 安全退化 kind: 'scroll'
        self._open_blogger_tab(page)
        page.locator('#blRows .b-title', has_text='无块纯文本长博 D').click()
        page.wait_for_selector('#articleView.on #articleBody .t-body')
        page.evaluate('''() => {
          const body = document.querySelector('#articleBody');
          body.scrollTop = 640;
          body.dispatchEvent(new Event('scroll'));
        }''')
        page.wait_for_timeout(80)
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        stored_scroll = self._read_store(page) or {}
        self.assertEqual(stored_scroll['blog-prb3:3']['kind'], 'scroll')
        self.assertGreater(stored_scroll['blog-prb3:3']['scrollTop'], 500)

        page.locator('#blRows .b-title', has_text='无块纯文本长博 D').click()
        page.wait_for_selector('#articleView.on #articleBody .t-body')
        page.wait_for_timeout(80)
        self.assertGreaterEqual(page.evaluate('document.querySelector("#articleBody").scrollTop'), 600)
        page.locator('#btnBack').click()
        page.locator('#articleView').wait_for(state='hidden')

        # 8c. PR-A（底栏 + 破图定高占位）/ PR-B1（博客全重叠宫格去重 + 灯箱排除破图）/ PR-B2（顶栏目录）全链路零回归
        page.locator('#blRows .b-title', has_text='周刊长文 A').click()
        page.wait_for_selector('#articleView.on #btnArtToc:not([hidden])')
        self.assertEqual(page.locator('#dBar button').count(), 6, 'PR-A 6 钮底栏 DOM 零回归')
        self.assertEqual(page.locator('#articleBody .media-grid').count(), 0, 'PR-B1 博客宫格去重零回归')
        # 滚动到含破图 prb3-fig-2.svg 的容器（容器恒可见，避免 404 瞬间隐藏 img 导致的竞态）
        page.locator('#articleBody .b-img:has(img[src*="prb3-fig-2.svg"])').scroll_into_view_if_needed()
        page.wait_for_selector('#articleBody .img-fallback')
        self.assertEqual(page.locator('#articleBody .img-fallback').count(), 1, 'PR-A 破图定高占位零回归')
        # 点正常图 1 -> 灯箱 1 / 1（破图 2 自动排除）
        page.locator('#articleBody .b-img img:not([hidden])').first.scroll_into_view_if_needed()
        page.locator('#articleBody .b-img img:not([hidden])').first.click()
        page.wait_for_selector('#zoomView.on')
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 1')
        page.keyboard.press('Escape')
        page.wait_for_selector('#zoomView.on', state='detached')
        # 目录跳转正常
        page.locator('#btnArtToc').click()
        page.wait_for_selector('#tocPanel:not([hidden])')
        page.locator('#tocList button[data-toc-i="4"]').click()
        page.wait_for_selector('#tocPanel', state='hidden')


if __name__ == '__main__':
    unittest.main()
