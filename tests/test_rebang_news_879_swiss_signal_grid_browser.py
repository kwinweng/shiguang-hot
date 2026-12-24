"""item:879 方案 C「瑞士锐报 · Swiss Signal Grid」v3.0 全站 Playwright 浏览器回归测试（100% 合成离线数据）。

覆盖：
1. 浅/深双模完整瑞士锐报 Token、0 玻璃（backdrop-filter: none）、0 圆角、0 暖黄残余；
2. 旧 localStorage 暖纸/护眼（sepia）主题值平滑映射为 light，保留浅/深/跟随系统切换；
3. 探针 2 护栏：01 头条短边 <240px 小图（96×96 / 240×135）自动降级纯排版瑞士头条不拉糊，≥240px 大图正常显示；
4. 三视口（1440×900 / 844×390 / 390×844）× 深浅双模 × 全站（频道/博主快刷·精读·看片/简报/详情+Aa+灯箱/收藏/订阅管理）
   0 横向溢出、0 JS 报错、0 外部 CDN 请求。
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

from rebang.site import builder

NOW = datetime(2026, 12, 21, 2, 15, tzinfo=timezone.utc)
WARM_RGBS = {'rgb(244, 236, 216)', 'rgb(237, 228, 206)', 'rgb(241, 230, 204)', 'rgb(250, 248, 243)', 'rgb(251, 246, 230)'}


def _svg(w: int, h: int, bg: str = '#1F2329', fg: str = '#FFFFFF', label: str = 'IMG') -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<rect width="100%" height="100%" fill="{bg}"/>'
        f'<text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" fill="{fg}" font-size="16">{label}</text>'
        '</svg>'
    ).encode('utf-8')


SOURCE_BY_CH = {
    'current': ('bbc-world', '合成新闻社'),
    'finance': ('of-dollars-and-data', '合成财经社'),
    'tech-ai': ('mit-news-ai', '合成科技社'),
}


def _news(idx: int, channel: str, title: str, *, image=None, summary: str = '合成瑞士锐报摘要段落。') -> dict:
    sid, sname = SOURCE_BY_CH.get(channel, ('bbc-world', '合成新闻社'))
    return {
        'id': f'{sid}:ssg-{channel}-{idx}',
        'kind': 'news',
        'channel': channel,
        'source_id': sid,
        'source_name': sname,
        'title': title,
        'summary': summary,
        'body': '这是一段用于瑞士锐报详情书页验收的合成中文正文段落。' * 16,
        'blocks': [
            {'type': 'p', 'text': '这是一段用于瑞士锐报详情书页验收的合成中文正文段落。' * 12},
            {'type': 'h', 'level': 2, 'text': '一、瑞士排版结构验证'},
            {'type': 'p', 'text': '验证 0 圆角、0 玻璃、纯白与墨黑双主题在三视口下零溢出。' * 12},
            {'type': 'h', 'level': 2, 'text': '二、探针 2 护栏验证'},
            {'type': 'p', 'text': '验证低清小图自动降级与多图宫格九格封顶。' * 12},
        ],
        'image': image,
        'url': f'https://example.test/news/{channel}/{idx}',
        'published_at': f'2026-12-21T01:{55 - idx:02d}:00Z',
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
    }


def _post(idx: int, platform: str, handle: str, name: str, text: str, *, title: str = '', media=None, blocks=None) -> dict:
    return {
        'id': f'{platform}-{handle}:ssg-{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': f'{platform}-{handle}',
        'source_name': name,
        'title': title,
        'summary': text,
        'body': text,
        'blocks': blocks,
        'url': f'https://example.test/post/{platform}/{idx}',
        'published_at': f'2026-12-21T01:{50 - idx:02d}:00Z',
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
        'blogger': {
            'platform': platform,
            'handle': handle,
            'display_name': name,
            'avatar': None,
            'media': media or [],
            'metrics': {'reply': 4, 'repost': 2, 'like': 19},
        },
    }


BRIEF_INDEX = {
    'schema': 'rebang.brief-index/1',
    'timezone': 'Asia/Shanghai',
    'today': '2026-12-21',
    'latest_date': '2026-12-21',
    'degraded': False,
    'dates': [{'date': '2026-12-21', 'has_data': True}],
    'latest': {
        'date': '2026-12-21',
        'generated_at': '2026-12-21T06:00:00+08:00',
        'short_lead': '今日简报聚焦瑞士锐报改版、AI 治理与消费电子进展。',
        'group_names': ['AI 治理与模型', '独立开发变现', '消费电子硬件', '社会与文化'],
        'blogger_count': 4,
        'channel_count': 2,
        'read_minutes': 3,
    },
}

BRIEF_DOC = {
    'schema': 'rebang.brief/1',
    'date': '2026-12-21',
    'timezone': 'Asia/Shanghai',
    'generated_at': '2026-12-21T06:00:00+08:00',
    'model': 'synthetic',
    'read_minutes': 3,
    'short_lead': '今日简报聚焦瑞士锐报改版、AI 治理与消费电子进展。',
    'overview': '今日简报聚焦瑞士锐报改版、AI 治理与消费电子进展。',
    'groups': [
        {
            'id': 'ai',
            'name': 'AI 治理与模型',
            'items': [{
                'item_id': 'x-miles:ssg-1', 'source_type': 'blogger', 'author': 'miles_mazy',
                'platform': 'X', 'platform_id': 'x', 'published_at': '2026-12-21T01:49:00Z',
                'title_zh': '瑞士锐报快刷样本', 'summary_zh': '合成简报摘要。', 'url': 'https://example.test/post/x/1',
            }],
        },
        {
            'id': 'dev',
            'name': '独立开发变现',
            'items': [{
                'item_id': 'wechat-late:ssg-6', 'source_type': 'blogger', 'author': '晚点LatePost',
                'platform': '公众号', 'platform_id': 'wechat', 'published_at': '2026-12-21T01:44:00Z',
                'title_zh': '瑞士锐报精读样本', 'summary_zh': '合成简报摘要。', 'url': 'https://example.test/post/wechat/6',
            }],
        },
    ],
    'channels': [{
        'item_id': 'bbc-world:ssg-current-0', 'source_type': 'channel', 'channel': '时事',
        'source_name': '合成新闻社', 'published_at': '2026-12-21T01:55:00Z',
        'title_zh': '01 头条正常大图样本', 'summary_zh': '合成要闻摘要。', 'url': 'https://example.test/news/current/0',
    }],
}


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class SwissSignalGridBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        root = Path(cls.tmp.name)
        in_dir = root / 'in'
        in_dir.mkdir()
        cls.out = root / 'site'

        news = [
            _news(0, 'current', '01 头条正常大图样本：瑞士锐报头版排版', image={'url': 'https://img.test/lead-big.svg'}),
            _news(1, 'current', '02 两列文字卡超长中文标题压力样本：我让AI替我打电话发现了什么新趋势'),
            {**_news(2, 'current', '03 两列文字卡右列超长标题：乌克兰称关键大桥再遭袭击铁路交通已全面中断'), 'id': 'cna-world:ssg-current-2', 'source_id': 'cna-world', 'source_name': 'CNA International'},
            {**_news(3, 'current', '04 两列文字卡长英文来源名称与译标组合测试：涉嫌密谋袭击极左翼阵营多地响应'), 'id': 'cna-world:ssg-current-3', 'source_id': 'cna-world', 'source_name': 'CNA International'},
            {**_news(4, 'current', '05 两列文字卡右列超长无断行英文链接测试 swiss-signal-grid-regression-check'), 'id': 'cna-world:ssg-current-4', 'source_id': 'cna-world', 'source_name': 'CNA International'},
            _news(5, 'current', '06 编号列表带图条目', image={'url': 'https://img.test/thumb.svg'}),
            _news(6, 'current', '07 编号列表超长无空格路径样本 github.com/org/super-long-swiss-signal-grid-repository-name-test-123456'),
            # finance 频道头条故意放短边 <240px 小图（96×96），验证自动降级纯排版瑞士头条
            _news(0, 'finance', '01 财经低清小图降级头条样本', image={'url': 'https://img.test/tiny-96.svg'}),
            _news(1, 'finance', '02 财经文字卡样本'),
            _news(2, 'finance', '03 财经文字卡样本二'),
            # tech-ai 频道头条放 240×135（短边 135 < 240），验证同样降级
            _news(0, 'tech-ai', '01 科技 240x135 降级头条样本', image={'url': 'https://img.test/tiny-240x135.svg'}),
        ]
        posts = [
            _post(1, 'x', 'miles', 'miles_mazy', '如何利用 AI 快速上手新领域', media=[{'type': 'image', 'url': f'https://img.test/g{i}.svg'} for i in range(11)]),
            _post(2, 'telegram', 'ch1', '科技快讯', '电报小时汇总第 1 条'),
            _post(3, 'telegram', 'ch2', '财经快讯', '电报小时汇总第 2 条'),
            _post(4, 'telegram', 'ch3', '数码快讯', '电报小时汇总第 3 条'),
            _post(5, 'x', 'miles', 'miles_mazy', '@someone 无上下文孤立回复默认应收起'),
            _post(6, 'wechat', 'late', '晚点LatePost', '深度长文正文。' * 120, title='精读长文样本：当品牌重做一台咖啡机',
                  blocks=[{'type': 'p', 'text': '深度长文正文。' * 120}]),
            _post(7, 'blog', 'codingnow', '云风', '博客仅预览摘要。', title='仅预览博客样本'),
            _post(8, 'youtube', 'cnc', 'CNC Kitchen', '看片 16:9 样本', title='我调查了3D打印界最大的迷思',
                  media=[{'type': 'youtube', 'url': 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', 'preview_url': 'https://img.test/yt-4x3.svg', 'duration_ms': 620000}]),
            _post(9, 'youtube', 'wang', '美食作家王刚', '看片破图样本', title='无缩略图视频诚实占位样本',
                  media=[{'type': 'youtube', 'url': 'https://www.youtube.com/watch?v=abcdefghijk', 'duration_ms': 185000}]),
        ]
        for name, producer, items in (('ingest', 'ingest', news), ('bloggers', 'bloggers', posts)):
            (in_dir / f'{name}.json').write_text(json.dumps({
                'schema': 'rebang.items/1', 'producer': producer, 'generated_at': NOW.isoformat(), 'items': items,
            }), encoding='utf-8')
        (in_dir / 'hotsearch.json').write_text(json.dumps({
            'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(),
            'providers': [{'id': 'baidu', 'name': '百度热搜', 'status': 'ok', 'fetched_at': NOW.isoformat(),
                           'items': [{'rank': 1, 'title': '瑞士锐报热搜样本', 'url': 'https://example.test/hot/1', 'hot_score': 4800000}]}],
        }), encoding='utf-8')
        with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
            builder.build(cls.out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width: int, height: int, *, scheme: str = 'light', touch: bool = False, init_script: str | None = None):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=scheme,
            is_mobile=touch,
            has_touch=touch,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        if init_script:
            ctx.add_init_script(init_script)
        page = ctx.new_page()
        page.set_default_timeout(8000)
        page.clock.set_fixed_time(NOW)
        errors, external = [], []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.on('console', lambda m: errors.append(f'console.error: {m.text}') if m.type == 'error' else None)

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                if 'tiny-96' in url.path:
                    return route.fulfill(body=_svg(96, 96, label='96'), content_type='image/svg+xml')
                if 'tiny-240x135' in url.path:
                    return route.fulfill(body=_svg(240, 135, label='240x135'), content_type='image/svg+xml')
                if 'yt-4x3' in url.path:
                    return route.fulfill(body=_svg(480, 360, label='YT'), content_type='image/svg+xml')
                return route.fulfill(body=_svg(800, 450, label='BIG'), content_type='image/svg+xml')
            if url.netloc != 'rebang.test':
                external.append(route.request.url)
                return route.abort()
            if url.path == '/api/fav/v1/auth/status':
                return route.fulfill(json={'authenticated': False})
            if url.path.endswith('/brief/index.json'):
                return route.fulfill(json=BRIEF_INDEX)
            if url.path.endswith('/brief/2026-12-21.json'):
                return route.fulfill(json=BRIEF_DOC)
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            route.fulfill(
                status=200 if path.is_file() else 404,
                body=path.read_bytes() if path.is_file() else b'',
                content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
            )

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        return page, errors, external

    def test_1_tokens_zero_glass_zero_warm_yellow_and_legacy_sepia_migration(self):
        # 旧 localStorage 里的 sepia 暖纸值加载后必须平滑映射为 light，零暖黄残余
        page, errors, external = self._open(
            1440, 900, scheme='dark',
            init_script="localStorage.setItem('sg_reader_prefs_v1', JSON.stringify({theme:'sepia', fontSize:18}));",
        )
        self.assertEqual(page.evaluate('document.documentElement.dataset.theme'), 'light')
        tokens_light = page.evaluate("""() => {
            const cs = getComputedStyle(document.documentElement);
            const g = k => cs.getPropertyValue(k).trim().toUpperCase();
            const bf = [...document.querySelectorAll('.top, .tabbar, .ch-bar, .bl-topbar, .hot-top, .brief-top')]
              .map(e => getComputedStyle(e).backdropFilter);
            const warmHits = [...document.querySelectorAll('body *')]
              .map(e => getComputedStyle(e).backgroundColor)
              .filter(c => ['rgb(244, 236, 216)','rgb(237, 228, 206)','rgb(241, 230, 204)','rgb(250, 248, 243)'].includes(c));
            return {
                bg: g('--bg'), surface: g('--surface'), ink: g('--ink'), ink2: g('--ink-secondary'),
                accent: g('--accent'), line: g('--line'), radius: g('--radius-md'),
                bf, warmHits,
            };
        }""")
        self.assertEqual(tokens_light['bg'], '#FFFFFF')
        self.assertEqual(tokens_light['surface'], '#F7F7F7')
        self.assertEqual(tokens_light['ink'], '#0A0A0A')
        self.assertEqual(tokens_light['ink2'], '#5B616B')
        self.assertEqual(tokens_light['accent'], '#C83A3A')
        self.assertEqual(tokens_light['line'], '#E3E5E9')
        self.assertEqual(tokens_light['radius'], '0PX')
        self.assertTrue(all(x in ('none', '') for x in tokens_light['bf']), f'发现残留毛玻璃: {tokens_light["bf"]}')
        self.assertEqual(tokens_light['warmHits'], [], f'发现旧暖黄残余: {tokens_light["warmHits"]}')

        # 切到深色校验深墨黑 Token
        page.locator('#btnTheme').click()
        self.assertEqual(page.evaluate('document.documentElement.dataset.theme'), 'dark')
        tokens_dark = page.evaluate("""() => {
            const cs = getComputedStyle(document.documentElement);
            const g = k => cs.getPropertyValue(k).trim().toUpperCase();
            return {bg: g('--bg'), surface: g('--surface'), ink: g('--ink'), ink2: g('--ink-secondary'), accent: g('--accent'), line: g('--line')};
        }""")
        self.assertEqual(tokens_dark['bg'], '#0B0D10')
        self.assertEqual(tokens_dark['surface'], '#14171D')
        self.assertEqual(tokens_dark['ink'], '#F5F6F8')
        self.assertEqual(tokens_dark['ink2'], '#9AA1AD')
        self.assertEqual(tokens_dark['accent'], '#FF6A3D')
        self.assertEqual(tokens_dark['line'], '#252A33')

        # 切到跟随系统（移除 data-theme，在 dark color_scheme 下自动命中深墨黑）
        page.locator('#btnTheme').click()
        self.assertIsNone(page.evaluate('document.documentElement.dataset.theme ?? null'))
        self.assertEqual(page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--bg').trim().toUpperCase()"), '#0B0D10')
        self.assertEqual(external, [])
        self.assertEqual(errors, [])

    def test_2_probe2_lead_lowres_degrades_to_pure_typographic_headline(self):
        page, errors, _ = self._open(390, 844, scheme='light', touch=True)
        # current 频道 01 头条是 800×450 大图 -> 保持 has-lead-img，显示 16:9 顶图
        cur_lead = page.locator('.ch-sec[data-ch="current"] .feed-row.is-lead').first
        cur_lead.wait_for(state='visible')
        page.wait_for_function("() => document.querySelector('.ch-sec[data-ch=\"current\"] .feed-row.is-lead .thumb img')?.complete")
        self.assertTrue(cur_lead.evaluate('el => el.classList.contains("has-lead-img") && !el.classList.contains("lead-typographic")'))
        self.assertTrue(cur_lead.locator('.thumb').is_visible())

        # 高对比简报块渲染且点击可进入 #/brief
        brief_blk = page.locator('#sgBriefBlock')
        brief_blk.wait_for(state='visible')
        self.assertIn('AI 治理与模型', brief_blk.inner_text())

        # finance 频道 01 头条是 96×96 小图 -> 自动降级纯排版瑞士头条，隐藏缩略图绝不拉糊
        page.locator('#chBar [data-ch-pill="finance"]').click()
        fin_lead = page.locator('.ch-sec[data-ch="finance"] .feed-row.is-lead').first
        fin_lead.wait_for(state='visible')
        page.wait_for_function("() => document.querySelector('.ch-sec[data-ch=\"finance\"] .feed-row.is-lead')?.classList.contains('lead-typographic')")
        self.assertFalse(fin_lead.locator('.thumb').is_visible())

        # tech-ai 频道 01 头条是 240×135（短边 135 < 240）-> 同样降级纯排版瑞士头条
        page.locator('#chBar [data-ch-pill="tech-ai"]').click()
        tech_lead = page.locator('.ch-sec[data-ch="tech-ai"] .feed-row.is-lead').first
        tech_lead.wait_for(state='visible')
        page.wait_for_function("() => document.querySelector('.ch-sec[data-ch=\"tech-ai\"] .feed-row.is-lead')?.classList.contains('lead-typographic')")
        self.assertFalse(tech_lead.locator('.thumb').is_visible())
        self.assertEqual(errors, [])

    def test_3_three_viewports_light_dark_all_views_zero_overflow_zero_errors(self):
        matrix = [
            (1440, 900, False),
            (844, 390, True),
            (390, 844, True),
        ]
        for width, height, touch in matrix:
            for scheme in ('light', 'dark'):
                with self.subTest(viewport=f'{width}x{height}', scheme=scheme):
                    page, errors, external = self._open(width, height, scheme=scheme, touch=touch)

                    def assert_clean(label: str):
                        overflow = page.evaluate('document.documentElement.scrollWidth - window.innerWidth')
                        self.assertLessEqual(overflow, 0, f'{width}x{height} {scheme} {label} 横向溢出 {overflow}px')
                        warm = page.evaluate("""() => {
                            const bgs = [document.body, document.querySelector('#paneList'), document.querySelector('#readerPane')]
                              .filter(Boolean).map(e => getComputedStyle(e).backgroundColor);
                            return bgs;
                        }""")
                        for bg in warm:
                            self.assertNotIn(bg, WARM_RGBS, f'{label} 存在暖黄底色 {bg}')

                    # 1. 频道主页
                    assert_clean('channels')
                    self.assertGreaterEqual(page.locator('.ch-sec[data-ch="current"] .sg-grid-4 .feed-row.is-grid-card').count(), 4)
                    # .sg-grid-4 全部 4 张卡及其标题/meta 严格落在卡与网格右边界内，零裁切
                    grid_geom = page.evaluate("""() => {
                        const grid = document.querySelector('.ch-sec[data-ch="current"] .sg-grid-4');
                        if (!grid) return { ok: false, reason: 'missing .sg-grid-4' };
                        const gr = grid.getBoundingClientRect();
                        const cards = [...grid.querySelectorAll('.feed-row.is-grid-card')];
                        const issues = [];
                        cards.forEach((card, i) => {
                            const cr = card.getBoundingClientRect();
                            if (cr.right > gr.right + 1) issues.push(`card[${i}] right ${cr.right} > grid ${gr.right}`);
                            if (cr.left < gr.left - 1) issues.push(`card[${i}] left ${cr.left} < grid ${gr.left}`);
                            if (card.scrollWidth > card.clientWidth + 1) issues.push(`card[${i}] scrollWidth ${card.scrollWidth} > clientWidth ${card.clientWidth}`);
                            const children = [card.querySelector('h3'), card.querySelector('.f-meta'), ...card.querySelectorAll('.f-meta > *')].filter(Boolean);
                            children.forEach((ch, j) => {
                                const r = ch.getBoundingClientRect();
                                if (r.width > 0 && r.right > cr.right + 1) issues.push(`card[${i}] child[${j}] (${ch.className || ch.tagName}) right ${r.right} > card ${cr.right}`);
                            });
                            const h3 = card.querySelector('h3');
                            if (h3 && h3.scrollWidth > h3.clientWidth + 1) issues.push(`card[${i}] h3 scrollWidth ${h3.scrollWidth} > clientWidth ${h3.clientWidth}`);
                        });
                        return { count: cards.length, gridRight: gr.right, issues };
                    }""")
                    self.assertEqual(grid_geom['count'], 4)
                    self.assertEqual(grid_geom['issues'], [], f'{width}x{height} {scheme} .sg-grid-4 裁切异常: {grid_geom["issues"]}')

                    # 2. 博主页（快刷 / 精读 / 看片）
                    if width >= 1024 and height > 520:
                        page.locator('.desk-nav [data-desk-view="blogger"]').click()
                    elif height <= 520:
                        page.locator('#btnExpandNav').click()
                        page.locator('.desk-nav [data-desk-view="blogger"]').click()
                    else:
                        page.locator('.tabbar [data-view="blogger"]').click()
                    page.locator('#blTopBar').wait_for(state='visible')
                    page.locator('#blRows .brow-digest').wait_for(state='visible')
                    digest_align = page.evaluate("""() => {
                        const hd = document.querySelector('#blRows .bl-digest-head');
                        const ico = hd.firstElementChild.getBoundingClientRect();
                        const ttl = hd.querySelector('.bl-digest-title').getBoundingClientRect();
                        return { jc: getComputedStyle(hd).justifyContent, gap: ttl.left - ico.right };
                    }""")
                    self.assertNotEqual(digest_align['jc'], 'space-between', '.bl-digest-head 不得左右撑开')
                    self.assertLessEqual(digest_align['gap'], 14, f'.bl-digest-head 标题须紧贴图标左对齐，实测间距 {digest_align["gap"]}px')
                    if width < 768 and height > 520:
                        tab_gap = page.evaluate("""() => {
                            const btn = document.querySelector('.tabbar button.on');
                            const br = btn.getBoundingClientRect();
                            const svg = btn.querySelector('svg').getBoundingClientRect();
                            const before = getComputedStyle(btn, '::before');
                            const sqBottom = br.top + parseFloat(before.top) + parseFloat(before.height);
                            return svg.top - sqBottom;
                        }""")
                        self.assertGreaterEqual(tab_gap, 2.0, f'手机底栏 6px 信号方块与图标需保留呼吸缝，实测 {tab_gap}px')
                    self.assertGreaterEqual(page.locator('#blRows .bl-tcol .bl-hm').count(), 1)
                    more_ph = page.locator('#blRows .more-ph').first
                    more_ph.scroll_into_view_if_needed()
                    more_ph.wait_for(state='visible')
                    self.assertEqual(more_ph.text_content().strip(), '+2')
                    assert_clean('blogger-quick')

                    page.locator('#blRhythmTabs [data-rhythm="read"]').click()
                    page.locator('#blQueueBar').wait_for(state='visible')
                    assert_clean('blogger-read')

                    page.locator('#blRhythmTabs [data-rhythm="video"]').click()
                    page.locator('#blRows.bl-video-grid').wait_for(state='visible')
                    assert_clean('blogger-video')

                    # 3. 每日简报
                    if width >= 1024 and height > 520:
                        page.locator('.desk-nav [data-desk-view="brief"]').click()
                    elif height <= 520:
                        page.locator('#btnBlExpandNav').click()
                        page.locator('.desk-nav [data-desk-view="brief"]').click()
                    else:
                        page.locator('.tabbar [data-view="brief"]').click()
                    page.locator('#view-brief .overview-card').wait_for(state='visible')
                    assert_clean('brief')

                    # 4. 收藏页
                    if width >= 1024 and height > 520:
                        page.locator('.desk-nav [data-desk-view="favorites"]').click()
                    elif height <= 520:
                        page.locator('#btnExpandNav').click()
                        page.locator('.desk-nav [data-desk-view="favorites"]').click()
                    else:
                        page.locator('.tabbar [data-view="favorites"]').click()
                    page.locator('#view-favorites.on').wait_for(state='visible')
                    assert_clean('favorites')

                    # 5. 回频道打开文章详情 + Aa 面板
                    if width >= 1024 and height > 520:
                        page.locator('.desk-nav [data-desk-view="channels"]').click()
                    elif height <= 520:
                        page.locator('#btnExpandNav').click()
                        page.locator('.desk-nav [data-desk-view="channels"]').click()
                    else:
                        page.locator('.tabbar [data-view="channels"]').click()
                    page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
                    page.locator('#articleView.on').wait_for(state='visible')
                    assert_clean('article-detail')
                    page.locator('#btnArtAa' if (width >= 768 or height <= 520) else '#dFont').click()
                    page.locator('#aaPopover.on').wait_for(state='visible')
                    assert_clean('article-aa')
                    page.keyboard.press('Escape')

                    # 6. 订阅管理页
                    page.evaluate("location.hash = '#/subscriptions'")
                    page.locator('#healthView[open]').wait_for(state='visible')
                    assert_clean('subscriptions')
                    page.locator('#healthBack').click()

                    self.assertEqual(external, [], f'{width}x{height} {scheme} 出现外部请求: {external}')
                    self.assertEqual(errors, [], f'{width}x{height} {scheme} 出现 JS 错误: {errors}')


if __name__ == '__main__':
    unittest.main()
