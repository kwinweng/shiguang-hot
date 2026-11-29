"""手机尺寸无头浏览器实测：收藏存取、搜索命中、按日期回看。"""
import json
import mimetypes
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

from rebang.archive import EMPTY_MESSAGE, build
from tests.screenshot_evidence import (
    EVIDENCE_DIR, EVIDENCE_ENV, SCREENSHOTS, refresh_directory, refresh_screenshot, screenshot_path,
)

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / 'tests/fixtures/rebang/archive'
FEATURES = ROOT / 'web-v11/features'
# 截图默认写进本次测试的临时目录，不改动仓库里留档的那三张；要刷新留档时：
# REBANG_EVIDENCE_DIR=docs/rebang-v1/evidence/history-favorites-search python -m pytest tests/test_rebang_archive_browser.py
# 相对路径按仓库根算，只允许刷新三张留档。


class ScreenshotDestinationTests(unittest.TestCase):
    def test_invalid_refresh_directory_is_rejected_before_setup(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
            EVIDENCE_ENV: str(Path(folder) / 'unexpected'),
        }), patch(f'{__name__}.sync_playwright', side_effect=AssertionError('browser started before validation')):
            with self.assertRaisesRegex(ValueError, 'REBANG_EVIDENCE_DIR'):
                HistoryFavoritesSearchBrowserTests.setUpClass()
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_shot_refuses_link_swapped_in_during_capture(self):
        name = '01-favorites-after-save.png'
        for swap_directory in (False, True):
            with (self.subTest(directory=swap_directory), tempfile.TemporaryDirectory() as folder,
                  patch.dict(os.environ, {EVIDENCE_ENV: str(EVIDENCE_DIR)})):
                root = Path(folder).resolve()
                target = root / 'outside'
                target.mkdir()
                outside = target / name
                outside.write_bytes(b'keep')
                evidence = root / EVIDENCE_DIR
                evidence.mkdir(parents=True)
                (evidence / name).write_bytes(b'old')
                case = HistoryFavoritesSearchBrowserTests()
                case.evidence = refresh_directory(root)
                case.refresh_root = root

                class Page:
                    def screenshot(self, *, path=None, full_page):
                        if swap_directory:
                            evidence.rename(evidence.with_name('old-evidence'))
                            evidence.symlink_to(target, target_is_directory=True)
                        else:
                            (evidence / name).unlink()
                            (evidence / name).symlink_to(outside)
                        if path:
                            Path(path).write_bytes(b'new')
                        return b'new'

                case.page = Page()
                with self.assertRaises((ValueError, OSError)):
                    case.shot(name)
                self.assertEqual(outside.read_bytes(), b'keep')

    def test_refresh_refuses_directory_moved_out_after_open(self):
        # R2：目录句柄已打开后，把留档目录移出仓库、原处放软链接。打开图片前或写完后发现，都不能留下改动。
        import tests.screenshot_evidence as module
        name = '01-favorites-after-save.png'
        for moment in ('before-file-open', 'during-write'):
            with (self.subTest(moment=moment), tempfile.TemporaryDirectory() as folder,
                  patch.dict(os.environ, {EVIDENCE_ENV: str(EVIDENCE_DIR)})):
                base = Path(folder).resolve()
                root = base / 'repo'
                evidence = root / EVIDENCE_DIR
                evidence.mkdir(parents=True)
                (evidence / name).write_bytes(b'keep')
                moved = base / 'moved-evidence'

                def move_out():
                    if not moved.exists():
                        evidence.rename(moved)
                        evidence.symlink_to(moved, target_is_directory=True)

                real_open, real_pwrite = os.open, os.pwrite

                def fake_open(path, flags, *args, **kwargs):
                    if moment == 'before-file-open' and path == name:
                        move_out()
                    return real_open(path, flags, *args, **kwargs)

                def fake_pwrite(fd, data, offset):
                    written = real_pwrite(fd, data, offset)
                    if moment == 'during-write':
                        move_out()
                    return written

                with patch.object(module.os, 'open', fake_open), patch.object(module.os, 'pwrite', fake_pwrite):
                    with self.assertRaisesRegex(ValueError, EVIDENCE_ENV):
                        refresh_screenshot(root, name, b'changed')
                self.assertTrue(moved.exists())
                self.assertEqual((moved / name).read_bytes(), b'keep')

    def test_refresh_writes_only_content_of_existing_screenshot(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {EVIDENCE_ENV: str(EVIDENCE_DIR)}):
            root = Path(folder).resolve()
            directory = root / EVIDENCE_DIR
            directory.mkdir(parents=True)
            path = directory / '01-favorites-after-save.png'
            path.write_bytes(b'old longer screenshot')
            path.chmod(0o640)
            before = path.stat()
            self.assertEqual(refresh_screenshot(root, path.name, b'new'), path)
            self.assertEqual(path.read_bytes(), b'new')
            self.assertEqual((path.stat().st_ino, path.stat().st_mode), (before.st_ino, before.st_mode))
            with self.assertRaises(FileNotFoundError):
                refresh_screenshot(root, '02-favorites-after-reload.png', b'new')

    def test_refresh_refuses_linked_directory_and_file(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {EVIDENCE_ENV: str(EVIDENCE_DIR)}):
            root = Path(folder)
            directory = root / EVIDENCE_DIR
            directory.parent.mkdir(parents=True)
            target = root / 'outside'
            target.mkdir()
            directory.symlink_to(target, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, EVIDENCE_ENV):
                refresh_directory(root)
            directory.unlink()
            directory.mkdir()
            original = target / 'keep'
            original.write_bytes(b'keep')
            name = '01-favorites-after-save.png'
            (directory / name).symlink_to(original)
            with self.assertRaisesRegex(ValueError, EVIDENCE_ENV):
                screenshot_path(directory, name)
            (directory / name).unlink()
            os.link(original, directory / name)
            with self.assertRaisesRegex(ValueError, EVIDENCE_ENV):
                screenshot_path(directory, name)
            self.assertEqual(original.read_bytes(), b'keep')


try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(sync_playwright, 'optional Playwright is unavailable')
class HistoryFavoritesSearchBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        evidence = refresh_directory(ROOT)
        if evidence is not None:
            for name in SCREENSHOTS:
                screenshot_path(evidence, name)
        cls.playwright = sync_playwright().start()
        executable = os.getenv('NEWS_TEST_CHROME') or next(
            (path for path in ('/opt/ungoogled-chromium/chrome', '/usr/bin/google-chrome')
             if Path(path).is_file()), None)
        try:
            cls.browser = cls.playwright.chromium.launch(
                executable_path=executable, headless=True,
                args=['--no-sandbox', '--disable-crash-reporter', '--disable-breakpad'])
        except Exception as error:
            cls.playwright.stop()
            raise unittest.SkipTest(f'Browser unavailable: {str(error).splitlines()[0]}')
        cls.temp = tempfile.TemporaryDirectory()
        cls.site = Path(cls.temp.name) / 'site-v11'
        cls.archive = Path(cls.temp.name) / 'archive'
        fixture = json.loads((FIX / 'published-items.json').read_text(encoding='utf-8'))
        build(fixture['items'], cls.site, archive_dir=cls.archive,
              generated_at='2026-11-15T20:00:00+08:00')
        shutil.copyfile(FIX / 'harness.html', cls.site / 'index.html')
        cls.evidence = evidence or Path(cls.temp.name) / 'evidence'
        cls.refresh_root = ROOT if evidence is not None else None
        if evidence is None:
            cls.evidence.mkdir()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        cls.temp.cleanup()

    def setUp(self):
        self.context = self.browser.new_context(
            viewport={'width': 393, 'height': 852},
            locale='zh-CN',
        )
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))

        pixel = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01'
                 b'\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00'
                 b'\x0cIDATx\x9cc\xd0\x80\x01\x00\x00\x03\x00\x01\x1e\xd4\x03'
                 b'\x1b\x00\x00\x00\x00IEND\xaeB`\x82')

        def serve(route):
            url = urlsplit(route.request.url)
            path_name = unquote(url.path)
            if path_name.startswith('/features/'):
                path = FEATURES / path_name.split('/features/', 1)[1]
            else:
                path = self.site / (path_name.lstrip('/') or 'index.html')
            if path.is_file():
                mime, _ = mimetypes.guess_type(path.name)
                route.fulfill(status=200, body=path.read_bytes(),
                              content_type=mime or 'application/octet-stream')
            elif path_name.endswith(('.jpg', '.jpeg', '.png', '.webp', '.gif')):
                route.fulfill(status=200, body=pixel, content_type='image/png')
            else:
                route.fulfill(status=404, body=b'missing', content_type='text/plain')

        self.page.route('**/*', serve)

    def open(self):
        self.page.goto('https://offline.test/index.html')
        self.page.evaluate('() => window.__ready')
        self.page.wait_for_selector('#channelList [data-open-id]')

    def shot(self, name):
        if self.refresh_root is not None:
            data = self.page.screenshot(full_page=False)
            return refresh_screenshot(self.refresh_root, name, data)
        path = self.evidence / name
        self.page.screenshot(path=str(path), full_page=False)
        return path

    def test_favorites_persist_and_search_hits(self):
        self.open()

        self.page.locator('#channelList [data-open-id="tnews365:1001"]').click()
        self.page.wait_for_selector('[data-favorite-button="tnews365:1001"]')
        self.assertEqual(self.page.locator('[data-favorite-button]').inner_text(), '收藏这条')
        self.page.locator('[data-favorite-button]').click()
        self.page.wait_for_function('() => document.querySelector("[data-favorite-button]").textContent.includes("取消收藏")')
        self.page.locator('#btnBack').click()
        self.page.locator('.tabbar button[data-view="favorites"]').click()
        self.page.wait_for_selector('#view-favorites [data-item-id="tnews365:1001"]')
        self.assertIn('合成标题一', self.page.locator('#view-favorites [data-item-id="tnews365:1001"]').inner_text())
        self.assertIn('换手机或清理数据会消失', self.page.locator('[data-favorites-note]').inner_text())
        self.shot('01-favorites-after-save.png')

        self.page.reload()
        self.page.evaluate('() => window.__ready')
        self.page.locator('.tabbar button[data-view="favorites"]').click()
        self.page.wait_for_selector('#view-favorites [data-item-id="tnews365:1001"]')
        self.assertIn('合成标题一', self.page.locator('#view-favorites [data-item-id="tnews365:1001"]').inner_text())
        self.shot('02-favorites-after-reload.png')

        self.page.locator('#btnSearch').click()
        self.page.wait_for_selector('#search-panel.on [data-search-input]')
        self.page.locator('[data-search-input]').fill('合成标题一')
        self.page.wait_for_selector('[data-search-hit="tnews365:1001"]')
        self.assertIn('合成标题一', self.page.locator('[data-search-hit="tnews365:1001"]').inner_text())
        self.shot('03-search-hit.png')
        self.page.locator('[data-search-input]').fill('合成译文标题')
        self.page.wait_for_selector('[data-search-hit="bbc-world:abc123"]')
        self.page.locator('[data-search-close]').click()

        self.assertFalse(self.page.locator('#view-history').count(), '历史页已去掉（2026-11-15 改为热搜页）')

        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
