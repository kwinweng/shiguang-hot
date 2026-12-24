"""Synthetic hang-injection tests for rebang_refresh.sh and mac_publish.py timeouts."""
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest

import pytest

from tests import test_mac_publish as _mac_publish_mod


ROOT = Path(__file__).resolve().parents[1]
FLOCK = shutil.which('flock')


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _wait_for_pids(pid_file: Path, count: int, timeout: float = 10.0) -> list[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pid_file.exists():
            lines = [line.strip() for line in pid_file.read_text(encoding='utf-8').splitlines() if line.strip()]
            if len(lines) >= count:
                return [int(x) for x in lines[:count]]
        time.sleep(0.05)
    raise AssertionError(f'expected {count} PIDs in {pid_file}, got {pid_file.read_text() if pid_file.exists() else None!r}')


def _assert_all_dead(pids: list[int], wait_s: float = 2.0) -> None:
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if not any(_pid_alive(pid) for pid in pids):
            return
        time.sleep(0.05)
    alive = [pid for pid in pids if _pid_alive(pid)]
    assert not alive, f'orphan processes survived termination: {alive}'


def _lock_is_free(lock_path: Path) -> bool:
    fd = os.open(lock_path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


# Synthetic hanger helper: spawns a grandchild, optionally ignores SIGTERM in both,
# records [parent_pid, grandchild_pid] to pid_file, then sleeps until killed.
HANG_HELPER = '''
import os, signal, subprocess, sys, time
from pathlib import Path

mode = sys.argv[1]
pid_file = Path(sys.argv[2])
ignore_term = mode == 'ignore-term'
if ignore_term:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
child_code = (
    "import signal, time; "
    + ("signal.signal(signal.SIGTERM, signal.SIG_IGN); " if ignore_term else "")
    + "time.sleep(60)"
)
child = subprocess.Popen([sys.executable, '-c', child_code])
with pid_file.open('a', encoding='utf-8') as f:
    f.write(f'{os.getpid()}\\n{child.pid}\\n')
    f.flush()
time.sleep(60)
'''


def _setup_refresh_fixture(tmp_path: Path, *, hang_modules: dict[str, tuple[str, Path]] | None = None,
                           partial_writes: set[str] | None = None) -> tuple[Path, dict[str, str]]:
    """Build an isolated rebang_refresh.sh workspace with a controllable synthetic BOX_PYTHON."""
    if not FLOCK:
        pytest.skip('flock is required')
    tools = tmp_path / 'tools'
    tools.mkdir()
    shutil.copy2(ROOT / 'tools/rebang_refresh.sh', tools / 'rebang_refresh.sh')
    hang_script = tools / 'hang_helper.py'
    hang_script.write_text(HANG_HELPER, encoding='utf-8')

    hang_modules = hang_modules or {}
    partial_writes = partial_writes or set()
    config = {
        'hang': {mod: [mode, str(pid_file)] for mod, (mode, pid_file) in hang_modules.items()},
        'partial': sorted(partial_writes),
        'hang_script': str(hang_script),
        'real_python': sys.executable,
    }
    config_path = tools / 'fake_py_config.json'
    config_path.write_text(json.dumps(config), encoding='utf-8')

    fake_py = tools / 'fake-py'
    fake_py.write_text(
        f'#!{sys.executable}\n'
        'import json, os, pathlib, subprocess, sys\n'
        f'cfg = json.loads(pathlib.Path({str(config_path)!r}).read_text(encoding="utf-8"))\n'
        'args = sys.argv[1:]\n'
        'if args and args[0] == "-c":\n'
        '    os.execv(cfg["real_python"], [cfg["real_python"], *args])\n'
        'mod = args[1] if len(args) >= 2 and args[0] == "-m" else ""\n'
        'if mod in cfg["partial"]:\n'
        '    if mod == "rebang.ingest":\n'
        '        out = pathlib.Path(args[args.index("--out") + 1])\n'
        '        out.parent.mkdir(parents=True, exist_ok=True)\n'
        '        out.write_text("partial-corrupt", encoding="utf-8")\n'
        '    elif mod == "rebang.site":\n'
        '        out = pathlib.Path(args[args.index("--out") + 1])\n'
        '        (out / "data").mkdir(parents=True, exist_ok=True)\n'
        '        (out / "index.html").write_text("partial-site", encoding="utf-8")\n'
        'if mod in cfg["hang"]:\n'
        '    mode, pid_file = cfg["hang"][mod]\n'
        '    os.execv(cfg["real_python"], [cfg["real_python"], cfg["hang_script"], mode, pid_file])\n'
        'if mod == "rebang.ingest":\n'
        '    out = pathlib.Path(args[args.index("--out") + 1])\n'
        '    out.parent.mkdir(parents=True, exist_ok=True)\n'
        '    out.write_text("{}", encoding="utf-8")\n'
        'elif mod == "rebang.site":\n'
        '    out = pathlib.Path(args[args.index("--out") + 1])\n'
        '    (out / "data").mkdir(parents=True, exist_ok=True)\n'
        '    (out / "index.html").write_text("fresh-site", encoding="utf-8")\n'
        '    (out / "data/meta.json").write_text("{}", encoding="utf-8")\n',
        encoding='utf-8',
    )
    fake_py.chmod(0o755)

    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    (bin_dir / 'flock').symlink_to(FLOCK)
    (bin_dir / 'python3').symlink_to(sys.executable)
    env = {
        'PATH': f'{bin_dir}:/usr/bin:/bin',
        'HOME': str(tmp_path),
        'BOX_PYTHON': str(fake_py),
    }
    return tmp_path, env


def test_refresh_normal_fast_steps_pass_with_production_defaults(tmp_path):
    cwd, env = _setup_refresh_fixture(tmp_path)
    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env=env,
        timeout=20,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for name in ('tgmeta', 'hotsearch', 'bloggers', 'ingest', 'brief', 'build'):
        assert f'ok   {name}' in result.stdout
    assert (cwd / 'site-v11/index.html').read_text(encoding='utf-8') == 'fresh-site'
    status = json.loads((cwd / 'var/rebang/logs/last-refresh.json').read_text(encoding='utf-8'))
    assert status['failed'] == ''
    assert _lock_is_free(cwd / 'var/rebang/.refresh.lock')


def test_refresh_bloggers_sigterm_ignoring_hang_escalates_to_sigkill_without_orphans(tmp_path):
    pid_file = tmp_path / 'bloggers.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.bloggers': ('ignore-term', pid_file)})
    env.update(REBANG_STEP_TIMEOUT_BLOGGERS='0.5', REBANG_KILL_GRACE_SECONDS='0.3')

    t0 = time.monotonic()
    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env=env,
        timeout=20,
        capture_output=True,
        text=True,
    )
    elapsed = time.monotonic() - t0

    assert elapsed < 10.0, f'timeout guard took too long: {elapsed:.2f}s'
    assert result.returncode != 0
    assert 'FAIL bloggers (timeout, see ' in result.stdout
    assert 'ok   ingest' in result.stdout
    assert 'ok   build' in result.stdout
    status = json.loads((cwd / 'var/rebang/logs/last-refresh.json').read_text(encoding='utf-8'))
    assert status['failed'] == 'bloggers'
    log_text = (cwd / status['log']).read_text(encoding='utf-8')
    assert 'TIMEOUT bloggers: exceeded 0.5s' in log_text
    assert 'SIGTERM+SIGKILL' in log_text
    pids = _wait_for_pids(pid_file, 2, timeout=1.0)
    _assert_all_dead(pids)
    assert _lock_is_free(cwd / 'var/rebang/.refresh.lock')


def test_refresh_optional_brief_timeout_degrades_gracefully_and_never_blocks_publish(tmp_path):
    pid_file = tmp_path / 'brief.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.brief': ('normal', pid_file)})
    env.update(REBANG_STEP_TIMEOUT_BRIEF='0.5', REBANG_KILL_GRACE_SECONDS='0.5')

    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env=env,
        timeout=20,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert 'WARN brief (degraded, timeout, see ' in result.stdout
    assert 'ok   build' in result.stdout
    status = json.loads((cwd / 'var/rebang/logs/last-refresh.json').read_text(encoding='utf-8'))
    assert status['failed'] == ''
    log_text = (cwd / status['log']).read_text(encoding='utf-8')
    assert 'TIMEOUT brief: exceeded 0.5s' in log_text
    assert 'via SIGTERM\n' in log_text
    pids = _wait_for_pids(pid_file, 2, timeout=1.0)
    _assert_all_dead(pids)
    assert (cwd / 'site-v11/index.html').read_text(encoding='utf-8') == 'fresh-site'


def test_refresh_direct_step_tgmeta_timeout_cleans_process_group(tmp_path):
    pid_file = tmp_path / 'tgmeta.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.tgmeta': ('ignore-term', pid_file)})
    env.update(REBANG_STEP_TIMEOUT_TGMETA='0.4', REBANG_KILL_GRACE_SECONDS='0.2')

    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env=env,
        timeout=20,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert 'FAIL tgmeta (timeout, see ' in result.stdout
    assert 'ok   hotsearch' in result.stdout
    pids = _wait_for_pids(pid_file, 2, timeout=1.0)
    _assert_all_dead(pids)


def test_refresh_ingest_and_build_timeout_preserve_previous_outputs_and_clean_temps(tmp_path):
    ingest_pids = tmp_path / 'ingest.pids'
    build_pids = tmp_path / 'build.pids'
    cwd, env = _setup_refresh_fixture(
        tmp_path,
        hang_modules={
            'rebang.ingest': ('ignore-term', ingest_pids),
            'rebang.site': ('ignore-term', build_pids),
        },
        partial_writes={'rebang.ingest', 'rebang.site'},
    )
    (cwd / 'var/rebang/in').mkdir(parents=True)
    (cwd / 'var/rebang/in/ingest.json').write_text('{"previous": true}', encoding='utf-8')
    (cwd / 'site-v11').mkdir()
    (cwd / 'site-v11/index.html').write_text('previous-site', encoding='utf-8')
    env.update(
        REBANG_STEP_TIMEOUT_INGEST='0.4',
        REBANG_STEP_TIMEOUT_BUILD='0.4',
        REBANG_KILL_GRACE_SECONDS='0.2',
    )

    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish', '--no-fetch'],
        cwd=cwd,
        env=env,
        timeout=20,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert 'FAIL ingest (timeout, see ' in result.stdout
    assert 'FAIL build (timeout, see ' in result.stdout
    assert (cwd / 'var/rebang/in/ingest.json').read_text(encoding='utf-8') == '{"previous": true}'
    assert not (cwd / 'var/rebang/in/ingest.json.tmp').exists()
    assert (cwd / 'site-v11/index.html').read_text(encoding='utf-8') == 'previous-site'
    assert not list(cwd.glob('site-v11.tmp-*'))
    _assert_all_dead(_wait_for_pids(ingest_pids, 2, timeout=1.0))
    _assert_all_dead(_wait_for_pids(build_pids, 2, timeout=1.0))


def test_refresh_total_timeout_budget_caps_remaining_steps(tmp_path):
    pid_file = tmp_path / 'tgmeta.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.tgmeta': ('normal', pid_file)})
    env.update(
        REBANG_REFRESH_TOTAL_TIMEOUT='0.6',
        REBANG_STEP_TIMEOUT_TGMETA='30',
        REBANG_KILL_GRACE_SECONDS='0.2',
    )

    t0 = time.monotonic()
    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env=env,
        timeout=20,
        capture_output=True,
        text=True,
    )
    elapsed = time.monotonic() - t0

    assert elapsed < 10.0
    assert result.returncode != 0
    assert 'FAIL tgmeta (timeout, see ' in result.stdout
    assert 'FAIL build (timeout, see ' in result.stdout
    assert 'WARN brief (degraded, timeout, see ' in result.stdout
    status = json.loads((cwd / 'var/rebang/logs/last-refresh.json').read_text(encoding='utf-8'))
    log_text = (cwd / status['log']).read_text(encoding='utf-8')
    assert 'total refresh budget' in log_text
    _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))


@pytest.mark.parametrize('bad_value', ['0', '-5', 'abc', 'nan', 'inf'])
def test_refresh_rejects_invalid_timeout_overrides_and_accepts_empty_default(tmp_path, bad_value):
    cwd, env = _setup_refresh_fixture(tmp_path)
    bad = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish', '--no-fetch'],
        cwd=cwd,
        env={**env, 'REBANG_STEP_TIMEOUT_BLOGGERS': bad_value},
        timeout=15,
        capture_output=True,
        text=True,
    )
    assert bad.returncode != 0
    assert 'invalid timeout' in bad.stderr

    empty_ok = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish', '--no-fetch'],
        cwd=cwd,
        env={**env, 'REBANG_STEP_TIMEOUT_BLOGGERS': ''},
        timeout=15,
        capture_output=True,
        text=True,
    )
    assert empty_ok.returncode == 0, empty_ok.stdout + empty_ok.stderr


def test_refresh_sigterm_forwards_cleanup_to_nested_session_grandchildren(tmp_path):
    pid_file = tmp_path / 'bloggers.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.bloggers': ('ignore-term', pid_file)})
    env.update(REBANG_STEP_TIMEOUT_BLOGGERS='60', REBANG_KILL_GRACE_SECONDS='0.3')

    proc = subprocess.Popen(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env=env,
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        pids = _wait_for_pids(pid_file, 2, timeout=10.0)
        os.killpg(proc.pid, signal.SIGTERM)
        proc.communicate(timeout=10)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)

    _assert_all_dead(pids)
    assert _lock_is_free(cwd / 'var/rebang/.refresh.lock')


def _load_mac_publish():
    spec = importlib.util.spec_from_file_location('mac_publish_timeout_check', ROOT / 'tools/mac_publish.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mac_publish_production_timeout_defaults_leave_headroom():
    mod = _load_mac_publish()
    assert mod.PUSH_TIMEOUT == 900
    assert mod.REFRESH_TIMEOUT > 1800
    assert mod.PIPELINE_TIMEOUT >= 600
    assert mod.BUILD_TIMEOUT >= 180
    assert mod.GIT_REMOTE_TIMEOUT >= 120
    assert mod.GIT_LOCAL_TIMEOUT >= 60
    assert mod.CURL_TIMEOUT >= 30
    assert 0 < mod.KILL_GRACE <= 10


@unittest.skipUnless(FLOCK, 'flock is required by the Mac publisher')
class MacPublishTimeoutTests(unittest.TestCase):
    def setUp(self):
        class _Fixture(_mac_publish_mod.MacPublishTests):
            def runTest(self):
                pass

        self.fixture = _Fixture()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.checkout = self.fixture.checkout
        self.state = self.fixture.state
        self.env = self.fixture.env
        self.plist = self.fixture.plist
        self.code = self.fixture.code
        self.before = self.fixture.before

    def git(self, *args, **kwargs):
        return self.fixture.git(*args, **kwargs)

    def heads(self):
        return self.fixture.heads()

    def cycle(self, env=None):
        return self.fixture.cycle(env=env)

    def on_first(self, command, script):
        return self.fixture.on_first(command, script)

    def assert_success(self, result):
        return self.fixture.assert_success(result)

    def assert_halted(self, result):
        return self.fixture.assert_halted(result)

    def run_with_overrides(self, overrides: dict[str, float], extra_env: dict[str, str] | None = None):
        assign = '; '.join(f'mac_publish.{k} = {v!r}' for k, v in overrides.items())
        driver = (
            "import sys; sys.path.insert(0, 'tools'); import mac_publish; "
            f"{assign}; "
            f"sys.argv = ['mac_publish.py', '--code-sha', '{self.code}']; "
            "sys.exit(mac_publish.main())"
        )
        env = self.env if extra_env is None else {**self.env, **extra_env}
        return subprocess.run(
            [sys.executable, '-c', driver],
            cwd=self.checkout,
            env=env,
            timeout=30,
            capture_output=True,
            text=True,
        )

    def _write_hang_helper(self) -> Path:
        helper = self.root / 'hang_helper.py'
        helper.write_text(HANG_HELPER, encoding='utf-8')
        return helper

    def test_pipeline_timeout_kills_process_group_releases_lock_without_halt(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'pipeline.pids'
        original = (self.checkout / 'pipeline.py').read_text(encoding='utf-8')
        # Trigger hang only when marker exists, so the checkout stays clean vs pinned code_sha.
        marker = self.checkout / '.git/hang-pipeline'
        marker.write_text(f'{helper}\n{pid_file}\n', encoding='utf-8')
        hooked = (
            'import os, pathlib, sys\n'
            'm = pathlib.Path(".git/hang-pipeline")\n'
            'if m.exists():\n'
            '    h, p = m.read_text(encoding="utf-8").splitlines()\n'
            '    os.execv(sys.executable, [sys.executable, h, "ignore-term", p])\n'
            + original
        )
        (self.checkout / 'pipeline.py').write_text(hooked, encoding='utf-8')
        self.git('add', 'pipeline.py')
        self.git('commit', '-m', 'Add synthetic pipeline hang hook')
        self.code = self.git('rev-parse', 'HEAD')
        self.git('push', 'origin', 'HEAD:refs/heads/main')
        self.plist['ProgramArguments'][3] = self.code
        self.before = self.heads()

        result = self.run_with_overrides({'PIPELINE_TIMEOUT': 0.8, 'KILL_GRACE': 0.4})

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('timed out', result.stderr)
        self.assertFalse((self.state / 'HALT').exists())
        self.assertEqual(self.heads(), self.before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))

        # Next round succeeds cleanly once hang marker is removed.
        marker.unlink()
        self.assert_success(self.cycle())

    def test_refresh_timeout_kills_nested_bloggers_group_and_releases_locks(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'refresh-bloggers.pids'
        marker = self.checkout / '.git/hang-bloggers'
        marker.write_text(f'{helper}\n{pid_file}\n', encoding='utf-8')
        bloggers_main = self.checkout / 'rebang/bloggers/__main__.py'
        original = bloggers_main.read_text(encoding='utf-8')
        bloggers_main.write_text(
            'import os, pathlib, sys\n'
            'm = pathlib.Path(".git/hang-bloggers")\n'
            'if m.exists():\n'
            '    h, p = m.read_text(encoding="utf-8").splitlines()\n'
            '    os.execv(sys.executable, [sys.executable, h, "ignore-term", p])\n'
            + original,
            encoding='utf-8',
        )
        self.git('add', 'rebang/bloggers/__main__.py')
        self.git('commit', '-m', 'Add synthetic bloggers hang hook')
        self.code = self.git('rev-parse', 'HEAD')
        self.git('push', 'origin', 'HEAD:refs/heads/main')
        self.plist['ProgramArguments'][3] = self.code
        self.before = self.heads()

        # Outer REFRESH_TIMEOUT triggers before inner 900s bloggers step timeout;
        # KILL_GRACE=3.0 > rebang_refresh.sh forward_signal cap (1.5s) ensures nested cleanup finishes.
        result = self.run_with_overrides({'REFRESH_TIMEOUT': 1.0, 'KILL_GRACE': 3.0})

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('timed out', result.stderr)
        self.assertFalse((self.state / 'HALT').exists())
        self.assertEqual(self.heads(), self.before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))
        self.assertTrue(_lock_is_free(self.checkout / 'var/rebang/.refresh.lock'))

        marker.unlink()
        self.assert_success(self.cycle())

    def test_fetch_timeout_cleans_group_without_halt_and_recovers(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'fetch.pids'
        self.on_first('fetch', f'exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} ignore-term {shlex.quote(str(pid_file))}')

        result = self.run_with_overrides({'GIT_REMOTE_TIMEOUT': 0.8, 'KILL_GRACE': 0.4})

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('timed out', result.stderr)
        self.assertFalse((self.state / 'HALT').exists())
        self.assertEqual(self.heads(), self.before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))
        self.assert_success(self.cycle())

    def test_push_timeout_keeps_halt_and_kills_grandchildren(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'push.pids'
        self.on_first('push', f'exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} ignore-term {shlex.quote(str(pid_file))}')

        result = self.run_with_overrides({'PUSH_TIMEOUT': 0.8, 'KILL_GRACE': 0.4})

        self.assertIn('timed out', result.stderr)
        self.assert_halted(result)
        self.assertEqual(self.heads(), self.before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))

    def test_sigterm_to_mac_publish_cleans_nested_refresh_children_and_releases_lock(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'sigterm-bloggers.pids'
        marker = self.checkout / '.git/hang-bloggers'
        marker.write_text(f'{helper}\n{pid_file}\n', encoding='utf-8')
        bloggers_main = self.checkout / 'rebang/bloggers/__main__.py'
        original = bloggers_main.read_text(encoding='utf-8')
        bloggers_main.write_text(
            'import os, pathlib, sys\n'
            'm = pathlib.Path(".git/hang-bloggers")\n'
            'if m.exists():\n'
            '    h, p = m.read_text(encoding="utf-8").splitlines()\n'
            '    os.execv(sys.executable, [sys.executable, h, "ignore-term", p])\n'
            + original,
            encoding='utf-8',
        )
        self.git('add', 'rebang/bloggers/__main__.py')
        self.git('commit', '-m', 'Add synthetic bloggers hang hook for sigterm')
        self.code = self.git('rev-parse', 'HEAD')
        self.git('push', 'origin', 'HEAD:refs/heads/main')
        self.plist['ProgramArguments'][3] = self.code
        self.before = self.heads()

        proc = subprocess.Popen(
            self.plist['ProgramArguments'],
            cwd=self.plist['WorkingDirectory'],
            env=self.env,
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            pids = _wait_for_pids(pid_file, 2, timeout=15.0)
            os.killpg(proc.pid, signal.SIGTERM)
            _, stderr = proc.communicate(timeout=15)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)

        self.assertEqual(proc.returncode, 128 + signal.SIGTERM, stderr)
        self.assertIn('terminated by signal', stderr)
        self.assertFalse((self.state / 'HALT').exists())
        _assert_all_dead(pids)
        self.assertTrue(_lock_is_free(self.state / 'lock'))
        self.assertTrue(_lock_is_free(self.checkout / 'var/rebang/.refresh.lock'))
