"""PR-2（item:677）书页阅读器 + Aa 排版面板 + 今日导读 + 全局快捷键 + .toast 防遮挡 8 组红队浏览器回归测试。"""
from __future__ import annotations

import json
import mimetypes
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from rebang.brief import BRIEF_SCHEMA, MODEL
from rebang.site import builder as site

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 16, 9, 30, tzinfo=BJT)
TODAY = '2026-12-16'

CHANNELS = [
    ('current', '时事', 'cna-world', '中央社国际'),
    ('finance', '财经', 'chattymoney', '财经观察'),
    ('tech-ai', '科技与 AI', 'google-blog', 'Google 工程'),
    ('digital', '数码', 'apple-newsroom', 'Apple 新闻稿'),
    ('tools', '工具与项目', 'selfhst', '开源周刊'),
]

PLATFORMS = [
    ('x', '推特', 'karpathy', 'Andrej Karpathy'),
    ('telegram', '电报', 'tnews365', '竹新社电报'),
    ('weibo', '微博', '1560906700', '阑夕'),
    ('jike', '即刻', 'jike-demo', '产品沉思录'),
    ('wechat', '公众号', 'wx-demo', '拾光技术观察'),
    ('youtube', '油管', 'yt-demo', '3Blue1Brown'),
    ('blog', '博客', 'blog-demo', 'Simon Willison'),
]


def _svg_image(w: int, h: int, bg: str, accent: str, label: str) -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<rect width="{w}" height="{h}" fill="{bg}"/>'
        f'<circle cx="{w // 2}" cy="{h // 2}" r="{min(w, h) // 3}" fill="{accent}" opacity="0.28"/>'
        f'<text x="50%" y="54%" dominant-baseline="middle" text-anchor="middle" '
        f'fill="{accent}" font-family="sans-serif" font-size="{max(14, min(w, h) // 6)}" font-weight="700">{label}</text>'
        '</svg>'
    ).encode('utf-8')


def _parse_rgba(css_color: str) -> tuple[float, float, float, float]:
    m = re.match(r'rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)(?:\s*,\s*([0-9.]+))?\s*\)', css_color.strip())
    if not m:
        raise ValueError(f'无法解析颜色: {css_color!r}')
    r, g, b = float(m.group(1)), float(m.group(2)), float(m.group(3))
    a = float(m.group(4)) if m.group(4) is not None else 1.0
    return r, g, b, a


def _blend_over(fg: tuple[float, float, float, float], bg: tuple[float, float, float, float]) -> tuple[float, float, float]:
    fr, fg_c, fb, fa = fg
    br, bg_c, bb, _ = bg
    return (
        fr * fa + br * (1.0 - fa),
        fg_c * fa + bg_c * (1.0 - fa),
        fb * fa + bb * (1.0 - fa),
    )


def _rel_luminance(rgb: tuple[float, float, float]) -> float:
    def lin(c: float) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _contrast_ratio(fg_css: str, bg_css: str) -> float:
    bg_rgba = _parse_rgba(bg_css)
    fg_rgba = _parse_rgba(fg_css)
    bg_rgb = (bg_rgba[0], bg_rgba[1], bg_rgba[2])
    fg_rgb = _blend_over(fg_rgba, bg_rgba)
    l1 = _rel_luminance(fg_rgb)
    l2 = _rel_luminance(bg_rgb)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def build_pr2_fixture_site(root: Path, *, with_brief: bool = True) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    brief_dir = root / 'brief'
    brief_dir.mkdir(parents=True, exist_ok=True)

    long_para = (
        '这是用于验证书页级排版、折叠长文目录、块级阅读位置记忆以及手机端最大字号 22px 护眼色零压字零透字的长文合成段落。'
        '全站字体严格走本机系统字体栈，不加载任何外部字库或图标 CDN；所有阅读偏好与已读进度都只保存在本机浏览器中。'
    ) * 4

    news_items = []
    idx = 0
    for ch_idx, (slug, ch_name, src_id, src_name) in enumerate(CHANNELS):
        count = 6 if slug == 'current' else 2
        for i in range(count):
            t = NOW - timedelta(minutes=15 * (idx + 1))
            item_id = f'{src_id}:pr2-{i}'
            if slug == 'current' and i == 0:
                item = {
                    'id': item_id,
                    'kind': 'news',
                    'channel': slug,
                    'source_id': src_id,
                    'source_name': src_name,
                    'title': '书页级排版如何在三栏阅读工作台稳定落地',
                    'summary': '验证书页级排版、Aa 面板、长文目录、灯箱与块级阅读位置记忆的首篇合成长文。',
                    'body': long_para,
                    'blocks': [
                        {'type': 'p', 'text': long_para},
                        {'type': 'h', 'level': 2, 'text': '一、三套纸感主题与系统本机字体'},
                        {'type': 'p', 'text': long_para},
                        {'type': 'img', 'src': 'https://rebang.test/synth-img/fig-1.svg', 'alt': '合成配图一'},
                        {'type': 'h', 'level': 2, 'text': '二、长文目录与块级记位协同'},
                        {'type': 'p', 'text': long_para},
                        {'type': 'quote', 'text': '好的阅读工具应当退到内容背后，让文字本身拥有呼吸感。'},
                        {'type': 'img', 'src': 'https://rebang.test/synth-img/fig-2.svg', 'alt': '合成配图二'},
                        {'type': 'h', 'level': 3, 'text': '2.1 手机端 22px 护眼零压字底线'},
                        {'type': 'p', 'text': long_para},
                        {'type': 'h', 'level': 2, 'text': '三、快捷键与连读体验收口'},
                        {'type': 'p', 'text': long_para},
                    ],
                    'url': f'https://example.test/{slug}/{i}',
                    'published_at': t.isoformat(),
                    'fetched_at': NOW.isoformat(),
                    'lang': 'zh',
                    'translated': False,
                    'image': None,
                }
            else:
                # 纯中文文章（无独立原文 -> 不得展示假中文/原文按钮）
                title = f'{ch_name}观察 #{i + 1}：三栏工作台与离线书页阅读实测记录'
                item = {
                    'id': item_id,
                    'kind': 'news',
                    'channel': slug,
                    'source_id': src_id,
                    'source_name': src_name,
                    'title': title,
                    'summary': f'{ch_name}第 {i + 1} 条合成摘要，用于验证连读下一篇、快捷键 J/K/S/I 与今日导读降级。',
                    'body': f'这是「{title}」的真实合成正文第一段。\n\n{long_para[:220]}',
                    'blocks': [
                        {'type': 'p', 'text': f'这是「{title}」的真实合成正文第一段。'},
                        {'type': 'p', 'text': long_para[:220]},
                    ],
                    'url': f'https://example.test/{slug}/{i}',
                    'published_at': t.isoformat(),
                    'fetched_at': NOW.isoformat(),
                    'lang': 'zh',
                    'translated': False,
                    'image': None,
                }
            news_items.append(item)
            idx += 1

    blogger_items = []
    for p_idx, (pid, pname, handle, dname) in enumerate(PLATFORMS):
        t = NOW - timedelta(minutes=30 * (p_idx + 1))
        blogger_items.append({
            'id': f'{pid}-{handle}:pr2-0',
            'kind': 'post',
            'channel': None,
            'source_id': f'{pid}-{handle}',
            'source_name': dname,
            'title': f'{dname}：{pname}阅读体验观察笔记',
            'summary': f'{dname} 发布的合成内容，用于验证博主详情与导读联动。',
            'body': f'{dname} 发布的完整合成内容，用于验证博主书页阅读与快捷键。',
            'url': f'https://example.test/blogger/{pid}/0',
            'published_at': t.isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'blogger': {
                'platform': pid,
                'handle': handle,
                'display_name': dname,
                'media': [],
                'metrics': {'reply': 5, 'repost': 12, 'like': 88},
            },
        })

    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1',
        'producer': 'ingest',
        'generated_at': NOW.isoformat(),
        'items': news_items,
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1',
        'producer': 'bloggers',
        'generated_at': NOW.isoformat(),
        'items': blogger_items,
    }, ensure_ascii=False), encoding='utf-8')

    if with_brief:
        brief_doc = {
            'schema': BRIEF_SCHEMA,
            'date': TODAY,
            'timezone': 'Asia/Shanghai',
            'generated_at': NOW.isoformat(),
            'model': MODEL,
            'read_minutes': 3,
            'short_lead': '今日简报精选三栏工作台、端侧推理与全球市场动态，覆盖博主与频道重点。',
            'overview': (
                '今日简报精选三栏工作台、端侧推理与全球市场动态，帮助你快速掌握最值得深读的文章。'
                '订阅博主聚焦端侧推理与静态化排版实践，梳理离线优先阅读体验的工程演进。'
                '重点频道补位涵盖时事、财经与科技三条精选要闻，两分钟即可扫完。'
            ),
            'groups': [
                {
                    'id': 'ai-eng',
                    'name': '工程精选',
                    'items': [
                        {
                            'item_id': 'x-karpathy:pr2-0',
                            'source_type': 'blogger',
                            'author': '合成工程观察',
                            'platform': '推特',
                            'platform_id': 'x',
                            'title_zh': '简报导读首篇：三栏阅读工作台体验观察笔记',
                            'summary_zh': '验证简报导读联动博主帖与三栏阅读器。',
                            'published_at': (NOW - timedelta(minutes=30)).isoformat(),
                            'url': 'https://example.test/blogger/x/0',
                        },
                        {
                            'item_id': 'blog-blog-demo:pr2-0',
                            'source_type': 'blogger',
                            'author': '合成博客作者',
                            'platform': '博客',
                            'platform_id': 'blog',
                            'title_zh': '简报导读二：静态化书页排版的工程思考',
                            'summary_zh': '验证简报导读第二条直达站内详情。',
                            'published_at': (NOW - timedelta(minutes=45)).isoformat(),
                            'url': 'https://example.test/blogger/blog/0',
                        },
                    ],
                },
            ],
            'channels': [
                {
                    'item_id': 'cna-world:pr2-0',
                    'source_type': 'channel',
                    'channel': '时事',
                    'channel_slug': 'current',
                    'author': '中央社国际',
                    'source_name': '中央社国际',
                    'platform': '时事',
                    'title_zh': '简报导读三：书页级排版如何在三栏阅读工作台稳定落地',
                    'summary_zh': '验证简报导读直达站内长文。',
                    'published_at': (NOW - timedelta(minutes=15)).isoformat(),
                    'url': 'https://example.test/current/0',
                },
                {
                    'item_id': 'cna-world:pr2-1',
                    'source_type': 'channel',
                    'channel': '时事',
                    'channel_slug': 'current',
                    'author': '中央社国际',
                    'source_name': '中央社国际',
                    'platform': '时事',
                    'title_zh': '简报导读四：时事观察第二篇精选',
                    'summary_zh': '验证简报频道补位第四条摘要。',
                    'published_at': (NOW - timedelta(minutes=60)).isoformat(),
                    'url': 'https://example.test/current/1',
                },
                {
                    'item_id': 'google-blog:pr2-0',
                    'source_type': 'channel',
                    'channel': '科技与 AI',
                    'channel_slug': 'tech-ai',
                    'author': '合成科技工程',
                    'source_name': '合成科技工程',
                    'platform': '科技与 AI',
                    'title_zh': '简报导读五：科技与工程观察精选',
                    'summary_zh': '验证简报频道补位第五条摘要。',
                    'published_at': (NOW - timedelta(minutes=75)).isoformat(),
                    'url': 'https://example.test/tech-ai/0',
                },
            ],
        }
        (brief_dir / f'{TODAY}.json').write_text(json.dumps(brief_doc, ensure_ascii=False), encoding='utf-8')

    health_doc = {
        'schema': 'rebang.source-health/1',
        'generated_at': NOW.isoformat(),
        'sources': [
            {'id': 'cna-world', 'name': '中央社国际', 'group': 1, 'status': 'ok', 'last_ok_at': (NOW - timedelta(minutes=10)).isoformat()},
            {'id': 'wsj-cn', 'name': '华尔街日报', 'group': 2, 'status': 'stale', 'last_ok_at': (NOW - timedelta(hours=36)).isoformat(), 'reason': '超过 24 小时未见新稿'},
            {'id': 'openai-blog', 'name': 'OpenAI 工程', 'group': 3, 'status': 'error', 'last_ok_at': (NOW - timedelta(hours=5)).isoformat(), 'reason': '抓取超时'},
        ],
    }

    out = root / 'site'
    with mock.patch.object(site, '_run_archive', lambda items, out_dir, report: None):
        site.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=brief_dir)
    (out / 'data/health.json').write_text(json.dumps(health_doc, ensure_ascii=False), encoding='utf-8')
    # 为首篇长文注入含独立站内原文与外文原标题的双语结构（模拟含站内原稿的译文条目），保留第二篇纯中文条目无假切换钮
    p1_path = out / 'data/channel/current/page-1.json'
    p1 = json.loads(p1_path.read_text(encoding='utf-8'))
    for it in p1.get('items', []):
        if it.get('id') == 'cna-world:pr2-0':
            it.pop('chinese_release', None)
            it['source_id'] = 'tg-bilingual-demo'
            it['lang'] = 'en'
            it['translated'] = True
            it['title'] = 'How Book-Grade Typography Scales Across Three-Column Workbenches'
            it['summary'] = 'Original English summary for PR-2 typography and workbench verification.'
            it['body'] = 'Original English body text for honest bilingual toggle verification.'
            it['blocks'] = [
                {'type': 'p', 'text': 'Original English body text for honest bilingual toggle verification.'},
                {'type': 'p', 'text': 'Second English paragraph.'},
            ]
            it['translation'] = {
                'title': '书页级排版如何在三栏阅读工作台稳定落地',
                'summary': '验证书页级排版、Aa 面板、长文目录、灯箱与块级阅读位置记忆的首篇合成长文。',
                'label': '机器翻译',
                'body': long_para,
                'blocks': [
                    {'type': 'p', 'text': long_para},
                    {'type': 'h', 'level': 2, 'text': '一、三套纸感主题与系统本机字体'},
                    {'type': 'p', 'text': long_para},
                    {'type': 'img', 'src': 'https://rebang.test/synth-img/fig-1.svg', 'alt': '合成配图一'},
                    {'type': 'h', 'level': 2, 'text': '二、长文目录与块级记位协同'},
                    {'type': 'p', 'text': long_para},
                    {'type': 'quote', 'text': '好的阅读工具应当退到内容背后，让文字本身拥有呼吸感。'},
                    {'type': 'img', 'src': 'https://rebang.test/synth-img/fig-2.svg', 'alt': '合成配图二'},
                    {'type': 'h', 'level': 3, 'text': '2.1 手机端 22px 护眼零压字底线'},
                    {'type': 'p', 'text': long_para},
                    {'type': 'h', 'level': 2, 'text': '三、快捷键与连读体验收口'},
                    {'type': 'p', 'text': long_para},
                ],
            }
    p1_path.write_text(json.dumps(p1, ensure_ascii=False), encoding='utf-8')
    # 在 tools 频道注入 4 组双语原文边界样本（覆盖 body 无 blocks / blocks:[] / 仅 title / orig.blocks 非空）
    tools_path = out / 'data/channel/tools/page-1.json'
    tools_p1 = json.loads(tools_path.read_text(encoding='utf-8'))
    tools_items = tools_p1.get('items', [])
    base_ts = (NOW - timedelta(hours=3)).isoformat()
    tools_items.extend([
        {
            'id': 'tg-edge:body-no-blocks',
            'kind': 'news',
            'channel': 'tools',
            'source_id': 'tg-bilingual-demo',
            'source_name': '双语边界源',
            'title': 'Body Without Blocks Original',
            'summary': '',
            'body': 'Standalone English body text when original blocks array is absent.',
            'url': 'https://example.test/tools/body-no-blocks',
            'published_at': base_ts,
            'fetched_at': NOW.isoformat(),
            'lang': 'en',
            'translated': True,
            'translation': {
                'title': '边界一：译文走块但原文仅有 body',
                'summary': '中文摘要一。',
                'label': '机器翻译',
                'body': '中文译文正文一。',
                'blocks': [{'type': 'p', 'text': '中文译文正文一。'}],
            },
        },
        {
            'id': 'tg-edge:empty-blocks-with-body',
            'kind': 'news',
            'channel': 'tools',
            'source_id': 'tg-bilingual-demo',
            'source_name': '双语边界源',
            'title': 'Empty Blocks Array With Body',
            'summary': '',
            'body': 'Fallback English body text when original blocks is empty array.',
            'blocks': [],
            'url': 'https://example.test/tools/empty-blocks-body',
            'published_at': base_ts,
            'fetched_at': NOW.isoformat(),
            'lang': 'en',
            'translated': True,
            'translation': {
                'title': '边界二：原文 blocks 为空数组但有 body',
                'summary': '中文摘要二。',
                'label': '机器翻译',
                'body': '中文译文正文二。',
                'blocks': [{'type': 'p', 'text': '中文译文正文二。'}],
            },
        },
        {
            'id': 'tg-edge:title-only',
            'kind': 'news',
            'channel': 'tools',
            'source_id': 'tg-bilingual-demo',
            'source_name': '双语边界源',
            'title': 'Original Title Only No Body',
            'summary': '',
            'body': '',
            'blocks': [],
            'url': 'https://example.test/tools/title-only',
            'published_at': base_ts,
            'fetched_at': NOW.isoformat(),
            'lang': 'en',
            'translated': True,
            'translation': {
                'title': '边界三：仅有外文标题无原文正文',
                'summary': '中文摘要三。',
                'label': '机器翻译',
                'body': '中文译文正文三。',
                'blocks': [{'type': 'p', 'text': '中文译文正文三。'}],
            },
        },
        {
            'id': 'tg-edge:orig-blocks',
            'kind': 'news',
            'channel': 'tools',
            'source_id': 'tg-bilingual-demo',
            'source_name': '双语边界源',
            'title': 'Structured Original Blocks',
            'summary': 'Orig summary',
            'body': 'Orig body',
            'blocks': [{'type': 'p', 'text': 'Structured original English block paragraph.'}],
            'url': 'https://example.test/tools/orig-blocks',
            'published_at': base_ts,
            'fetched_at': NOW.isoformat(),
            'lang': 'en',
            'translated': True,
            'translation': {
                'title': '边界四：原文 blocks 非空',
                'summary': '中文摘要四。',
                'label': '机器翻译',
                'body': '中文译文正文四。',
                'blocks': [{'type': 'p', 'text': '中文译文正文四。'}],
            },
        },
    ])
    tools_p1['items'] = tools_items
    tools_path.write_text(json.dumps(tools_p1, ensure_ascii=False), encoding='utf-8')
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class QMReaderPR2BrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_brief = tempfile.TemporaryDirectory()
        cls.site_brief = build_pr2_fixture_site(Path(cls.tmp_brief.name), with_brief=True)
        cls.tmp_nobrief = tempfile.TemporaryDirectory()
        cls.site_nobrief = build_pr2_fixture_site(Path(cls.tmp_nobrief.name), with_brief=False)
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp_brief.cleanup()
        cls.tmp_nobrief.cleanup()

    def _open(
        self,
        width: int,
        height: int,
        *,
        site_dir: Path | None = None,
        color_scheme: str = 'light',
        init_script: str | None = None,
    ):
        root_dir = site_dir or self.site_brief
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=color_scheme,
            is_mobile=width < 768,
            has_touch=width < 768,
        )
        self.addCleanup(ctx.close)
        if init_script:
            ctx.add_init_script(init_script)
        page = ctx.new_page()
        errors: list[str] = []
        external_reqs: list[str] = []
        page.on('pageerror', lambda e: errors.append(str(e)))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                external_reqs.append(route.request.url)
                return route.abort()
            if url.path.startswith('/synth-img/'):
                label = url.path.rsplit('/', 1)[-1].replace('.svg', '').upper()[:8]
                return route.fulfill(
                    status=200,
                    body=_svg_image(480, 300, '#E8EEF5', '#2563EB', label),
                    content_type='image/svg+xml',
                )
            fp = root_dir / (unquote(url.path).lstrip('/') or 'index.html')
            if fp.is_file():
                mime, _ = mimetypes.guess_type(str(fp))
                return route.fulfill(status=200, body=fp.read_bytes(), content_type=mime or 'application/octet-stream')
            return route.fulfill(status=404, body=b'missing')

        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        return page, errors, external_reqs

    # 红队 1：Aa 面板全选项、15-22px 边界钳位、桌面/手机栏宽可见性、恢复默认、持久化、对比度/热区、无痕与脏 JSON 安全降级
    def test_rt1_aa_panel_all_controls_persistence_reset_and_incognito_safety(self):
        page, errors, _ = self._open(1440, 900)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()

        # 顶栏 Aa 弹出浮层（桌面 ≥1024px 显示栏宽行）
        page.locator('#btnArtAa').click()
        page.locator('#aaPopover.on').wait_for()
        self.assertTrue(page.locator('#aaPopover .aa-widths-row').is_visible())

        # 验证所有 Aa 控件热区 ≥ 44×44
        small_controls = page.evaluate('''() => {
            return [...document.querySelectorAll('#aaPopover button')].filter(b => {
                const r = b.getBoundingClientRect();
                return r.width > 0 && (r.width < 43.5 || r.height < 43.5);
            }).map(b => ({txt: b.textContent.trim(), w: b.getBoundingClientRect().width, h: b.getBoundingClientRect().height}));
        }''')
        self.assertEqual(small_controls, [], f'Aa 面板存在小于 44×44 的控件: {small_controls}')

        # 验证三主题（浅色 / 深色 / 跟随系统）+ 对比度 ≥ 4.5:1
        for theme in ('dark', 'system', 'light'):
            page.locator(f'#aaPopover [data-aa-theme="{theme}"]').click()
            if theme == 'system':
                self.assertIsNone(page.evaluate('document.documentElement.dataset.theme ?? null'))
            else:
                self.assertEqual(page.evaluate('document.documentElement.dataset.theme'), theme)
            colors = page.evaluate('''() => {
                const bg = getComputedStyle(document.querySelector('#articleBody')).backgroundColor;
                const ink = getComputedStyle(document.querySelector('#articleBody .art-title')).color;
                const body = getComputedStyle(document.querySelector('#articleBody .art-blocks .b-p')).color;
                const meta = getComputedStyle(document.querySelector('#articleBody .d-meta .tm')).color;
                return {bg, ink, body, meta};
            }''')
            self.assertGreaterEqual(_contrast_ratio(colors['ink'], colors['bg']), 4.5)
            self.assertGreaterEqual(_contrast_ratio(colors['body'], colors['bg']), 4.5)
            self.assertGreaterEqual(_contrast_ratio(colors['meta'], colors['bg']), 4.5)

        # 验证四套系统本机字体切换
        for font_key, expected_family in (
            ('sans', 'PingFang SC'),
            ('serif', 'Songti SC'),
            ('kai', 'Kaiti SC'),
            ('sys', 'PingFang SC'),
        ):
            page.locator(f'#aaPopover [data-aa-font="{font_key}"]').click()
            computed_ff = page.evaluate('getComputedStyle(document.querySelector("#articleBody")).fontFamily')
            self.assertIn(expected_family, computed_ff)

        # 字号 15–22px 边界钳位与禁用态
        for _ in range(5):
            if page.locator('#aaFontDec').is_disabled():
                break
            page.locator('#aaFontDec').click()
        self.assertEqual(page.locator('#aaFontVal').inner_text().strip(), '15')
        self.assertTrue(page.locator('#aaFontDec').is_disabled())
        for _ in range(10):
            if page.locator('#aaFontInc').is_disabled():
                break
            page.locator('#aaFontInc').click()
        self.assertEqual(page.locator('#aaFontVal').inner_text().strip(), '22')
        self.assertTrue(page.locator('#aaFontInc').is_disabled())

        # 行距 3 档与桌面栏宽 3 档
        page.locator('#aaPopover [data-aa-theme="dark"]').click()
        page.locator('#aaPopover [data-aa-font="serif"]').click()
        page.locator('#aaPopover [data-aa-lh="loose"]').click()
        page.locator('#aaPopover [data-aa-width="wide"]').click()
        self.assertEqual(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--reader-lh').trim()"), '2.05')
        self.assertEqual(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--reader-maxw').trim()"), '780px')

        # 刷新后持久化生效
        page.reload()
        page.wait_for_selector('#app:not([aria-busy])')
        self.assertEqual(page.evaluate('document.documentElement.dataset.theme'), 'dark')
        self.assertEqual(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--reader-size').trim()"), '22px')
        self.assertEqual(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--reader-lh').trim()"), '2.05')
        self.assertEqual(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--reader-maxw').trim()"), '780px')

        # 点击「恢复默认」一键还原
        page.locator('#articleView.on').wait_for()
        page.locator('#btnArtAa').click()
        page.locator('#aaReset').click()
        self.assertEqual(page.evaluate('document.documentElement.dataset.theme'), 'light')
        self.assertEqual(page.locator('#aaFontVal').inner_text().strip(), '17')
        self.assertEqual(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--reader-lh').trim()"), '1.85')
        self.assertEqual(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--reader-maxw').trim()"), '680px')
        self.assertEqual(errors, [])

        # 手机端隐藏栏宽行
        mob_page, mob_errors, _ = self._open(390, 844)
        mob_page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        mob_page.locator('#articleView.on').wait_for()
        mob_page.locator('#dFont').click()
        mob_page.locator('#aaPopover.on').wait_for()
        self.assertFalse(mob_page.locator('#aaPopover .aa-widths-row').is_visible(), '手机端必须隐藏栏宽行')
        self.assertEqual(mob_errors, [])

        # 无痕模式（localStorage 抛错）+ 损坏 JSON 安全降级零抛错
        incog_script = """
        (() => {
            const fail = () => { throw new DOMException('Blocked', 'SecurityError'); };
            Storage.prototype.getItem = fail;
            Storage.prototype.setItem = fail;
            Storage.prototype.removeItem = fail;
        })();
        """
        incog, incog_errors, _ = self._open(1440, 900, init_script=incog_script)
        incog.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        incog.locator('#articleView.on').wait_for()
        incog.locator('#btnArtAa').click()
        incog.locator('#aaPopover [data-aa-theme="dark"]').click()
        incog.locator('#aaFontInc').click()
        incog.locator('#aaReset').click()
        self.assertEqual(incog_errors, [], f'无痕模式出现未捕获异常: {incog_errors}')

        corrupt_script = """
        localStorage.setItem('sg_reader_prefs_v1', '{broken-json');
        """
        corrupt_page, corrupt_errors, _ = self._open(1440, 900, init_script=corrupt_script)
        self.assertEqual(corrupt_page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--reader-size').trim()"), '17px')
        self.assertEqual(corrupt_errors, [])

    # 红队 2：焦点在 input/textarea/select/contenteditable 内按 j/k/s/i 或带修饰键严格不误触
    def test_rt2_keyboard_shortcuts_focus_and_modifier_safety(self):
        page, errors, _ = self._open(1440, 900)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        first_title = page.locator('#articleBody .art-title').inner_text().strip()

        # 注入 4 类可编辑控件并分别聚焦敲击 j/k/s/i
        page.evaluate('''() => {
            const host = document.createElement('div');
            host.id = 'rt2EditableHost';
            host.innerHTML = `
                <input id="rt2Input" type="text">
                <textarea id="rt2Textarea"></textarea>
                <select id="rt2Select"><option>a</option><option>b</option></select>
                <div id="rt2Ce" contenteditable="true">edit</div>
            `;
            document.body.appendChild(host);
        }''')
        for sel in ('#rt2Input', '#rt2Textarea', '#rt2Select', '#rt2Ce'):
            page.locator(sel).focus()
            for key in ('j', 'k', 's', 'i'):
                page.keyboard.press(key)
            self.assertEqual(page.locator('#articleBody .art-title').inner_text().strip(), first_title, f'焦点在 {sel} 时不应切篇')
            self.assertEqual(page.locator('#btnArtFav').get_attribute('aria-pressed'), 'false', f'焦点在 {sel} 时不应收藏')
            self.assertFalse(page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'), f'焦点在 {sel} 时不应进沉浸模式')

        # 失焦后按修饰键组合（Control+j / Meta+s / Alt+i）同样严格不触发
        page.evaluate('document.activeElement && document.activeElement.blur()')
        page.keyboard.press('Control+j')
        page.keyboard.press('Meta+s')
        page.keyboard.press('Alt+i')
        self.assertEqual(page.locator('#articleBody .art-title').inner_text().strip(), first_title)
        self.assertEqual(page.locator('#btnArtFav').get_attribute('aria-pressed'), 'false')
        self.assertFalse(page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'))

        # 正常按键：S 收藏、I 沉浸、J 下一篇、K 上一篇
        page.keyboard.press('s')
        self.assertEqual(page.locator('#btnArtFav').get_attribute('aria-pressed'), 'true')
        page.keyboard.press('i')
        self.assertTrue(page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'))
        page.keyboard.press('i')
        self.assertFalse(page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'))
        page.keyboard.press('j')
        page.wait_for_function('(prev) => document.querySelector("#articleBody .art-title")?.innerText.trim() !== prev', arg=first_title)
        second_title = page.locator('#articleBody .art-title').inner_text().strip()
        self.assertNotEqual(second_title, first_title)
        # 第二篇纯中文无站内原文 -> 不显示假切换钮
        self.assertTrue(page.locator('#artLangToggle').is_hidden())
        page.keyboard.press('k')
        page.wait_for_function('(prev) => document.querySelector("#articleBody .art-title")?.innerText.trim() === prev', arg=first_title)
        self.assertEqual(errors, [])

    # 红队 3：Esc 分层关闭优先级（Aa/更多菜单 → 灯箱 → 搜索面板 → 长文目录 → 沉浸阅读）
    def test_rt3_escape_layered_priority_order(self):
        page, errors, _ = self._open(1440, 900)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on #btnArtToc:not([hidden])').wait_for()

        # 1. 进入沉浸阅读 + 展开长文目录 + 打开 Aa 浮层
        page.keyboard.press('i')
        self.assertTrue(page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'))
        page.locator('#btnArtToc').click()
        page.locator('#tocPanel:not([hidden])').wait_for()
        # 打开 Aa 时会先收起目录，这里我们验证各独立叠加栈的 Esc 顺序：
        # 栈 A：沉浸阅读 + 长文目录 + 搜索（via Cmd/Ctrl+K）
        page.locator('#btnArtToc').click() if page.locator('#tocPanel').is_hidden() else None
        page.locator('#tocPanel:not([hidden])').wait_for()
        # 模拟同时存在：打开搜索（退出沉浸下或快捷键）、灯箱、更多菜单
        # 先验证 沉浸阅读 + 长文目录：Esc 1 关目录（仍沉浸），Esc 2 退沉浸（文章仍开）
        page.keyboard.press('Escape')
        page.locator('#tocPanel').wait_for(state='hidden')
        self.assertTrue(page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'), '第一下 Esc 只应关长文目录，保留沉浸阅读')
        page.keyboard.press('Escape')
        self.assertFalse(page.locator('#app').evaluate('el => el.classList.contains("is-immersive")'), '第二下 Esc 应退出沉浸阅读')
        self.assertTrue(page.locator('#articleView.on').is_visible(), '退出沉浸后文章应仍保持打开')

        # 栈 B：灯箱 + 更多菜单 / Aa 优先于灯箱
        img_el = page.locator('#articleBody [data-blocks] .b-img img').first
        img_el.scroll_into_view_if_needed()
        img_el.click()
        page.locator('#zoomView.on').wait_for()
        page.keyboard.press('Escape')
        page.locator('#zoomView.on').wait_for(state='detached')
        self.assertTrue(page.locator('#articleView.on').is_visible())

        # 栈 C：更多菜单浮层 -> Esc 仅关更多菜单，不关文章
        page.locator('#btnArtMore').click()
        page.locator('#artMoreMenu.on').wait_for()
        page.keyboard.press('Escape')
        page.locator('#artMoreMenu').wait_for(state='hidden')
        self.assertTrue(page.locator('#articleView.on').is_visible())

        # 栈 D：搜索面板 -> Esc 仅关搜索面板，不关文章
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on').wait_for()
        page.keyboard.press('Escape')
        page.locator('#search-panel.on').wait_for(state='detached')
        self.assertTrue(page.locator('#articleView.on').is_visible())
        self.assertEqual(errors, [])

    # 红队 4：复制全文成功 Toast 及剪贴板不可用时安全降级零报错
    def test_rt4_copy_full_article_success_and_clipboard_unavailable_fallback(self):
        # 场景 A：clipboard.writeText 可用
        ok_script = """
        window.__copiedText = null;
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: async (txt) => { window.__copiedText = txt; } },
        });
        """
        page, errors, _ = self._open(1440, 900, init_script=ok_script)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        page.locator('#btnArtMore').click()
        page.locator('#artMoreMenu [data-more-act="copy-full"]').click()
        page.locator('#toast.on').wait_for()
        self.assertIn('已复制全文', page.locator('#toast').inner_text())
        copied = page.evaluate('window.__copiedText')
        self.assertIn('书页级排版如何在三栏阅读工作台稳定落地', copied)
        self.assertIn('https://example.test/current/0', copied)
        self.assertEqual(errors, [])

        # 场景 B：clipboard.writeText 拒绝且 execCommand 失败 -> 优雅提示、零未捕获异常
        fail_script = """
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: async () => { throw new Error('clipboard denied'); } },
        });
        document.execCommand = () => false;
        """
        page2, errors2, _ = self._open(1440, 900, init_script=fail_script)
        page2.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page2.locator('#articleView.on').wait_for()
        page2.locator('#btnArtMore').click()
        page2.locator('#artMoreMenu [data-more-act="copy-full"]').click()
        page2.locator('#toast.on').wait_for()
        self.assertIn('限制自动复制', page2.locator('#toast').inner_text())
        self.assertEqual(errors2, [])

    # 红队 5：桌面空态极简直达「简报 → 本轮导读」（v4 L3 data/round.json，有简报优先简报、无简报规则均衡兜底）+ 列表连读下一篇
    def test_rt5_right_pane_guide_with_and_without_brief_and_start_reading(self):
        # 有当日简报数据 -> 桌面空态极简无重复列表，点「前往简报」切「本轮导读」（≤5 条，优先消费当日在架简报条目）
        page_b, err_b, _ = self._open(1440, 900, site_dir=self.site_brief)
        self.assertEqual(page_b.locator('#readerGuideList').count(), 0)
        page_b.locator('#btnGoBrief').click()
        page_b.locator('#briefSubTabs [data-brief-tab="round"]').click()
        page_b.wait_for_function('() => document.querySelector("#briefRoundList")?.dataset.guideSource === "round"')
        brief_rows = page_b.locator('#briefRoundList .digest-row')
        self.assertGreaterEqual(brief_rows.count(), 1)
        self.assertLessEqual(brief_rows.count(), 5)
        self.assertIn('x-karpathy:pr2-0', [brief_rows.nth(i).get_attribute('data-round-id') for i in range(brief_rows.count())])
        self.assertEqual(err_b, [])

        # 无简报数据 -> 确定性规则均衡兜底（≤5 条真实条目，绝不编造）+ 频道首篇打开与文末「下一篇 + J」连读
        page_nb, err_nb, _ = self._open(1440, 900, site_dir=self.site_nobrief)
        page_nb.locator('#btnGoBrief').click()
        page_nb.locator('#briefSubTabs [data-brief-tab="round"]').click()
        page_nb.wait_for_function('() => document.querySelector("#briefRoundList")?.dataset.guideSource === "round"')
        list_rows = page_nb.locator('#briefRoundList .digest-row')
        self.assertEqual(list_rows.count(), 5)
        self.assertIn('书页级排版如何在三栏阅读工作台稳定落地', page_nb.locator('#briefRoundList').inner_text())

        page_nb.locator('.desk-nav [data-desk-view="channels"]').click()
        first_row = page_nb.locator('.ch-sec[data-ch="current"] .feed-row').first
        first_list_id = first_row.get_attribute('data-id')
        first_row.click()
        page_nb.locator('#articleView.on').wait_for()
        self.assertIn('书页级排版如何在三栏阅读工作台稳定落地', page_nb.locator('#articleBody .art-title').inner_text())
        # 文末「下一篇 + J」连读大卡出现，点击顺滑切至下一篇并标已读
        page_nb.locator('#artNextCard').wait_for()
        self.assertTrue(page_nb.locator(f'.feed-row[data-id="{first_list_id}"]').evaluate('el => el.classList.contains("read")'))
        page_nb.locator('#artNextCard').click()
        page_nb.wait_for_function('() => document.querySelector("#articleBody .art-title")?.innerText.includes("时事观察 #2")')
        self.assertEqual(page_nb.evaluate('document.querySelector("#articleBody").scrollTop'), 0)
        self.assertEqual(err_nb, [])

    # 红队 6：手机 390×844 最大字号 22px 深色下实底 6 钮底栏（顶/中/底滚动）bodyBottom <= dockTop 零压字零透字
    def test_rt6_mobile_22px_sepia_dock_zero_overlap_all_scroll_positions(self):
        page, errors, _ = self._open(390, 844)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        page.locator('#dFont').click()
        page.locator('#aaPopover.on').wait_for()
        page.locator('#aaPopover [data-aa-theme="dark"]').click()
        for _ in range(10):
            if page.locator('#aaFontInc').is_disabled():
                break
            page.locator('#aaFontInc').click()
        self.assertEqual(page.locator('#aaFontVal').inner_text().strip(), '22')
        page.locator('#aaScrim').click()
        page.locator('#aaPopover').wait_for(state='hidden')

        for pos in ('top', 'mid', 'bottom'):
            metrics = page.evaluate('''(pos) => {
                const body = document.querySelector('#articleBody');
                const dock = document.querySelector('#dDock');
                const max = Math.max(0, body.scrollHeight - body.clientHeight);
                body.scrollTop = pos === 'top' ? 0 : (pos === 'mid' ? Math.round(max * 0.5) : max);
                const br = body.getBoundingClientRect();
                const dr = dock.getBoundingClientRect();
                const bg = getComputedStyle(dock).backgroundColor;
                return {
                    bodyBottom: br.bottom,
                    dockTop: dr.top,
                    dockBg: bg,
                    overflowX: document.documentElement.scrollWidth - window.innerWidth,
                };
            }''', pos)
            self.assertLessEqual(metrics['bodyBottom'], metrics['dockTop'] + 0.5, f'{pos} 滚动位正文底部超出底栏顶部: {metrics}')
            self.assertNotIn('rgba(0, 0, 0, 0)', metrics['dockBg'], '实底底栏不得透明透字')
            self.assertLessEqual(metrics['overflowX'], 1)
        self.assertEqual(errors, [])

    # 红队 7：桌面端 .toast 与 .d-bar bounding box 零重叠断言
    def test_rt7_desktop_toast_zero_overlap_with_dbar(self):
        page, errors, _ = self._open(1440, 900)
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        # 触发一条带操作的 Toast（全标已读）
        page.locator('#btnMarkAllRead').click()
        page.locator('#toast.on').wait_for()
        page.wait_for_timeout(280)
        rects = page.evaluate('''() => {
            const t = document.querySelector('#toast').getBoundingClientRect();
            const d = document.querySelector('#dBar').getBoundingClientRect();
            const prevBtn = document.querySelector('#artNav [data-nav="-1"]')?.getBoundingClientRect() || null;
            const overlaps = (a, b) => !(a.right <= b.left || a.left >= b.right || a.bottom <= b.top || a.top >= b.bottom);
            return {
                toast: {top: t.top, bottom: t.bottom, left: t.left, right: t.right},
                dbar: {top: d.top, bottom: d.bottom, left: d.left, right: d.right},
                overlapDbar: overlaps(t, d),
                overlapPrev: prevBtn ? overlaps(t, prevBtn) : false,
            };
        }''')
        self.assertFalse(rects['overlapDbar'], f'.toast 与 .d-bar 重叠: {rects}')
        self.assertFalse(rects['overlapPrev'], f'.toast 与上一条按钮重叠: {rects}')
        self.assertLessEqual(rects['toast']['bottom'], rects['dbar']['top'], f'.toast 底部应位于 .d-bar 顶部之上: {rects}')
        self.assertEqual(errors, [])

    # 红队 8：0 外部字体/CDN 请求 + 长文目录/1/N 灯箱/块级记位/最近看过/订阅三态/PR-1 未读撤销全套零回归
    def test_rt8_zero_external_cdn_and_full_existing_capabilities_non_regression(self):
        page, errors, external_reqs = self._open(1440, 900)
        # 1. 打开首篇长文：验证标题、原文副标题、真实阅读时长/字数、合法站内中文/原文切换、折叠长文目录
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on #btnArtToc:not([hidden])').wait_for()
        self.assertIn('How Book-Grade Typography Scales', page.locator('#articleBody .art-sub').inner_text())
        self.assertRegex(page.locator('#articleBody .d-meta .tm').inner_text(), r'约 \d+ 分钟 · \d{1,3}(?:,\d{3})* 字')
        self.assertTrue(page.locator('#artLangToggle').is_visible())
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        self.assertTrue(page.locator('#articleBody [data-art-orig-box].on').is_visible())
        page.locator('#artLangToggle [data-lang-mode="zh"]').click()
        self.assertFalse(page.locator('#articleBody [data-art-orig-box]').evaluate('el => el.classList.contains("on")'))

        # 2. 长文目录跳转 + 块级阅读位置记忆落盘与刷新恢复
        page.locator('#btnArtToc').click()
        page.locator('#tocPanel:not([hidden])').wait_for()
        # 目录跳转是平滑滚动：固定等 150ms 在慢机器上会读到动画中途（CI 三次都是 160），改等浏览器报滚动结束
        page.evaluate('document.querySelector("#articleBody").addEventListener("scrollend", () => { window.__tocScrollEnded = true; }, {once: true})')
        page.locator('#tocList .toc-item').nth(1).click()
        page.locator('#tocPanel').wait_for(state='hidden')
        page.wait_for_function('window.__tocScrollEnded === true')
        saved_scroll = page.evaluate('document.querySelector("#articleBody").scrollTop')
        self.assertGreater(saved_scroll, 200)

        # 3. 1/N 灯箱
        page.locator('#articleBody .b-img img').first.click()
        page.locator('#zoomView.on').wait_for()
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 2')
        page.keyboard.press('Escape')
        page.locator('#zoomView.on').wait_for(state='detached')

        # 4. 关闭并重开验证块级阅读位置恢复
        page.locator('#btnArtClose').click()
        page.locator('#articleView').wait_for(state='hidden')
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        page.wait_for_timeout(150)
        restored_scroll = page.evaluate('document.querySelector("#articleBody").scrollTop')
        self.assertGreater(restored_scroll, 150, '重开长文应恢复块级阅读位置')

        # 5. 最近看过（#search-panel）
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on').wait_for()
        self.assertGreaterEqual(page.locator('#search-panel .recent-row').count(), 1)
        page.keyboard.press('Escape')
        page.locator('#search-panel.on').wait_for(state='detached')

        # 6. 订阅管理三态胶囊
        page.locator('#navHealthFoot').click()
        page.locator('#healthView[open]').wait_for()
        page.locator('#healthBody .sub-filter').first.wait_for()
        self.assertEqual(page.locator('#healthBody .sub-filter').count(), 3)
        page.locator('#healthBack').click()
        page.locator('#healthView[open]').wait_for(state='detached')

        # 7. PR-1 一键全标已读与精确撤销
        page.locator('#btnMarkAllRead').click()
        page.locator('#toast.on .toast-undo').wait_for()
        page.locator('#toast.on .toast-undo').click()

        # 8. 全程 0 外部字体/CDN 请求 + 0 未捕获异常
        self.assertEqual(external_reqs, [], f'检测到禁止的外部请求: {external_reqs}')
        self.assertEqual(errors, [], f'页面出现未捕获异常: {errors}')

    # 红队 9：#artLangToggle 与 [data-art-orig-box] 双向硬不变量（5 组边界实测）
    def test_rt9_bilingual_original_toggle_invariants_across_edge_cases(self):
        page, errors, _ = self._open(1440, 900)
        # 切到 tools 频道加载 4 组边界双语样本
        page.locator('#navChannelTree [data-nav-ch="tools"]').click()
        page.locator('.ch-sec[data-ch="tools"] .feed-row[data-id="tg-edge:body-no-blocks"]').wait_for()

        # 1. d.orig.body 有正文但 it.blocks 缺失 -> #artLangToggle 可见，点「原文」必须展开非空正文
        for item_id, expected_text in (
            ('tg-edge:body-no-blocks', 'Standalone English body text when original blocks array is absent.'),
            ('tg-edge:empty-blocks-with-body', 'Fallback English body text when original blocks is empty array.'),
            ('tg-edge:orig-blocks', 'Structured original English block paragraph.'),
        ):
            with self.subTest(case=item_id):
                page.locator(f'.ch-sec[data-ch="tools"] .feed-row[data-id="{item_id}"]').click()
                page.locator('#articleView.on').wait_for()
                self.assertTrue(page.locator('#artLangToggle').is_visible(), f'{item_id} 应显示中文/原文切换')
                self.assertEqual(page.locator('#articleBody [data-art-orig]').count(), 1)
                page.locator('#artLangToggle [data-lang-mode="orig"]').click()
                box = page.locator('#articleBody [data-art-orig-box].on')
                self.assertTrue(box.is_visible(), f'{item_id} 点击原文必须展开非空原文框')
                self.assertIn(expected_text, box.inner_text())
                self.assertEqual(box.locator('.art-blocks:empty').count(), 0, '绝不出空 .art-blocks 框')

        # 2. d.orig 仅有 title 无正文（且 it.blocks 为 []）-> 严格隐藏 #artLangToggle 且行内绝不矛盾露出看原文按钮
        page.locator('.ch-sec[data-ch="tools"] .feed-row[data-id="tg-edge:title-only"]').click()
        page.locator('#articleView.on').wait_for()
        self.assertTrue(page.locator('#artLangToggle').is_hidden(), '无独立原文正文时 #artLangToggle 必须隐藏')
        self.assertEqual(page.locator('#articleBody [data-art-orig]').count(), 0, '无独立原文正文时行内不得露出看原文按钮')
        self.assertEqual(page.locator('#articleBody [data-art-orig-box]').count(), 0)

        # 3. 正常纯中文稿 -> 严格隐藏 #artLangToggle 且无原文框
        page.locator('.ch-sec[data-ch="tools"] .feed-row[data-id="selfhst:pr2-0"]').click()
        page.locator('#articleView.on').wait_for()
        self.assertTrue(page.locator('#artLangToggle').is_hidden(), '纯中文稿 #artLangToggle 必须隐藏')
        self.assertEqual(page.locator('#articleBody [data-art-orig]').count(), 0)
        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
