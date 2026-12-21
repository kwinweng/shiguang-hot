"""本地验收和手动检查工作流用同一份依赖、同一套命令；工作流只手动触发、只读权限。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ToolchainTest(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / '.github/workflows/hourly.yml').read_text(encoding='utf-8')
        self.rules = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')

    def test_ci_and_local_acceptance_share_dependencies_and_commands(self):
        installs = [line.strip() for line in self.workflow.splitlines() if 'pip install' in line]
        self.assertEqual(installs, ['- run: python -m pip install -r requirements-test.txt'])
        for command in ('- run: python -m pytest -q -rs', '- run: node --test tests/*.test.js'):
            self.assertIn(command, self.workflow)
        self.assertNotIn('unittest discover', self.workflow)
        # Keep real permission checks: prepare and verify a private temp directory before pytest.
        prep = self.workflow.index('name: Prepare a private test directory')
        pytest = self.workflow.index('- run: python -m pytest -q -rs')
        setup = self.workflow[prep:pytest]
        self.assertIn('mktemp -d "/run/user/$(id -u)/shiguang-tests.XXXXXX"', setup)
        self.assertIn('\n          "$TEST_TMP/check-exec"\n', setup)
        self.assertIn("open_private_dir(os.environ['TEST_TMP'])", setup)
        self.assertIn('>> "$GITHUB_ENV"', setup)
        self.assertNotIn("env: {TMPDIR: '${{ runner.temp }}'}", self.workflow)
        self.assertIn('--with-requirements requirements-test.txt', self.rules)
        self.assertNotIn('--with pytest', self.rules)
        packages = {line.strip() for line in (ROOT / 'requirements-test.txt').read_text(encoding='utf-8').splitlines()
                    if line.strip() and not line.startswith('#')}
        self.assertLessEqual({'pytest', 'playwright', 'beautifulsoup4', 'lxml', 'pillow', 'ruff', 'segno'}, packages)

    def test_ruff_deadcode_gate_wired(self):
        expected = 'python -m ruff check --no-cache --select F401,F841,F811 rebang tools tests'
        pr_ci = (ROOT / '.github/workflows/pr-ci.yml').read_text(encoding='utf-8')
        check_sh = (ROOT / 'scripts/check.sh').read_text(encoding='utf-8')
        self.assertIn('python -m pip install -r requirements-test.txt', pr_ci)
        self.assertIn('python tools/lint_repo_rules.py', pr_ci)
        self.assertIn(expected, check_sh)

    def test_workflow_stays_manual_and_read_only(self):
        # 要加自动触发或写权限，先经阿欢批准（建例程是红灯），再改这里。
        self.assertIn('\non:\n  workflow_dispatch:\npermissions: {contents: read}\njobs:\n', self.workflow)
        self.assertEqual(self.workflow.count('permissions:'), 1)
        for trigger in ('push:', 'pull_request', 'schedule:', 'workflow_run:', 'cron'):
            self.assertNotIn(trigger, self.workflow)


if __name__ == '__main__':
    unittest.main()
