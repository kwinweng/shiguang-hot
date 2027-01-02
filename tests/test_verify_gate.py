"""Offline unit tests for the item:986 self-verification gate components."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools import check_hardcoded_paths as gate

ROOT = Path(__file__).resolve().parents[1]
VERIFY_SH = ROOT / 'scripts' / 'verify.sh'
CHECKLIST_MD = ROOT / 'docs' / 'VERIFY-CHECKLIST.md'

# Assemble test fixture tokens dynamically so this test file stays violation-free.
HOMEBREW_PY = '/'.join(('', 'opt', 'homebrew', 'bin', 'python3'))
USERS_ROOT = '/'.join(('', 'Users'))


class TestHardcodedPathsGate:
    def test_current_repo_passes_with_zero_false_positives(self):
        assert gate.scan_root(ROOT) == []
        proc = subprocess.run(
            [sys.executable, str(ROOT / 'tools' / 'check_hardcoded_paths.py')],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert 'hardcoded paths ok' in proc.stdout

    def test_allows_normal_production_baseline_samples(self, tmp_path: Path):
        (tmp_path / 'scripts').mkdir()
        (tmp_path / 'tools').mkdir()
        (tmp_path / 'tests').mkdir()
        (tmp_path / 'rebang').mkdir()

        (tmp_path / 'scripts' / 'ok.sh').write_text(
            '#!/usr/bin/env bash\n'
            'export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"\n'
            'python3 -m pytest -q\n',
            encoding='utf-8',
        )
        (tmp_path / 'tools' / 'ok.py').write_text(
            '#!/usr/bin/env python3\n'
            '# Placeholder comment: /Users/<user>/repo and /Users/$USER/repo\n'
            "FORBIDDEN_PREFIXES = ('/Users/', '/tmp/')\n"
            'HOVERCARD_HTML = \'<a data-hovercard-url="/users/alice/hovercard">ok</a>\'\n',
            encoding='utf-8',
        )
        # Audited baseline redaction fixture in tests/test_rebang_health.py remains allowed.
        (tmp_path / 'tests' / 'test_rebang_health.py').write_text(
            f"raw = '{USERS_ROOT}/private/.config/session'\n",
            encoding='utf-8',
        )
        # Non-scanned docs directory is out of default scope.
        (tmp_path / 'docs').mkdir()
        (tmp_path / 'docs' / 'note.md').write_text(
            f'Example path: {USERS_ROOT}/alice/example\n',
            encoding='utf-8',
        )

        assert gate.scan_root(tmp_path) == []

    def test_blocks_hardcoded_homebrew_python_variants(self, tmp_path: Path):
        (tmp_path / 'scripts').mkdir()
        (tmp_path / 'tools').mkdir()
        (tmp_path / 'scripts' / 'bad.sh').write_text(
            f'#!{HOMEBREW_PY}\n'
            f'exec "{HOMEBREW_PY}" -m pytest\n',
            encoding='utf-8',
        )
        (tmp_path / 'tools' / 'bad.py').write_text(
            f"PY = '{HOMEBREW_PY}.11'\n",
            encoding='utf-8',
        )

        findings = gate.scan_root(tmp_path)
        assert len(findings) == 3
        assert all(f.rule == 'hardcoded-homebrew-python' for f in findings)
        assert {f.path for f in findings} == {'scripts/bad.sh', 'tools/bad.py'}

        proc = subprocess.run(
            [sys.executable, str(ROOT / 'tools' / 'check_hardcoded_paths.py'), '--root', str(tmp_path)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert 'hardcoded-homebrew-python' in proc.stderr

    @pytest.mark.parametrize(
        'rel_path,content',
        [
            ('rebang/leak.py', f'DATA_DIR = "{USERS_ROOT}/alice/repo/data"\n'),
            ('tools/leak.sh', f'export PATH="/usr/bin:{USERS_ROOT}/alice/bin"\n'),
            ('scripts/space_dir.sh', f'cd "{USERS_ROOT}/alice/My Project/sub dir" && pwd\n'),
            ('tests/test_space_user.py', f"CFG = '{USERS_ROOT}/alice smith/my docs/cfg.json'\n"),
            ('scripts/escaped_space.sh', f'ls {USERS_ROOT}/alice\\ smith/my\\ repo/run.sh\n'),
            ('tools/quoted.json', f'{{"cmd": "\\"{USERS_ROOT}/bob_1/space dir/run.sh\\""}}\n'),
            ('tests/test_rebang_health.py', f"leak = '{USERS_ROOT}/alice/personal/secret'\n"),
        ],
    )
    def test_blocks_personal_users_paths_including_spaces_and_quotes(
        self, tmp_path: Path, rel_path: str, content: str
    ):
        target = tmp_path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding='utf-8')

        findings = gate.scan_root(tmp_path)
        assert len(findings) == 1, findings
        assert findings[0].path == rel_path
        assert findings[0].rule == 'hardcoded-users-path'
        assert findings[0].line == 1

    def test_skips_symlinks_and_tg_db_safely(self, tmp_path: Path):
        (tmp_path / 'tools').mkdir()
        outside = tmp_path / 'outside.py'
        outside.write_text(f'BAD = "{USERS_ROOT}/alice/outside"\n', encoding='utf-8')
        os.symlink(outside, tmp_path / 'tools' / 'link.py')
        # Even if a fake tg.db file exists in a scan dir, the scanner must never read it.
        (tmp_path / 'tools' / 'tg.db').write_text(
            f'{USERS_ROOT}/alice/never-read-tgdb\n', encoding='utf-8'
        )
        assert gate.scan_root(tmp_path) == []


class TestVerifyScriptAndChecklist:
    def test_verify_sh_syntax_executable_help_and_contracts(self):
        assert VERIFY_SH.is_file()
        assert os.access(VERIFY_SH, os.X_OK), 'scripts/verify.sh must be executable'

        syntax = subprocess.run(
            ['bash', '-n', str(VERIFY_SH)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert syntax.returncode == 0, syntax.stderr

        help_proc = subprocess.run(
            ['bash', str(VERIFY_SH), '--help'],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert help_proc.returncode == 0
        assert '--full' in help_proc.stdout
        assert 'check_hardcoded_paths.py' in help_proc.stdout

        bad_arg = subprocess.run(
            ['bash', str(VERIFY_SH), '--no-such-flag'],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert bad_arg.returncode == 2

        text = VERIFY_SH.read_text(encoding='utf-8')
        assert 'SKIPPED (fast mode; pass --full for full suite)' in text
        assert 'trap cleanup EXIT INT TERM' in text
        assert 'mktemp -d /tmp/shiguang-hot-verify.XXXXXX' in text
        assert '=== VERIFY SUMMARY ===' in text
        assert 'tools/check_hardcoded_paths.py' in text
        assert 'tools/lint_repo_rules.py' in text
        assert 'F401,F841,F811' in text

    def test_verify_sh_blocks_dirty_tg_db_in_isolated_temp_repo(self, tmp_path: Path):
        repo = tmp_path / 'mini-repo'
        (repo / 'scripts').mkdir(parents=True)
        (repo / 'scripts' / 'verify.sh').write_text(
            VERIFY_SH.read_text(encoding='utf-8'), encoding='utf-8'
        )
        os.chmod(repo / 'scripts' / 'verify.sh', 0o755)
        subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
        subprocess.run(['git', 'config', 'user.email', 'test@example.com'], cwd=repo, check=True)
        subprocess.run(['git', 'config', 'user.name', 'Test'], cwd=repo, check=True)
        (repo / 'README.md').write_text('init\n', encoding='utf-8')
        subprocess.run(['git', 'add', 'README.md', 'scripts/verify.sh'], cwd=repo, check=True)
        subprocess.run(['git', 'commit', '-q', '-m', 'init'], cwd=repo, check=True)

        # Synthetic untracked tg.db in temp repo must trigger Step 1 redline block.
        (repo / 'tg.db').write_bytes(b'fake')
        proc = subprocess.run(
            ['bash', str(repo / 'scripts' / 'verify.sh')],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert 'tg.db redline violated' in proc.stderr
        assert '=== VERIFY SUMMARY ===' in proc.stdout
        assert 'overall: FAIL' in proc.stdout

    def test_verify_checklist_exists_within_60_lines_and_covers_all_4_rules(self):
        assert CHECKLIST_MD.is_file()
        text = CHECKLIST_MD.read_text(encoding='utf-8')
        lines = text.splitlines()
        assert len(lines) <= 60, f'VERIFY-CHECKLIST.md has {len(lines)} lines (>60)'
        for required in (
            'bash scripts/verify.sh',
            '正常生产基线放行样本',
            '禁重定向',
            '0 重试',
            '超大整数',
            'UTF-16',
            '软硬链',
            '并发去重',
            '事前验收合同',
            '高风险改动按需补充关键反例',
            'tg.db',
            ':00–:25',
            ':15–:35',
        ):
            assert required in text, f'VERIFY-CHECKLIST.md missing required item: {required}'
