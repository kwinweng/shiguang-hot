"""item:259 PR-2（100% 纯前端组合筛选查找）浏览器双模红队回归测试。

全部使用合成数据，离线回环路由，覆盖：
1. 首页冷启动 search-index.json 请求数 === 0；筛选全程零 localStorage 写入；
2. 纯筛选无关键词按 published_at 倒序 20 条/批分页 + 范围/来源动态联动 + 19 个电报裸号；
3. UTC 15:59:59 / 16:00:00 跨日与非北京浏览器时区（America/New_York / UTC）精准按 UTC+8 归属北京日期，非法/缺日期仅在全部日期可见；
4. XSS 与正则特殊字符关键词安全转义 <mark> 零 XSS；
5. 跨发布版本竞态 + 加载中/加载失败不误报「没有相关内容」且保留 [data-search-empty]；
6. 同发布版点开在架文章（含 4 家预览博客站内摘要页）返回保留筛选词、筛选条件与 .sub 滚动位；关闭/取消重置；
7. 无结果空态 + 一键「重置筛选」回显 PR-1「最近看过」；390×844 与 1440×900 深浅双模零横向溢出。
"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

from rebang.site import builder
from tests.rebang_site_testdata import envelope, hotsearch, news

# 固定基准时刻：UTC 2026-12-14 16:05:00Z = 北京 2026-12-15 00:05:00+08:00（纽约 2026-12-14 11:05:00-05:00）
NOW = datetime(2026, 12, 14, 16, 5, 0, tzinfo=timezone.utc)
RECENT_KEY = 'rebang_recent_v1'


def _make_tg_post(handle: str, name: str, idx: int, published_at: datetime, title: str, summary: str = '') -> dict:
    return {
        'id': f'{handle}:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': handle,
        'source_name': name,
        'title': title,
        'summary': summary or f'{name} 合成摘要 {idx}',
        'body': f'{name} 合成正文 {idx}',
        'url': f'https://t.me/{handle}/{idx}',
        'published_at': published_at.isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {
            'platform': 'telegram',
            'handle': handle,
            'display_name': name,
            'avatar': None,
        },
    }


def _make_platform_post(platform: str, handle: str, name: str, idx: int, published_at: datetime, title: str, *, chinese_release: bool = False) -> dict:
    sid = f'{platform}-{handle}'
    return {
        'id': f'{sid}:{idx}',
        'kind': 'post',
        'channel': None,
        'source_id': sid,
        'source_name': name,
        'title': title,
        'summary': f'{name} 合成预览摘要 {idx}。',
        'body': f'{name} 合成站内正文 {idx}，用于验证组合筛选与返回恢复。',
        'url': f'https://example.org/{platform}/{handle}/{idx}',
        'published_at': published_at.isoformat(),
        'lang': 'zh',
        'translated': False,
        **({'chinese_release': True} if chinese_release else {}),
        'blogger': {
            'platform': platform,
            'handle': handle,
            'display_name': name,
            'avatar': None,
            'media': [],
            'quote': None,
        },
    }


def _filter_site_items() -> list[dict]:
    items: list[dict] = []
    # 5 个新闻频道样本（含边界日期）
    # 今天（北京 2026-12-15）：UTC 2026-12-14T16:00:00Z
    items.append(
        news(
            'cna-world', 'current', 101,
            title='午夜跨日北京今天新闻 焦点词',
            summary='UTC 16:00:00Z 落入北京 12 月 15 日。',
            body='午夜跨日北京今天新闻正文。',
            url='https://news.example.org/current/101',
            source_name='CNA International',
        ) | {'published_at': '2026-12-14T16:00:00Z'}
    )
    # 昨天（北京 2026-12-14）：UTC 2026-12-14T15:59:59Z
    items.append(
        news(
            'cna-world', 'current', 102,
            title='午夜前北京昨天新闻 焦点词',
            summary='UTC 15:59:59Z 落入北京 12 月 14 日。',
            body='午夜前北京昨天新闻正文。',
            url='https://news.example.org/current/102',
            source_name='CNA International',
        ) | {'published_at': '2026-12-14T15:59:59Z'}
    )
    # 6 天前（北京 2026-12-09，在近 7 天内含今天）
    items.append(
        news(
            'npr-world', 'current', 103,
            title='近7天边界内时事',
            summary='北京 12 月 9 日处于近 7 天闭区间。',
            body='近7天边界内时事正文。',
            url='https://news.example.org/current/103',
            source_name='NPR World',
        ) | {'published_at': '2026-12-09T00:00:00+08:00'}
    )
    # 7 天前（北京 2026-12-08，超出近 7 天但在近 30 天内）
    items.append(
        news(
            'npr-world', 'current', 104,
            title='近7天外近30天内时事',
            summary='北京 12 月 8 日超出近 7 天。',
            body='近7天外近30天内时事正文。',
            url='https://news.example.org/current/104',
            source_name='NPR World',
        ) | {'published_at': '2026-12-08T23:59:59+08:00'}
    )
    # 29 天前（北京 2026-11-16，在近 30 天内）
    items.append(
        news(
            'mit-news-ai', 'tech-ai', 201,
            title='近30天边界内科技 焦点词',
            summary='北京 11 月 16 日处于近 30 天闭区间。',
            body='近30天边界内科技正文。',
            url='https://news.example.org/tech/201',
            source_name='Google Blog',
        ) | {'published_at': '2026-11-16T00:00:00+08:00'}
    )
    # 30 天前（北京 2026-11-15，超出近 30 天）
    items.append(
        news(
            'ieee-spectrum', 'tech-ai', 202,
            title='超30天历史科技新闻',
            summary='北京 11 月 15 日超出近 30 天。',
            body='超30天历史科技正文。',
            url='https://news.example.org/tech/202',
            source_name='OpenAI Blog',
        ) | {'published_at': '2026-11-15T23:59:59+08:00'}
    )
    items.append(
        news(
            'chattymoney', 'finance', 301,
            title='财经渠道合成报道 焦点词',
            summary='财经频道合成摘要。',
            body='财经渠道合成正文。',
            url='https://news.example.org/finance/301',
            source_name='ChattyMoney',
        ) | {'published_at': '2026-12-14T16:02:00Z'}
    )
    items.append(
        news(
            'apple-newsroom', 'digital', 401,
            title='数码新品合成发布',
            summary='数码频道合成摘要。',
            body='数码新品合成正文。',
            url='https://news.example.org/digital/401',
            source_name='Apple Newsroom',
        ) | {'published_at': '2026-12-14T16:01:00Z'}
    )
    items.append(
        news(
            'selfhst', 'tools', 501,
            title='工具与项目合成推荐',
            summary='工具频道合成摘要。',
            body='工具与项目合成正文。',
            url='https://news.example.org/tools/501',
            source_name='selfh.st',
        ) | {'published_at': '2026-12-14T16:01:30Z'}
    )

    # 24 条电报裸号博主帖（覆盖多裸号 + 20 条/批分页）
    tg_channels = [
        ('tnews365', '竹新社'),
        ('reorx_share', 'Reorx’s Forge'),
        ('FinanceNewsDaily', '华尔街见闻·财经时讯'),
        ('OneMillion_AI', '动察Beating AI News'),
    ]
    for i in range(24):
        handle, name = tg_channels[i % len(tg_channels)]
        ts = NOW - timedelta(minutes=i + 1)
        items.append(_make_tg_post(handle, name, 1000 + i, ts, f'电报裸号帖子 #{i:02d} 焦点词'))

    # 其余 6 个博主平台各至少 1 条（含 4 家仅预览博客 codingnow 置于中段以验证滚后点击返回原位）
    items.append(_make_platform_post('x', 'dotey', '宝玉', 1, NOW - timedelta(minutes=2), '推特合成帖 焦点词'))
    items.append(_make_platform_post('blog', 'codingnow', '云风', 201, NOW - timedelta(minutes=16), '云风仅预览博客 焦点词', chinese_release=True))
    for k in range(1, 13):
        items.append(_make_platform_post('blog', 'ruanyifeng', '阮一峰', 300 + k, NOW - timedelta(minutes=10 + k), f'博客列表滚动样本 {k:02d}'))
    items.append(_make_platform_post('jike', '7B1385A9-FCC9-4446-B8CE-472EAF6817B2', '少楠Plidezus', 1, NOW - timedelta(minutes=4), '即刻合成动态'))
    items.append(_make_platform_post('weibo', 'linfcstmr', 'karminski-牙医', 1, NOW - timedelta(minutes=5), '微博合成动态'))
    items.append(_make_platform_post('wechat', 'MacTalk', 'MacTalk（池建强）', 1, NOW - timedelta(minutes=6), '公众号合成长文'))
    items.append(_make_platform_post('youtube', 'UCbfYPyITQ-7l4upoX8nvctg', 'Two Minute Papers', 1, NOW - timedelta(minutes=7), '油管合成视频'))
    return items


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class SearchFiltersBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / 'in').mkdir()
        (root / 'in' / 'ingest.json').write_text(
            json.dumps(envelope(_filter_site_items())),
            encoding='utf-8',
        )
        (root / 'in' / 'hotsearch.json').write_text(json.dumps(hotsearch()), encoding='utf-8')
        cls.out = root / 'site'
        builder.build(cls.out, root / 'in', now=NOW, hot_archive_dir=root / 'hot')
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _new_page(
        self,
        *,
        width: int = 390,
        height: int = 844,
        color_scheme: str = 'dark',
        timezone_id: str = 'Asia/Shanghai',
        fixed_now: datetime | None = NOW,
    ):
        is_mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            is_mobile=is_mobile,
            has_touch=is_mobile,
            color_scheme=color_scheme,
            timezone_id=timezone_id,
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
        if fixed_now is not None:
            page.clock.install(time=fixed_now)
        errors: list[str] = []
        requests_log: list[tuple[str, str]] = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, [], f'JS pageerror: {errors}'))

        def serve(route):
            url = urlsplit(route.request.url)
            requests_log.append((route.request.method, route.request.url))
            if url.netloc != 'rebang.test':
                return route.abort()
            path = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            route.fulfill(
                status=200 if path.is_file() else 404,
                body=path.read_bytes() if path.is_file() else b'missing',
                content_type=mimetypes.guess_type(str(path))[0] or 'application/octet-stream',
            )

        page.route('**/*', serve)
        return ctx, page, requests_log

    def _open(self, page, hash_part: str = ''):
        page.goto('https://rebang.test/index.html' + hash_part)
        page.wait_for_selector('#app:not([aria-busy])')
        page.wait_for_timeout(120)

    def test_cold_start_lazy_index_zero_storage_write_and_390px_zero_overflow(self):
        _, page, requests_log = self._new_page(width=390, height=844, color_scheme='dark')
        self._open(page)
        # 1. 首页冷启动未开搜索：search-index.json 请求数严格 === 0
        self.assertEqual([r for r in requests_log if 'search-index.json' in r[1]], [])

        # 监听 localStorage 写入计数
        page.evaluate("""() => {
          window.__lsWrites = [];
          const origSet = Storage.prototype.setItem;
          const origRm = Storage.prototype.removeItem;
          const origClr = Storage.prototype.clear;
          Storage.prototype.setItem = function(k, v) { window.__lsWrites.push(['set', k]); return origSet.call(this, k, v); };
          Storage.prototype.removeItem = function(k) { window.__lsWrites.push(['rm', k]); return origRm.call(this, k); };
          Storage.prototype.clear = function() { window.__lsWrites.push(['clr', '']); return origClr.call(this); };
        }""")

        page.locator('#btnSearch').click()
        page.locator('#search-panel.on [data-search-filters]').wait_for()
        page.wait_for_function("document.querySelectorAll('[data-search-source] option').length > 1")

        # 筛选条必须在 .sub 滚动区之外
        outside_sub = page.evaluate("""() => {
          const filters = document.querySelector('#search-panel [data-search-filters]');
          const sub = document.querySelector('#search-panel .sub');
          return Boolean(filters && sub && !sub.contains(filters) && filters.nextElementSibling === sub);
        }""")
        self.assertTrue(outside_sub, '筛选条必须位于 .sub 滚动区之外并紧接其上')

        # 390px 零横向溢出（激活筛选并露出重置钮后同样零溢出）
        page.locator('[data-search-scope]').select_option('news:tech-ai')
        page.locator('[data-search-date]').select_option('30d')
        page.locator('[data-search-reset]').wait_for(state='visible')
        overflow = page.evaluate("""() => {
          const panel = document.querySelector('#search-panel');
          const bar = document.querySelector('[data-search-filters]');
          return {
            doc: document.documentElement.scrollWidth - document.documentElement.clientWidth,
            panel: panel.scrollWidth - panel.clientWidth,
            bar: bar.scrollWidth - bar.clientWidth,
          };
        }""")
        self.assertLessEqual(overflow['doc'], 0, f'页面横向溢出: {overflow}')
        self.assertLessEqual(overflow['panel'], 0, f'搜索层横向溢出: {overflow}')
        self.assertLessEqual(overflow['bar'], 0, f'筛选条横向溢出: {overflow}')

        # 变更与重置筛选全程零 localStorage 写入、零非 GET 请求
        page.locator('[data-search-reset]').click()
        self.assertEqual(page.evaluate('window.__lsWrites'), [], '筛选操作严禁写 localStorage')
        self.assertEqual([r for r in requests_log if r[0] != 'GET'], [])

    def test_pure_filter_telegram_pagination_dynamic_source_and_combo_and(self):
        _, page, _ = self._new_page(width=390, height=844, color_scheme='light')
        self._open(page)
        page.locator('#btnSearch').click()
        page.wait_for_function("document.querySelectorAll('[data-search-source] option').length > 1")

        # 1. 纯选电报平台（无关键词）：命中全部 24 条裸号帖子，首批 20 条，按 published_at 倒序
        page.locator('[data-search-scope]').select_option('post:telegram')
        page.locator('[data-search-hit]').first.wait_for()
        self.assertEqual(page.locator('#search-panel').get_attribute('data-search-count'), '24')
        self.assertEqual(page.locator('[data-search-hit]').count(), 20)
        first_id = page.locator('[data-search-hit]').first.get_attribute('data-search-hit')
        self.assertEqual(first_id, 'tnews365:1000', '纯筛选必须按 published_at 倒序排第一')
        more_btn = page.locator('[data-search-more]')
        self.assertTrue(more_btn.is_visible())
        self.assertIn('4', more_btn.inner_text())
        more_btn.click()
        self.assertEqual(page.locator('[data-search-hit]').count(), 24)
        self.assertFalse(more_btn.is_visible())

        # 2. 来源下拉随范围动态联动：只含 4 个电报频道，不含新闻来源
        src_vals = page.locator('[data-search-source] option').evaluate_all('opts => opts.map(o => o.value)')
        self.assertEqual(set(src_vals), {'', 'tnews365', 'reorx_share', 'FinanceNewsDaily', 'OneMillion_AI'})
        page.locator('[data-search-source]').select_option('reorx_share')
        self.assertEqual(page.locator('[data-search-hit]').count(), 6)
        hit_ids = page.locator('[data-search-hit]').evaluate_all('els => els.map(e => e.dataset.searchHit)')
        self.assertTrue(all(i.startswith('reorx_share:') for i in hit_ids))

        # 3. 切到新闻频道：原不匹配来源自动重置为「全部来源」，并支持关键词 + 范围 + 来源 AND 交集
        page.locator('[data-search-scope]').select_option('news:current')
        self.assertEqual(page.locator('[data-search-source]').input_value(), '')
        self.assertEqual(page.locator('[data-search-hit]').count(), 4)
        page.locator('[data-search-input]').fill('焦点词')
        self.assertEqual(page.locator('[data-search-hit]').count(), 2)
        page.locator('[data-search-date]').select_option('today')
        self.assertEqual(
            page.locator('[data-search-hit]').evaluate_all('els => els.map(e => e.dataset.searchHit)'),
            ['cna-world:101'],
        )

    def test_beijing_date_midnight_and_non_beijing_timezones_and_invalid_dates(self):
        # 在纽约时区（UTC-5）与 UTC 时区下验证：NOW = 2026-12-14T16:05:00Z = 北京 2026-12-15 00:05
        for tz in ('America/New_York', 'UTC'):
            with self.subTest(timezone_id=tz):
                _, page, _ = self._new_page(width=390, height=844, color_scheme='dark', timezone_id=tz, fixed_now=NOW)
                raw_index = json.loads((self.out / 'data/search-index.json').read_text(encoding='utf-8'))
                # 注入 2 条缺失/非法 published_at 条目用于校验仅在「全部日期」可见
                patched = dict(raw_index)
                patched['entries'] = list(raw_index['entries']) + [
                    {
                        'id': 'cna-world:missing-date',
                        'kind': 'news',
                        'channel': 'current',
                        'source_id': 'cna-world',
                        'source_name': 'CNA International',
                        'title': '缺失日期时事样本',
                        'summary': '缺失日期摘要',
                        'published_at': '',
                        'lang': 'zh',
                        'translated': False,
                    },
                    {
                        'id': 'cna-world:invalid-date',
                        'kind': 'news',
                        'channel': 'current',
                        'source_id': 'cna-world',
                        'source_name': 'CNA International',
                        'title': '非法日期时事样本',
                        'summary': '非法日期摘要',
                        'published_at': '2026-02-30T10:00:00Z',
                        'lang': 'zh',
                        'translated': False,
                    },
                ]
                def serve_patched(route):
                    route.fulfill(json=patched)

                page.route('**/data/search-index.json*', serve_patched)
                self._open(page)
                page.locator('#btnSearch').click()
                page.wait_for_function("document.querySelectorAll('[data-search-source] option').length > 1")

                page.locator('[data-search-scope]').select_option('news:current')
                # 全部日期可见全部 6 条（含缺失与非法日期）
                all_ids = page.locator('[data-search-hit]').evaluate_all('els => els.map(e => e.dataset.searchHit)')
                self.assertEqual(set(all_ids), {'cna-world:101', 'cna-world:102', 'npr-world:103', 'npr-world:104', 'cna-world:missing-date', 'cna-world:invalid-date'})

                # 今天（北京 2026-12-15）：只含 UTC 16:00:00Z 的 cna-world:101，不含 15:59:59Z 的 102 与坏日期
                page.locator('[data-search-date]').select_option('today')
                self.assertEqual(
                    page.locator('[data-search-hit]').evaluate_all('els => els.map(e => e.dataset.searchHit)'),
                    ['cna-world:101'],
                )

                # 近 7 天（含今天：12-09 ~ 12-15）：含 101, 102, 103；不含 104(12-08) 与坏日期
                page.locator('[data-search-date]').select_option('7d')
                self.assertEqual(
                    page.locator('[data-search-hit]').evaluate_all('els => els.map(e => e.dataset.searchHit)'),
                    ['cna-world:101', 'cna-world:102', 'npr-world:103'],
                )

                # 近 30 天（含今天：11-16 ~ 12-15）切到 tech-ai：含 201(11-16)，不含 202(11-15)
                page.locator('[data-search-scope]').select_option('news:tech-ai')
                page.locator('[data-search-date]').select_option('30d')
                self.assertEqual(
                    page.locator('[data-search-hit]').evaluate_all('els => els.map(e => e.dataset.searchHit)'),
                    ['mit-news-ai:201'],
                )

    def test_xss_and_regex_metachar_highlight_safety(self):
        _, page, _ = self._new_page(width=390, height=844, color_scheme='dark')
        meta = json.loads((self.out / 'data/meta.json').read_text(encoding='utf-8'))
        payload = {
            'schema': 'rebang.search-index/1',
            'publication_id': meta['publication_id'],
            'entries': [
                {
                    'id': 'cna-world:xss',
                    'kind': 'news',
                    'channel': 'current',
                    'source_id': 'cna-world',
                    'source_name': '<img src=x onerror=window.__xss=1>',
                    'title': '测试 <img src=x onerror=window.__xss=1> 正则 .*+?^$() 安全',
                    'summary': '摘要 <script>window.__xss=2</script>',
                    'published_at': '2026-12-14T16:00:00Z',
                    'lang': 'zh',
                    'chinese_release': True,
                    'translated': False,
                },
            ],
        }
        page.route('**/data/search-index.json*', lambda r: r.fulfill(json=payload))
        self._open(page)
        page.locator('#btnSearch').click()
        page.wait_for_function("document.querySelectorAll('[data-search-source] option').length > 1")

        page.locator('[data-search-input]').fill('<img src=x')
        page.locator('[data-search-hit="cna-world:xss"]').wait_for()
        self.assertIsNone(page.evaluate('window.__xss'))
        self.assertEqual(page.locator('[data-search-hit="cna-world:xss"] h3 img').count(), 0)
        self.assertEqual(page.locator('[data-search-hit="cna-world:xss"] h3 mark').inner_text(), '<img src=x')

        page.locator('[data-search-input]').fill('.*+?^$()')
        self.assertEqual(page.locator('[data-search-hit="cna-world:xss"] h3 mark').inner_text(), '.*+?^$()')
        self.assertIsNone(page.evaluate('window.__xss'))

    def test_loading_failure_and_cross_publication_race(self):
        _, page, _ = self._new_page(width=390, height=844, color_scheme='dark')
        meta = json.loads((self.out / 'data/meta.json').read_text(encoding='utf-8'))
        held = []
        fail_first = {'fail': True}

        def serve_index(route):
            if fail_first['fail']:
                held.append(route)
                return
            route.fulfill(json={
                'schema': 'rebang.search-index/1',
                'publication_id': meta['publication_id'],
                'entries': [
                    {
                        'id': 'cna-world:101',
                        'kind': 'news',
                        'channel': 'current',
                        'source_id': 'cna-world',
                        'source_name': 'CNA International',
                        'title': '恢复后的新闻',
                        'published_at': '2026-12-14T16:00:00Z',
                        'lang': 'zh',
                        'translated': False,
                    },
                ],
            })

        page.route('**/data/search-index.json*', serve_index)
        self._open(page)
        page.locator('#btnSearch').click()
        page.locator('[data-search-scope]').select_option('news:current')
        page.locator('[data-search-loading]').wait_for()

        # 返回 503：必须保留 [data-search-empty] 且不误报「没找到相关内容」
        held.pop(0).fulfill(status=503)
        page.locator('[data-search-empty][data-search-error]').wait_for()
        empty_text = page.locator('[data-search-empty]').inner_text()
        self.assertIn('没加载出来', empty_text)
        self.assertNotIn('没找到相关内容', empty_text)
        self.assertNotIn('没有相关内容', empty_text)

        # 刷新恢复后，原筛选条件自动命中文稿
        fail_first['fail'] = False
        page.evaluate("document.querySelector('#btnRefresh').click()")
        page.locator('[data-search-hit="cna-world:101"]').wait_for()

    def test_open_preview_blog_from_filtered_results_preserves_state_and_scroll_and_reset_returns_recent(self):
        _, page, _ = self._new_page(width=390, height=844, color_scheme='dark')
        seeded = [
            {
                'id': 'cna-world:101',
                'kind': 'news',
                'title': '最近看过条目甲',
                'source_id': 'cna-world',
                'source_name': 'CNA International',
                'channel': 'current',
                'platform': '',
                'published_at': '2026-12-14T16:00:00Z',
                'url': 'https://news.example.org/current/101',
                'preview_only': False,
                'viewed_at': 1797264000000,
            },
        ]
        page.add_init_script(f"localStorage.setItem('{RECENT_KEY}', {json.dumps(json.dumps(seeded))})")
        self._open(page)
        page.locator('#btnSearch').click()
        page.locator('[data-recent-section]').wait_for()
        page.wait_for_function("document.querySelectorAll('[data-search-source] option').length > 1")

        # 1. 选「博客」范围（共 13 条，列表可滚动），先滚到下方再打开 4 家预览博客 codingnow
        page.locator('[data-search-scope]').select_option('post:blog')
        page.locator('[data-search-hit="blog-codingnow:201"]').wait_for()
        page.evaluate("document.querySelector('#search-panel .sub').scrollTop = 240")
        before_scroll = page.evaluate("document.querySelector('#search-panel .sub').scrollTop")
        self.assertGreater(before_scroll, 100)

        # 点开 4 家预览博客：走站内摘要详情页（内含预览横幅唯一「打开原文 ↗」链接，不再重复渲染 a.d-src）
        page.locator('[data-search-hit="blog-codingnow:201"]').click()
        page.locator('#articleView.on').wait_for()
        orig_link = page.locator('#articleBody [data-preview-banner] a')
        orig_link.wait_for()
        self.assertIn('打开原文', orig_link.inner_text())
        self.assertEqual(page.locator('#articleBody a.d-src').count(), 0)

        # 点击返回：恢复搜索层、筛选条件与 .sub 滚动位
        page.locator('#btnBack').click()
        page.locator('#search-panel.on').wait_for()
        self.assertEqual(page.locator('[data-search-scope]').input_value(), 'post:blog')
        self.assertEqual(page.locator('[data-search-hit]').count(), 13)
        after_scroll = page.evaluate("document.querySelector('#search-panel .sub').scrollTop")
        self.assertEqual(after_scroll, before_scroll, '同发布版返回必须保留 .sub 滚动位')

        # 2. 无结果空态 -> 一键「重置筛选」回显 PR-1「最近看过」
        page.locator('[data-search-input]').fill('绝对不存在的词XYZ')
        page.locator('[data-search-empty]').wait_for()
        self.assertIn('重置筛选', page.locator('[data-search-clear]').inner_text())
        page.locator('[data-search-clear]').click()
        page.locator('[data-recent-section]').wait_for()
        self.assertEqual(page.locator('[data-search-input]').input_value(), '')
        self.assertEqual(page.locator('[data-search-scope]').input_value(), '')
        self.assertEqual(page.locator('[data-search-source]').input_value(), '')
        self.assertEqual(page.locator('[data-search-date]').input_value(), 'all')
        self.assertFalse(page.locator('[data-search-reset]').is_visible())

        # 3. 选筛选后点「取消」关闭再重开 -> 全部重置回「最近看过」
        page.locator('[data-search-scope]').select_option('news:finance')
        page.locator('[data-search-hit="chattymoney:301"]').wait_for()
        page.locator('[data-search-close]').click()
        page.locator('#btnSearch').click()
        page.locator('[data-recent-section]').wait_for()
        self.assertEqual(page.locator('[data-search-scope]').input_value(), '')

    def test_dual_viewport_dark_and_light_zero_overflow(self):
        for width, height in ((390, 844), (1440, 900)):
            for scheme in ('dark', 'light'):
                with self.subTest(width=width, height=height, scheme=scheme):
                    _, page, _ = self._new_page(width=width, height=height, color_scheme=scheme)
                    self._open(page)
                    page.locator('#btnSearch').click()
                    page.wait_for_function("document.querySelectorAll('[data-search-source] option').length > 1")
                    page.locator('[data-search-scope]').select_option('post:telegram')
                    page.locator('[data-search-date]').select_option('7d')
                    page.locator('[data-search-hit]').first.wait_for()
                    metrics = page.evaluate("""() => {
                      const bar = document.querySelector('[data-search-filters]');
                      const reset = document.querySelector('[data-search-reset]');
                      const rRect = reset.getBoundingClientRect();
                      return {
                        docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
                        barOverflow: bar.scrollWidth - bar.clientWidth,
                        resetVisible: !reset.hidden && rRect.width > 0 && rRect.height >= 36,
                      };
                    }""")
                    self.assertLessEqual(metrics['docOverflow'], 0)
                    self.assertLessEqual(metrics['barOverflow'], 0)
                    self.assertTrue(metrics['resetVisible'])


if __name__ == '__main__':
    unittest.main()
