"""item:1005 Wave-2B PR-2（长文带段号导读纯前端）Playwright Chromium 端到端回归测试。

100% 合成离线数据，零联网，严禁碰 tg.db / .env / 生产目录 / 任何 ENABLED 文件。
覆盖全部核心验收项（桌面 1440×900 亮/暗 + 手机 390×844 暗）：
1. 冷启动首屏、频道/博主/简报切换及打开非白名单文章时，对 data/longform-points.json 请求严格 === 0；
2. 命中文章展示「长文导读」与「AI 概括 · 以原文为准」+ 默认引文 + 折叠/展开 + 0 圆角 + ≥44px 热区 + 卡片位于 [data-blocks] 外部上方；
3. N7 严格纯文本防 XSS：未闭合 HTML 标签（<img src=x onerror=...）按字面纯文本展示，零 DOM 注入与脚本执行；
4. A11 先看原文（隐藏导读卡）→ 切回中文（恢复导读卡）→ 点导读精准跳至中文目标段并信号高亮，绝不命中前置隐藏英文原文；
5. A12 已读到一半重开 + 延迟插入卡片：按高度差精确补偿 scrollTop，当前阅读行不跳动；
6. A12 快切下一篇（命中 → 非白名单 / 命中 A → 命中 C）：异步延迟返回绝不串卡；
7. A13 引文不匹配剩余 <2 条静默隐藏，以及 404 / 坏 JSON 静默降级、正文 100% 可读；
8. 0 console.error / pageerror、0px 横向溢出、零回归底栏与既有模块。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import mimetypes
from pathlib import Path
import tempfile
import unittest
from importlib import import_module
from unittest import mock
from urllib.parse import unquote, urlsplit

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import article_blocks_binding
from rebang.longform_points.generate import ARCHIVE_RECORD_SCHEMA, archive_items_dir
from rebang.longform_points.select import load_public_site_items
from rebang.longform_points.verify import compute_content_hash
from rebang.site import builder

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

CST = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 26, 15, 0, tzinfo=CST)
READ_POS_KEY = 'rebang_read_pos_v1'


def _zh_para(prefix: str, repeat: int = 5) -> str:
    return (
        f'{prefix}：这是用于验证 Wave-2B 长文带段号导读卡片、段号精准回跳、看原文切换兼容、'
        '以及已读到一半异步延迟插入防跳动补偿的合成中文长文段落内容。'
    ) * repeat


def _en_para(prefix: str, repeat: int = 3) -> str:
    return (
        f'{prefix}: This synthetic English paragraph verifies bilingual original toggle and ensures '
        'longform point jumps target only the main Chinese reading blocks rather than hidden English slots. '
    ) * repeat


def _build_bilingual_longform_blocks(tag: str):
    src_blocks = [
        {'type': 'p', 'text': _en_para(f'{tag} Intro')},
        {'type': 'h', 'level': 2, 'text': f'{tag} Section 1: Architecture Baseline'},
        {'type': 'p', 'text': _en_para(f'{tag} Slot2 Architecture')},
        {'type': 'p', 'text': _en_para(f'{tag} Slot3 Throughput')},
        {'type': 'p', 'text': _en_para(f'{tag} Slot4 Caching')},
        {'type': 'h', 'level': 2, 'text': f'{tag} Section 2: Grounding and Isolation'},
        {'type': 'p', 'text': _en_para(f'{tag} Slot6 Grounding')},
        {'type': 'p', 'text': _en_para(f'{tag} Slot7 Validation')},
        {'type': 'p', 'text': _en_para(f'{tag} Slot8 ReadingPos')},
        {'type': 'h', 'level': 2, 'text': f'{tag} Section 3: Scroll Precision'},
        {'type': 'p', 'text': _en_para(f'{tag} Slot10 TargetAnchor')},
        {'type': 'p', 'text': _en_para(f'{tag} Slot11 Continuity')},
        {'type': 'p', 'text': _en_para(f'{tag} Slot12 ClosingAnchor')},
    ]
    tr_blocks = [
        {'type': 'p', 'text': _zh_para(f'{tag} 导语段', 5)},
        {'type': 'h', 'level': 2, 'text': f'一、{tag} 架构基线与按需加载'},
        {'type': 'p', 'text': f'{tag} 第二段核心结论：冷启动阶段零额外请求，仅在命中白名单长文时按需加载导读数据。' + _zh_para(f'{tag} 架构细节', 4)},
        {'type': 'p', 'text': _zh_para(f'{tag} 吞吐细节', 5)},
        {'type': 'p', 'text': _zh_para(f'{tag} 缓存细节', 5)},
        {'type': 'h', 'level': 2, 'text': f'二、{tag} 验真与原文隔离'},
        {'type': 'p', 'text': f'{tag} 第六段核心结论：前端在主正文区块内执行引文二次验真，有效条数不足两条即静默隐藏。' + _zh_para(f'{tag} 验真细节', 4)},
        {'type': 'p', 'text': _zh_para(f'{tag} 校验细节', 5)},
        {'type': 'p', 'text': f'{tag} 第八段阅读锚点：用于测试已读到一半重开后延迟插入导读卡补偿滚动位置不跳动。' + _zh_para(f'{tag} 锚点细节', 4)},
        {'type': 'h', 'level': 2, 'text': f'三、{tag} 精准回跳与信号高亮'},
        {'type': 'p', 'text': f'{tag} 第十段精准回跳目标：点击导读条后应平滑滚动至此中文段落并短暂高亮，绝不命中隐藏英文原文。' + _zh_para(f'{tag} 回跳细节', 4)},
        {'type': 'p', 'text': _zh_para(f'{tag} 连续阅读细节', 5)},
        {'type': 'p', 'text': f'{tag} 第十二段尾声总结：全链路保持瑞士锐报零圆角风格与零横向溢出。' + _zh_para(f'{tag} 尾声细节', 4)},
    ]
    return src_blocks, tr_blocks


def _translated_news_item(item_id: str, minutes_ago: int, *, channel: str, source_id: str, source_name: str,
                          title_en: str, title_zh: str, src_blocks: list[dict], tr_blocks: list[dict]) -> dict:
    src_body = blocks_text(src_blocks)
    tr_body = blocks_text(tr_blocks)
    item = {
        'id': item_id,
        'kind': 'news',
        'channel': channel,
        'source_id': source_id,
        'source_name': source_name,
        'title': title_en,
        'summary': f'{title_en} summary for synthetic bilingual longform testing.',
        'body': src_body,
        'blocks': deepcopy(src_blocks),
        'web_body_source': 'article',
        'url': f'https://example.test/{item_id.replace(":", "/")}',
        'published_at': (NOW - timedelta(minutes=minutes_ago)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'image': None,
    }
    tr = {
        'title': title_zh,
        'summary': f'{title_zh}：用于验证长文导读与看原文协同的合成中文摘要。',
        'summary_source': item['summary'],
        'body': tr_body,
        'blocks': deepcopy(tr_blocks),
        'blocks_source': article_blocks_binding(item, tr_blocks),
        'engine': 'synthetic',
        'label': '机器翻译',
    }
    item.update(translated=True, translation=tr)
    return item


def _build_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)

    src_a, tr_a = _build_bilingual_longform_blocks('文章A')
    src_b, tr_b = _build_bilingual_longform_blocks('文章B')
    src_c, tr_c = _build_bilingual_longform_blocks('文章C')

    item_a = _translated_news_item(
        'bbc-world:1005-a', 10,
        channel='current', source_id='bbc-world', source_name='BBC 国际',
        title_en='Article A: Synthetic Bilingual Longform With Points',
        title_zh='文章A：含长文导读与双语原文的深度长文',
        src_blocks=src_a, tr_blocks=tr_a,
    )
    item_b = _translated_news_item(
        'cna-world:1005-b', 20,
        channel='current', source_id='cna-world', source_name='CNA International',
        title_en='Article B: Synthetic Longform Without Points',
        title_zh='文章B：不在导读白名单中的普通长文',
        src_blocks=src_b, tr_blocks=tr_b,
    )
    item_c = _translated_news_item(
        'dw-world:1005-c', 30,
        channel='current', source_id='dw-world', source_name='德国之声中文',
        title_en='Article C: Second Whitelisted Longform For Fast Switch',
        title_zh='文章C：用于验证快切防串卡的第二篇白名单长文',
        src_blocks=src_c, tr_blocks=tr_c,
    )

    blogger_blocks = [
        {'type': 'p', 'text': '博主长文导语：本篇用于验证博主详情页同样在 [data-blocks] 外部上方渲染长文导读卡片。' + _zh_para('博主导语', 3)},
        {'type': 'p', 'text': '博主第二段关键引文：精读流长文也共享统一的纯文本安全渲染与精准段号回跳机制。' + _zh_para('博主二段', 4)},
        {'type': 'p', 'text': '博主第三段关键引文：卡片折叠状态与正文块序号互不干扰。' + _zh_para('博主三段', 4)},
    ]
    post_d = {
        'id': 'blog-simonw:1005-d',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-simonw',
        'source_name': 'Simon Willison',
        'title': '博主D：含导读的合成精读长文',
        'summary': '博主精读长文摘要。',
        'body': blocks_text(blogger_blocks),
        'blocks': deepcopy(blogger_blocks),
        'url': 'https://example.test/blog/1005-d',
        'published_at': (NOW - timedelta(minutes=15)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {'platform': 'blog', 'handle': 'simonw', 'display_name': 'Simon Willison', 'media': []},
    }

    (in_dir / 'ingest.json').write_text(json.dumps({
        'schema': 'rebang.items/1',
        'producer': 'ingest',
        'generated_at': NOW.isoformat(),
        'items': [item_a, item_b, item_c],
    }, ensure_ascii=False), encoding='utf-8')
    (in_dir / 'bloggers.json').write_text(json.dumps({
        'schema': 'rebang.items/1',
        'producer': 'bloggers',
        'generated_at': NOW.isoformat(),
        'items': [post_d],
    }, ensure_ascii=False), encoding='utf-8')

    # 第一遍建站取得公开形态的精确 content_hash，写入合成 sidecar 归档后再正式建站（与生产真实链路一致）
    probe_out = root / 'probe-site'
    archive_mod = import_module('rebang.archive.build')
    with mock.patch.object(archive_mod, 'DEFAULT_ARCHIVE_DIR', root / 'private-archive-probe'):
        builder.build(probe_out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')

    # 从构建后的站点公开数据读取实际 public item，计算精确 content_hash
    pub_by_id = {it['id']: it for it in load_public_site_items(probe_out / 'data')}

    lp_archive = root / 'lp-archive'
    items_dir = archive_items_dir(lp_archive)
    items_dir.mkdir(parents=True, exist_ok=True)

    records = [
        (
            'bbc-world:1005-a',
            [
                {
                    'slot_idx': 2,
                    'point': 'A导读一：冷启动保持零额外请求，仅在命中白名单时按需加载',
                    'quote': '冷启动阶段零额外请求，仅在命中白名单长文时按需加载导读数据',
                },
                {
                    'slot_idx': 6,
                    'point': 'A导读二：前端在主正文内二次验真，有效条数不足两条即隐藏',
                    'quote': '前端在主正文区块内执行引文二次验真，有效条数不足两条即静默隐藏',
                },
                {
                    'slot_idx': 10,
                    'point': 'A导读三：点击后平滑跳至中文第十段并信号高亮，绝不命中隐藏英文',
                    'quote': '点击导读条后应平滑滚动至此中文段落并短暂高亮，绝不命中隐藏英文原文',
                },
            ],
        ),
        (
            'dw-world:1005-c',
            [
                {
                    'slot_idx': 2,
                    'point': 'C导读一：文章C专属首条概括，用于验证快切绝不串卡',
                    'quote': '冷启动阶段零额外请求，仅在命中白名单长文时按需加载导读数据',
                },
                {
                    'slot_idx': 10,
                    'point': 'C导读二：文章C专属第二条概括，指向中文第十段',
                    'quote': '点击导读条后应平滑滚动至此中文段落并短暂高亮，绝不命中隐藏英文原文',
                },
            ],
        ),
        (
            'blog-simonw:1005-d',
            [
                {
                    'slot_idx': 1,
                    'point': '博主导读一：精读长文共享纯文本安全渲染与精准回跳',
                    'quote': '精读流长文也共享统一的纯文本安全渲染与精准段号回跳机制',
                },
                {
                    'slot_idx': 2,
                    'point': '博主导读二：导读卡折叠状态不改变正文块序号',
                    'quote': '卡片折叠状态与正文块序号互不干扰',
                },
            ],
        ),
    ]

    for idx, (iid, pts) in enumerate(records, start=1):
        rec = {
            'schema': ARCHIVE_RECORD_SCHEMA,
            'item_id': iid,
            'date': NOW.date().isoformat(),
            'generated_at': NOW.isoformat(),
            'content_hash': compute_content_hash(pub_by_id[iid]),
            'ai_summary': True,
            'points': pts,
        }
        (items_dir / f'rec-{idx}.json').write_text(json.dumps(rec, ensure_ascii=False), encoding='utf-8')

    out = root / 'site'
    with mock.patch.object(archive_mod, 'DEFAULT_ARCHIVE_DIR', root / 'private-archive'):
        builder.build(
            out, in_dir, now=NOW,
            hot_archive_dir=root / 'hot',
            brief_archive_dir=root / 'brief',
            longform_points_archive_dir=lp_archive,
        )
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class LongformPointsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.site = _build_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _new_page(
        self,
        width: int,
        height: int,
        *,
        scheme: str,
        touch: bool,
        lp_override=None,
        gate_lp: bool = False,
        allow_404_console: bool = False,
    ):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=scheme,
            is_mobile=touch,
            has_touch=touch,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.clock.install(time=NOW)
        errors: list[str] = []
        reqs: list[str] = []
        gated_routes: list[tuple[object, Path]] = []
        page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))

        def on_console(msg):
            if msg.type == 'error':
                if allow_404_console and '404' in msg.text:
                    return
                errors.append(f'console.error: {msg.text}')

        page.on('console', on_console)
        self.addCleanup(lambda: self.assertEqual(errors, [], f'{width}x{height} {scheme} errors: {errors}'))

        def fulfill_lp(route, target: Path):
            if callable(lp_override):
                status, body_bytes, ctype = lp_override(target)
                return route.fulfill(status=status, body=body_bytes, content_type=ctype)
            if target.is_file():
                return route.fulfill(status=200, body=target.read_bytes(), content_type='application/json')
            return route.fulfill(status=404, body=b'missing')

        def release_lp():
            while gated_routes:
                r, target = gated_routes.pop(0)
                fulfill_lp(r, target)

        def serve(route):
            url = urlsplit(route.request.url)
            reqs.append(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            target = self.site / rel
            if rel == 'data/longform-points.json':
                if gate_lp:
                    gated_routes.append((route, target))
                    return
                return fulfill_lp(route, target)
            if target.is_file():
                return route.fulfill(
                    status=200,
                    body=target.read_bytes(),
                    content_type=mimetypes.guess_type(str(target))[0] or 'application/octet-stream',
                )
            return route.fulfill(status=404, body=b'missing')

        page.route('**/*', serve)
        page.goto('https://rebang.test/index.html', wait_until='networkidle')
        page.locator('#app:not([aria-busy])').wait_for(timeout=10000)
        return page, reqs, release_lp, gated_routes

    def _lp_reqs(self, reqs: list[str]) -> list[str]:
        return [u for u in reqs if 'longform-points.json' in u]

    def _open_news_row(self, page, item_id: str):
        row = page.locator(f'.ch-sec[data-ch="current"] [data-id="{item_id}"]').first
        row.wait_for(state='visible', timeout=8000)
        row.click()
        page.locator('#articleView.on').wait_for(state='visible', timeout=8000)

    def test_1_cold_start_and_non_whitelist_zero_requests_across_viewports(self):
        for w, h, scheme, touch in ((1440, 900, 'light', False), (1440, 900, 'dark', False), (390, 844, 'dark', True)):
            with self.subTest(viewport=f'{w}x{h}', scheme=scheme):
                page, reqs, _, _ = self._new_page(w, h, scheme=scheme, touch=touch)
                self.assertEqual(self._lp_reqs(reqs), [], '冷启动首屏禁止请求 longform-points.json')
                self.assertEqual(page.locator('.tabbar button').count(), 5, '严禁新增底栏项')

                # 切换博主与简报，仍严格 0 请求
                if touch:
                    page.locator('.tabbar button[data-view="blogger"]').click()
                    page.locator('#view-blogger.on').wait_for(state='visible')
                    page.locator('.tabbar button[data-view="brief"]').click()
                    page.locator('#view-brief.on').wait_for(state='visible')
                    page.locator('.tabbar button[data-view="channels"]').click()
                    page.locator('#view-channels.on').wait_for(state='visible')
                else:
                    page.locator('.desk-nav [data-desk-view="blogger"]').click()
                    page.locator('#view-blogger.on').wait_for(state='visible')
                    page.locator('.desk-nav [data-desk-view="brief"]').click()
                    page.locator('#view-brief.on').wait_for(state='visible')
                    page.locator('.desk-nav [data-desk-view="channels"]').click()
                    page.locator('#view-channels.on').wait_for(state='visible')

                self.assertEqual(self._lp_reqs(reqs), [], '切换视图期间禁止请求 longform-points.json')

                # 打开不在 meta.json longform_point_ids 白名单的文章 B，仍严格 0 请求且无导读卡
                self._open_news_row(page, 'cna-world:1005-b')
                page.wait_for_timeout(180)
                self.assertEqual(self._lp_reqs(reqs), [], '打开非白名单文章禁止请求 longform-points.json')
                self.assertEqual(page.locator('#articleBody [data-lp-card]').count(), 0)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth - window.innerWidth'), 0)

    def test_2_hit_card_rendering_swiss_style_collapse_and_orig_jump_a11(self):
        for w, h, scheme, touch in ((1440, 900, 'light', False), (1440, 900, 'dark', False), (390, 844, 'dark', True)):
            with self.subTest(viewport=f'{w}x{h}', scheme=scheme):
                page, reqs, _, _ = self._new_page(w, h, scheme=scheme, touch=touch)
                self._open_news_row(page, 'bbc-world:1005-a')

                card = page.locator('#articleBody [data-lp-card]')
                card.wait_for(state='visible', timeout=8000)
                self.assertEqual(len(self._lp_reqs(reqs)), 1, '命中白名单文章应按需加载 1 次 longform-points.json')

                # 校验标题与 AI 标识 + 默认引文 + 最多 3 条
                self.assertEqual(card.locator('.lp-title').inner_text().strip(), '长文导读')
                self.assertEqual(card.locator('[data-lp-disclaimer]').inner_text().strip(), 'AI 概括 · 以原文为准')
                items = card.locator('[data-lp-item]')
                self.assertEqual(items.count(), 3)
                self.assertTrue(items.first.locator('[data-lp-quote-txt]').is_visible())
                self.assertIn('冷启动阶段零额外请求', items.first.locator('[data-lp-quote-txt]').inner_text())

                # 校验卡片位于 [data-blocks] 外部正上方、0 圆角、≥44px 热区、0 横向溢出
                geom = page.evaluate("""() => {
                    const body = document.getElementById('articleBody');
                    const card = body.querySelector('[data-lp-card]');
                    const blocks = [...body.querySelectorAll('[data-blocks]')].find(el => !el.closest('.art-orig, .orig, .quote'));
                    const toggle = card.querySelector('[data-lp-toggle]');
                    const item = card.querySelector('[data-lp-item]');
                    const csCard = getComputedStyle(card);
                    return {
                        insideBlocks: blocks.contains(card),
                        isImmediatelyBefore: card.nextElementSibling === blocks,
                        radius: csCard.borderRadius,
                        toggleH: toggle.getBoundingClientRect().height,
                        itemH: item.getBoundingClientRect().height,
                        overflowX: document.documentElement.scrollWidth - window.innerWidth,
                    };
                }""")
                self.assertFalse(geom['insideBlocks'], '导读卡绝不能放进 [data-blocks] 内部')
                self.assertTrue(geom['isImmediatelyBefore'], '导读卡应紧邻挂载在 [data-blocks] 外部上方')
                self.assertEqual(geom['radius'], '0px')
                self.assertGreaterEqual(geom['toggleH'], 44)
                self.assertGreaterEqual(geom['itemH'], 44)
                self.assertLessEqual(geom['overflowX'], 0)

                # 折叠 / 展开
                toggle = card.locator('[data-lp-toggle]')
                toggle.click()
                self.assertEqual(toggle.get_attribute('aria-expanded'), 'false')
                self.assertFalse(card.locator('[data-lp-list]').is_visible())
                toggle.click()
                self.assertEqual(toggle.get_attribute('aria-expanded'), 'true')
                self.assertTrue(card.locator('[data-lp-list]').is_visible())

                # A11 核心闭环：先看原文 → 隐藏导读卡 → 切回中文 → 恢复导读卡 → 点导读精准跳中文段不命中隐藏英文
                page.locator('#artLangToggle [data-lang-mode="orig"]').click()
                page.locator('#articleBody.is-orig-mode [data-art-orig-box].on .orig-blocks [data-orig-slot="10"]').wait_for(state='visible', timeout=8000)
                self.assertFalse(card.is_visible(), '看原文模式下必须自动隐藏导读卡')

                page.locator('#artLangToggle [data-lang-mode="zh"]').click()
                card.wait_for(state='visible', timeout=8000)

                # 点击指向第 10 段的第 3 条导读，等待平滑滚动完成到位
                card.locator('[data-lp-item][data-lp-slot="10"]').click()
                page.wait_for_function("""() => {
                    const body = document.getElementById('articleBody');
                    const bar = document.getElementById('artBar');
                    const blocks = [...body.querySelectorAll('[data-blocks]')].find(el => !el.closest('.art-orig, .orig, .quote'));
                    const zhTarget = blocks && blocks.querySelector('[data-orig-slot="10"]');
                    if (!zhTarget) return false;
                    const bodyR = body.getBoundingClientRect();
                    const barR = bar.getBoundingClientRect();
                    const topEdge = Math.max(bodyR.top, barR.bottom);
                    const zhR = zhTarget.getBoundingClientRect();
                    return zhR.top >= topEdge - 4 && zhR.top <= topEdge + 80;
                }""", timeout=5000)
                jump_state = page.evaluate("""() => {
                    const body = document.getElementById('articleBody');
                    const bar = document.getElementById('artBar');
                    const blocks = [...body.querySelectorAll('[data-blocks]')].find(el => !el.closest('.art-orig, .orig, .quote'));
                    const zhTarget = blocks.querySelector('[data-orig-slot="10"]');
                    const origTarget = body.querySelector('.art-orig [data-orig-slot="10"]');
                    const bodyR = body.getBoundingClientRect();
                    const barR = bar.getBoundingClientRect();
                    const topEdge = Math.max(bodyR.top, barR.bottom);
                    const zhR = zhTarget.getBoundingClientRect();
                    return {
                        scrollTop: body.scrollTop,
                        zhHighlighted: zhTarget.classList.contains('is-lp-highlight'),
                        origHighlighted: Boolean(origTarget && origTarget.classList.contains('is-lp-highlight')),
                        zhTopRelativeToEdge: Math.round(zhR.top - topEdge),
                        zhInViewport: zhR.top >= topEdge - 4 && zhR.top < bodyR.bottom,
                        overflowX: document.documentElement.scrollWidth - window.innerWidth,
                    };
                }""")
                self.assertGreater(jump_state['scrollTop'], 200, '点击远段导读后应实际滚动到位')
                self.assertTrue(jump_state['zhHighlighted'], '目标中文段应出现短暂信号高亮')
                self.assertFalse(jump_state['origHighlighted'], '绝不能命中前置隐藏英文原文段落')
                self.assertTrue(jump_state['zhInViewport'], f'目标中文段应在可视区内: {jump_state}')
                self.assertLessEqual(jump_state['overflowX'], 0)

    def test_3_read_halfway_reopen_delayed_card_compensates_scroll_no_jump_a12(self):
        # 第一步：打开文章 A，滚到第 8 段记下阅读位置后关闭（无延迟）
        page, _, _, _ = self._new_page(1440, 900, scheme='light', touch=False)
        self._open_news_row(page, 'bbc-world:1005-a')
        page.locator('#articleBody [data-lp-card]').wait_for(state='visible')

        page.evaluate("""() => {
            const body = document.getElementById('articleBody');
            const blocks = [...body.querySelectorAll('[data-blocks]')].find(el => !el.closest('.art-orig, .orig, .quote'));
            const slot8 = blocks.querySelector('[data-orig-slot="8"]');
            const bodyR = body.getBoundingClientRect();
            const slotR = slot8.getBoundingClientRect();
            body.scrollTop = Math.round(body.scrollTop + (slotR.top - bodyR.top) - 20);
            body.dispatchEvent(new Event('scroll'));
        }""")
        page.wait_for_timeout(350)
        saved_raw = page.evaluate(f'localStorage.getItem({READ_POS_KEY!r})')
        self.assertIsNotNone(saved_raw, '应已保存阅读位置到 rebang_read_pos_v1')

        # 第二步：新页面携带该阅读位置，并拦截挂起 longform-points.json 请求，验证先恢复原位再延迟插卡不跳动
        page2, _, release_lp, gated = self._new_page(1440, 900, scheme='light', touch=False, gate_lp=True)
        page2.evaluate(f'localStorage.setItem({READ_POS_KEY!r}, {saved_raw!r})')

        self._open_news_row(page2, 'bbc-world:1005-a')
        page2.wait_for_timeout(120)
        self.assertEqual(len(gated), 1, '应已发出 1 次 longform-points.json 请求并处于挂起态')

        # 此时延迟中的导读卡尚未挂载，但阅读位置已同步恢复
        before = page2.evaluate("""() => {
            const body = document.getElementById('articleBody');
            const blocks = [...body.querySelectorAll('[data-blocks]')].find(el => !el.closest('.art-orig, .orig, .quote'));
            const slot8 = blocks.querySelector('[data-orig-slot="8"]');
            return {
                hasCard: Boolean(body.querySelector('[data-lp-card]')),
                scrollTop: body.scrollTop,
                slot8Top: slot8.getBoundingClientRect().top,
            };
        }""")
        self.assertFalse(before['hasCard'], '延迟响应返回前导读卡应尚未挂载')
        self.assertGreater(before['scrollTop'], 200, '重开应已恢复到半途阅读位')

        # 放行挂起响应，等待延迟加载的导读卡插入完成
        release_lp()
        page2.locator('#articleBody [data-lp-card]').wait_for(state='visible', timeout=8000)
        page2.wait_for_timeout(120)
        after = page2.evaluate("""() => {
            const body = document.getElementById('articleBody');
            const card = body.querySelector('[data-lp-card]');
            const blocks = [...body.querySelectorAll('[data-blocks]')].find(el => !el.closest('.art-orig, .orig, .quote'));
            const slot8 = blocks.querySelector('[data-orig-slot="8"]');
            return {
                cardHeight: card.getBoundingClientRect().height,
                scrollTop: body.scrollTop,
                slot8Top: slot8.getBoundingClientRect().top,
            };
        }""")
        self.assertGreater(after['cardHeight'], 80)
        self.assertGreater(after['scrollTop'], before['scrollTop'] + after['cardHeight'] - 5, 'scrollTop 必须按卡片高度差补偿')
        self.assertLessEqual(
            abs(after['slot8Top'] - before['slot8Top']), 2.0,
            f'延迟插入卡片后第 8 段视口位置发生跳动: before={before["slot8Top"]}, after={after["slot8Top"]}',
        )

    def test_4_fast_switch_no_cross_article_bleed_a12(self):
        # 场景 1：先开白名单文章 A（挂起请求），不等加载立刻切去非白名单文章 B，再放行 A 的请求 -> B 绝不串卡
        page, _, release_lp, gated = self._new_page(1440, 900, scheme='dark', touch=False, gate_lp=True)
        self._open_news_row(page, 'bbc-world:1005-a')
        page.wait_for_timeout(80)
        self.assertEqual(len(gated), 1)
        self._open_news_row(page, 'cna-world:1005-b')
        release_lp()
        page.wait_for_timeout(200)
        self.assertEqual(page.locator('#articleBody [data-lp-card]').count(), 0, '快切至非白名单文章 B 后绝不可串入 A 的导读卡')

        # 场景 2：新页面先开文章 A（挂起请求），不等加载立刻切去白名单文章 C，再放行响应 -> 只展示 C 的导读
        page2, _, release_lp2, gated2 = self._new_page(1440, 900, scheme='dark', touch=False, gate_lp=True)
        self._open_news_row(page2, 'bbc-world:1005-a')
        page2.wait_for_timeout(80)
        self.assertEqual(len(gated2), 1)
        self._open_news_row(page2, 'dw-world:1005-c')
        release_lp2()
        card_c = page2.locator('#articleBody [data-lp-card]')
        card_c.wait_for(state='visible', timeout=8000)
        card_text = card_c.inner_text()
        self.assertIn('C导读一', card_text)
        self.assertNotIn('A导读一', card_text, '快切至文章 C 后绝不可展示文章 A 的导读')

    def test_5_xss_plain_text_n7_and_a13_hide_and_404_corrupt_silent_degrade(self):
        # 5a: N7 未闭合 HTML 标签纯文本渲染防 XSS
        def xss_override(real_path: Path):
            doc = json.loads(real_path.read_text(encoding='utf-8'))
            doc['items']['bbc-world:1005-a']['points'][0]['point'] = '含未闭合标签 <img src=x onerror="window.__lpXss=1"'
            doc['items']['bbc-world:1005-a']['points'][1]['point'] = '含闭合尝试 </button><script>window.__lpXss=2</script>'
            return 200, json.dumps(doc, ensure_ascii=False).encode('utf-8'), 'application/json'

        page, _, _, _ = self._new_page(1440, 900, scheme='light', touch=False, lp_override=xss_override)
        self._open_news_row(page, 'bbc-world:1005-a')
        card = page.locator('#articleBody [data-lp-card]')
        card.wait_for(state='visible', timeout=8000)
        xss_check = page.evaluate("""() => {
            const card = document.querySelector('#articleBody [data-lp-card]');
            return {
                xssGlobal: window.__lpXss || null,
                injectedTags: card.querySelectorAll('img, script, svg, iframe').length,
                firstPointText: card.querySelectorAll('[data-lp-point]')[0].textContent,
                secondPointText: card.querySelectorAll('[data-lp-point]')[1].textContent,
            };
        }""")
        self.assertIsNone(xss_check['xssGlobal'])
        self.assertEqual(xss_check['injectedTags'], 0)
        self.assertIn('<img src=x onerror="window.__lpXss=1"', xss_check['firstPointText'])
        self.assertIn('<script>window.__lpXss=2</script>', xss_check['secondPointText'])

        # 5b: A13 二次校验仅剩 1 条有效 (<2) 时整张卡片静默隐藏
        def a13_mismatch_override(real_path: Path):
            doc = json.loads(real_path.read_text(encoding='utf-8'))
            doc['items']['bbc-world:1005-a']['points'][1]['quote'] = '已被正文修订后不存在的引文一'
            doc['items']['bbc-world:1005-a']['points'][2]['quote'] = '已被正文修订后不存在的引文二'
            return 200, json.dumps(doc, ensure_ascii=False).encode('utf-8'), 'application/json'

        page_a13, _, _, _ = self._new_page(1440, 900, scheme='light', touch=False, lp_override=a13_mismatch_override)
        self._open_news_row(page_a13, 'bbc-world:1005-a')
        page_a13.wait_for_timeout(250)
        self.assertEqual(page_a13.locator('#articleBody [data-lp-card]').count(), 0)
        self.assertTrue(page_a13.locator('#articleBody [data-blocks]').is_visible())

        # 5c: 404 与坏 JSON 静默降级，正文 100% 可读
        for label, ov, allow_404 in (
            ('404', lambda _p: (404, b'not found', 'text/plain'), True),
            ('corrupt_json', lambda _p: (200, b'{"schema": broken', 'application/json'), False),
        ):
            with self.subTest(degrade=label):
                p, _, _, _ = self._new_page(390, 844, scheme='dark', touch=True, lp_override=ov, allow_404_console=allow_404)
                self._open_news_row(p, 'bbc-world:1005-a')
                p.wait_for_timeout(250)
                self.assertEqual(p.locator('#articleBody [data-lp-card]').count(), 0)
                self.assertIn('文章A 第二段核心结论', p.locator('#articleBody [data-blocks]').inner_text())

    def test_6_blogger_longform_also_mounts_card_outside_blocks(self):
        page, reqs, _, _ = self._new_page(1440, 900, scheme='dark', touch=False)
        page.locator('.desk-nav [data-desk-view="blogger"]').click()
        page.locator('#view-blogger.on').wait_for(state='visible')
        page.locator('#blRhythmTabs [data-rhythm="read"]').click()
        row = page.locator('#blRows [data-id="blog-simonw:1005-d"]').first
        row.wait_for(state='visible', timeout=8000)
        row.click()
        card = page.locator('#articleBody [data-lp-card]')
        card.wait_for(state='visible', timeout=8000)
        self.assertEqual(len(self._lp_reqs(reqs)), 1)
        self.assertEqual(card.locator('[data-lp-item]').count(), 2)
        inside = page.evaluate("""() => {
            const body = document.getElementById('articleBody');
            const card = body.querySelector('[data-lp-card]');
            const blocks = [...body.querySelectorAll('[data-blocks]')].find(el => !el.closest('.art-orig, .orig, .quote'));
            return blocks.contains(card);
        }""")
        self.assertFalse(inside)


if __name__ == '__main__':
    unittest.main()
