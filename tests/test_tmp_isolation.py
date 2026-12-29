"""测试私有临时目录隔离与防误删保护专项回归/验收测试（item:1106）。

全部在独立隔离的迷你仓库与外置私有父目录中运行真实子进程，覆盖：
1. 无 var/ 样本：正常成功、测试失败、可捕获中断（SIGINT/SIGTERM）、子进程沿用；
2. 预置合成 var/ 样本：原内容一字节不变、旧 var/ 不清、违规写入 var/ 必被守卫拦截；
3. 两次独立并行运行：互不覆盖、各自清理；
4. 防误删红线：目录内外部软链接绝不跟随删除、目录本身被替换成软链接或标记被篡改时保留并报告、
   不扫删兄弟残留目录、不清父目录、无法清理（只读权限）时保留并报告且保留原退出码；
5. 临时目录不可用（落工作区、软链接、共享世界可写目录、不存在、不可写）立即停止不回落；
6. 归档与翻译真实落盘于私有临时目录，未删用例或跳过检查。
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests._tmp_isolation import (
    ENV_TMP_BASE,
    ENV_TMP_ROOT,
    TestTempIsolationError,
    create_or_attach_session,
)

ROOT = Path(__file__).resolve().parents[1]


def _clean_env(base_dir: Path, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    """构造脱离当前父测试隔离会话的干净子进程环境，确保子进程独立创建自己的私有临时目录。"""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in (ENV_TMP_ROOT, ENV_TMP_BASE, 'REBANG_TRANSLATE_CACHE', 'REBANG_X_DUMP', 'REBANG_WEIBO_OUTPUT', 'PYTHONPATH')
    }
    env[ENV_TMP_BASE] = str(base_dir)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    # 供迷你仓库子进程导入主仓 rebang 包，同时保留独立 pytest 根目录。
    env['PYTHONPATH'] = str(ROOT)
    if extra:
        env.update(extra)
    return env


def _make_mini_repo(parent: Path, name: str = 'mini-repo') -> Path:
    repo = parent / name
    (repo / 'tests').mkdir(parents=True)
    for fname in ('__init__.py', '_tmp_isolation.py', 'conftest.py', 'screenshot_evidence.py'):
        shutil.copyfile(ROOT / 'tests' / fname, repo / 'tests' / fname)
    return repo


class TestTempIsolationTests(unittest.TestCase):
    def setUp(self):
        # 顶层测试底座建在当前受控私有临时空间下，测试结束自动清理。
        self._outer = tempfile.TemporaryDirectory(prefix='iso-suite-')
        self.outer = Path(self._outer.name).resolve()
        self.base = self.outer / 'private-base'
        self.base.mkdir(mode=0o700)
        os.chmod(self.base, 0o700)

    def tearDown(self):
        # 恢复测试中可能故意改成只读的目录权限，避免测试底座自身清理失败。
        for root_dir, dirs, _files in os.walk(self.outer):
            for d in dirs:
                p = Path(root_dir) / d
                try:
                    if not p.is_symlink():
                        os.chmod(p, 0o700)
                except OSError:
                    pass
        self._outer.cleanup()

    def _run_pytest_in(self, repo: Path, test_body: str, *, base_dir: Path | None = None, extra_env: dict[str, str] | None = None):
        (repo / 'tests' / 'test_probe.py').write_text(test_body, encoding='utf-8')
        env = _clean_env(base_dir if base_dir is not None else self.base, extra=extra_env)
        return subprocess.run(
            [sys.executable, '-m', 'pytest', '-q', 'tests/test_probe.py'],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_no_var_sample_real_archive_and_translate_isolated_and_cleaned(self):
        repo = _make_mini_repo(self.outer, 'repo-no-var')
        report_file = self.outer / 'observed.json'
        body = f"""
import json
import os
import subprocess
import sys
from pathlib import Path

from importlib import import_module
from rebang.translate import Translator
from tests._tmp_isolation import ENV_TMP_ROOT

REPO = Path(__file__).resolve().parents[1]

def test_real_archive_translate_and_child():
    run_root = Path(os.environ[ENV_TMP_ROOT])
    assert not run_root.is_relative_to(REPO)
    assert not (REPO / 'var').exists()

    # 1. 归档真实执行并落盘于私有临时目录
    out_site = run_root / 'site-out'
    out_site.mkdir(parents=True, exist_ok=True)
    items = [{{
        'id': 'bbc-world:iso-1',
        'kind': 'news',
        'channel': 'current',
        'source_id': 'bbc-world',
        'source_name': 'BBC World',
        'title': '隔离归档样本标题',
        'summary': '隔离归档样本摘要',
        'url': 'https://example.test/iso-1',
        'published_at': '2026-12-08T02:00:00Z',
        'lang': 'zh',
        'translated': False,
    }}]
    archive_mod = import_module('rebang.archive.build')
    archive_mod.build(items, out_site, summarize_history=False)
    archive_index = run_root / 'var/rebang/archive/index.json'
    assert archive_index.is_file()

    # 2. 翻译缓存/待译/锁文件真实执行并落盘于私有临时目录
    tr = Translator()
    tr.translate_detailed(['Hello isolation world'], 'en')
    tr.save()
    tr_dir = run_root / 'var/rebang/translate'
    assert (tr_dir / 'cache.json').is_file()
    assert (tr_dir / 'pending.json').is_file()
    assert (tr_dir / '.cache.lock').is_file()

    # 3. 子进程沿用同一私有临时目录（不写工作区 var/，也不提前删父目录）
    child = subprocess.run(
        [
            sys.executable, '-c',
            'import importlib, os; '
            'ab = importlib.import_module("rebang.archive.build"); '
            'print(str(ab.DEFAULT_ARCHIVE_DIR)); '
            'print(os.environ["REBANG_TRANSLATE_CACHE"])'
        ],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    )
    lines = [ln.strip() for ln in child.stdout.splitlines() if ln.strip()]
    assert lines[0] == str(run_root / 'var/rebang/archive')
    assert lines[1] == str(run_root / 'var/rebang/translate/cache.json')
    assert not (REPO / 'var').exists()

    Path({str(report_file)!r}).write_text(json.dumps({{'run_root': str(run_root)}}), encoding='utf-8')
"""
        proc = self._run_pytest_in(repo, body)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        observed = json.loads(report_file.read_text(encoding='utf-8'))
        run_root = Path(observed['run_root'])
        self.assertFalse((repo / 'var').exists(), '工作区不得生成 var/')
        self.assertFalse((repo / '.pytest_cache').exists(), '工作区不得生成 .pytest_cache')
        self.assertFalse(run_root.exists(), '测试结束后本次私有临时目录应自动清除')
        self.assertEqual(list(self.base.iterdir()), [], '私有父目录中无残留')

    def test_preexisting_var_preserved_and_direct_var_write_rejected(self):
        repo = _make_mini_repo(self.outer, 'repo-with-var')
        pre_keep = repo / 'var/rebang/archive/preexisting.json'
        pre_keep.parent.mkdir(parents=True)
        pre_keep.write_text('{"keep": "synthetic-preexisting"}\n', encoding='utf-8')
        pre_tr = repo / 'var/rebang/translate/cache.json'
        pre_tr.parent.mkdir(parents=True)
        pre_tr.write_text('{"entries": {"k": "keep"}}\n', encoding='utf-8')

        # 正常测试：预置 var/ 保持一字节不变，测试产物走私有临时目录并在结束自动清除
        ok_body = """
from rebang.translate import Translator

def test_does_not_touch_preexisting_var():
    tr = Translator()
    tr.translate_detailed(['Synthetic English line'], 'en')
    tr.save()
"""
        proc = self._run_pytest_in(repo, ok_body)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(pre_keep.read_text(encoding='utf-8'), '{"keep": "synthetic-preexisting"}\n')
        self.assertEqual(pre_tr.read_text(encoding='utf-8'), '{"entries": {"k": "keep"}}\n')
        self.assertEqual(list(self.base.iterdir()), [])

        # 反例：硬编码直接往工作区 var/ 写入 -> 守卫必须拦截判失败，且绝不自动删旧 var/
        bad_body = """
from pathlib import Path
REPO = Path(__file__).resolve().parents[1]

def test_illegal_write_to_repo_var():
    (REPO / 'var/rebang/leaked.txt').write_text('bad', encoding='utf-8')
"""
        bad = self._run_pytest_in(repo, bad_body)
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
        self.assertIn('测试期间改动或生成了工作区 var/ 内容', bad.stdout + bad.stderr)
        self.assertEqual(pre_keep.read_text(encoding='utf-8'), '{"keep": "synthetic-preexisting"}\n')
        self.assertEqual(list(self.base.iterdir()), [], '即使测试失败，本次私有临时目录仍自动清理')

    def test_failed_test_preserves_exit_code_and_cleans_temp_dir(self):
        repo = _make_mini_repo(self.outer, 'repo-fail')
        marker = self.outer / 'fail-run.txt'
        body = f"""
import os
from pathlib import Path
from tests._tmp_isolation import ENV_TMP_ROOT

def test_intentional_failure():
    Path({str(marker)!r}).write_text(os.environ[ENV_TMP_ROOT], encoding='utf-8')
    assert False, 'boom'
"""
        proc = self._run_pytest_in(repo, body)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        run_root = Path(marker.read_text(encoding='utf-8').strip())
        self.assertFalse(run_root.exists(), '测试失败后私有临时目录应自动清理')
        self.assertFalse((repo / 'var').exists())

    def test_interrupt_sigterm_and_sigint_clean_temp_dir_and_keep_nonzero_status(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig.name):
                repo = _make_mini_repo(self.outer, f'repo-{sig.name.lower()}')
                ready = self.outer / f'ready-{sig.name}.txt'
                child_done = self.outer / f'child-done-{sig.name}.txt'
                script = (
                    'import os, subprocess, sys, time\n'
                    'from pathlib import Path\n'
                    'from tests._tmp_isolation import ensure_session_isolation\n'
                    f'sess = ensure_session_isolation(Path({str(repo)!r}))\n'
                    'child = subprocess.Popen([sys.executable, "-c", '
                    f'"import time; from pathlib import Path; time.sleep(0.25); Path({str(child_done)!r}).write_text(\'done\')"])\n'
                    f'Path({str(ready)!r}).write_text(str(sess.run_dir), encoding="utf-8")\n'
                    'time.sleep(30)\n'
                )
                env = _clean_env(self.base)
                proc = subprocess.Popen([sys.executable, '-c', script], cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                deadline = time.monotonic() + 10.0
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(ready.exists(), '子进程未就绪')
                run_root = Path(ready.read_text(encoding='utf-8').strip())
                self.assertTrue(run_root.is_dir())
                proc.send_signal(sig)
                _out, err = proc.communicate(timeout=15)
                self.assertNotEqual(proc.returncode, 0, f'{sig.name} 不得返回 0')
                self.assertTrue(child_done.exists(), '清理前应等待子进程正常退出')
                self.assertFalse(run_root.exists(), f'{sig.name} 后应自动清除本次临时目录: {err}')
                self.assertFalse((repo / 'var').exists())

    def test_two_parallel_runs_do_not_collide_and_both_clean_up(self):
        repo = _make_mini_repo(self.outer, 'repo-parallel')
        gate = self.outer / 'parallel-go'
        out1 = self.outer / 'p1.txt'
        out2 = self.outer / 'p2.txt'

        def spawn(tag: str, out_file: Path):
            code = (
                'import time\n'
                'from pathlib import Path\n'
                'from tests._tmp_isolation import ensure_session_isolation\n'
                f'sess = ensure_session_isolation(Path({str(repo)!r}))\n'
                f'(sess.run_dir / "marker.txt").write_text({tag!r}, encoding="utf-8")\n'
                f'Path({str(out_file)!r}).write_text(str(sess.run_dir), encoding="utf-8")\n'
                f'while not Path({str(gate)!r}).exists(): time.sleep(0.02)\n'
                f'assert (sess.run_dir / "marker.txt").read_text(encoding="utf-8") == {tag!r}\n'
            )
            return subprocess.Popen([sys.executable, '-c', code], cwd=repo, env=_clean_env(self.base), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        p1 = spawn('run-A', out1)
        p2 = spawn('run-B', out2)
        deadline = time.monotonic() + 10.0
        while (not out1.exists() or not out2.exists()) and time.monotonic() < deadline:
            time.sleep(0.03)
        self.assertTrue(out1.exists() and out2.exists())
        d1 = Path(out1.read_text(encoding='utf-8').strip())
        d2 = Path(out2.read_text(encoding='utf-8').strip())
        self.assertNotEqual(d1, d2)
        self.assertTrue(d1.is_dir() and d2.is_dir())
        gate.write_text('go', encoding='utf-8')
        _, err1 = p1.communicate(timeout=15)
        _, err2 = p2.communicate(timeout=15)
        self.assertEqual(p1.returncode, 0, err1)
        self.assertEqual(p2.returncode, 0, err2)
        self.assertFalse(d1.exists())
        self.assertFalse(d2.exists())
        self.assertEqual(list(self.base.iterdir()), [])

    def test_external_symlink_inside_temp_is_never_followed_and_sibling_stale_dir_untouched(self):
        external_dir = self.outer / 'external-target'
        external_dir.mkdir()
        external_file = external_dir / 'precious.txt'
        external_file.write_text('do-not-delete', encoding='utf-8')

        # 模拟上次硬中止残留的兄弟目录：绝不扫删
        stale_sibling = self.base / 'run-999999-stale-hard-kill'
        stale_sibling.mkdir(mode=0o700)
        (stale_sibling / 'leftover.txt').write_text('stay', encoding='utf-8')

        repo = _make_mini_repo(self.outer, 'repo-symlink')
        code = (
            'from pathlib import Path\n'
            'from tests._tmp_isolation import ensure_session_isolation\n'
            f'sess = ensure_session_isolation(Path({str(repo)!r}))\n'
            f'(sess.run_dir / "ext-dir-link").symlink_to(Path({str(external_dir)!r}))\n'
            f'(sess.run_dir / "ext-file-link").symlink_to(Path({str(external_file)!r}))\n'
        )
        proc = subprocess.run([sys.executable, '-c', code], cwd=repo, env=_clean_env(self.base), capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(external_dir.is_dir(), '外部目录不得被跟随软链接删除')
        self.assertEqual(external_file.read_text(encoding='utf-8'), 'do-not-delete')
        self.assertTrue((stale_sibling / 'leftover.txt').is_file(), '不得扫删历史残留兄弟目录')

    def test_replaced_dir_or_tampered_marker_or_unremovable_dir_is_preserved_and_reported(self):
        # 1. 临时目录路径本身被替换为指向外部目录的软链接 -> 拒绝删除、保留并报告
        repo = _make_mini_repo(self.outer, 'repo-replace')
        external = self.outer / 'victim-dir'
        external.mkdir()
        (external / 'safe.txt').write_text('intact', encoding='utf-8')
        code_swap = (
            'import shutil\n'
            'from pathlib import Path\n'
            'from tests._tmp_isolation import ensure_session_isolation\n'
            f'sess = ensure_session_isolation(Path({str(repo)!r}))\n'
            'target = sess.run_dir\n'
            'shutil.rmtree(target)\n'
            f'target.symlink_to(Path({str(external)!r}))\n'
        )
        p_swap = subprocess.run([sys.executable, '-c', code_swap], cwd=repo, env=_clean_env(self.base), capture_output=True, text=True, timeout=30)
        self.assertEqual(p_swap.returncode, 0)
        self.assertIn('保留临时目录未清理', p_swap.stderr)
        self.assertEqual((external / 'safe.txt').read_text(encoding='utf-8'), 'intact')

        # 2. 标记文件 token 被篡改 -> 归属不明，保留并报告
        code_tamper = (
            'import json\n'
            'from pathlib import Path\n'
            'from tests._tmp_isolation import OWNER_MARKER, ensure_session_isolation\n'
            f'sess = ensure_session_isolation(Path({str(repo)!r}))\n'
            'marker = sess.run_dir / OWNER_MARKER\n'
            'data = json.loads(marker.read_text(encoding="utf-8"))\n'
            'data["token"] = "tampered"\n'
            'marker.write_text(json.dumps(data), encoding="utf-8")\n'
            'print(sess.run_dir)\n'
        )
        p_tamper = subprocess.run([sys.executable, '-c', code_tamper], cwd=repo, env=_clean_env(self.base), capture_output=True, text=True, timeout=30)
        self.assertEqual(p_tamper.returncode, 0)
        self.assertIn('归属标记内容不匹配', p_tamper.stderr)
        preserved_dir = Path(p_tamper.stdout.strip().splitlines()[-1])
        self.assertTrue(preserved_dir.is_dir())

        # 3. 无法清理（目录内子目录被设为 0o500 只读不可删除项）-> 保留并报告，同时保留原测试失败退出码
        code_ro = (
            'import os, sys\n'
            'from pathlib import Path\n'
            'from tests._tmp_isolation import ensure_session_isolation\n'
            f'sess = ensure_session_isolation(Path({str(repo)!r}))\n'
            'locked = sess.run_dir / "locked-sub"\n'
            'locked.mkdir()\n'
            '(locked / "inside.txt").write_text("x", encoding="utf-8")\n'
            'os.chmod(locked, 0o500)\n'
            'print(sess.run_dir)\n'
            'sys.exit(7)\n'
        )
        p_ro = subprocess.run([sys.executable, '-c', code_ro], cwd=repo, env=_clean_env(self.base), capture_output=True, text=True, timeout=30)
        self.assertEqual(p_ro.returncode, 7, '无法清理时必须保留原退出状态')
        self.assertIn('保留临时目录未清理', p_ro.stderr)
        ro_run_dir = Path(p_ro.stdout.strip().splitlines()[-1])
        self.assertTrue(ro_run_dir.is_dir())

    def test_unavailable_temp_base_fails_closed_without_fallback(self):
        repo = _make_mini_repo(self.outer, 'repo-unavailable')

        # 1. 工作区内部路径
        inside = repo / 'var-attempt'
        inside.mkdir(mode=0o700)
        # 2. 软链接
        link_base = self.outer / 'link-base'
        link_base.symlink_to(self.base)
        # 3. 共享世界可写目录 (0o777)
        shared_dir = self.outer / 'shared-777'
        shared_dir.mkdir()
        os.chmod(shared_dir, 0o777)
        # 4. 不存在的目录
        missing_dir = self.outer / 'does-not-exist'
        # 5. 只读不可写目录 (0o500)
        ro_dir = self.outer / 'readonly-base'
        ro_dir.mkdir(mode=0o500)
        os.chmod(ro_dir, 0o500)

        for label, bad_base in (
            ('inside-repo', inside),
            ('symlink', link_base),
            ('world-writable', shared_dir),
            ('missing', missing_dir),
            ('readonly', ro_dir),
        ):
            with self.subTest(case=label):
                old_root = os.environ.pop(ENV_TMP_ROOT, None)
                old_base = os.environ.get(ENV_TMP_BASE)
                try:
                    os.environ[ENV_TMP_BASE] = str(bad_base)
                    with self.assertRaises(TestTempIsolationError):
                        create_or_attach_session(repo)
                finally:
                    if old_root is not None:
                        os.environ[ENV_TMP_ROOT] = old_root
                    if old_base is not None:
                        os.environ[ENV_TMP_BASE] = old_base
                    else:
                        os.environ.pop(ENV_TMP_BASE, None)
                self.assertFalse((repo / 'var').exists(), f'{label} 失败时绝不回落到工作区 var/')

    def test_unittest_entrypoint_isolates_and_cleans_up(self):
        proc = subprocess.run(
            [
                sys.executable, '-m', 'unittest',
                'tests.test_rebang_ingest.IngestTests.test_cli_no_fetch_writes_valid_file',
            ],
            cwd=ROOT,
            env=_clean_env(self.base),
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(list(self.base.iterdir()), [], 'unittest 入口结束后私有临时目录应自动清除')

    def test_real_pytest_sigint_and_sigterm_clean_pytest_cache_with_zero_leftover(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig.name):
                repo = _make_mini_repo(self.outer, f'repo-pytest-{sig.name.lower()}')
                ready = self.outer / f'pytest-ready-{sig.name}.txt'
                child_done = self.outer / f'pytest-child-{sig.name}.txt'
                child_code = (
                    'import time; from pathlib import Path; '
                    f'time.sleep(0.25); Path({str(child_done)!r}).write_text("done", encoding="utf-8")'
                )
                body = (
                    'import os, subprocess, sys, time\n'
                    'from pathlib import Path\n'
                    'from tests._tmp_isolation import ENV_TMP_ROOT\n\n'
                    'def test_wait_for_signal():\n'
                    f'    subprocess.Popen([sys.executable, "-c", {child_code!r}])\n'
                    f'    Path({str(ready)!r}).write_text(os.environ[ENV_TMP_ROOT], encoding="utf-8")\n'
                    '    time.sleep(30)\n'
                )
                (repo / 'tests' / 'test_sig_probe.py').write_text(body, encoding='utf-8')
                proc = subprocess.Popen(
                    [sys.executable, '-m', 'pytest', '-q', 'tests/test_sig_probe.py'],
                    cwd=repo,
                    env=_clean_env(self.base),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                deadline = time.monotonic() + 10.0
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue(ready.exists(), '真实 pytest 子进程未就绪')
                run_root = Path(ready.read_text(encoding='utf-8').strip())
                self.assertTrue(run_root.is_dir())
                proc.send_signal(sig)
                out, err = proc.communicate(timeout=15)
                self.assertNotEqual(proc.returncode, 0, f'真实 pytest {sig.name} 不得返回 0')
                self.assertTrue(child_done.exists(), '清理前应等待子进程退出')
                self.assertFalse(run_root.exists(), f'真实 pytest {sig.name} 后不得残留私有临时目录或 pytest-cache: {out}{err}')
                self.assertFalse((repo / 'var').exists())
                self.assertFalse((repo / '.pytest_cache').exists())

    def test_default_bound_function_args_redirect_to_private_temp_dir(self):
        repo = _make_mini_repo(self.outer, 'repo-default-args')
        body = """
import os
from pathlib import Path
from rebang import tgmeta
from rebang.bloggers import weread
from rebang.hotsearch import archive as hot_archive
from rebang.translate.pregate import DecisionPreGateCache
from tests._tmp_isolation import ENV_TMP_ROOT

REPO = Path(__file__).resolve().parents[1]

def test_default_param_calls_stay_isolated():
    run_root = Path(os.environ[ENV_TMP_ROOT])

    tgmeta.save_store({'ch/1': {'text': 'synthetic'}})
    assert (run_root / 'var/rebang/cache/tgmeta.json').is_file()

    weread.save_books({'books': []})
    assert (run_root / 'var/rebang/cache/weread-books.json').is_file()

    pg = DecisionPreGateCache()
    assert pg.path == run_root / 'var/rebang/translate/decision-pregate-cache.json'

    hot_archive.save_snapshot({
        'schema': 'rebang.hotsearch/1',
        'generated_at': '2026-12-08T02:30:00+00:00',
        'providers': [{'id': 'baidu', 'name': '百度', 'status': 'ok', 'items': [{'rank': 1, 'title': 't', 'url': 'https://example.test/1'}]}],
    })
    assert any((run_root / 'var/rebang/hotsearch-archive').glob('*.json'))
    assert not (REPO / 'var').exists()
"""
        proc = self._run_pytest_in(repo, body)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertFalse((repo / 'var').exists())
        self.assertEqual(list(self.base.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
