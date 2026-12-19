"""item:692 波次 2 · PR-3B（纯前端按需加载填充现有 [data-art-orig-box]）8 组红队浏览器回归测试。

全部使用合成数据，离线回环路由，覆盖桌面 1440×900（浅色/护眼/暖灰深色）与手机 390×844（浅色/深色 22px）。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import mimetypes
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from urllib.parse import unquote, urlsplit

from rebang.bloggers.common import blocks_text
from rebang.chinese_news import article_blocks_binding
from rebang.site import builder

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 17, 22, 30, tzinfo=BJT)
READ_POS_KEY = 'rebang_read_pos_v1'


def _svg(label: str, *, w: int = 800, h: int = 360, bg: str = '#2563EB') -> bytes:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<rect width="100%" height="100%" fill="{bg}" opacity="0.18"/>'
        f'<rect x="24" y="24" width="{w - 48}" height="{h - 48}" rx="12" fill="{bg}" opacity="0.22"/>'
        f'<text x="50%" y="52%" dominant-baseline="middle" text-anchor="middle" '
        f'fill="{bg}" font-family="sans-serif" font-size="28" font-weight="700">{label}</text>'
        '</svg>'
    ).encode('utf-8')


def _zh_para(tag: str, repeat: int = 4) -> str:
    return (
        f'{tag}：这是一段用于验证按需外文原文加载、块级骨架叠加、长文折叠目录、全文图片灯箱与中文篇内阅读位置记忆的合成中文长文段落。'
        '全站维持纯中文默认展示，不触发任何多余网络请求，也不引入任何外部字体或图标 CDN。'
    ) * repeat


def _en_para(tag: str, repeat: int = 2) -> str:
    return (
        f'{tag}: This synthetic English paragraph verifies on-demand original loading inside the existing '
        'article original container without replacing the main Chinese reading blocks or disturbing TOC, '
        'lightbox, or reading position tracking. '
    ) * repeat


def _build_long_blocks_pair():
    src_blocks = [
        {'type': 'p', 'text': _en_para('Opening lead')},
        {'type': 'h', 'level': 2, 'text': 'Section 1: Architecture and Zero-Request Default'},
        {'type': 'p', 'text': _en_para('Architecture detail')},
        {'type': 'img', 'src': 'https://img.test/pr3b-fig-1.svg', 'alt': ''},
        {'type': 'quote', 'text': 'Plain-text slots preserve reading structure without duplicating images or URLs.'},
        {'type': 'ul', 'items': ['Strict 32-hex orig_ref validation', 'Session Map cache with zero repeat fetch']},
        {'type': 'ol', 'items': ['Open article in Chinese mode', 'Click Original to fetch once']},
        {'type': 'h', 'level': 2, 'text': 'Section 2: Security and Reading Continuity'},
        {'type': 'p', 'text': _en_para('Security detail')},
        {'type': 'img', 'src': 'https://img.test/pr3b-fig-2.svg', 'alt': ''},
        {'type': 'h', 'level': 3, 'text': '2.1 Mobile Readability and Long Token Wrapping'},
        {'type': 'pre', 'text': 'https://example.test/very-long-unbroken-reference-segment-for-mobile-wrap-check-0123456789abcdef'},
        {'type': 'hr'},
        {'type': 'p', 'text': _en_para('Closing summary')},
    ]
    tr_blocks = [
        {'type': 'p', 'text': _zh_para('导语段', 4)},
        {'type': 'h', 'level': 2, 'text': '一、架构设计与默认零请求'},
        {'type': 'p', 'text': _zh_para('架构详解', 4)},
        {'type': 'img', 'src': 'https://img.test/pr3b-fig-1.svg', 'alt': ''},
        {'type': 'quote', 'text': '纯文本槽保留清晰版式骨架，同时彻底避免图片重复与外链注入。'},
        {'type': 'ul', 'items': ['严格 32 位十六进制指针校验', '本会话缓存命中后零二次请求']},
        {'type': 'ol', 'items': ['默认打开中文态且零请求', '主动点击原文后按需拉取一次']},
        {'type': 'h', 'level': 2, 'text': '二、安全防线与阅读连续性'},
        {'type': 'p', 'text': _zh_para('安全详解', 4)},
        {'type': 'img', 'src': 'https://img.test/pr3b-fig-2.svg', 'alt': ''},
        {'type': 'h', 'level': 3, 'text': '2.1 手机端 22px 排版与长串折行'},
        {'type': 'pre', 'text': 'https://example.test/very-long-unbroken-reference-segment-for-mobile-wrap-check-0123456789abcdef'},
        {'type': 'hr'},
        {'type': 'p', 'text': _zh_para('结语段', 4)},
    ]
    return src_blocks, tr_blocks


def _translated_news(item_id, minutes_ago, *, title, summary, body=None, blocks=None,
                     tr_title, tr_summary, tr_body=None, tr_blocks=None, web_body_source='article'):
    src_body = body if body is not None else (blocks_text(blocks) if blocks is not None else '')
    item = {
        'id': item_id,
        'kind': 'news',
        'channel': 'current',
        'source_id': 'bbc-world',
        'source_name': 'BBC 国际',
        'title': title,
        'summary': summary,
        'body': src_body,
        'url': f'https://example.test/{item_id.replace(":", "/")}',
        'published_at': (NOW - timedelta(minutes=minutes_ago)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'lang': 'en',
        'image': None,
    }
    if web_body_source is not None:
        item['web_body_source'] = web_body_source
    if blocks is not None:
        item['blocks'] = deepcopy(blocks)
    tr = {
        'title': tr_title,
        'summary': tr_summary,
        'summary_source': summary,
        'engine': 'synthetic',
        'label': '机器翻译',
    }
    if tr_body is not None:
        tr['body'] = tr_body
    elif tr_blocks is not None:
        tr['body'] = blocks_text(tr_blocks)
    if tr_blocks is not None:
        tr['blocks'] = deepcopy(tr_blocks)
        binding = article_blocks_binding(item, tr_blocks)
        assert binding is not None, f'blocks binding failed for {item_id}'
        tr['blocks_source'] = binding
    item.update(translated=True, translation=tr)
    return item


def build_pr3b_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir = root / 'site'

    src_blocks, tr_blocks = _build_long_blocks_pair()
    xss_title = '<img src=x onerror="window.__xss=1"> Headline https://evil.example/title'
    xss_summary = '<script>window.__xss=2</script> Summary with https://evil.example/sum'
    xss_body = (
        '<a href="javascript:window.__xss=3">click me</a>\n\n'
        'Visit https://evil.example/phish and <svg onload="window.__xss=4"></svg> safely.'
    )

    news_items = [
        # 1. 结构化长文（texts 叠槽 + TOC + 1/N 灯箱 + 块级 readPos）
        _translated_news(
            'bbc-world:pr3b-long-blocks',
            5,
            title='How On-Demand Original Loading Protects Reading Flow',
            summary='A structured English article testing slot-aligned original rendering across three paper themes.',
            blocks=src_blocks,
            tr_title='按需外文原文如何在三栏书页阅读器中稳定落地',
            tr_summary='验证按需原文加载、块骨架叠槽、长文目录、灯箱与块级阅读位置记忆的首篇合成长文。',
            tr_blocks=tr_blocks,
        ),
        # 2. 纯中文新闻（无 orig_ref -> 严禁显示 #artLangToggle）
        {
            'id': 'cna-world:pr3b-pure-zh',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'cna-world',
            'source_name': '中央社国际',
            'title': '纯中文报道：原生中文条目不应露出中文原文切换按钮',
            'summary': '这是一条原生中文合成报道，用于验证翻篇与单篇打开时顶栏诚实隐藏切换钮。',
            'body': _zh_para('纯中文正文', 2),
            'web_body_source': 'article',
            'blocks': [{'type': 'p', 'text': _zh_para('纯中文正文', 2)}],
            'url': 'https://example.test/cna/pure-zh',
            'published_at': (NOW - timedelta(minutes=10)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'image': None,
        },
        # 3. 无 blocks 纯 body 形态
        _translated_news(
            'bbc-world:pr3b-plain-body',
            15,
            title='Plain Body Dispatch Without Structured Blocks',
            summary='English dispatch summary distinct from body.',
            body='First plain English paragraph about static publishing.\n\nSecond plain English paragraph for mobile readability.',
            tr_title='无结构化块的纯文本外文快讯',
            tr_summary='与正文不同的中文摘要说明。',
            tr_body='第一段中文快讯正文，说明纯文本静态发布链路。\n\n第二段中文快讯正文，验证按段切分展示。',
        ),
        # 4. XSS 红队样本（含 <img onerror>, <script>, javascript:, 裸 URL）
        _translated_news(
            'bbc-world:pr3b-xss',
            25,
            title=xss_title,
            summary=xss_summary,
            body=xss_body,
            tr_title='安全防线测试：纯文本槽防脚本与链接注入',
            tr_summary='验证原文载荷中的危险标记一律作为普通文本原样展示。',
            tr_body='这条合成中文正文对应的外文原文包含多种典型跨站脚本与裸链接载荷，必须零执行零链接化。',
        ),
        # 6. 用于槽数不匹配与失败降级红队的另一篇结构化新闻
        _translated_news(
            'bbc-world:pr3b-mismatch',
            30,
            title='Slot Mismatch Resilience Check',
            summary='English summary for slot mismatch check.',
            blocks=[
                {'type': 'p', 'text': 'Original paragraph one.'},
                {'type': 'p', 'text': 'Original paragraph two.'},
            ],
            tr_title='版式槽数不匹配降级验证样本',
            tr_summary='用于验证前端检测到槽数不一致时自动收起原文框并切回中文态。',
            tr_blocks=[
                {'type': 'p', 'text': '中文第一段。'},
                {'type': 'p', 'text': '中文第二段。'},
            ],
        ),
        # 7. 用于 404 / 超时 / 非法 JSON 失败降级红队
        _translated_news(
            'bbc-world:pr3b-error-case',
            35,
            title='Error Recovery Original Check',
            summary='English summary for network error recovery.',
            body='Original body used when simulating 404, timeout, or bad JSON.',
            tr_title='网络异常与非法响应降级验证样本',
            tr_summary='用于验证 404、超时和损坏 JSON 均能安全退回中文态并保留原网页入口。',
            tr_body='中文正文内容保持完好，右上角打开原网页入口始终可用。',
        ),
    ]

    blogger_items = [
        {
            'id': 'x-simonw:pr3b-x',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-simonw',
            'source_name': 'Simon Willison',
            'title': '',
            'summary': 'English X post summary verifying blogger on-demand original loading.',
            'body': 'English X post full body line one.\n\nEnglish X post full body line two with https://evil.example/x-link.',
            'url': 'https://x.com/simonw/status/999001',
            'published_at': (NOW - timedelta(minutes=8)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'en',
            'translated': True,
            'translation': {
                'title': '',
                'summary': '中文推特摘要，验证外文博主按需原文加载。',
                'body': '中文推特正文第一段。\n\n中文推特正文第二段，确保无内联原文泄漏。',
                'engine': 'synthetic',
                'label': '机器翻译',
            },
            'blogger': {
                'platform': 'x',
                'handle': 'simonw',
                'display_name': 'Simon Willison',
                'media': [],
                'metrics': {'reply': 3, 'repost': 9, 'like': 42},
            },
        },
    ]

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
    (in_dir / 'hotsearch.json').write_text(json.dumps({
        'schema': 'rebang.hotsearch/1',
        'generated_at': NOW.isoformat(),
        'providers': [{'id': 'baidu', 'name': '百度热搜', 'status': 'ok', 'fetched_at': NOW.isoformat(), 'items': []}],
    }, ensure_ascii=False), encoding='utf-8')

    with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
        builder.build(out_dir, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')

    # 额外注入 1 条仅 title+summary 形态（与 PR-3A 逐字段对等产物同构）及 4 条非法 orig_ref 样本到 page-1
    page1_path = out_dir / 'data' / 'channel' / 'current' / 'page-1.json'
    page1 = json.loads(page1_path.read_text(encoding='utf-8'))
    meta_only_payload = {
        'v': 1,
        'id': 'bbc-world:pr3b-meta-only',
        'title': 'Headline and Summary Only Wire Note',
        'summary': 'Short English wire summary without an attached full body.',
    }
    meta_only_canonical = json.dumps(meta_only_payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    meta_only_ref = hashlib.sha256(f'bbc-world:pr3b-meta-only\0{meta_only_canonical}'.encode('utf-8')).hexdigest()[:32]
    (out_dir / 'data' / 'orig' / f'{meta_only_ref}.json').write_text(meta_only_canonical, encoding='utf-8')
    page1['items'].insert(3, {
        'id': 'bbc-world:pr3b-meta-only',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'bbc-world',
        'source_name': 'BBC 国际',
        'chinese_release': True,
        'lang': 'zh',
        'translated': True,
        'title': '仅含标题与摘要的外文简讯',
        'summary': '这条合成外文简讯没有附带正文，仅用于验证逐字段对等展示原文标题与摘要。',
        'body': '',
        'blocks': [],
        'orig_ref': meta_only_ref,
        'url': 'https://example.test/bbc-world/pr3b-meta-only',
        'published_at': (NOW - timedelta(minutes=20)).isoformat(),
        'fetched_at': NOW.isoformat(),
        'image': None,
    })
    for idx, bad_ref in enumerate(('short123', 'A' * 32, '../meta.json', 'id_' + '0' * 29)):
        page1['items'].append({
            'id': f'bbc-world:pr3b-badref-{idx}',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': 'BBC 国际',
            'chinese_release': True,
            'lang': 'zh',
            'translated': True,
            'title': f'非法指针红队样本 #{idx + 1}',
            'summary': '携带非法 orig_ref 的合成条目，前端必须隐藏切换钮且零请求。',
            'body': '非法 orig_ref 合成中文正文。',
            'orig_ref': bad_ref,
            'url': f'https://example.test/badref/{idx}',
            'published_at': (NOW - timedelta(minutes=40 + idx)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'image': None,
        })
    page1_path.write_text(json.dumps(page1, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    return out_dir


@unittest.skipIf(sync_playwright is None, 'playwright not installed')
class OnDemandOrigPr3bBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.out = build_pr3b_fixture_site(Path(cls.tmp.name))
        cls.page1_data = json.loads((cls.out / 'data' / 'channel' / 'current' / 'page-1.json').read_text(encoding='utf-8'))
        cls.orig_refs = {it['id']: it.get('orig_ref') for it in cls.page1_data['items'] if it.get('orig_ref')}
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def _open(self, width=1440, height=900, *, scheme='light', orig_handler=None, data_override=None, allow_http_error=False):
        mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=scheme,
            is_mobile=mobile,
            has_touch=mobile,
            timezone_id='Asia/Shanghai',
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(8000)
        page_errors = []
        console_errors = []
        orig_requests = []
        external_requests = []

        page.on('pageerror', lambda e: page_errors.append(str(e)))
        page.on(
            'console',
            lambda m: console_errors.append(m.text)
            if m.type == 'error' and not (allow_http_error and ('404' in m.text or 'Failed to load resource' in m.text))
            else None,
        )
        self.addCleanup(lambda: self.assertEqual(page_errors, [], f'pageerror: {page_errors}'))
        self.addCleanup(lambda: self.assertEqual(console_errors, [], f'console.error: {console_errors}'))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc == 'img.test':
                name = url.path.lstrip('/')
                return route.fulfill(status=200, body=_svg(name), content_type='image/svg+xml')
            if url.netloc != 'rebang.test':
                external_requests.append(route.request.url)
                return route.abort()
            rel = unquote(url.path).lstrip('/') or 'index.html'
            if rel.startswith('data/orig/'):
                orig_requests.append(rel)
                if orig_handler is not None:
                    handled = orig_handler(route, rel)
                    if handled is True:
                        return
            if data_override is not None and rel in data_override:
                val = data_override[rel]
                body = val.encode('utf-8') if isinstance(val, str) else json.dumps(val, ensure_ascii=False).encode('utf-8')
                return route.fulfill(status=200, body=body, content_type='application/json')
            path = self.out / rel
            return route.fulfill(
                status=200 if path.is_file() else 404,
                body=path.read_bytes() if path.is_file() else b'',
                content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
            )

        ctx.route('**/*', serve)
        page.goto('https://rebang.test/index.html')
        page.wait_for_selector('#app:not([aria-busy])')
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.wait_for()
        return page, orig_requests, external_requests

    # 红队 1：默认零请求 + 点击原文首次拉取 + 切回再点命中 Map 缓存（含跨篇重开零二次请求）
    def test_rt1_zero_default_fetch_and_session_map_cache(self):
        page, orig_reqs, ext_reqs = self._open(1440, 900)
        ref = self.orig_refs['bbc-world:pr3b-long-blocks']
        page.locator('.ch-sec[data-ch="current"] .feed-row[data-id="bbc-world:pr3b-long-blocks"]').click()
        page.locator('#articleView.on').wait_for()

        self.assertTrue(page.locator('#artLangToggle').is_visible())
        self.assertEqual(page.locator('#artLangToggle [data-lang-mode="zh"]').get_attribute('aria-pressed'), 'true')
        self.assertEqual(page.locator('#artLangToggle [data-lang-mode="orig"]').get_attribute('aria-pressed'), 'false')
        self.assertFalse(page.locator('#articleBody [data-art-orig-box]').evaluate('el => el.classList.contains("on")'))
        self.assertEqual(orig_reqs, [], '默认打开中文态不得请求 data/orig/')

        # 首次点「原文」 -> 触发 1 次请求
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        box = page.locator('#articleBody [data-art-orig-box].on')
        box.wait_for()
        self.assertEqual(orig_reqs, [f'data/orig/{ref}.json'])
        self.assertIn('How On-Demand Original Loading Protects Reading Flow', box.inner_text())
        self.assertEqual(page.locator('#artLangToggle [data-lang-mode="orig"]').get_attribute('aria-pressed'), 'true')

        # 切回中文 -> 收起原文；再点原文 -> 零二次请求
        page.locator('#artLangToggle [data-lang-mode="zh"]').click()
        self.assertFalse(page.locator('#articleBody [data-art-orig-box]').evaluate('el => el.classList.contains("on")'))
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        box.wait_for()
        self.assertEqual(len(orig_reqs), 1, '同篇二次切换原文必须命中缓存零请求')

        # 切到别的文章再切回来重开 -> 仍命中本会话 Map 缓存，零二次请求
        page.locator('.ch-sec[data-ch="current"] .feed-row[data-id="cna-world:pr3b-pure-zh"]').click()
        page.locator('#artLangToggle').wait_for(state='hidden')
        page.locator('.ch-sec[data-ch="current"] .feed-row[data-id="bbc-world:pr3b-long-blocks"]').click()
        page.locator('#artLangToggle').wait_for(state='visible')
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        box.wait_for()
        self.assertEqual(len(orig_reqs), 1, '跨篇重开再点原文必须命中会话 Map 缓存零二次请求')
        self.assertEqual(ext_reqs, [])

    # 红队 2：三种数据形态全覆盖（texts 叠槽且跳过 img + 纯 body + 仅 title/summary + 外文博主 X）
    def test_rt2_three_payload_shapes_and_blogger_post(self):
        page, orig_reqs, _ = self._open(1440, 900)

        # 形态 1：texts 结构化块叠槽（含 h2/h3/p/quote/ul/ol/pre/hr，图片块跳过不重复出图，主 [data-blocks] 原样不动）
        page.locator('.feed-row[data-id="bbc-world:pr3b-long-blocks"]').click()
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        box = page.locator('#articleBody [data-art-orig-box].on')
        box.wait_for()
        self.assertEqual(box.locator('img').count(), 0, '原文框内严禁重复渲染图片')
        self.assertGreaterEqual(box.locator('.orig-blocks h2').count(), 2)
        self.assertEqual(box.locator('.orig-blocks blockquote').count(), 1)
        self.assertEqual(box.locator('.orig-blocks ul li').count(), 2)
        self.assertEqual(box.locator('.orig-blocks ol li').count(), 2)
        self.assertEqual(box.locator('.orig-blocks pre').count(), 1)
        # Wave 1 纯原文切换：主中文 [data-blocks] 视觉隐藏但 DOM 完整保留（切回中文即恢复）
        main_blocks = page.locator('#articleBody > .art-blocks[data-blocks]')
        self.assertTrue(main_blocks.is_hidden(), '原文态应隐藏中文正文，不再双倍叠放')
        self.assertIn('一、架构设计与默认零请求', main_blocks.text_content())
        self.assertEqual(main_blocks.locator('.b-img img').count(), 2)

        # 形态 2：无 texts 纯 body（多段换行）
        page.locator('.feed-row[data-id="bbc-world:pr3b-plain-body"]').click()
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        box.wait_for()
        self.assertIn('Plain Body Dispatch Without Structured Blocks', box.inner_text())
        self.assertIn('English dispatch summary distinct from body.', box.inner_text())
        self.assertEqual(box.locator('.orig-body p').count(), 2)

        # 形态 3：仅含 title + summary（无 texts 与 body）
        page.locator('.feed-row[data-id="bbc-world:pr3b-meta-only"]').click()
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        box.wait_for()
        self.assertIn('Headline and Summary Only Wire Note', box.inner_text())
        self.assertIn('Short English wire summary without an attached full body.', box.inner_text())
        self.assertIn('仅含原文标题/摘要', box.inner_text())

        # 外文博主 X 按需原文
        page.locator('.desk-nav [data-desk-view="blogger"]').click()
        page.locator('#blRows [data-id="x-simonw:pr3b-x"]').wait_for()
        page.locator('#blRows [data-id="x-simonw:pr3b-x"]').click()
        page.locator('#artLangToggle').wait_for(state='visible')
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        box.wait_for()
        self.assertIn('English X post full body line one.', box.inner_text())
        self.assertEqual(box.locator('a').count(), 0, '博主原文框同样严禁 linkify 注入链接')
        self.assertEqual(len(orig_reqs), 4)

    # 红队 3：边界与错误降级（槽数不匹配、404、非法 JSON、非法 orig_ref、过期异步竞态丢弃）
    def test_rt3_mismatch_errors_invalid_refs_and_stale_race(self):
        mismatch_ref = self.orig_refs['bbc-world:pr3b-mismatch']
        error_ref = self.orig_refs['bbc-world:pr3b-error-case']
        long_ref = self.orig_refs['bbc-world:pr3b-long-blocks']
        error_mode = {'kind': '404'}

        def handler(route, rel):
            if rel == f'data/orig/{mismatch_ref}.json':
                bad_payload = {'v': 1, 'id': 'bbc-world:pr3b-mismatch', 'texts': ['Only one slot instead of two.']}
                route.fulfill(status=200, body=json.dumps(bad_payload).encode('utf-8'), content_type='application/json')
                return True
            if rel == f'data/orig/{error_ref}.json':
                if error_mode['kind'] == '404':
                    route.fulfill(status=404, body=b'not found', content_type='text/plain')
                elif error_mode['kind'] == 'badjson':
                    route.fulfill(status=200, body=b'{not-valid-json', content_type='application/json')
                elif error_mode['kind'] == 'badversion':
                    route.fulfill(status=200, body=json.dumps({'v': 2, 'id': 'bbc-world:pr3b-error-case', 'body': 'x'}).encode(), content_type='application/json')
                elif error_mode['kind'] == 'abort':
                    route.abort('timedout')
                return True
            return False

        page, orig_reqs, _ = self._open(1440, 900, orig_handler=handler, allow_http_error=True)

        # 3.1 槽数不匹配 -> 收起原文框 + 切回中文 + 轻量内联提示
        page.locator('.feed-row[data-id="bbc-world:pr3b-mismatch"]').click()
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        notice = page.locator('#articleBody [data-art-orig-notice][data-state="error"]')
        notice.wait_for(state='visible')
        self.assertIn('原文版式暂不匹配', notice.inner_text())
        self.assertFalse(page.locator('#articleBody [data-art-orig-box]').evaluate('el => el.classList.contains("on")'))
        self.assertEqual(page.locator('#artLangToggle [data-lang-mode="zh"]').get_attribute('aria-pressed'), 'true')
        self.assertTrue(page.locator('#btnArtOrig').is_visible())

        # 3.2 404 / 非法 JSON / 版本错误 / 网络中止超时 -> 自动收起回中文 + 轻提示 + 原网页入口完好
        for kind in ('404', 'badjson', 'badversion', 'abort'):
            error_mode['kind'] = kind
            page.locator('.feed-row[data-id="bbc-world:pr3b-error-case"]').click()
            page.locator('#artLangToggle [data-lang-mode="orig"]').click()
            notice.wait_for(state='visible')
            self.assertFalse(page.locator('#articleBody [data-art-orig-box]').evaluate('el => el.classList.contains("on")'), kind)
            self.assertEqual(page.locator('#artLangToggle [data-lang-mode="zh"]').get_attribute('aria-pressed'), 'true', kind)
            self.assertEqual(page.locator('#btnArtOrig').get_attribute('href'), 'https://example.test/bbc-world/pr3b-error-case')

        # 3.3 四类非法 orig_ref -> 严格隐藏 #artLangToggle 且零请求
        before_bad_count = len(orig_reqs)
        for idx in range(4):
            page.locator(f'.feed-row[data-id="bbc-world:pr3b-badref-{idx}"]').click()
            page.locator('#articleView.on').wait_for()
            self.assertTrue(page.locator('#artLangToggle').is_hidden(), f'badref-{idx} 必须隐藏 #artLangToggle')
            self.assertEqual(page.locator('#articleBody [data-art-orig]').count(), 0)
            self.assertEqual(page.locator('#articleBody [data-art-orig-box]').count(), 0)
        self.assertEqual(len(orig_reqs), before_bad_count, '非法 orig_ref 严禁触发任何 data/orig 请求')

        # 3.4 过期异步响应竞态：打开长文点击原文（挂起响应），立即切到纯文本篇，再放行旧响应 -> 必须丢弃不污染新篇
        page.evaluate(f'''() => {{
            const rawFetch = window.fetch.bind(window);
            window.__staleGate = null;
            window.__staleStarted = false;
            window.fetch = (input, init) => {{
                const u = typeof input === 'string' ? input : (input && input.url) || '';
                if (u.includes('orig/{long_ref}.json')) {{
                    window.__staleStarted = true;
                    return new Promise((resolve, reject) => {{
                        window.__staleGate = () => rawFetch(input, init).then(resolve, reject);
                    }});
                }}
                return rawFetch(input, init);
            }};
        }}''')
        page.locator('.feed-row[data-id="bbc-world:pr3b-long-blocks"]').click()
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        page.wait_for_function('() => window.__staleStarted === true')
        page.locator('.feed-row[data-id="bbc-world:pr3b-plain-body"]').click()
        page.locator('#articleBody h3.art-title', has_text='无结构化块的纯文本外文快讯').wait_for()
        page.evaluate('() => window.__staleGate && window.__staleGate()')
        page.wait_for_timeout(200)
        self.assertFalse(page.locator('#articleBody [data-art-orig-box]').evaluate('el => el.classList.contains("on")'))
        self.assertEqual(page.locator('#artLangToggle [data-lang-mode="zh"]').get_attribute('aria-pressed'), 'true')
        self.assertNotIn('How On-Demand Original Loading', page.locator('#articleBody').inner_text())

    # 红队 4：XSS 安全红队（零脚本执行、零 <a>/<img>/<script>/<svg> 注入、原样文本呈现）
    def test_rt4_xss_and_no_linkify_security(self):
        page, _, _ = self._open(1440, 900)
        page.locator('.feed-row[data-id="bbc-world:pr3b-xss"]').click()
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        box = page.locator('#articleBody [data-art-orig-box].on')
        box.wait_for()

        self.assertIsNone(page.evaluate('() => window.__xss'))
        self.assertEqual(box.locator('a, img, script, iframe, svg').count(), 0, '原文框不得注入任何链接/图片/脚本/SVG 节点')
        text = box.inner_text()
        self.assertIn('<img src=x onerror="window.__xss=1">', text)
        self.assertIn('<script>window.__xss=2</script>', text)
        self.assertIn('https://evil.example/phish', text)

    # 红队 5：原文态翻篇（J / K / 下一篇）自动重置回中文并准确切换 #artLangToggle 显隐
    def test_rt5_step_navigation_from_orig_mode_resets_cleanly(self):
        page, orig_reqs, _ = self._open(1440, 900)
        # 打开第 1 篇（有 orig_ref）并展开原文
        page.locator('.feed-row[data-id="bbc-world:pr3b-long-blocks"]').click()
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        page.locator('#articleBody [data-art-orig-box].on').wait_for()
        self.assertEqual(len(orig_reqs), 1)

        # 按 J 翻到第 2 篇（纯中文无 orig_ref）-> 隐藏 #artLangToggle、无残留原文框
        page.keyboard.press('j')
        page.locator('#articleBody h3.art-title', has_text='纯中文报道').wait_for()
        self.assertTrue(page.locator('#artLangToggle').is_hidden())
        self.assertEqual(page.locator('#articleBody [data-art-orig-box]').count(), 0)

        # 按 J 翻到第 3 篇（有 orig_ref）-> 露出 #artLangToggle 且默认中文态，零请求第 3 篇原文
        page.keyboard.press('j')
        page.locator('#articleBody h3.art-title', has_text='无结构化块的纯文本外文快讯').wait_for()
        self.assertTrue(page.locator('#artLangToggle').is_visible())
        self.assertEqual(page.locator('#artLangToggle [data-lang-mode="zh"]').get_attribute('aria-pressed'), 'true')
        self.assertFalse(page.locator('#articleBody [data-art-orig-box]').evaluate('el => el.classList.contains("on")'))
        self.assertEqual(len(orig_reqs), 1, '翻篇到下一篇带 orig_ref 文章时默认不得自动请求原文')

        # 按 K 退回第 2 篇（纯中文）-> 再次隐藏 #artLangToggle
        page.keyboard.press('k')
        page.locator('#articleBody h3.art-title', has_text='纯中文报道').wait_for()
        self.assertTrue(page.locator('#artLangToggle').is_hidden())

    # 红队 6：原文态触发换版刷新（doRefresh）无报错、无残留脏状态
    def test_rt6_do_refresh_while_orig_open(self):
        meta_v1 = json.loads((self.out / 'data' / 'meta.json').read_text(encoding='utf-8'))
        page1_v1 = json.loads((self.out / 'data' / 'channel' / 'current' / 'page-1.json').read_text(encoding='utf-8'))
        meta_v2 = deepcopy(meta_v1)
        meta_v2['publication_id'] = 'pub-v2-refresh-test'
        meta_v2['built_at'] = (NOW + timedelta(minutes=5)).isoformat()
        page1_v2 = deepcopy(page1_v1)
        page1_v2['publication_id'] = 'pub-v2-refresh-test'
        page1_v2['built_at'] = meta_v2['built_at']

        overrides = {}
        page, orig_reqs, _ = self._open(1440, 900, data_override=overrides)
        page.locator('.feed-row[data-id="bbc-world:pr3b-long-blocks"]').click()
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        page.locator('#articleBody [data-art-orig-box].on').wait_for()

        # 1) 同版刷新：零报错，原文框保持正常
        page.locator('#btnRefresh').click()
        page.locator('#toast.on').wait_for()
        self.assertTrue(page.locator('#articleBody [data-art-orig-box].on').is_visible())

        # 2) 换版刷新：触发 publication_id 变更，重开当前篇并干净重置回中文态
        overrides['data/meta.json'] = meta_v2
        overrides['data/channel/current/page-1.json'] = page1_v2
        page.locator('#btnRefresh').click()
        page.wait_for_function(
            '() => document.querySelector("#artLangToggle [data-lang-mode=\'zh\']")?.getAttribute("aria-pressed") === "true"'
        )
        self.assertFalse(page.locator('#articleBody [data-art-orig-box]').evaluate('el => el.classList.contains("on")'))
        # 换版后再点原文依然顺畅命中缓存且无报错
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        page.locator('#articleBody [data-art-orig-box].on').wait_for()
        self.assertEqual(len(orig_reqs), 1)

    # 红队 7：三大既有功能零破坏（中文篇内阅读位置 localStorage 零改写 + 长文目录 + 1/N 灯箱）
    def test_rt7_toc_lightbox_and_read_pos_zero_interference(self):
        page, _, _ = self._open(1440, 900)
        page.locator('.feed-row[data-id="bbc-world:pr3b-long-blocks"]').click()
        page.locator('#articleView.on #btnArtToc:not([hidden])').wait_for()

        # 先滚动中文长文落盘块级阅读位置
        page.evaluate('() => { const b = document.querySelector("#articleBody"); b.scrollTop = 620; b.dispatchEvent(new Event("scroll")); }')
        page.wait_for_timeout(320)
        before_raw = page.evaluate(f'() => localStorage.getItem("{READ_POS_KEY}")')
        self.assertIsNotNone(before_raw, '应已记录中文篇内阅读位置')
        before_map = json.loads(before_raw)
        self.assertIn('bbc-world:pr3b-long-blocks', before_map)

        # 切到原文并滚动阅读原文 -> localStorage 块级记位必须一字未改
        page.locator('#artLangToggle [data-lang-mode="orig"]').click()
        page.locator('#articleBody [data-art-orig-box].on').wait_for()
        page.evaluate('() => { const b = document.querySelector("#articleBody"); b.scrollTop = 120; b.dispatchEvent(new Event("scroll")); }')
        page.wait_for_timeout(320)
        during_raw = page.evaluate(f'() => localStorage.getItem("{READ_POS_KEY}")')
        self.assertEqual(during_raw, before_raw, '切原文与浏览原文期间不得改写中文篇内阅读位置')

        # 切回中文 -> localStorage 仍一字未改，且滚动位恢复回原中文位置
        page.locator('#artLangToggle [data-lang-mode="zh"]').click()
        page.wait_for_timeout(320)
        after_raw = page.evaluate(f'() => localStorage.getItem("{READ_POS_KEY}")')
        self.assertEqual(after_raw, before_raw, '切回中文不得改写中文篇内阅读位置')
        restored_top = page.evaluate('() => document.querySelector("#articleBody").scrollTop')
        self.assertGreater(restored_top, 550, '切回中文应恢复切原文前的中文阅读位置')

        # 长文目录只收录主中文标题，零英文原文标题渗入，跳转正常
        page.locator('#btnArtToc').click()
        page.locator('#tocPanel:not([hidden])').wait_for()
        toc_texts = page.locator('#tocList .toc-item').all_inner_texts()
        self.assertEqual(len(toc_texts), 3)
        self.assertTrue(all('Section' not in t for t in toc_texts), f'英文标题不应渗入目录: {toc_texts}')
        page.locator('#tocList .toc-item').nth(1).click()
        page.locator('#tocPanel').wait_for(state='hidden')

        # 1/N 全文灯箱不受 [data-art-orig-box] 干扰
        page.locator('#articleBody > .art-blocks .b-img img').first.click()
        page.locator('#zoomView.on').wait_for()
        self.assertEqual(page.locator('#zoomCount').inner_text().strip(), '1 / 2')
        page.keyboard.press('Escape')
        page.locator('#zoomView.on').wait_for(state='detached')

    # 红队 8：三主题与手机端 390×844 @ 22px 零横向溢出、底栏零压字、零外部 CDN
    def test_rt8_three_themes_mobile_22px_zero_overflow_and_zero_cdn(self):
        for width, height, scheme, set_22px in (
            (1440, 900, 'light', False),
            (1440, 900, 'dark', False),
            (390, 844, 'light', False),
            (390, 844, 'dark', True),
        ):
            with self.subTest(viewport=f'{width}x{height}', scheme=scheme, font22=set_22px):
                page, _, ext_reqs = self._open(width, height, scheme=scheme)
                page.locator('.feed-row[data-id="bbc-world:pr3b-long-blocks"]').click()
                page.locator('#articleView.on').wait_for()
                if set_22px:
                    page.evaluate('() => { localStorage.setItem("sg_reader_prefs_v1", JSON.stringify({theme:"dark",font:"sys",fontSize:22,lineHeight:"normal",colWidth:"normal"})); }')
                    page.reload()
                    page.wait_for_selector('#app:not([aria-busy])')
                    page.locator('#articleView.on').wait_for()
                page.locator('#artLangToggle [data-lang-mode="orig"]').click()
                page.locator('#articleBody [data-art-orig-box].on').wait_for()

                metrics = page.evaluate('''() => {
                    const body = document.querySelector('#articleBody');
                    const box = document.querySelector('#articleBody [data-art-orig-box]');
                    const dock = document.querySelector('#dDock');
                    const br = body.getBoundingClientRect();
                    const dr = dock.getBoundingClientRect();
                    const boxr = box.getBoundingClientRect();
                    return {
                        docOverflow: document.documentElement.scrollWidth - window.innerWidth,
                        bodyOverflow: body.scrollWidth - body.clientWidth,
                        boxOverflow: box.scrollWidth - box.clientWidth,
                        boxRightOver: boxr.right - br.right,
                        dockOverlapBody: dr.top < br.bottom - 1,
                    };
                }''')
                self.assertLessEqual(metrics['docOverflow'], 0, f'页面横向溢出: {metrics}')
                self.assertLessEqual(metrics['bodyOverflow'], 0, f'正文区横向溢出: {metrics}')
                self.assertLessEqual(metrics['boxOverflow'], 0, f'原文框横向溢出: {metrics}')
                self.assertLessEqual(metrics['boxRightOver'], 1, f'原文框超出正文右边界: {metrics}')
                self.assertFalse(metrics['dockOverlapBody'], f'实底底栏不得压盖正文区: {metrics}')
                self.assertEqual(ext_reqs, [], f'检测到禁止外部请求: {ext_reqs}')


if __name__ == '__main__':
    unittest.main()
