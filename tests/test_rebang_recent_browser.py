"""item:259 PR-1（本机「最近看过 ≤50 篇」）浏览器双模红队回归测试。

全部使用合成数据，离线回环路由，覆盖 390×844 与 1440×900 深浅双模、
4 家仅预览博客点击与 Enter 记录、索引加载中/失败不误标归档、到货原地 patch
零重建不跳滚动与焦点、严格 URL 与 XSS 防护、跨标签重读合并及写盘失败 toast。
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

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
RECENT_KEY = 'rebang_recent_v1'


def _recent_site_items() -> list[dict]:
    items: list[dict] = []
    for n in range(1, 6):
        items.append(
            news(
                'cna-world',
                'current',
                n,
                minutes=n * 10,
                title=f'合成新闻条目 {n}',
                summary=f'合成新闻摘要 {n}。',
                body=f'合成新闻正文 {n}，仅用于最近看过端到端回归测试。',
                url=f'https://news.example.org/item/{n}',
                source_name='合成新闻源',
            )
        )
    # 无标题 X 博主帖：检验摘要首段兜底
    items.append({
        'id': 'x-dotey:101',
        'kind': 'post',
        'channel': None,
        'source_id': 'x-dotey',
        'source_name': 'X',
        'title': '',
        'summary': 'https://t.co/demo 合成无标题博主摘要首段用于兜底显示。\n第二段不进入最近看过标题。',
        'body': '合成无标题博主完整正文。',
        'url': 'https://x.com/dotey/status/101',
        'published_at': (NOW - timedelta(minutes=15)).isoformat(),
        'lang': 'zh',
        'translated': False,
        'blogger': {
            'platform': 'x',
            'handle': 'dotey',
            'display_name': 'dotey',
            'avatar': None,
            'verified': True,
            'metrics': {'reply': 2, 'repost': 3, 'like': 8},
            'media': [],
            'quote': None,
        },
    })
    # 4 家仅预览博客之一（codingnow），带公开标记与安全原文链接
    items.append({
        'id': 'blog-codingnow:201',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-codingnow',
        'source_name': '云风的 BLOG',
        'title': '合成仅预览博客文章',
        'summary': '合成仅预览博客摘要。',
        'body': '合成仅预览博客预览正文。',
        'url': 'https://blog.codingnow.example.org/2026/12/demo.html',
        'published_at': (NOW - timedelta(minutes=25)).isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
        'blogger': {
            'platform': 'blog',
            'handle': 'codingnow',
            'display_name': '云风',
            'avatar': None,
            'media': [],
            'quote': None,
        },
    })
    # 另一家仅预览博客（1q43）用于键盘 Enter 触发测试
    items.append({
        'id': 'blog-1q43:202',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-1q43',
        'source_name': '1q43 博客',
        'title': '合成仅预览键盘测试文章',
        'summary': '合成仅预览键盘测试摘要。',
        'body': '合成仅预览键盘测试正文。',
        'url': 'https://1q43.example.org/post/202',
        'published_at': (NOW - timedelta(minutes=30)).isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
        'blogger': {
            'platform': 'blog',
            'handle': '1q43',
            'display_name': '1q43',
            'avatar': None,
            'media': [],
            'quote': None,
        },
    })
    # 普通博客 prusa-blog（即便带 preview_policy=feed_summary 也绝不能误判为 4 家仅预览博客）
    items.append({
        'id': 'blog-prusa-blog:203',
        'kind': 'post',
        'channel': None,
        'source_id': 'blog-prusa-blog',
        'source_name': 'Prusa 合成博客',
        'title': '合成普通博客文章',
        'summary': '合成普通博客摘要。',
        'body': '合成普通博客正文。',
        'url': 'https://blog.prusa.example.org/post/203',
        'published_at': (NOW - timedelta(minutes=35)).isoformat(),
        'lang': 'zh',
        'translated': False,
        'chinese_release': True,
        'preview_policy': 'feed_summary',
        'blogger': {
            'platform': 'blog',
            'handle': 'prusa-blog',
            'display_name': 'Prusa',
            'avatar': None,
            'media': [],
            'quote': None,
        },
    })
    return items


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class RecentViewedBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / 'in').mkdir()
        (root / 'in' / 'ingest.json').write_text(
            json.dumps(envelope(_recent_site_items())),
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

    def _new_page(self, *, width: int = 390, height: int = 844, color_scheme: str = 'dark'):
        is_mobile = width < 600
        ctx = self.browser.new_context(
            viewport={'width': width, 'height': height},
            is_mobile=is_mobile,
            has_touch=is_mobile,
            color_scheme=color_scheme,
        )
        self.addCleanup(ctx.close)
        page = ctx.new_page()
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

    def test_record_news_post_and_preview_blog_click_enter_reload_zero_upload(self):
        ctx, page, requests_log = self._new_page(width=390, height=844, color_scheme='dark')
        self._open(page)

        # 1. 打开新闻条目
        page.locator('.feed-row[data-id="cna-world:1"]').click()
        page.locator('#articleView.on').wait_for()
        page.locator('#btnBack').click()
        page.wait_for_function("!document.querySelector('#articleView').classList.contains('on')")

        # 2. 切到博主，点击无标题 X 短帖原地展开（不进整页书页阅读器）并同样记入最近看过
        page.locator('.tabbar [data-view="blogger"]').click()
        page.locator('.brow[data-id="x-dotey:101"]').wait_for()
        page.locator('.brow[data-id="x-dotey:101"] [data-bl-item]').first.click()
        page.locator('.brow[data-id="x-dotey:101"].is-inline-expanded [data-inline-detail]').wait_for()
        self.assertFalse(page.locator('#articleView').evaluate('el => el.classList.contains("on")'))
        page.locator('.brow[data-id="x-dotey:101"] [data-inline-collapse]').click()
        page.locator('#blRhythmTabs [data-rhythm="read"]').click()

        # 3. 4 家仅预览博客（codingnow）鼠标点「读原文」；拦截新标签弹窗不离开当前页
        coding_card = page.locator('.brow[data-id="blog-codingnow:201"]')
        coding_link = coding_card.locator('.bl-platform a.q-open')
        coding_link.wait_for()
        with ctx.expect_page() as popup_info:
            coding_link.click()
        popup_info.value.close()

        # 4. 4 家仅预览博客（1q43）键盘 Enter 激活「读原文」
        q43_link = page.locator('.brow[data-id="blog-1q43:202"] .bl-platform a.q-open')
        q43_link.focus()
        with ctx.expect_page() as popup_info_2:
            page.keyboard.press('Enter')
        popup_info_2.value.close()

        # 5. 普通博客 prusa-blog 不带「仅预览」和「读原文」，正常站内打开后 preview_only=false
        prusa_card = page.locator('.brow[data-id="blog-prusa-blog:203"]')
        self.assertEqual(prusa_card.locator('.bl-platform a.q-open').count(), 0)
        prusa_card.locator('[data-bl-item]').first.click()
        page.locator('#articleView.on').wait_for()
        page.locator('#btnBack').click()
        page.wait_for_function("!document.querySelector('#articleView').classList.contains('on')")

        # 验证全程零非 GET 上传请求，且此时 search-index.json 仍未请求（首页/阅读未开搜索）
        self.assertEqual([r for r in requests_log if r[0] != 'GET'], [])
        self.assertEqual([r for r in requests_log if 'search-index.json' in r[1]], [])

        # 6. 整页刷新后打开 #search-panel 校验倒序、字段脱敏、无 data-item-id 不置灰
        self._open(page)
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on [data-recent-section]').wait_for()
        rows = page.locator('#search-panel [data-recent-row]')
        self.assertEqual(rows.count(), 5)
        ids = rows.evaluate_all('els => els.map(e => e.getAttribute("data-recent-row"))')
        self.assertEqual(
            ids,
            ['blog-prusa-blog:203', 'blog-1q43:202', 'blog-codingnow:201', 'x-dotey:101', 'cna-world:1'],
        )
        # 无标题 X 帖以摘要首段兜底且不含裸链接与第二段
        x_title = page.locator('[data-recent-row="x-dotey:101"] .recent-title').inner_text()
        self.assertIn('合成无标题博主摘要首段用于兜底显示', x_title)
        self.assertNotIn('https://t.co', x_title)
        self.assertNotIn('第二段', x_title)

        # 标题「最近看过」走 sh-off 防数黑体混排；行绝不带 data-item-id / data-search-hit / .read
        self.assertEqual(page.locator('[data-recent-title]').get_attribute('class'), 'sh-off')
        self.assertEqual(page.locator('#search-panel [data-item-id]').count(), 0)
        self.assertEqual(page.locator('#search-panel [data-search-hit]').count(), 0)
        self.assertEqual(page.locator('#search-panel [data-recent-row].read').count(), 0)

        # 4 家仅预览博客带同步「仅预览 · 去原文」外链；prusa-blog 在架时不显示外链
        coding_ext = page.locator('[data-recent-row="blog-codingnow:201"] [data-recent-ext]')
        self.assertTrue(coding_ext.is_visible())
        self.assertEqual(coding_ext.inner_text(), '仅预览 · 去原文')
        self.assertEqual(coding_ext.get_attribute('target'), '_blank')
        self.assertEqual(coding_ext.get_attribute('rel'), 'noopener noreferrer')
        self.assertFalse(page.locator('[data-recent-row="blog-prusa-blog:203"] [data-recent-ext]').is_visible())

        # 点击最旧的 cna-world:1 重开并置顶；点返回回到 #search-panel
        page.locator('[data-recent-open="cna-world:1"]').click()
        page.locator('#articleView.on').wait_for()
        page.locator('#articleBody').get_by_text('合成新闻正文 1').wait_for()
        page.locator('#btnBack').click()
        page.locator('#search-panel.on').wait_for()
        # 关闭再重开搜索面板可见 cna-world:1 已置顶且无重复
        page.locator('[data-search-close]').click()
        page.locator('#btnSearch').click()
        new_ids = page.locator('[data-recent-row]').evaluate_all('els => els.map(e => e.getAttribute("data-recent-row"))')
        self.assertEqual(new_ids[0], 'cna-world:1')
        self.assertEqual(len(new_ids), 5)

    def test_index_loading_failure_and_inplace_patch_preserves_scroll_and_focus(self):
        _, page, _ = self._new_page(width=390, height=844, color_scheme='dark')
        # 构造 16 条记录（含在架、4 家预览、归档带安全链接、归档无安全链接），保证列表可滚动
        seeded = [
            {
                'id': 'cna-world:1',
                'kind': 'news',
                'title': '在架新闻条目 1',
                'source_id': 'cna-world',
                'source_name': '合成新闻源',
                'channel': 'current',
                'platform': '',
                'published_at': NOW.isoformat(),
                'url': 'https://news.example.org/item/1',
                'preview_only': False,
                'viewed_at': 1700000002000,
            },
            {
                'id': 'blog-codingnow:201',
                'kind': 'post',
                'title': '合成仅预览博客文章',
                'source_id': 'blog-codingnow',
                'source_name': '云风的 BLOG',
                'channel': '',
                'platform': 'blog',
                'published_at': NOW.isoformat(),
                'url': 'https://blog.codingnow.example.org/2026/12/demo.html',
                'preview_only': True,
                'viewed_at': 1700000001900,
            },
            {
                'id': 'archived:with-url',
                'kind': 'news',
                'title': '已归档带原文链接条目',
                'source_id': 'cna-world',
                'source_name': '合成新闻源',
                'channel': 'current',
                'platform': '',
                'published_at': NOW.isoformat(),
                'url': 'https://archive.example.org/old-1',
                'preview_only': False,
                'viewed_at': 1700000001800,
            },
            {
                'id': 'archived:no-url',
                'kind': 'news',
                'title': '已归档无安全原文链接条目',
                'source_id': 'cna-world',
                'source_name': '合成新闻源',
                'channel': 'current',
                'platform': '',
                'published_at': NOW.isoformat(),
                'url': '',
                'preview_only': False,
                'viewed_at': 1700000001700,
            },
        ]
        for i in range(5, 17):
            seeded.append({
                'id': f'archived:pad-{i}',
                'kind': 'news',
                'title': f'占位归档条目 {i}',
                'source_id': 'cna-world',
                'source_name': '合成新闻源',
                'channel': 'current',
                'platform': '',
                'published_at': NOW.isoformat(),
                'url': f'https://archive.example.org/pad-{i}',
                'preview_only': False,
                'viewed_at': 1700000001700 - i,
            })

        page.add_init_script(f"localStorage.setItem({json.dumps(RECENT_KEY)}, {json.dumps(json.dumps(seeded))})")
        held_routes = []
        raw_index = (self.out / 'data/search-index.json').read_bytes()
        page.route('**/data/search-index.json*', lambda route: held_routes.append(route))

        self._open(page)
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on [data-recent-row]').first.wait_for()
        self.assertEqual(len(held_routes), 1)

        # 1. 索引加载中绝不误标已归档
        states_loading = page.locator('[data-recent-row]').evaluate_all('els => els.map(e => e.getAttribute("data-recent-state"))')
        self.assertTrue(all(s == 'unknown' for s in states_loading))
        self.assertEqual(page.locator('[data-recent-archived-tag]:visible').count(), 0)

        # 2. 索引尚未到货时点击在架项仍可直接按 id 打开
        page.locator('[data-recent-open="cna-world:1"]').click()
        page.locator('#articleView.on').wait_for()
        page.locator('#articleBody').get_by_text('合成新闻正文 1').wait_for()
        page.locator('#btnBack').click()
        page.locator('#search-panel.on').wait_for()

        # 3. 滚动列表 + 聚焦某行按钮 + 标记现有 DOM 节点引用，再释放索引
        page.evaluate("""async () => {
            await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            const sub = document.querySelector('#search-panel .sub');
            sub.scrollTop = 220;
            const target = document.querySelector('[data-recent-open="archived:with-url"]');
            target.focus({preventScroll: true});
            window.__recentNodeBefore = document.querySelector('[data-recent-row="archived:with-url"]');
            window.__recentFocusBefore = document.activeElement;
        }""")
        held_routes[0].fulfill(status=200, body=raw_index, content_type='application/json')
        page.wait_for_function(
            "document.querySelector('[data-recent-row=\"archived:with-url\"]')?.getAttribute('data-recent-state') === 'archived'"
        )

        # 验证原地 patch：DOM 节点引用完全一致、滚动位零归零、焦点零跳变
        patch_check = page.evaluate("""() => ({
            sameNode: document.querySelector('[data-recent-row="archived:with-url"]') === window.__recentNodeBefore,
            sameFocus: document.activeElement === window.__recentFocusBefore,
            scrollTop: Math.round(document.querySelector('#search-panel .sub').scrollTop),
        })""")
        self.assertTrue(patch_check['sameNode'], '索引到货必须原地 patch，绝不重建 DOM')
        self.assertTrue(patch_check['sameFocus'], '索引到货绝不抢走焦点')
        self.assertEqual(patch_check['scrollTop'], 220, '索引到货绝不归零滚动条')

        # 校验原地 patch 结果
        self.assertEqual(page.locator('[data-recent-row="cna-world:1"]').get_attribute('data-recent-state'), 'live')
        arch_ext = page.locator('[data-recent-row="archived:with-url"] [data-recent-ext]')
        self.assertTrue(arch_ext.is_visible())
        self.assertEqual(arch_ext.inner_text(), '本期已下架 · 打开原文')
        self.assertEqual(arch_ext.get_attribute('href'), 'https://archive.example.org/old-1')
        self.assertEqual(arch_ext.get_attribute('target'), '_blank')
        self.assertEqual(arch_ext.get_attribute('rel'), 'noopener noreferrer')

        no_url_row = page.locator('[data-recent-row="archived:no-url"]')
        self.assertEqual(no_url_row.get_attribute('data-recent-state'), 'archived')
        self.assertTrue(no_url_row.locator('[data-recent-unavail]').is_visible())
        self.assertEqual(no_url_row.locator('[data-recent-ext]').count(), 0)
        self.assertEqual(no_url_row.locator('[data-recent-open]').get_attribute('aria-disabled'), 'true')
        # 强制点击灰态无链行也不会打开详情
        no_url_row.locator('[data-recent-open]').click(force=True)
        page.wait_for_timeout(120)
        self.assertEqual(page.locator('#articleView.on').count(), 0)

        # 4. 索引 503 失败绝不误标已下架，展示「暂时没连上 · 重试」
        _, fail_page, _ = self._new_page(width=390, height=844, color_scheme='dark')
        fail_page.add_init_script(f"localStorage.setItem({json.dumps(RECENT_KEY)}, {json.dumps(json.dumps(seeded[:4]))})")
        fail_page.route('**/data/search-index.json*', lambda route: route.fulfill(status=503))
        self._open(fail_page)
        fail_page.locator('#btnSearch').click()
        fail_page.locator('#search-panel.on [data-recent-row]').first.wait_for()
        fail_page.wait_for_function(
            "document.querySelector('[data-recent-row]')?.getAttribute('data-recent-state') === 'network_error'"
        )
        fail_states = fail_page.locator('[data-recent-row]').evaluate_all('els => els.map(e => e.getAttribute("data-recent-state"))')
        self.assertTrue(all(s == 'network_error' for s in fail_states))
        self.assertEqual(fail_page.locator('[data-recent-archived-tag]:visible').count(), 0)
        self.assertEqual(fail_page.locator('[data-recent-retry]:visible').first.inner_text(), '暂时没连上 · 重试')

    def test_a11y_xss_hot_and_refreshing_guards(self):
        ctx, page, _ = self._new_page(width=390, height=844, color_scheme='light')
        hostile = [
            {
                'id': 'cna-world:1',
                'kind': 'news',
                'title': '<img src=x onerror="window.__xss=1">恶意标题',
                'source_id': 'cna-world',
                'source_name': '<script>window.__xss=2</script>源',
                'channel': 'current',
                'platform': '',
                'published_at': NOW.isoformat(),
                'url': 'javascript:window.__xss=3',
                'preview_only': False,
                'viewed_at': 1700000005000,
            },
            {
                'id': 'archived:cred',
                'kind': 'news',
                'title': '凭据链接测试',
                'source_id': 'cna-world',
                'source_name': '源',
                'channel': 'current',
                'platform': '',
                'published_at': NOW.isoformat(),
                'url': 'https://user:pass@evil.example.org/a',
                'preview_only': False,
                'viewed_at': 1700000004000,
            },
        ]
        page.add_init_script(f"localStorage.setItem({json.dumps(RECENT_KEY)}, {json.dumps(json.dumps(hostile))})")
        self._open(page)
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on [data-recent-row]').first.wait_for()
        page.wait_for_function(
            "document.querySelector('[data-recent-row=\"archived:cred\"]')?.getAttribute('data-recent-state') === 'archived'"
        )

        # 1. XSS 零执行，危险 URL 零 <a> 泄露
        self.assertIsNone(page.evaluate('window.__xss'))
        self.assertEqual(page.locator('[data-recent-ext]').count(), 0)

        # 2. 原生 <button> + 兄弟删除 <button> 无嵌套，热区 >= 44×44
        a11y = page.evaluate("""() => {
            const rows = [...document.querySelectorAll('[data-recent-row]')];
            const nested = rows.some(r => r.querySelector('button button, button a, a button, a a'));
            const openTags = rows.map(r => r.querySelector('[data-recent-open]')?.tagName);
            const delTags = rows.map(r => r.querySelector('[data-recent-del]')?.tagName);
            return { nested, openTags, delTags };
        }""")
        self.assertFalse(a11y['nested'], '严禁嵌套交互控件')
        self.assertTrue(all(t == 'BUTTON' for t in a11y['openTags']))
        self.assertTrue(all(t == 'BUTTON' for t in a11y['delTags']))

        del_box = page.locator('[data-recent-del]').first.bounding_box()
        clear_box = page.locator('[data-recent-clear]').bounding_box()
        self.assertGreaterEqual(del_box['width'], 44)
        self.assertGreaterEqual(del_box['height'], 44)
        self.assertGreaterEqual(clear_box['width'], 44)
        self.assertGreaterEqual(clear_box['height'], 44)

        # 3. 关搜索，清空最近看过，点热搜外链绝不写入 rebang_recent_v1
        page.locator('[data-recent-clear]').click()
        page.locator('[data-recent-empty]').wait_for()
        page.locator('[data-search-close]').click()
        page.locator('.tabbar [data-view="hot"]').click()
        page.locator('#hotHost .hot-list a').first.wait_for()
        with ctx.expect_page() as hot_popup:
            page.locator('#hotHost .hot-list a').first.click()
        hot_popup.value.close()
        self.assertEqual(json.loads(page.evaluate(f"localStorage.getItem({json.dumps(RECENT_KEY)}) || '[]'")), [])

        # 4. 换版自动重开（refreshing: true）绝不写入 rebang_recent_v1
        meta = json.loads((self.out / 'data/meta.json').read_text(encoding='utf-8'))
        page.route('**/data/meta.json*', lambda route: route.fulfill(json=meta))
        page.locator('.tabbar [data-view="channels"]').click()
        page.locator('.feed-row[data-id="cna-world:2"]').click()
        page.locator('#articleView.on').wait_for()
        # 打开后先清空记录，再改 publication_id 触发刷新自动重开
        page.evaluate(f"localStorage.setItem({json.dumps(RECENT_KEY)}, '[]')")
        meta['built_at'] = (NOW + timedelta(minutes=2)).isoformat()
        page.evaluate("document.querySelector('#btnRefresh').click()")
        page.locator('#articleBody').get_by_text('合成新闻正文 2').wait_for()
        page.wait_for_timeout(150)
        self.assertEqual(json.loads(page.evaluate(f"localStorage.getItem({json.dumps(RECENT_KEY)}) || '[]'")), [])

    def test_delete_clear_cross_tab_and_quota_error_toast(self):
        _, page, _ = self._new_page(width=390, height=844, color_scheme='dark')
        self._open(page)
        for idx in (1, 2, 3):
            page.locator(f'.feed-row[data-id="cna-world:{idx}"]').click()
            page.locator('#articleView.on').wait_for()
            page.locator('#btnBack').click()
            page.wait_for_function("!document.querySelector('#articleView').classList.contains('on')")

        page.locator('#btnSearch').click()
        page.locator('#search-panel.on [data-recent-row]').first.wait_for()
        self.assertEqual(page.locator('[data-recent-row]').count(), 3)

        # 模拟另一标签写入 cna-world:4 后，在当前标签删除 cna-world:2 -> 必须保留 cna-world:4
        page.evaluate("""() => {
            const cur = JSON.parse(localStorage.getItem('rebang_recent_v1') || '[]');
            cur.unshift({
                id: 'cna-world:4', kind: 'news', title: '跨标签新文章 4',
                source_id: 'cna-world', source_name: '合成新闻源', channel: 'current',
                platform: '', published_at: '', url: 'https://news.example.org/item/4',
                preview_only: false, viewed_at: Date.now() + 5000
            });
            localStorage.setItem('rebang_recent_v1', JSON.stringify(cur));
        }""")
        page.locator('[data-recent-del="cna-world:2"]').click()
        ids = page.locator('[data-recent-row]').evaluate_all('els => els.map(e => e.getAttribute("data-recent-row"))')
        self.assertEqual(ids, ['cna-world:4', 'cna-world:3', 'cna-world:1'])

        # 模拟 QuotaExceededError：删除与清空都必须弹「没有保存成功」且保留原列表
        page.evaluate("""() => {
            window.__origSetItem = Storage.prototype.setItem;
            Storage.prototype.setItem = function () {
                const err = new DOMException('QuotaExceededError', 'QuotaExceededError');
                throw err;
            };
        }""")
        page.locator('[data-recent-del="cna-world:3"]').click()
        page.wait_for_function("document.querySelector('#toast')?.textContent?.includes('没有保存成功')")
        self.assertEqual(page.locator('[data-recent-row]').count(), 3)
        page.locator('[data-recent-clear]').click()
        page.wait_for_function("document.querySelector('#toast')?.textContent?.includes('没有保存成功')")
        self.assertEqual(page.locator('[data-recent-row]').count(), 3)

        # 恢复写盘能力，执行一键清空并刷新验证持久生效
        page.evaluate("() => { Storage.prototype.setItem = window.__origSetItem; }")
        page.locator('[data-recent-clear]').click()
        page.locator('[data-recent-empty]').wait_for()
        self._open(page)
        page.locator('#btnSearch').click()
        page.locator('#search-panel.on [data-recent-empty]').wait_for()
        self.assertEqual(page.locator('[data-recent-row]').count(), 0)

    def test_dual_viewport_and_theme_layout_zero_overflow(self):
        seeded = [
            {
                'id': 'cna-world:1',
                'kind': 'news',
                'title': '在架合成新闻：验证手机 390 与桌面 1440 双模不溢出排版表现',
                'source_id': 'cna-world',
                'source_name': '合成新闻源',
                'channel': 'current',
                'platform': '',
                'published_at': NOW.isoformat(),
                'url': 'https://news.example.org/item/1',
                'preview_only': False,
                'viewed_at': 1700000003000,
            },
            {
                'id': 'blog-codingnow:201',
                'kind': 'post',
                'title': '四家仅预览博客：带同步读原文外链',
                'source_id': 'blog-codingnow',
                'source_name': '云风的 BLOG',
                'channel': '',
                'platform': 'blog',
                'published_at': NOW.isoformat(),
                'url': 'https://blog.codingnow.example.org/2026/12/demo.html',
                'preview_only': True,
                'viewed_at': 1700000002000,
            },
            {
                'id': 'archived:demo-1',
                'kind': 'news',
                'title': '已归档新闻：滑出在架后仍可安全打开原文',
                'source_id': 'cna-world',
                'source_name': '合成新闻源',
                'channel': 'current',
                'platform': '',
                'published_at': NOW.isoformat(),
                'url': 'https://archive.example.org/demo-1',
                'preview_only': False,
                'viewed_at': 1700000001000,
            },
        ]
        for width, height in ((390, 844), (1440, 900)):
            for scheme in ('dark', 'light'):
                _, page, _ = self._new_page(width=width, height=height, color_scheme=scheme)
                page.add_init_script(f"localStorage.setItem({json.dumps(RECENT_KEY)}, {json.dumps(json.dumps(seeded))})")
                self._open(page)
                page.locator('#btnSearch').click()
                page.wait_for_function(
                    "document.querySelector('[data-recent-row=\"archived:demo-1\"]')?.getAttribute('data-recent-state') === 'archived'"
                )
                overflow = page.evaluate("""() => {
                    const sub = document.querySelector('#search-panel .sub');
                    return sub.scrollWidth - sub.clientWidth;
                }""")
                self.assertLessEqual(overflow, 1, f'{width}x{height} {scheme} 出现横向溢出: {overflow}')


if __name__ == '__main__':
    unittest.main()
