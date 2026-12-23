"""item:933 电报详情页先图后文 + 解除桌面/平板 420px 压扁限高 4 视口 Playwright Chromium E2E 测试（100% 合成离线夹具）。

覆盖 5 组视口/主题矩阵：
- 1440×900 浅色（桌面三栏）
- 1440×900 深色（桌面三栏 + Aa 三档栏宽 580/680/780）
- 820×1180 深色（平板极窄导轨三栏）
- 390×844 深色（手机竖屏单列）
- 844×390 深色（手机横屏矮屏双栏）

核心验证：
1. 电报详情页（无 blocks）600×800 竖版信息图：图片严格排在正文之前；桌面 1440×900 以自然清晰 600×800 展示（不再被 420px 压成 315×420）；平板 820×1180 按栏宽自然比例展示（> 460px 高）；横屏矮屏 844×390 仍保留高度上限（≤ 220px）不撑破屏；点击封面正常打开灯箱并支持 Escape 关闭。
2. 电报 320×240 小图：不强行放大超过原宽（避免发糊），保持先图后文。
3. 电报 1200×1600 超宽竖图：在 --reader-maxw 栏宽内自然比例缩放，0 横向溢出。
4. X 短帖（无 blocks）：严格保留「先正文再图片」原顺序。
5. 5 频道新闻带竖版封面：不受 420px 压扁限制，零回归。
6. 与 item:919 详情页模块左边缘对齐、划词复制（userSelect === 'text' + Selection API）兼容零回归，全程 0 JS 报错、0 横向溢出。
"""
from __future__ import annotations

import io
import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from PIL import Image

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

from rebang.site import builder

NOW = datetime(2026, 12, 23, 14, 0, tzinfo=timezone.utc)  # 北京时间 2026-12-23 22:00


def _write_synth_img(path: Path, fmt: str, size: tuple[int, int], color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new('RGB', size, color)
    buf = io.BytesIO()
    im.save(buf, format=fmt, **({'quality': 90} if fmt == 'JPEG' else {}))
    path.write_bytes(buf.getvalue())


def _build_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir = root / 'site'
    media_root = root / 'media_src'

    # 真实离线光栅图：600x800 竖版信息图(.jpg)、320x240 小图(.jpg)、1200x1600 大竖图(.png)、600x800 新闻封面(.jpg)、640x360 X 图(.jpg)
    p_info = media_root / 'media/tnews365/933_info.jpg'
    p_small = media_root / 'media/tnews365/933_small.jpg'
    p_large = media_root / 'media/tnews365/933_large.png'
    p_news = media_root / 'media/bbc/933_news.jpg'
    p_x = media_root / 'media/x/933_x.jpg'

    _write_synth_img(p_info, 'JPEG', (600, 800), (35, 72, 118))
    _write_synth_img(p_small, 'JPEG', (320, 240), (70, 110, 82))
    _write_synth_img(p_large, 'PNG', (1200, 1600), (112, 56, 72))
    _write_synth_img(p_news, 'JPEG', (600, 800), (62, 68, 92))
    _write_synth_img(p_x, 'JPEG', (640, 360), (90, 74, 52))

    news = [
        {
            'id': 'bbc-world:933-portrait-news',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'bbc-world',
            'source_name': '合成国际新闻',
            'title': '合成新闻：带 600×800 竖版图表封面的测试报道',
            'summary': '这是五频道新闻详情页的合成正文段落，用于验证新闻详情封面图同样解除桌面 420px 压扁限制且不产生横向溢出。',
            'body': '这是五频道新闻详情页的合成正文段落，用于验证新闻详情封面图同样解除桌面 420px 压扁限制且不产生横向溢出。',
            'url': 'https://example.test/news/933-portrait',
            'published_at': '2026-12-23T13:30:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'image_local': {'path': str(p_news), 'rel': 'media/bbc/933_news.jpg', 'width': 600, 'height': 800},
        },
    ]

    long_tail = '。'.join([
        '这是电报详情页位于配图下方的详细正文内容，长度超过两百八十字以便点击卡片直接进入书页详情阅读器',
        '桌面端 600×800 竖版信息图应按自然清晰比例渲染而非被 420px 限高压扁成 315×420',
        '同时验证电报平台正文支持完整划词复制并与头部标题对齐',
        '补充一段可读文本确保字数充足且跨端排版稳定零横向溢出',
        '再补充一段关于上游原图直存与旧缓存兼容的说明文字，确保列表自动归类到长文可点击打开详情页',
        '最后一段用于验证图片和正文之间的自然间距以及文末打开原文按钮对齐',
    ]) + '。'

    posts = [
        {
            'id': 'tnews365:933-infographic',
            'kind': 'post',
            'channel': None,
            'source_id': 'tnews365',
            'source_name': '科技电报',
            'title': '电报竖版信息图：600×800 完整清晰展示测试',
            'summary': long_tail[:120],
            'body': f'【电报竖版信息图：600×800 完整清晰展示测试】\n{long_tail}',
            'url': 'https://t.me/tnews365/93301',
            'published_at': '2026-12-23T13:50:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'image_local': {'path': str(p_info), 'rel': 'media/tnews365/933_info.jpg', 'width': 600, 'height': 800},
            'tg': {'views': 4200},
            'blogger': {
                'platform': 'telegram',
                'handle': 'tnews365',
                'display_name': '科技电报',
                'avatar': None,
            },
        },
        {
            'id': 'tnews365:933-small',
            'kind': 'post',
            'channel': None,
            'source_id': 'tnews365',
            'source_name': '科技电报',
            'title': '电报小图测试：320×240 不得强行放大发糊',
            'summary': long_tail[:120],
            'body': f'【电报小图测试：320×240 不得强行放大发糊】\n{long_tail}',
            'url': 'https://t.me/tnews365/93302',
            'published_at': '2026-12-23T13:40:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'image_local': {'path': str(p_small), 'rel': 'media/tnews365/933_small.jpg', 'width': 320, 'height': 240},
            'tg': {'views': 1800},
            'blogger': {
                'platform': 'telegram',
                'handle': 'tnews365',
                'display_name': '科技电报',
                'avatar': None,
            },
        },
        {
            'id': 'tnews365:933-large',
            'kind': 'post',
            'channel': None,
            'source_id': 'tnews365',
            'source_name': '科技电报',
            'title': '电报超宽竖图测试：1200×1600 贴合阅读栏宽',
            'summary': long_tail[:120],
            'body': f'【电报超宽竖图测试：1200×1600 贴合阅读栏宽】\n{long_tail}',
            'url': 'https://t.me/tnews365/93303',
            'published_at': '2026-12-23T13:35:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'image_local': {'path': str(p_large), 'rel': 'media/tnews365/933_large.png', 'width': 1200, 'height': 1600},
            'tg': {'views': 2600},
            'blogger': {
                'platform': 'telegram',
                'handle': 'tnews365',
                'display_name': '科技电报',
                'avatar': None,
            },
        },
        {
            'id': 'x-933:1',
            'kind': 'post',
            'channel': None,
            'source_id': 'x-933',
            'source_name': '合成推特博主',
            'title': '',
            'summary': long_tail[:120],
            'body': f'这是非电报平台推特长帖正文（无 blocks），必须严格保持先正文再媒体的原有阅读顺序。{long_tail}',
            'url': 'https://x.com/syn933/status/9330001',
            'published_at': '2026-12-23T13:20:00+08:00',
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
            'chinese_release': True,
            'blogger': {
                'platform': 'x',
                'handle': 'syn933',
                'display_name': '合成推特博主',
                'avatar': None,
                'media': [{
                    'type': 'image',
                    'url': 'https://pbs.twimg.com/media/933_x.jpg',
                    'local': {'path': str(p_x), 'rel': 'media/x/933_x.jpg', 'width': 640, 'height': 360},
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
            }, ensure_ascii=False),
            encoding='utf-8',
        )
    (in_dir / 'hotsearch.json').write_text(
        json.dumps({'schema': 'rebang.hotsearch/1', 'generated_at': NOW.isoformat(), 'providers': []}),
        encoding='utf-8',
    )

    with mock.patch.object(builder, '_run_archive', lambda items, out_dir, report: None):
        builder.build(
            out_dir,
            in_dir,
            now=NOW,
            hot_archive_dir=root / 'hot-arch',
            brief_archive_dir=root / 'brief-arch',
        )
    return out_dir


@unittest.skipIf(sync_playwright is None, 'playwright not installed')
class TestNews933TgImgFirstBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.site_dir = _build_fixture_site(Path(cls._tmp.name))
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls._tmp.cleanup()

    def _route(self, route):
        url = route.request.url
        parts = urlsplit(url)
        if parts.netloc != 'rebang.test':
            route.abort()
            return
        rel = unquote(parts.path.lstrip('/')) or 'index.html'
        target = (self.site_dir / rel).resolve()
        if not target.is_relative_to(self.site_dir.resolve()) or not target.is_file():
            route.fulfill(status=404, body='not found')
            return
        ctype, _ = mimetypes.guess_type(str(target))
        route.fulfill(status=200, content_type=ctype or 'application/octet-stream', body=target.read_bytes())

    def _new_page(self, width: int, height: int, *, scheme: str, mobile: bool):
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            color_scheme=scheme,
            is_mobile=mobile,
            has_touch=mobile,
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        page.set_default_timeout(8000)
        page.clock.set_fixed_time(NOW)
        errors: list[str] = []
        page.on('pageerror', lambda e: errors.append(f'pageerror: {e}'))
        page.on('console', lambda m: errors.append(f'console.{m.type}: {m.text}') if m.type == 'error' else None)
        ctx.route('**/*', self._route)
        page.goto('https://rebang.test/index.html', wait_until='domcontentloaded')
        page.wait_for_selector('#app:not([aria-busy])')
        page.evaluate(f"localStorage.setItem('sg_reader_prefs_v1', JSON.stringify({{theme: {json.dumps(scheme)}}}))")
        page.reload(wait_until='domcontentloaded')
        page.wait_for_selector('#app:not([aria-busy])')
        return page, errors

    def _wait_img_loaded(self, page, selector: str):
        page.wait_for_selector(selector, state='visible')
        page.wait_for_function(
            """sel => {
                const el = document.querySelector(sel);
                return Boolean(el && el.complete && el.naturalWidth > 0 && el.naturalHeight > 0);
            }""",
            arg=selector,
        )

    def _open_item_by_hash(self, page, item_id: str, wait_selector: str = '#articleView.on #articleBody'):
        page.evaluate(f"location.hash = '#/item/' + encodeURIComponent({json.dumps(item_id)})")
        page.wait_for_selector(wait_selector, state='visible')

    def test_tg_img_first_natural_cover_and_regressions_across_viewports(self):
        matrix = (
            (1440, 900, False, 'light'),
            (1440, 900, False, 'dark'),
            (820, 1180, False, 'dark'),
            (390, 844, True, 'dark'),
            (844, 390, True, 'dark'),
        )
        for w, h, mobile, scheme in matrix:
            label = f'{w}x{h}-{scheme}'
            is_landscape_short = w > h and h <= 520
            with self.subTest(case=label):
                page, errors = self._new_page(w, h, scheme=scheme, mobile=mobile)
                self.assertLessEqual(page.evaluate('document.documentElement.scrollWidth'), w, f'{label}: 初始横向溢出')

                # ===== 1. 电报 600×800 竖版信息图：先图后文 + 自然比例（不压扁 420px）+ 灯箱 + 对齐 + 划词 =====
                self._open_item_by_hash(page, 'tnews365:933-infographic', '#articleView.on #articleBody [data-id="tnews365:933-infographic"]')
                self._wait_img_loaded(page, '#articleBody .tg-detail img.cover')

                info = page.evaluate("""() => {
                    const art = document.querySelector('#articleBody .tg-detail');
                    const img = art.querySelector('img.cover');
                    const body = art.querySelector('.t-body');
                    const hd = art.querySelector('.hd');
                    const title = art.querySelector('.b-title');
                    const srcBtn = document.querySelector('#articleBody a.d-src');
                    const ir = img.getBoundingClientRect();
                    const br = body.getBoundingClientRect();
                    const ar = art.getBoundingClientRect();
                    const hr = hd.getBoundingClientRect();
                    const tr = title.getBoundingClientRect();
                    const sr = srcBtn.getBoundingClientRect();
                    const cs = getComputedStyle(body);
                    return {
                        imgBeforeBodyDom: Boolean(img.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING),
                        img: {x: ir.left, y: ir.top, bottom: ir.bottom, w: ir.width, h: ir.height, nw: img.naturalWidth, nh: img.naturalHeight},
                        body: {x: br.left, y: br.top, w: br.width, userSelect: cs.userSelect},
                        art: {x: ar.left, right: ar.right, w: ar.width},
                        hdX: hr.left,
                        titleX: tr.left,
                        srcX: sr.left,
                        srcRight: sr.right,
                        scrollW: document.documentElement.scrollWidth,
                    };
                }""")
                self.assertTrue(info['imgBeforeBodyDom'], f'{label}: DOM 中电报图片必须在正文之前')
                self.assertLessEqual(info['img']['bottom'], info['body']['y'] + 1.5, f'{label}: 视觉上电报图片必须在正文之前: {info}')
                self.assertEqual((info['img']['nw'], info['img']['nh']), (600, 800))
                self.assertLessEqual(info['scrollW'], w, f'{label}: 详情页出现横向溢出')

                # 比例保持 3:4（0.75），零压扁畸变
                ratio = info['img']['w'] / info['img']['h']
                self.assertAlmostEqual(ratio, 0.75, delta=0.02, msg=f'{label}: 宽高比被破坏: {info["img"]}')

                if w >= 1024 and not is_landscape_short:
                    # 桌面 1440×900：600×800 自然展示，绝不被 420px 压扁成 315×420
                    self.assertGreaterEqual(info['img']['w'], 595, f'{label}: 桌面 600×800 被错误缩小: {info["img"]}')
                    self.assertLessEqual(info['img']['w'], 605, f'{label}: 桌面 600×800 不得放大超原宽: {info["img"]}')
                    self.assertGreaterEqual(info['img']['h'], 795, f'{label}: 桌面 600×800 被限高压扁: {info["img"]}')
                    self.assertLessEqual(info['img']['h'], 805, f'{label}: 桌面 600×800 高度异常: {info["img"]}')

                    # 桌面深色额外实测 Aa 三档栏宽（narrow 580 / wide 780 / normal 680）
                    if scheme == 'dark':
                        page.locator('#btnArtAa').click()
                        page.locator('#aaPopover').wait_for(state='visible')
                        page.locator('#aaPopover [data-aa-width="narrow"]').click()
                        narrow_box = page.locator('#articleBody .tg-detail img.cover').bounding_box()
                        self.assertLessEqual(narrow_box['width'], 582, f'{label}: narrow 栏宽应约束 600px 图到 <=580px: {narrow_box}')
                        self.assertAlmostEqual(narrow_box['width'] / narrow_box['height'], 0.75, delta=0.02)

                        page.locator('#aaPopover [data-aa-width="wide"]').click()
                        wide_box = page.locator('#articleBody .tg-detail img.cover').bounding_box()
                        self.assertLessEqual(wide_box['width'], 605, f'{label}: wide 栏宽不得强拉 600px 图到 780px: {wide_box}')
                        self.assertGreaterEqual(wide_box['height'], 795)

                        page.locator('#aaPopover [data-aa-width="normal"]').click()
                        page.keyboard.press('Escape')
                elif w >= 768 and not is_landscape_short:
                    # 平板 820×1180：解除 420px 限制，贴合阅读栏宽自然展示（高度应显著 > 420px）
                    self.assertGreater(info['img']['h'], 460, f'{label}: 平板竖图仍被 420px 压扁: {info["img"]}')
                    self.assertLessEqual(info['img']['w'], info['art']['w'] + 1.5)
                elif is_landscape_short:
                    # 横屏矮屏 844×390：保留 max-height:min(220px,50dvh) 保护矮屏
                    self.assertLessEqual(info['img']['h'], min(220, h * 0.5) + 4, f'{label}: 横屏矮屏限高失效: {info["img"]}')
                else:
                    # 手机竖屏 390×844：贴合单列宽，完整 3:4 展示
                    self.assertGreater(info['img']['h'], 420, f'{label}: 手机竖屏 600×800 高度异常: {info["img"]}')
                    self.assertLessEqual(info['img']['w'], info['art']['w'] + 1.5)

                # item:919 左边缘对齐与划词复制零回归
                self.assertAlmostEqual(info['img']['x'], info['art']['x'], delta=1.5, msg=f'{label}: 图片左缘与阅读列不齐')
                self.assertAlmostEqual(info['hdX'], info['art']['x'], delta=1.5)
                self.assertAlmostEqual(info['titleX'], info['art']['x'], delta=1.5)
                self.assertAlmostEqual(info['body']['x'], info['art']['x'], delta=1.5)
                self.assertAlmostEqual(info['srcX'], info['art']['x'], delta=1.5)
                self.assertAlmostEqual(info['srcRight'], info['art']['right'], delta=1.5)
                self.assertEqual(info['body']['userSelect'], 'text', f'{label}: 详情页划词复制回归')
                selected = page.evaluate("""() => {
                    const el = document.querySelector('#articleBody .tg-detail .t-body');
                    const r = document.createRange();
                    r.selectNodeContents(el);
                    const s = window.getSelection();
                    s.removeAllRanges();
                    s.addRange(r);
                    const out = s.toString().trim();
                    s.removeAllRanges();
                    return out;
                }""")
                self.assertIn('位于配图下方的详细正文', selected)

                # 点击电报封面正常唤起灯箱，Escape 关闭灯箱不关详情页
                page.locator('#articleBody .tg-detail img.cover').click()
                page.wait_for_selector('#zoomView.on #zoomStage img')
                self.assertTrue(page.locator('#zoomStage img').get_attribute('src').endswith('media/tnews365/933_info.jpg'))
                page.keyboard.press('Escape')
                page.wait_for_selector('#zoomView.on', state='detached')
                self.assertEqual(page.locator('#articleView.on').count(), 1)

                # ===== 2. 电报 320×240 小图：先图后文 + 不强行放大发糊 =====
                self._open_item_by_hash(page, 'tnews365:933-small', '#articleView.on #articleBody [data-id="tnews365:933-small"]')
                self._wait_img_loaded(page, '#articleBody .tg-detail img.cover')
                small = page.evaluate("""() => {
                    const art = document.querySelector('#articleBody .tg-detail');
                    const img = art.querySelector('img.cover');
                    const body = art.querySelector('.t-body');
                    const ir = img.getBoundingClientRect();
                    const br = body.getBoundingClientRect();
                    return {w: ir.width, h: ir.height, bottom: ir.bottom, bodyY: br.top, scrollW: document.documentElement.scrollWidth};
                }""")
                self.assertLessEqual(small['bottom'], small['bodyY'] + 1.5, f'{label}: 小图电报应先图后文')
                self.assertLessEqual(small['w'], 324, f'{label}: 320px 小图被错误拉大发糊: {small}')
                self.assertLessEqual(small['h'], 244, f'{label}: 240px 小图高度异常: {small}')
                self.assertLessEqual(small['scrollW'], w)

                # ===== 3. 电报 1200×1600 大竖图：在 --reader-maxw 内自然缩放，0 溢出 =====
                self._open_item_by_hash(page, 'tnews365:933-large', '#articleView.on #articleBody [data-id="tnews365:933-large"]')
                self._wait_img_loaded(page, '#articleBody .tg-detail img.cover')
                large = page.evaluate("""() => {
                    const art = document.querySelector('#articleBody .tg-detail');
                    const img = art.querySelector('img.cover');
                    const ir = img.getBoundingClientRect();
                    const ar = art.getBoundingClientRect();
                    return {w: ir.width, h: ir.height, artW: ar.width, scrollW: document.documentElement.scrollWidth};
                }""")
                self.assertLessEqual(large['w'], large['artW'] + 1.5, f'{label}: 大图超出阅读栏宽: {large}')
                self.assertAlmostEqual(large['w'] / large['h'], 0.75, delta=0.02, msg=f'{label}: 大图比例变形: {large}')
                self.assertLessEqual(large['scrollW'], w, f'{label}: 大图导致横向溢出')
                if w >= 1024 and not is_landscape_short:
                    self.assertGreater(large['h'], 850, f'{label}: 桌面 1200×1600 应铺满 680px 栏宽 (~906px 高): {large}')

                # ===== 4. 非电报无 blocks 短帖（推特）：严格保留先正文再图片原顺序 =====
                self._open_item_by_hash(page, 'x-933:1', '#articleView.on #articleBody [data-id="x-933:1"]')
                self._wait_img_loaded(page, '#articleBody .tweet .media-grid img')
                x_info = page.evaluate("""() => {
                    const art = document.querySelector('#articleBody .tweet');
                    const body = art.querySelector('.t-body');
                    const grid = art.querySelector('.media-grid');
                    const br = body.getBoundingClientRect();
                    const gr = grid.getBoundingClientRect();
                    return {
                        bodyBeforeMediaDom: Boolean(body.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING),
                        bodyBottom: br.bottom,
                        gridTop: gr.top,
                        scrollW: document.documentElement.scrollWidth,
                    };
                }""")
                self.assertTrue(x_info['bodyBeforeMediaDom'], f'{label}: X 帖子必须保留先正文后媒体')
                self.assertLessEqual(x_info['bodyBottom'], x_info['gridTop'] + 1.5, f'{label}: X 帖子视觉顺序异常: {x_info}')
                self.assertLessEqual(x_info['scrollW'], w)

                # ===== 5. 5 频道新闻竖版封面：解除 420px 压扁且 0 溢出 =====
                self._open_item_by_hash(page, 'bbc-world:933-portrait-news', '#articleView.on #articleBody h3.art-title')
                self._wait_img_loaded(page, '#articleBody img.cover')
                news_info = page.evaluate("""() => {
                    const img = document.querySelector('#articleBody img.cover');
                    const text = document.querySelector('#articleBody .art-text');
                    const ir = img.getBoundingClientRect();
                    const tr = text.getBoundingClientRect();
                    return {w: ir.width, h: ir.height, imgBottom: ir.bottom, textTop: tr.top, scrollW: document.documentElement.scrollWidth};
                }""")
                self.assertLessEqual(news_info['imgBottom'], news_info['textTop'] + 1.5)
                self.assertAlmostEqual(news_info['w'] / news_info['h'], 0.75, delta=0.02)
                self.assertLessEqual(news_info['scrollW'], w)
                if w >= 1024 and not is_landscape_short:
                    self.assertGreaterEqual(news_info['h'], 795, f'{label}: 新闻竖版封面桌面端应自然展示: {news_info}')

                self.assertEqual(errors, [], f'{label}: 存在控制台或页面报错: {errors}')


if __name__ == '__main__':
    unittest.main()
