"""tests/conftest.py 的「测试不许改仓库文件」守卫自测：在临时 Git 仓库里跑一遍真 pytest，看退出码。"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = 'docs/rebang-v1/evidence/history-favorites-search'


def _git(repo, *args):
    subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True,
                   env={**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'})


class TrackedStateGuardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp.name) / 'repo'
        (self.repo / 'tests').mkdir(parents=True)
        for name in ('__init__.py', '_tmp_isolation.py', 'conftest.py', 'screenshot_evidence.py'):
            shutil.copyfile(ROOT / 'tests' / name, self.repo / 'tests' / name)
        (self.repo / EVIDENCE).mkdir(parents=True)
        (self.repo / EVIDENCE / '01-favorites-after-save.png').write_bytes(b'old')
        (self.repo / 'outside.txt').write_text('v1')
        (self.repo / 'tool.sh').write_text('echo')
        _git(self.repo, 'init', '-q')
        _git(self.repo, 'add', '-A')
        _git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'base')

    def reset(self):
        _git(self.repo, 'checkout', '-qf', 'HEAD', '--', '.')

    def tearDown(self):
        self.temp.cleanup()

    def run_pytest(self, body, evidence=None):
        (self.repo / 'tests' / 'test_case.py').write_text(
            'import os\nfrom pathlib import Path\nROOT = Path(__file__).resolve().parents[1]\n\n'
            'def test_case():\n' + ''.join(f'    {line}\n' for line in body.splitlines()) + '    pass\n')
        env = {k: v for k, v in os.environ.items() if k != 'REBANG_EVIDENCE_DIR'}
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        if evidence is not None:
            env['REBANG_EVIDENCE_DIR'] = evidence
        result = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', 'tests/test_case.py'],
                                cwd=self.repo, capture_output=True, text=True, env=env, timeout=120)
        return result.returncode, result.stdout + result.stderr

    def assertFails(self, body, evidence=None):
        code, out = self.run_pytest(body, evidence)
        self.assertEqual(code, 1, out)
        self.assertIn('测试改动了仓库里已跟踪的文件', out)

    def assertPasses(self, body, evidence=None):
        code, out = self.run_pytest(body, evidence)
        self.assertEqual(code, 0, out)

    # ---- 默认：任何已跟踪文件变化都判失败 ----
    def test_untouched_tree_passes(self):
        self.assertPasses('')

    def test_editing_clean_file_fails(self):
        self.assertFails("(ROOT / 'outside.txt').write_text('v2')")

    def test_editing_already_dirty_file_fails(self):
        (self.repo / 'outside.txt').write_text('dirty')
        self.assertFails("(ROOT / 'outside.txt').write_text('dirtier')")

    def test_deleting_tracked_file_fails(self):
        self.assertFails("(ROOT / 'outside.txt').unlink()")

    def test_restoring_dirty_file_counts_as_change(self):
        (self.repo / 'outside.txt').write_text('dirty')
        self.assertFails("(ROOT / 'outside.txt').write_text('v1')")

    def test_non_executable_permission_change_fails(self):
        self.assertFails("os.chmod(ROOT / 'outside.txt', 0o600)")

    def test_refresh_does_not_exempt_content_plus_permission_change(self):
        self.assertFails(f"p = ROOT / '{EVIDENCE}' / '01-favorites-after-save.png'\n"
                         "p.write_bytes(b'new')\np.chmod(0o600)", evidence=EVIDENCE)

    def test_index_only_change_fails_even_for_refreshable_screenshot(self):
        for name, refresh in (('outside.txt', None), (EVIDENCE + '/01-favorites-after-save.png', EVIDENCE)):
            with self.subTest(name=name):
                self.assertFails("import subprocess\n"
                                 f"p = ROOT / {name!r}\noriginal = p.read_bytes()\n"
                                 "p.write_bytes(b'new')\n"
                                 "subprocess.run(['git', 'add', '--', str(p)], check=True)\n"
                                 "p.write_bytes(original)", evidence=refresh)
                self.reset()

    def test_intent_to_add_becoming_staged_fails(self):
        # R2：空文件 git add -N 后再正式 git add，ls-files --stage 输出不变，但暂存区变了。
        (self.repo / 'empty').write_bytes(b'')
        _git(self.repo, 'add', '-N', 'empty')
        self.assertFails("import subprocess\nsubprocess.run(['git', 'add', 'empty'], check=True)")

    def test_git_disappearing_after_failed_start_sample_fails(self):
        # R2：开始取样失败（索引损坏），测试里再移走 .git，不能报成功。
        (self.repo / '.git' / 'index').write_bytes(b'broken index')
        code, output = self.run_pytest("import shutil\nshutil.move(str(ROOT / '.git'), str(ROOT.parent / 'moved-git'))")
        self.assertEqual(code, 1, output)
        self.assertIn('本次未能检查已跟踪文件', output)

    def test_source_tree_without_git_still_passes_with_notice(self):
        shutil.rmtree(self.repo / '.git')
        code, output = self.run_pytest('')
        self.assertEqual(code, 0, output)
        self.assertIn('本次未能检查已跟踪文件', output)

    def test_chmod_fails(self):
        self.assertFails("os.chmod(ROOT / 'tool.sh', 0o755)")

    def test_chmod_is_detected_with_filemode_disabled(self):
        _git(self.repo, 'config', 'core.filemode', 'false')
        self.assertFails("os.chmod(ROOT / 'tool.sh', 0o755)")

    def test_edit_is_detected_with_assume_unchanged(self):
        _git(self.repo, 'update-index', '--assume-unchanged', 'outside.txt')
        self.assertFails("(ROOT / 'outside.txt').write_text('v2')")

    def test_dirty_file_swapped_for_symlink_with_same_bytes_fails(self):
        # X3：目录外已有未提交改动的文件，被换成指向留档目录内同内容文件的软链接。
        (self.repo / 'outside.txt').write_text('same')
        (self.repo / EVIDENCE / '01-favorites-after-save.png').write_text('same')
        body = ("p = ROOT / 'outside.txt'\np.unlink()\n"
                f"p.symlink_to(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png')")
        self.assertFails(body)
        (self.repo / 'outside.txt').unlink()
        (self.repo / 'outside.txt').write_text('same')
        self.assertFails(body, evidence=EVIDENCE)   # 设了刷新留档也不放行目录外的文件

    def test_untracked_dirty_state_preexisting_is_not_blamed(self):
        (self.repo / 'outside.txt').write_text('dirty before the run')
        self.assertPasses('')

    # ---- 显式刷新留档：只放行那个目录下的 png 普通文件 ----
    def test_screenshot_change_without_refresh_fails(self):
        self.assertFails(f"(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png').write_bytes(b'new')")

    def test_refresh_allows_screenshot(self):
        self.assertPasses(f"(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png').write_bytes(b'new')", evidence=EVIDENCE)
        self.assertPasses(f"(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png').write_bytes(b'newer')", evidence=EVIDENCE + '/')
        # 刷新出来正好和已提交的一样（改动前是脏的）也放行
        self.assertPasses(f"(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png').write_bytes(b'old')", evidence=EVIDENCE)

    def test_refresh_still_flags_changes_outside(self):
        self.assertFails(f"(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png').write_bytes(b'new')\n"
                         "(ROOT / 'outside.txt').write_text('v2')", evidence=EVIDENCE)

    def test_refresh_pointing_elsewhere_exempts_nothing(self):
        for value in ('.', 'docs', 'docs/rebang-v1/evidence', str(self.repo), str(self.repo / EVIDENCE),
                      EVIDENCE + '/../history-favorites-search-x'):
            self.reset()
            self.assertFails("(ROOT / 'outside.txt').write_text('v2')", evidence=value)
            self.reset()
            self.assertFails(f"(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png').write_bytes(b'new')", evidence=value)

    def test_refresh_does_not_allow_deleting_or_linking_screenshots(self):
        self.assertFails(f"(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png').unlink()", evidence=EVIDENCE)
        self.reset()
        (self.repo / 'elsewhere.png').write_bytes(b'x')
        self.assertFails(f"p = ROOT / '{EVIDENCE}' / '01-favorites-after-save.png'\np.unlink()\np.symlink_to(ROOT / 'elsewhere.png')",
                         evidence=EVIDENCE)

    def test_refresh_does_not_allow_non_png(self):
        _git(self.repo, 'rm', '-q', '--cached', EVIDENCE + '/01-favorites-after-save.png')
        (self.repo / EVIDENCE / 'notes.txt').write_text('a')
        _git(self.repo, 'add', EVIDENCE + '/notes.txt')
        _git(self.repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'notes')
        self.assertFails(f"(ROOT / '{EVIDENCE}' / 'notes.txt').write_text('b')", evidence=EVIDENCE)

    def test_refresh_does_not_exempt_another_png(self):
        path = self.repo / EVIDENCE / 'other.png'
        path.write_bytes(b'old')
        _git(self.repo, 'add', EVIDENCE + '/other.png')
        self.assertFails(f"(ROOT / '{EVIDENCE}' / 'other.png').write_bytes(b'new')", evidence=EVIDENCE)

    def test_refresh_does_not_exempt_executable_bit_change(self):
        self.assertFails(f"os.chmod(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png', 0o755)",
                         evidence=EVIDENCE)

    def test_guard_preserves_an_existing_nonzero_exit_status(self):
        code, output = self.run_pytest("(ROOT / 'outside.txt').write_text('v2')\nraise KeyboardInterrupt")
        self.assertEqual(code, 2, output)
        self.assertIn('测试改动了仓库里已跟踪的文件', output)

    def test_refresh_through_symlinked_parent_is_not_exempt(self):
        real = self.repo / 'real-evidence'
        shutil.copytree(self.repo / EVIDENCE, real)
        shutil.rmtree(self.repo / 'docs' / 'rebang-v1' / 'evidence')
        (self.repo / 'docs' / 'rebang-v1' / 'evidence').mkdir()
        (self.repo / EVIDENCE).symlink_to(real, target_is_directory=True)
        self.assertFails(f"(ROOT / '{EVIDENCE}' / '01-favorites-after-save.png').write_bytes(b'new')", evidence=EVIDENCE)


if __name__ == '__main__':
    unittest.main()
