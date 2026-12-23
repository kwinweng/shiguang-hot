"""item:919 详情页对齐修复、打开原文去重与划词复制 Playwright Chromium E2E 测试（100% 合成离线夹具）。

覆盖桌面 1440×900（浅/深色）、平板 820×1180（深色）、手机竖屏 390×844（深色）与手机横屏 844×390（深色）：
1. MacStories 类仅预览博客详情页：
   - 仅出现 1 个正文区「打开原文」入口（preview-detail-banner 内），绝不重复渲染底部全宽 a.d-src 大按钮，顶栏小外链图标保留；
   - 预览横幅、媒体网格、标题、元信息、正文、「另一侧同样提到」与「下一篇 · Hyperallergic」卡片左右边缘严格同列对齐（delta <= 1px）；
   - 桌面端切换 Aa 三档栏宽（580 / 680 / 780）依然严格对齐（delta <= 1px）。
2. 非预览全文新闻、全文博客、博主长帖（含引用卡与热评）、YouTube 视频帖：
   - 底部正常保留唯一 1 个 a.d-src「打开原文」按钮，无预览横幅，所有模块左右严格对齐（delta <= 1px）。
3. 详情页文字划词选择与复制：
   - 新闻正文、博客文章、博主帖（.tweet）、标题、元信息、引用卡、代码块、表格、列表、「另一侧同样提到」的 computed userSelect === "text"；
   - 实际鼠标拖选（桌面）与 Selection API 选中文案均使 window.getSelection().toString() 非空；
   - 右键 contextmenu 在详情页 .tweet / 正文内不被 preventDefault；
   - 有选区或按 Ctrl/Meta+C 时不触发单键快捷键（j / s / i），清空选区后 j 键正常切下一篇。
4. 全程 0 JS console/pageerror、0 横向溢出。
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

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from rebang import chinese_news
from rebang.site import builder

NOW = datetime(2026, 12, 23, 13, 10, tzinfo=timezone.utc)  # 北京时间 2026-12-23 21:10

MACSTORIES_URL = 'https://www.macstories.net/stories/macstories-919-preview-test/'
HYPERALLERGIC_URL = 'https://hyperallergic.com/919-next-story/'
SIMON_URL = 'https://simonwillison.net/2026/Dec/23/fulltext-919/'
LONG_X_URL = 'https://x.com/longwriter/status/2135999000000000919'
YOUTUBE_URL = 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'
NEWS_FULL_URL = 'https://example.test/news/919-full-article'
NEWS_NEXT_URL = 'https://example.test/news/919-next-article'

# 1x1 合成 SVG 占位图（100% 离线，避免外链）
SYNTH_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" width="960" height="540" viewBox="0 0 960 540">'
    b'<rect width="960" height="540" fill="#1d2430"/>'
    b'<rect x="48" y="48" width="864" height="444" fill="#2d384a"/>'
    b'<text x="480" y="280" fill="#f5f6f8" font-size="36" text-anchor="middle">SYNTH 919</text>'
    b'</svg>'
)


def _build_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir = root / 'site'

    news_en_blocks = [
        {'type': 'p', 'text': 'Original English body paragraph covering openai/codex-cli and K3.2 details.'},
        {'type': 'h', 'level': 2, 'text': 'Key Findings and Comparison'},
        {'type': 'quote', 'text': 'Quoted English paragraph for alignment and selection checks.'},
        {'type': 'ul', 'items': ['Item one: desktop and mobile alignment', 'Item two: text copy enabled']},
        {'type': 'pre', 'text': '{"status": "ok", "model": "K3.2"}'},
    ]
    news_zh_blocks = [
        {'type': 'p', 'text': '第一段合成中文新闻正文，包含 openai/codex-cli 评测细节与 K3.2 关键数据。'},
        {'type': 'h', 'level': 2, 'text': '核心发现与数据对比'},
        {'type': 'quote', 'text': '这是新闻正文中的引用段落，应支持直接划词复制且与正文左右对齐。'},
        {'type': 'ul', 'items': ['列表第一项：桌面与手机同列对齐', '列表第二项：支持划词选择复制']},
        {'type': 'pre', 'text': '{"status": "ok", "model": "K3.2"}'},
    ]
    news_full = {
        'id': 'bbc-world:919-full',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'bbc-world',
        'source_name': '合成新闻社',
        'title': 'Synthetic Full News Title on openai/codex-cli and K3.2',
        'summary': 'Original English summary paragraph for testing art-orig alignment and copy.',
        'body': chinese_news.blocks_text(news_en_blocks),
        'blocks': news_en_blocks,
        'web_body_source': 'article',
        'url': NEWS_FULL_URL,
        'published_at': '2026-12-23T12:30:00+08:00',
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'translated': True,
        'chinese_release': True,
        'translation': {
            'title': '合成分层新闻标题：围绕 openai/codex-cli 与 K3.2 发布的完整评测',
            'summary': '这是一篇包含段落、引用、列表、代码块与原文切换的合成新闻全文，用于回归详情页对齐与划词复制。',
            'summary_source': 'Original English summary paragraph for testing art-orig alignment and copy.',
            'body': chinese_news.blocks_text(news_zh_blocks),
            'blocks': news_zh_blocks,
            'engine': 'deepseek',
            'label': '机器翻译',
        },
    }
    news_full['translation']['blocks_source'] = chinese_news.article_blocks_binding(news_full, news_zh_blocks)

    news = [
        news_full,
        {
            'id': 'bbc-world:919-next',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': '合成新闻社',
            'title': '合成新闻下一篇条目',
            'summary': '用于在新闻详情底部渲染下一篇连读卡。',
            'body': '合成新闻下一篇正文。',
            'url': NEWS_NEXT_URL,
            'published_at': '2026-12-23T12:00:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
        },
    ]

    posts = [
        {
            'id': 'blog-macstories:919-preview',
            'kind': 'post',
            'channel': None,
            'source_id': 'blog-macstories',
            'source_name': 'MacStories',
            'title': 'MacStories Weekly: Hands-on with openai/codex-cli and K3.2',
            'summary': 'Preview summary for MacStories workflow with openai/codex-cli and K3.2.',
            'body': '',
            'blocks': [],
            'subscription_preview': True,
            'preview_policy': 'standard',
            'url': MACSTORIES_URL,
            'published_at': '2026-12-23T12:40:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'en',
            'translated': True,
            'chinese_release': True,
            'translation': {
                'title': 'MacStories 本周精选：深入体验 openai/codex-cli 与 K3.2 工作流',
                'summary': '这是 MacStories 仅预览博客的合成摘要段落，顶部带有配图，底部展示仅预览横幅，绝不能重复出现第二个打开原文按钮。',
                'engine': 'deepseek',
                'label': '机器翻译',
            },
            'blogger': {
                'platform': 'blog',
                'handle': 'macstories',
                'display_name': 'MacStories',
                'avatar': None,
                'media': [{'type': 'image', 'url': 'https://rebang.test/synth-919.svg', 'alt': 'MacStories 合成头图'}],
            },
        },
        {
            'id': 'blog-hyperallergic:919-next',
            'kind': 'post',
            'channel': None,
            'source_id': 'blog-hyperallergic',
            'source_name': 'Hyperallergic',
            'title': 'Hyperallergic 艺术评论：当代网格排版展回顾',
            'summary': '用于充当 MacStories 下方的「下一篇 · Hyperallergic」连读卡目标。',
            'body': '这是 Hyperallergic 合成正文内容。',
            'blocks': [{'type': 'p', 'text': '这是 Hyperallergic 合成正文内容。'}],
            'url': HYPERALLERGIC_URL,
            'published_at': '2026-12-23T12:20:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'blogger': {
                'platform': 'blog',
                'handle': 'hyperallergic',
                'display_name': 'Hyperallergic',
                'avatar': None,
                'media': [],
            },
        },
        {
            'id': 'blog-simonw:919-full',
            'kind': 'post',
            'channel': None,
            'source_id': 'blog-simonw',
            'source_name': 'Simon Willison',
            'title': 'Simon Willison 全文博客：浏览器选区与布局边界实测',
            'summary': '非预览全文博客摘要。',
            'body': '这是非预览全文博客的完整中文正文，应保留底部唯一的打开原文按钮。',
            'blocks': [
                {'type': 'p', 'text': '这是非预览全文博客的完整中文正文，应保留底部唯一的打开原文按钮。'},
                {'type': 'quote', 'text': '全文博客引用块：支持划词复制并保持左右齐平。'},
                {'type': 'pre', 'text': 'const alignDelta = 0;'},
            ],
            'url': SIMON_URL,
            'published_at': '2026-12-23T12:10:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'blogger': {
                'platform': 'blog',
                'handle': 'simonw',
                'display_name': 'Simon Willison',
                'avatar': None,
                'media': [],
            },
        },
        {
            'id': 'x-longwriter:919-long',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-longwriter',
            'source_name': '长文博主',
            'title': '',
            'summary': (
                '这是一条超过三百字的合成推特长帖，用于直接进入书页详情阅读器验证划词复制与唯一打开原文按钮。'
                '过去因为详情页内的博主容器复用了列表态的 .tweet 类，导致 user-select: none 继承到整篇长帖，'
                '读者既无法用鼠标拖选复制段落，也无法右键弹出系统复制菜单，手机长按更是毫无反应。'
                '修复之后，详情页内所有可读文字包括博主名、时间、正文段落、引用卡片以及评论楼文本都默认开放划词选择，'
                '并且底部只保留唯一一个打开原文按钮，同时在桌面、平板与手机多种视口下保持左右边缘严丝合缝。'
                '再补充一段详尽的测试背景说明：在深浅双模与窄栏标准栏宽栏切换下，媒体网格、引用卡与底部按钮的左右坐标偏差必须严格控制在 1 像素以内，'
                '且有选区时按下单键快捷键绝不误翻页、误收藏或误切沉浸模式。'
            ),
            'body': (
                '这是一条超过三百字的合成推特长帖，用于直接进入书页详情阅读器验证划词复制与唯一打开原文按钮。'
                '过去因为详情页内的博主容器复用了列表态的 .tweet 类，导致 user-select: none 继承到整篇长帖，'
                '读者既无法用鼠标拖选复制段落，也无法右键弹出系统复制菜单，手机长按更是毫无反应。'
                '修复之后，详情页内所有可读文字包括博主名、时间、正文段落、引用卡片以及评论楼文本都默认开放划词选择，'
                '并且底部只保留唯一一个打开原文按钮，同时在桌面、平板与手机多种视口下保持左右边缘严丝合缝。'
                '再补充一段详尽的测试背景说明：在深浅双模与窄栏标准栏宽栏切换下，媒体网格、引用卡与底部按钮的左右坐标偏差必须严格控制在 1 像素以内，'
                '且有选区时按下单键快捷键绝不误翻页、误收藏或误切沉浸模式。'
            ),
            'url': LONG_X_URL,
            'published_at': '2026-12-23T11:50:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'blogger': {
                'platform': 'x',
                'handle': 'longwriter',
                'display_name': '长文博主',
                'avatar': None,
                'media': [{'type': 'image', 'url': 'https://rebang.test/synth-919.svg', 'alt': '长帖配图'}],
                'metrics': {'reply': 4, 'repost': 12, 'like': 68},
                'quote': {
                    'handle': 'quoted_dev',
                    'display_name': '被引用作者',
                    'published_at': '2026-12-23T11:10:00+08:00',
                    'url': 'https://x.com/quoted_dev/status/2135999000000000100',
                    'text': '这是长帖详情中的引用卡片文案，也必须可以自由划词复制。',
                },
                'comments': [
                    {
                        'handle': 'reader_hot',
                        'display_name': '热评读者',
                        'published_at': '2026-12-23T11:55:00+08:00',
                        'text': '详情页评论区文字同样应当开放划词复制并与正文对齐。',
                        'like': 9,
                    },
                ],
            },
        },
        {
            'id': 'yt-demo:919-video',
            'kind': 'post',
            'channel': None,
            'source_id': 'yt-demo',
            'source_name': '演示频道',
            'title': '合成视频帖：检查底部唯一打开原文按钮与对齐',
            'summary': '视频帖合成简介文本，同样应支持复制与对齐。',
            'body': '视频帖合成简介文本，同样应支持复制与对齐。',
            'url': YOUTUBE_URL,
            'published_at': '2026-12-23T11:30:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'blogger': {
                'platform': 'youtube',
                'handle': 'demo',
                'display_name': '演示频道',
                'avatar': None,
                'media': [{
                    'type': 'youtube',
                    'url': YOUTUBE_URL,
                    'preview_url': 'https://rebang.test/synth-919.svg',
                    'duration_ms': 420000,
                }],
            },
        },
    ]

    for name, producer, items in (('ingest', 'ingest', news), ('bloggers', 'bloggers', posts)):
        (in_dir / f'{name}.json').write_text(
            json.dumps({
                'schema': 'rebang.items/1',
                'producer': producer,
                'generated_at': NOW.isoformat(),
                'items': items,
            }),
            encoding='utf-8',
        )
    (in_dir / 'hotsearch.json').write_text(
        json.dumps({'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': []}),
        encoding='utf-8',
    )
    with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
        builder.build(out_dir, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
    (out_dir / 'synth-919.svg').write_bytes(SYNTH_SVG)
    return out_dir


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class News919DetailAlignCopyBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = _build_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _new_page(self, width: int, height: int, *, scheme: str, mobile: bool):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=scheme,
            is_mobile=mobile,
            has_touch=mobile,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(10000)
        page.clock.set_fixed_time(NOW)
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('console', lambda m: errors.append(f'console.error: {m.text}') if m.type == 'error' else None)

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            if path.is_file():
                ctype = mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
                if path.suffix == '.svg':
                    ctype = 'image/svg+xml'
                return route.fulfill(status=200, body=path.read_bytes(), content_type=ctype)
            return route.fulfill(status=404, body=b'', content_type='text/plain')

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        return page, errors

    def _switch_to_blogger_read(self, page, *, width: int, height: int):
        is_landscape_short = width > height and height <= 520
        if width >= 1024 and not is_landscape_short:
            page.locator('.desk-nav [data-desk-view="blogger"]').click()
        elif width >= 768 and not is_landscape_short:
            page.locator('.mini-rail [data-rail-view="blogger"]').click()
        elif is_landscape_short:
            page.locator('#btnExpandNav').click()
            page.locator('.desk-nav [data-desk-view="blogger"]').click()
        else:
            page.locator('.tabbar [data-view="blogger"]').click()
        page.locator('#blRhythmTabs [data-rhythm="read"]').click()
        page.locator('#blRows article[data-id="blog-macstories:919-preview"]').wait_for(state='visible')

    def _assert_blocks_aligned(self, page, selectors: list[str], label: str):
        rects = page.evaluate("""sels => {
            const out = [];
            for (const s of sels) {
                const el = document.querySelector(s);
                if (!el) continue;
                const r = el.getBoundingClientRect();
                if (r.width <= 0 || r.height <= 0) continue;
                out.push({sel: s, left: r.left, right: r.right, width: r.width});
            }
            return out;
        }""", selectors)
        self.assertGreaterEqual(len(rects), 2, f'{label}: 至少需量测 2 个可见区块，实际: {rects}')
        base = rects[0]
        for row in rects[1:]:
            left_delta = abs(row['left'] - base['left'])
            right_delta = abs(row['right'] - base['right'])
            self.assertLessEqual(
                left_delta,
                1.0,
                f'{label}: {row["sel"]} 左缘错位 {left_delta:.2f}px (base={base["sel"]}:{base["left"]:.2f}, cur={row["left"]:.2f})',
            )
            self.assertLessEqual(
                right_delta,
                1.0,
                f'{label}: {row["sel"]} 右缘错位 {right_delta:.2f}px (base={base["sel"]}:{base["right"]:.2f}, cur={row["right"]:.2f})',
            )

    def _assert_selectable_and_copy_ready(self, page, text_selectors: list[str], *, desktop: bool, label: str):
        styles = page.evaluate("""sels => sels.map(s => {
            const el = document.querySelector(s);
            if (!el) return {sel: s, missing: true};
            const cs = getComputedStyle(el);
            return {
                sel: s,
                userSelect: cs.userSelect,
                webkitUserSelect: cs.webkitUserSelect || cs.getPropertyValue('-webkit-user-select'),
            };
        })""", text_selectors)
        for st in styles:
            self.assertFalse(st.get('missing'), f'{label}: 缺少目标元素 {st["sel"]}')
            self.assertEqual(st['userSelect'], 'text', f'{label}: {st["sel"]} userSelect={st["userSelect"]}')
            self.assertEqual(st['webkitUserSelect'], 'text', f'{label}: {st["sel"]} -webkit-user-select={st["webkitUserSelect"]}')

        # Selection API 选中第一段可读文字
        target_sel = text_selectors[0]
        selected_api = page.evaluate("""sel => {
            const el = document.querySelector(sel);
            const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
            let node = walker.nextNode();
            while (node && !node.textContent.trim()) node = walker.nextNode();
            if (!node) return '';
            const r = document.createRange();
            r.selectNodeContents(node);
            const s = window.getSelection();
            s.removeAllRanges();
            s.addRange(r);
            return s.toString().trim();
        }""", target_sel)
        self.assertGreater(len(selected_api), 4, f'{label}: Selection API 选中文本不应为空')

        # 确认 contextmenu 不被 preventDefault 拦截
        ctx_prevented = page.evaluate("""sel => {
            const el = document.querySelector(sel);
            const ev = new MouseEvent('contextmenu', {bubbles: true, cancelable: true});
            el.dispatchEvent(ev);
            return ev.defaultPrevented;
        }""", target_sel)
        self.assertFalse(ctx_prevented, f'{label}: 右键菜单不应在详情页 {target_sel} 被 preventDefault')

        # 有选区时 Ctrl+C / Meta+C 不触发默认阻断，单键 j / s / i 不误切文章或收藏
        before_id = page.evaluate('location.hash')
        before_fav = page.locator('#dFav').get_attribute('aria-pressed')
        before_imm = page.locator('#app').evaluate('el => el.classList.contains("is-immersive")')

        copy_prevented = page.evaluate("""() => {
            const ev = new KeyboardEvent('keydown', {key: 'c', ctrlKey: true, bubbles: true, cancelable: true});
            document.dispatchEvent(ev);
            return ev.defaultPrevented;
        }""")
        self.assertFalse(copy_prevented, f'{label}: Ctrl+C 不应被 preventDefault')
        page.keyboard.press('j')
        page.keyboard.press('s')
        page.keyboard.press('i')
        self.assertEqual(page.evaluate('location.hash'), before_id, f'{label}: 有选区时按 j 不应切篇')
        self.assertEqual(page.locator('#dFav').get_attribute('aria-pressed'), before_fav, f'{label}: 有选区时按 s 不应切换收藏')
        self.assertEqual(
            page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'),
            before_imm,
            f'{label}: 有选区时按 i 不应切沉浸模式',
        )

        # 桌面端再实测真实鼠标拖选
        if desktop:
            page.evaluate('window.getSelection().removeAllRanges()')
            loc = page.locator(target_sel).first
            loc.scroll_into_view_if_needed()
            box = loc.bounding_box()
            self.assertIsNotNone(box, f'{label}: {target_sel} 缺少 bounding_box')
            y = box['y'] + min(14.0, box['height'] / 2.0)
            page.mouse.move(box['x'] + 6, y)
            page.mouse.down()
            page.mouse.move(box['x'] + min(box['width'] - 10, 260), y, steps=8)
            page.mouse.up()
            drag_txt = page.evaluate('window.getSelection().toString().trim()')
            self.assertGreater(len(drag_txt), 2, f'{label}: 桌面真实鼠标拖选应产生非空选区')

        page.evaluate('window.getSelection().removeAllRanges()')

    def test_detail_alignment_dedup_and_copy_across_viewports_and_themes(self):
        matrix = (
            (1440, 900, False, 'light'),
            (1440, 900, False, 'dark'),
            (820, 1180, False, 'dark'),
            (390, 844, True, 'dark'),
            (844, 390, True, 'dark'),
        )
        for w, h, mobile, scheme in matrix:
            label = f'{w}x{h}-{scheme}'
            with self.subTest(case=label):
                page, errors = self._new_page(w, h, scheme=scheme, mobile=mobile)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)

                # ===== 1. MacStories 仅预览博客详情：对齐 + 打开原文去重 + 划词复制 =====
                self._switch_to_blogger_read(page, width=w, height=h)
                page.locator('#blRows article[data-id="blog-macstories:919-preview"] .b-title').click()
                page.wait_for_selector('#articleView.on')
                page.locator('#articleBody [data-preview-banner]').wait_for(state='visible')
                page.locator('#artNextCard').wait_for(state='visible')
                page.locator('#artCrossMentions [data-cm-toggle]').wait_for(state='visible')

                # 顶栏小外链图标保留；正文区仅有 1 个「打开原文」入口（位于预览横幅），无重复 a.d-src
                self.assertTrue(page.locator('#btnArtOrig').is_visible())
                self.assertEqual(page.locator('#btnArtOrig').get_attribute('href'), MACSTORIES_URL)
                self.assertEqual(page.locator('#articleBody [data-preview-banner]').count(), 1)
                self.assertEqual(page.locator('#articleBody [data-preview-banner] a').get_attribute('href'), MACSTORIES_URL)
                self.assertEqual(page.locator('#articleBody a.d-src').count(), 0, f'{label}: 预览横幅已出现时不得重复渲染 a.d-src')
                self.assertEqual(page.locator('#articleBody [data-preview-banner] a, #articleBody a.d-src').count(), 1)

                # 展开「另一侧同样提到」一起验齐平与划词
                page.locator('#artCrossMentions [data-cm-toggle]').click()
                page.locator('#artCrossMentions [data-cm-panel]').wait_for(state='visible')

                preview_align_sels = [
                    '#articleBody > .tweet',
                    '#articleBody .tweet .hd',
                    '#articleBody .tweet .b-title',
                    '#articleBody .media-grid',
                    '#articleBody .tweet .t-body',
                    '#articleBody [data-preview-banner]',
                    '#artCrossMentions',
                    '#artNextCard',
                ]
                self._assert_blocks_aligned(page, preview_align_sels, f'{label}-macstories')

                # 桌面 1440×900 实测切换 Aa 三档栏宽（narrow / wide / normal）全齐平
                if w >= 1024:
                    page.locator('#btnArtAa').click()
                    page.locator('#aaPopover').wait_for(state='visible')
                    for col_w in ('narrow', 'wide', 'normal'):
                        page.locator(f'#aaPopover [data-aa-width="{col_w}"]').click()
                        self._assert_blocks_aligned(page, preview_align_sels, f'{label}-macstories-w{col_w}')
                    page.keyboard.press('Escape')

                self._assert_selectable_and_copy_ready(
                    page,
                    [
                        '#articleBody .tweet .t-body',
                        '#articleBody .tweet .b-title',
                        '#articleBody .tweet .hd .nm',
                        '#articleBody [data-preview-banner] span',
                        '#artCrossMentions .cm-note',
                        '#artCrossMentions .cm-row-title',
                    ],
                    desktop=(not mobile),
                    label=f'{label}-macstories',
                )

                # 清空选区后按 j 正常跳到下一篇（Hyperallergic，同样为仅预览博客）
                if not mobile:
                    page.keyboard.press('j')
                    page.wait_for_function(
                        '() => document.querySelector("#articleBody .b-title")?.textContent?.includes("Hyperallergic")',
                    )
                    self.assertEqual(page.locator('#articleBody [data-preview-banner]').count(), 1)
                    self.assertEqual(page.locator('#articleBody [data-preview-banner] a').get_attribute('href'), HYPERALLERGIC_URL)
                    self.assertEqual(page.locator('#articleBody a.d-src').count(), 0)

                # ===== 2. 全文博客（Simon Willison）对齐 + 唯一底部打开原文 + 代码/引用可复制 =====
                if mobile and page.locator('#articleView.on').count():
                    page.locator('#btnBack').click()
                    page.wait_for_selector('#articleView.on', state='detached')
                page.locator('#blRows article[data-id="blog-simonw:919-full"] .b-title').click()
                page.wait_for_function(
                    '() => document.querySelector("#articleBody .b-title")?.textContent?.includes("Simon Willison")',
                )
                self.assertEqual(page.locator('#articleBody [data-preview-banner]').count(), 0)
                self.assertEqual(page.locator('#articleBody a.d-src').count(), 1)
                self.assertEqual(page.locator('#articleBody a.d-src').get_attribute('href'), SIMON_URL)
                self._assert_blocks_aligned(
                    page,
                    [
                        '#articleBody > .tweet',
                        '#articleBody .art-blocks',
                        '#articleBody .b-q',
                        '#articleBody .b-code',
                        '#articleBody .actions',
                        '#articleBody a.d-src',
                    ],
                    f'{label}-simon',
                )
                self._assert_selectable_and_copy_ready(
                    page,
                    ['#articleBody .art-blocks .b-p', '#articleBody .b-q', '#articleBody .b-code code'],
                    desktop=(not mobile),
                    label=f'{label}-simon',
                )

                # ===== 3. 博主长帖（含引用卡 + 评论）对齐 + 唯一打开原文 + 划词复制 =====
                if mobile and page.locator('#articleView.on').count():
                    page.locator('#btnBack').click()
                    page.wait_for_selector('#articleView.on', state='detached')
                page.locator('#blRhythmTabs [data-rhythm="quick"]').click()
                page.locator('#blRows article[data-id="x-longwriter:919-long"]').wait_for(state='visible')
                page.locator('#blRows article[data-id="x-longwriter:919-long"] .b-text').click()
                page.wait_for_function(
                    '() => document.querySelector("#articleBody")?.textContent?.includes("超过三百字的合成推特长帖")',
                )
                self.assertEqual(page.locator('#articleBody [data-preview-banner]').count(), 0)
                self.assertEqual(page.locator('#articleBody a.d-src').count(), 1)
                self.assertEqual(page.locator('#articleBody a.d-src').get_attribute('href'), LONG_X_URL)
                self._assert_blocks_aligned(
                    page,
                    [
                        '#articleBody > .tweet',
                        '#articleBody .media-grid',
                        '#articleBody .quote',
                        '#articleBody .comments',
                        '#articleBody .actions',
                        '#articleBody a.d-src',
                    ],
                    f'{label}-long-x',
                )
                self._assert_selectable_and_copy_ready(
                    page,
                    ['#articleBody .tweet > .art-body-zh > .t-body', '#articleBody .quote .t-body', '#articleBody .comments .t-body'],
                    desktop=(not mobile),
                    label=f'{label}-long-x',
                )

                # ===== 3b. YouTube 视频帖：唯一底部打开原文 + 对齐 + 划词复制 =====
                if mobile and page.locator('#articleView.on').count():
                    page.locator('#btnBack').click()
                    page.wait_for_selector('#articleView.on', state='detached')
                page.locator('#blRhythmTabs [data-rhythm="video"]').click()
                page.locator('#blRows article[data-id="yt-demo:919-video"]').wait_for(state='visible')
                page.locator('#blRows article[data-id="yt-demo:919-video"] .b-title').click()
                page.wait_for_function(
                    '() => document.querySelector("#articleBody .b-title")?.textContent?.includes("合成视频帖")',
                )
                self.assertEqual(page.locator('#articleBody [data-preview-banner]').count(), 0)
                self.assertEqual(page.locator('#articleBody a.d-src').count(), 1)
                self.assertEqual(page.locator('#articleBody a.d-src').get_attribute('href'), YOUTUBE_URL)
                self._assert_blocks_aligned(
                    page,
                    ['#articleBody > .tweet', '#articleBody .bl-vid-embed', '#articleBody .actions', '#articleBody a.d-src'],
                    f'{label}-video',
                )
                self._assert_selectable_and_copy_ready(
                    page,
                    ['#articleBody .tweet .b-title', '#articleBody .tweet .t-body'],
                    desktop=(not mobile),
                    label=f'{label}-video',
                )

                # ===== 4. 非预览全文新闻（含表格/代码/列表/原文切换/跨侧提到/下一篇）对齐 + 唯一打开原文 + 划词复制 =====
                if mobile and page.locator('#articleView.on').count():
                    page.locator('#btnBack').click()
                    page.wait_for_selector('#articleView.on', state='detached')
                is_landscape_short = w > h and h <= 520
                if w >= 1024 and not is_landscape_short:
                    page.locator('.desk-nav [data-desk-view="channels"]').click()
                elif w >= 768 and not is_landscape_short:
                    page.locator('.mini-rail [data-rail-view="channels"]').click()
                elif is_landscape_short:
                    page.locator('#btnBlExpandNav').click()
                    page.locator('.desk-nav [data-desk-view="channels"]').click()
                else:
                    page.locator('.tabbar [data-view="channels"]').click()

                news_row = page.locator('.feed-row[data-id="bbc-world:919-full"]')
                news_row.wait_for(state='visible')
                news_row.click()
                page.wait_for_function(
                    '() => document.querySelector("#articleBody h3.art-title")?.textContent?.includes("合成分层新闻标题")',
                )
                self.assertEqual(page.locator('#articleBody [data-preview-banner]').count(), 0)
                self.assertEqual(page.locator('#articleBody a.d-src').count(), 1)
                self.assertEqual(page.locator('#articleBody a.d-src').get_attribute('href'), NEWS_FULL_URL)
                self.assertTrue(page.locator('#btnArtOrig').is_visible())

                news_align_sels = [
                    '#articleBody h3.art-title',
                    '#articleBody .d-meta',
                    '#articleBody .art-blocks',
                    '#articleBody .b-q',
                    '#articleBody .b-code',
                    '#articleBody .actions',
                    '#articleBody a.d-src',
                    '#artNextCard',
                ]
                self._assert_blocks_aligned(page, news_align_sels, f'{label}-news-zh')

                # 切换原文态检查 .art-orig 同样严格对齐 --reader-maxw 且支持划词复制
                page.locator('#artLangToggle [data-lang-mode="orig"]').click()
                page.locator('#articleBody [data-art-orig-box].on').wait_for(state='visible')
                self._assert_blocks_aligned(
                    page,
                    ['#articleBody h3.art-title', '#articleBody .d-meta', '#articleBody .art-orig', '#articleBody a.d-src'],
                    f'{label}-news-orig',
                )
                self._assert_selectable_and_copy_ready(
                    page,
                    ['#articleBody .art-orig .b-p'],
                    desktop=(not mobile),
                    label=f'{label}-news-orig',
                )
                page.locator('#artLangToggle [data-lang-mode="zh"]').click()

                self._assert_selectable_and_copy_ready(
                    page,
                    [
                        '#articleBody .art-blocks[data-blocks] .b-p',
                        '#articleBody h3.art-title',
                        '#articleBody .d-meta .nm',
                        '#articleBody .art-blocks[data-blocks] .b-q',
                        '#articleBody .art-blocks[data-blocks] .b-list li',
                        '#articleBody .art-blocks[data-blocks] .b-code code',
                    ],
                    desktop=(not mobile),
                    label=f'{label}-news',
                )

                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w)
                self.assertEqual(errors, [], f'{label}: 存在 JS 报错: {errors}')


if __name__ == '__main__':
    unittest.main()
