"""item:920 第 0 笔：纯前端收藏止血与搜索提示/异常态修复浏览器回归测试。"""
from __future__ import annotations

import json
import mimetypes
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import unquote, urlsplit

from rebang.site import builder as site

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

BJT = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 23, 18, 0, tzinfo=BJT)


def _build_fixture_site(root: Path) -> Path:
    in_dir = root / 'in'
    in_dir.mkdir(parents=True, exist_ok=True)
    news_items = [
        {
            'id': f'cna-world:live-{i}',
            'kind': 'news',
            'channel': 'current',
            'source_id': 'cna-world',
            'source_name': '中央社国际',
            'title': f'在架合成报道 {i}',
            'summary': f'在架合成摘要 {i}，用于端到端收藏与搜索测试。',
            'body': f'在架合成正文 {i}，内容足够用于详情页阅读与收藏交互验证。',
            'url': f'https://example.test/live-{i}',
            'published_at': (NOW - timedelta(minutes=10 + i)).isoformat(),
            'fetched_at': NOW.isoformat(),
            'lang': 'zh',
            'translated': False,
        }
        for i in range(4)
    ]
    (in_dir / 'news.json').write_text(
        json.dumps({
            'schema': 'rebang.items/1',
            'producer': 'news',
            'generated_at': NOW.isoformat(),
            'items': news_items,
        }, ensure_ascii=False),
        encoding='utf-8',
    )
    out = root / 'site'
    with mock.patch.object(site, '_run_archive', lambda items, out_dir, report: None):
        site.build(out, in_dir, now=NOW, hot_archive_dir=root / 'hot', brief_archive_dir=root / 'brief')
    return out


@unittest.skipUnless(sync_playwright, 'Playwright 不可用')
class News920FeBleedstopBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = _build_fixture_site(Path(cls.tmp.name))
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def _open(self, *, width: int = 390, height: int = 844, color_scheme: str = 'light',
              init_script: str | None = None, custom_route=None):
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
        page.on('pageerror', lambda e: errors.append(str(e)))

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != 'rebang.test':
                return route.abort()
            if custom_route and custom_route(route, url):
                return
            fp = self.out / (unquote(url.path).lstrip('/') or 'index.html')
            if fp.is_file():
                mime, _ = mimetypes.guess_type(str(fp))
                return route.fulfill(status=200, body=fp.read_bytes(), content_type=mime or 'application/octet-stream')
            return route.fulfill(status=404, body=b'not found')

        page.route('**/*', serve)
        page.goto('http://rebang.test/', wait_until='domcontentloaded')
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.wait_for(timeout=5000)
        return page, errors

    def test_off_shelf_snapshot_legacy_id_xss_filter_and_export(self):
        seeded = [
            {
                'id': 'tnews365:off-zh',
                'kind': 'news',
                'source_id': 'tnews365',
                'source_name': '竹新社',
                'title': '已下架中文快照标题',
                'summary': '已下架中文快照摘要',
                'url': 'https://example.test/off-zh',
                'saved_at': '2026-12-20T08:00:00.000Z',
            },
            {
                'id': 'tnews365:off-xss',
                'kind': 'news',
                'source_id': 'tnews365',
                'source_name': '危险链源',
                'title': '危险链接过滤样本',
                'url': 'javascript:alert(1)',
            },
            'legacy:pure-id-only',
        ]
        init = f"localStorage.setItem('rebang.favorites.v1', {json.dumps(json.dumps(seeded, ensure_ascii=False))});"
        page, errors = self._open(width=1440, height=900, color_scheme='dark', init_script=init)
        page.locator('.desk-nav [data-desk-view="favorites"]').click()

        off_row = page.locator('[data-favorites-list] [data-item-id="tnews365:off-zh"]')
        off_row.locator('[data-fav-state-copy]').get_by_text('本机旧快照 · 本期已下架', exact=False).wait_for()
        self.assertIn('已下架中文快照标题', off_row.inner_text())
        self.assertIn('已下架中文快照摘要', off_row.inner_text())
        self.assertEqual(off_row.locator('[data-fav-ext]').get_attribute('href'), 'https://example.test/off-zh')

        xss_row = page.locator('[data-favorites-list] [data-item-id="tnews365:off-xss"]')
        xss_row.locator('[data-fav-state-copy]').get_by_text('本机旧快照 · 本期已下架', exact=False).wait_for()
        self.assertEqual(xss_row.locator('[data-fav-ext]').count(), 0)

        legacy_row = page.locator('[data-favorites-list] [data-item-id="legacy:pure-id-only"]')
        legacy_row.locator('[data-fav-state-copy]').get_by_text('本机旧快照 · 本期已下架', exact=False).wait_for()
        self.assertIn('旧版收藏记录（无本地标题）', legacy_row.inner_text())

        # 导出本机记录区域诚实标注非云端备份，并可触发导出下载
        self.assertIn('仅导出当前浏览器本地记录，非云端备份', page.locator('[data-favorites-toolbar]').inner_text())
        with page.expect_download() as dl_info:
            page.locator('[data-favorites-export]').click()
        dl = dl_info.value
        self.assertTrue(dl.suggested_filename.startswith('shiguang-favorites-'))
        payload = json.loads(Path(dl.path()).read_text(encoding='utf-8'))
        self.assertEqual(payload['version'], 1)
        self.assertEqual(payload['local_only'], True)
        self.assertEqual(payload['count'], 3)
        self.assertEqual(payload['items'][1]['url'], '')
        self.assertEqual(errors, [])

    def test_corrupted_json_lock_quota_error_and_unfav_undo(self):
        broken_raw = '{"version":1,"items":[{"id":"keep:1","title":"旧收藏"'
        init = f"localStorage.setItem('rebang.favorites.v1', {json.dumps(broken_raw)});"
        page, errors = self._open(width=390, height=844, init_script=init)

        # 点星收藏时严禁静默覆盖损坏原值，且不得假亮星
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        page.locator('#dFav').click()
        page.locator('#toast.on').get_by_text('损坏', exact=False).wait_for()
        self.assertEqual(page.locator('#dFav').get_attribute('aria-pressed'), 'false')
        self.assertEqual(page.evaluate("localStorage.getItem('rebang.favorites.v1')"), broken_raw)

        # 进入收藏页：展示损坏异常出口；导出原始损坏数据后重置为空
        page.locator('#btnBack').click()
        page.locator('.tabbar [data-view="favorites"]').click()
        page.locator('[data-favorites-list] [data-favorites-corrupted]').wait_for()
        with page.expect_download() as dl_info:
            page.locator('[data-favorites-export-raw]').click()
        raw_payload = json.loads(Path(dl_info.value.path()).read_text(encoding='utf-8'))
        self.assertEqual(raw_payload['raw'], broken_raw)
        page.locator('[data-favorites-reset-corrupted]').click()
        page.locator('[data-favorites-list] [data-favorites-empty]').wait_for()

        # 重置后正常收藏，再取消收藏并点撤销完整恢复原快照与 saved_at
        page.locator('.tabbar [data-view="channels"]').click()
        page.locator('.ch-sec[data-ch="current"] .feed-row').first.click()
        page.locator('#articleView.on').wait_for()
        page.locator('#dFav').click()
        self.assertEqual(page.locator('#dFav').get_attribute('aria-pressed'), 'true')
        saved_before = page.evaluate("RebangFavorites.load()")
        self.assertEqual(len(saved_before), 1)
        self.assertTrue(bool(saved_before[0].get('saved_at')))

        page.locator('#dFav').click()
        self.assertEqual(page.locator('#dFav').get_attribute('aria-pressed'), 'false')
        undo_btn = page.locator('#toast.on .toast-undo')
        undo_btn.wait_for()
        self.assertEqual(undo_btn.inner_text().strip(), '撤销')
        undo_btn.click()
        self.assertEqual(page.locator('#dFav').get_attribute('aria-pressed'), 'true')
        saved_after = page.evaluate("RebangFavorites.load()")
        self.assertEqual(saved_after[0]['saved_at'], saved_before[0]['saved_at'])

        # 模拟 QuotaExceededError：写盘失败提示「浏览器存储空间不足，未能保存」且绝不假切换状态
        page.evaluate("""() => {
            Storage.prototype._origSetItem = Storage.prototype.setItem;
            Storage.prototype.setItem = function () {
                throw new DOMException('Quota exceeded', 'QuotaExceededError');
            };
        }""")
        page.locator('#dFav').click()
        page.locator('#toast.on').get_by_text('浏览器存储空间不足，未能保存', exact=False).wait_for()
        self.assertEqual(page.locator('#dFav').get_attribute('aria-pressed'), 'true')
        self.assertEqual(errors, [])

    def test_search_honest_copy_and_404_retry_recovery(self):
        meta = json.loads((self.out / 'data/meta.json').read_text(encoding='utf-8'))
        state = {'calls': 0}

        def custom_route(route, url):
            if url.path == '/data/search-index.json':
                state['calls'] += 1
                if state['calls'] == 1:
                    route.fulfill(status=404, body=b'not found')
                    return True
                route.fulfill(json={
                    'schema': 'rebang.search-index/1',
                    'publication_id': meta['publication_id'],
                    'entries': [
                        {
                            'id': 'cna-world:live-0',
                            'kind': 'news',
                            'channel': 'current',
                            'source_id': 'cna-world',
                            'source_name': '中央社国际',
                            'title': '在架合成报道 0',
                            'summary': '在架合成摘要 0',
                            'published_at': NOW.isoformat(),
                            'lang': 'zh',
                            'translated': False,
                        },
                    ],
                })
                return True
            return False

        page, errors = self._open(width=390, height=844, custom_route=custom_route)
        page.locator('#btnSearch').click()
        placeholder = page.locator('#q').get_attribute('placeholder') or ''
        self.assertNotIn('原文', placeholder)
        hint = page.locator('[data-search-hint]').inner_text()
        self.assertNotIn('原文', hint)
        self.assertIn('标题', hint)
        self.assertIn('摘要', hint)

        # 404 不得误报「没找到相关内容」，必须显示加载失败与原位重试按钮
        page.locator('#q').fill('在架合成报道')
        page.locator('[data-search-empty][data-search-error]').wait_for()
        err_text = page.locator('[data-search-empty]').inner_text()
        self.assertIn('搜索索引没加载出来', err_text)
        self.assertNotIn('没找到相关内容', err_text)
        retry_btn = page.locator('[data-search-retry]')
        retry_btn.wait_for()

        # 点击原位重试，恢复 200 后自动命中
        retry_btn.click()
        page.locator('[data-search-hit="cna-world:live-0"]').wait_for()
        self.assertEqual(state['calls'], 2)
        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
