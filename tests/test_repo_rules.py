"""Executable enforcement tests for repository rules (replaces prose rules)."""
import json
import tempfile
import unittest
from pathlib import Path

from tools import lint_repo_rules as linter

ROOT = Path(__file__).resolve().parents[1]


class RepoRulesLiveTests(unittest.TestCase):
    def test_current_repo_passes_all_executable_rules(self):
        self.assertEqual(linter.lint_repo(ROOT), [])


class RepoRulesRejectionTests(unittest.TestCase):
    def test_rejects_modified_claude_md(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'CLAUDE.md').write_text('extra prose\n', encoding='utf-8')
            errors = linter.check_claude_md_pointer(root)
            self.assertTrue(any('CLAUDE.md' in e for e in errors))

    def test_rejects_secret_file_and_hardcoded_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / '.env').write_text('FOO=bar\n', encoding='utf-8')
            (root / 'app.py').write_text('API_KEY = "sk-1234567890abcdefghijklmnop"\n', encoding='utf-8')
            errors = linter.check_no_secrets_or_private_files(root)
            self.assertTrue(any('.env' in e for e in errors))
            self.assertTrue(any('hardcoded-openai-or-deepseek-key' in e for e in errors))

    def test_rejects_non_flash_translate_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'tools').mkdir()
            (root / 'tools/translate_deepseek.py').write_text("MODEL = 'deepseek-pro'\n", encoding='utf-8')
            errors = linter.check_translate_flash_only(root)
            self.assertTrue(any('deepseek-flash' in e for e in errors))
            self.assertTrue(any('deepseek-pro' in e for e in errors))

    def test_rejects_js_regex_lookbehind(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'web-v11/features').mkdir(parents=True)
            (root / 'web-v11/features/bad.js').write_text('const r = /(?<=foo)bar/;\n', encoding='utf-8')
            errors = linter.check_js_no_lookbehind(root)
            self.assertTrue(any('bad.js:1' in e for e in errors))

    def test_rejects_css_js_motion_token_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'web-v11').mkdir()
            (root / 'web-v11/app.css').write_text(
                ':root{--duration-fast:150ms;--duration-base:200ms;--duration-slow:300ms;'
                '--ease-out:cubic-bezier(.22,1,.36,1);}\n',
                encoding='utf-8',
            )
            (root / 'web-v11/app.js').write_text(
                'const MOTION = {\n'
                '  get fast() { return 150; }, get base() { return 250; }, get slow() { return 300; },\n'
                "  ease: 'cubic-bezier(.2,.8,.2,1)',\n"
                '};\n',
                encoding='utf-8',
            )
            errors = linter.check_motion_tokens_synced(root)
            self.assertTrue(any('MOTION.base' in e for e in errors))
            self.assertTrue(any('MOTION.ease' in e for e in errors))

    def test_rejects_display_none_on_view_and_missing_reduced_motion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'web-v11').mkdir()
            (root / 'web-v11/app.css').write_text('.view{display:none}\n', encoding='utf-8')
            errors = linter.check_css_view_and_motion_invariants(root)
            self.assertTrue(any('display:none' in e for e in errors))
            self.assertTrue(any('prefers-reduced-motion' in e for e in errors))

    def test_rejects_html_index_zoom_lock_and_external_cdn(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'web-v11').mkdir()
            (root / 'web-v11/index.html').write_text(
                '<meta name="viewport" content="width=device-width,maximum-scale=1">'
                '<script src="https://cdn.example.com/app.js"></script>',
                encoding='utf-8',
            )
            errors = linter.check_index_html_invariants(root)
            self.assertTrue(any('noindex' in e for e in errors))
            self.assertTrue(any('pinch zoom' in e for e in errors))
            self.assertTrue(any('CDN' in e for e in errors))

    def test_rejects_weibo_hotsearch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'rebang/contract').mkdir(parents=True)
            (root / 'rebang/contract/hotsearch.json').write_text(
                json.dumps({'providers': [{'id': 'weibo', 'enabled': True}]}),
                encoding='utf-8',
            )
            errors = linter.check_contract_and_types_sync(root)
            self.assertTrue(any('weibo' in e for e in errors))

    def test_rejects_broken_doc_links_and_budget_overflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'AGENTS.md').write_text('See [missing](docs/nope.md) and /workspace/old\n', encoding='utf-8')
            errors = linter.check_doc_hygiene(root, max_agents_bytes=10)
            self.assertTrue(any('exceeding budget' in e for e in errors))
            self.assertTrue(any('docs/nope.md' in e for e in errors))
            self.assertTrue(any('/workspace/' in e for e in errors))

    def test_rejects_hot_tabs_missing_horizontal_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'web-v11').mkdir()
            (root / 'web-v11/app.css').write_text(
                '.view{visibility:hidden;content-visibility:hidden}\n'
                '@media (prefers-reduced-motion:reduce){:root{--duration-fast:0ms;--duration-base:0ms;--duration-slow:0ms}}\n'
                '.hot-tabs{gap:4px}\n',
                encoding='utf-8',
            )
            errors = linter.check_css_view_and_motion_invariants(root)
            self.assertTrue(any('.hot-tabs' in e for e in errors))

    def test_rejects_external_icon_font_cdn_and_off_grid_icons(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'web-v11/features').mkdir(parents=True)
            (root / 'web-v11/index.html').write_text(
                '<svg class="ico ico-search" viewBox="0 0 1024 1024" fill="currentColor"></svg>', encoding='utf-8')
            (root / 'web-v11/lib.js').write_text('const x = 1;\n', encoding='utf-8')
            (root / 'web-v11/features/brief.js').write_text("const FONT = 'https://fonts.googleapis.com/css2?family=Noto';\n", encoding='utf-8')
            errors = linter.check_icon_invariants(root)
            self.assertTrue(any('features/brief.js' in e for e in errors), errors)
            self.assertTrue(any('svg.ico[0]' in e for e in errors), errors)
            self.assertTrue(any('icon() helper' in e for e in errors), errors)

    def test_rejects_hotsearch_provider_missing_stability_or_duplicate_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'rebang/contract').mkdir(parents=True)
            (root / 'rebang/hotsearch/providers').mkdir(parents=True)
            (root / 'rebang/hotsearch/providers/a.py').write_text('def fetch(h, n): return []\n', encoding='utf-8')
            (root / 'rebang/hotsearch/providers/b.py').write_text('def fetch(h, n): return []\n', encoding='utf-8')
            (root / 'rebang/contract/hotsearch.json').write_text(
                json.dumps({'providers': [
                    {'id': 'a', 'name': 'A', 'enabled': True, 'order': 1, 'endpoint': 'https://a.test/'},
                    {'id': 'b', 'name': 'B', 'enabled': True, 'order': 1, 'endpoint': 'https://b.test/', 'stability': 'mid'},
                ]}),
                encoding='utf-8',
            )
            errors = linter.check_contract_and_types_sync(root)
            self.assertTrue(any("missing required field 'stability'" in e for e in errors))
            self.assertTrue(any('duplicate hotsearch provider order' in e for e in errors))

    def _write_clean_publish_entries(self, root: Path) -> None:
        (root / 'tools').mkdir(exist_ok=True)
        (root / 'deploy').mkdir(exist_ok=True)
        clean_plist = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!-- NEVER access /Volumes/kwin_SSD or /Volumes/资料盘 or /volumes/ext -->\n'
            '<plist version="1.0"><dict>'
            '<key>Stage</key><string>/Users/kwin/projects/shiguang-news-publish/x-inbox-stage</string>'
            '<key>LocalSub</key><string>/Users/kwin/volumes/local-cache</string>'
            '<key>ParenSub</key><string>/Users/kwin/archive(2026)/volumes/local-cache</string>'
            '<key>BracketSub</key><string>/Users/kwin/dir[1]/Volumes/stage</string>'
            '<key>DataUser</key><string>/System/Volumes/Data/Users/kwin/projects/shiguang-news-publish/x-inbox-stage</string>'
            '</dict></plist>\n'
        )
        clean_sh = (
            '#!/bin/sh\n'
            '# NEVER access /Volumes/kwin_SSD or /Volumes/资料盘 or /volumes/ext\n'
            'STAGE=/Users/kwin/projects/shiguang-news-publish/x-inbox-stage\n'
            'LOCAL=/Users/kwin/volumes/local-cache\n'
            'PAREN="/Users/kwin/archive(2026)/volumes/local-cache"\n'
            'BRACKET="/Users/kwin/dir[1]/Volumes/stage"\n'
            'DATA_USER=/System/Volumes/Data/Users/kwin/projects/shiguang-news-publish/x-inbox-stage\n'
            'echo ok # avoid /Volumes/kwin_SSD\n'
        )
        clean_py = (
            '# NEVER access /Volumes/kwin_SSD or /Volumes/资料盘 or /volumes/ext\n'
            "STAGE = '/Users/kwin/projects/shiguang-news-publish/x-inbox-stage'\n"
            "LOCAL = '/Users/kwin/volumes/local-cache'\n"
            "PAREN = '/Users/kwin/archive(2026)/volumes/local-cache'\n"
            "BRACKET = '/Users/kwin/dir[1]/Volumes/stage'\n"
            "DATA_USER = '/System/Volumes/Data/Users/kwin/projects/shiguang-news-publish/x-inbox-stage'\n"
        )
        for rel in linter.PUBLISH_INTERNAL_DISK_ENTRIES:
            path = root / rel
            if rel.endswith(('.plist', '.plist.example')):
                path.write_text(clean_plist, encoding='utf-8')
            elif rel.endswith('.py'):
                path.write_text(clean_py, encoding='utf-8')
            else:
                path.write_text(clean_sh, encoding='utf-8')

    def test_publish_entries_allow_comments_and_internal_subdirs_across_all_seven_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._write_clean_publish_entries(root)
            self.assertEqual(linter.check_no_external_volume_in_publish_entries(root), [])

    def test_rejects_hardcoded_external_volume_variants_across_all_seven_publish_entries(self):
        bad_paths = (
            '/Volumes/kwin_SSD/Development/shiguang-data/x-inbox',
            '/Volumes/资料盘/x-inbox',
            '/Volumes/资料盘 (1)/x-inbox',
            '/Volumes/(Backup)/x-inbox',
            '/Volumes/My SSD/x-inbox',
            '/Volumes/disk,1/x-inbox',
            '/Volumes/*disk/x-inbox',
            '/volumes/kwin_SSD/x-inbox',
            '//Volumes/kwin_SSD/x-inbox',
            '/System/Volumes/Data/Volumes/kwin_SSD/x-inbox',
        )
        for rel in linter.PUBLISH_INTERNAL_DISK_ENTRIES:
            for bad in bad_paths:
                with self.subTest(rel=rel, bad=bad):
                    with tempfile.TemporaryDirectory() as tmp:
                        root = Path(tmp)
                        self._write_clean_publish_entries(root)
                        target = root / rel
                        if rel.endswith(('.plist', '.plist.example')):
                            target.write_text(
                                '<?xml version="1.0" encoding="UTF-8"?>\n'
                                f'<plist version="1.0"><dict><key>Dir</key><string>{bad}</string></dict></plist>\n',
                                encoding='utf-8',
                            )
                        elif rel.endswith('.py'):
                            target.write_text(f"X_INBOX = '{bad}'\n", encoding='utf-8')
                        else:
                            target.write_text(f'#!/bin/sh\nDEST="{bad}"\n', encoding='utf-8')
                        errors = linter.check_no_external_volume_in_publish_entries(root)
                        self.assertTrue(any(rel in e for e in errors), (rel, bad, errors))

    def test_rejects_ruff_dead_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'rebang').mkdir()
            (root / 'rebang/bad.py').write_text(
                'import os\n'
                'def dup():\n    unused = 1\n    return 0\n'
                'def dup():\n    return 1\n',
                encoding='utf-8',
            )
            errors = linter.check_ruff_dead_code(root)
            joined = '\n'.join(errors)
            self.assertIn('F401', joined)
            self.assertIn('F841', joined)
            self.assertIn('F811', joined)


if __name__ == '__main__':
    unittest.main()
