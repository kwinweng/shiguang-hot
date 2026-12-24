"""Synthetic hang-injection and R1-closure regression tests for rebang_refresh.sh, mac_publish.py, and telegram ingest."""
from datetime import datetime, timedelta
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import unittest

import pytest

from shiguang.model import BEIJING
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
    raise AssertionError(
        f'expected {count} PIDs in {pid_file}, got {pid_file.read_text() if pid_file.exists() else None!r}'
    )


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
        'import json, os, pathlib, sys\n'
        f'cfg = json.loads(pathlib.Path({str(config_path)!r}).read_text(encoding="utf-8"))\n'
        'args = sys.argv[1:]\n'
        'if args and args[0] == "-c":\n'
        '    os.execv(cfg["real_python"], [cfg["real_python"], *args])\n'
        'mod = args[1] if len(args) >= 2 and args[0] == "-m" else ""\n'
        'if mod in cfg["partial"]:\n'
        '    if mod in ("rebang.ingest", "rebang.hotsearch"):\n'
        '        out = pathlib.Path(args[args.index("--out") + 1])\n'
        '        out.parent.mkdir(parents=True, exist_ok=True)\n'
        '        out.write_text("{\\"truncated\\": ", encoding="utf-8")\n'
        '    elif mod == "rebang.site":\n'
        '        out = pathlib.Path(args[args.index("--out") + 1])\n'
        '        (out / "data").mkdir(parents=True, exist_ok=True)\n'
        '        (out / "index.html").write_text("partial-site", encoding="utf-8")\n'
        'if mod in cfg["hang"]:\n'
        '    mode, pid_file = cfg["hang"][mod]\n'
        '    os.execv(cfg["real_python"], [cfg["real_python"], cfg["hang_script"], mode, pid_file])\n'
        'if mod in ("rebang.ingest", "rebang.hotsearch"):\n'
        '    out = pathlib.Path(args[args.index("--out") + 1])\n'
        '    out.parent.mkdir(parents=True, exist_ok=True)\n'
        '    out.write_text("{\\"fresh\\": true}", encoding="utf-8")\n'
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


# ---------------------------------------------------------------------------
# rebang_refresh.sh tests (B2, B4, B5 + baseline)
# ---------------------------------------------------------------------------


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
    assert json.loads((cwd / 'var/rebang/in/hotsearch.json').read_text(encoding='utf-8')) == {'fresh': True}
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
    _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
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
    _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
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
    _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))


def test_b5_hotsearch_partial_write_timeout_preserves_existing_json(tmp_path):
    pid_file = tmp_path / 'hotsearch.pids'
    cwd, env = _setup_refresh_fixture(
        tmp_path,
        hang_modules={'rebang.hotsearch': ('ignore-term', pid_file)},
        partial_writes={'rebang.hotsearch'},
    )
    in_dir = cwd / 'var/rebang/in'
    in_dir.mkdir(parents=True)
    previous = '{"providers": [{"id": "baidu"}], "previous": true}\n'
    (in_dir / 'hotsearch.json').write_text(previous, encoding='utf-8')
    env.update(REBANG_STEP_TIMEOUT_HOTSEARCH='0.4', REBANG_KILL_GRACE_SECONDS='0.2')

    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env=env,
        timeout=20,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert 'FAIL hotsearch (timeout, see ' in result.stdout
    assert (in_dir / 'hotsearch.json').read_text(encoding='utf-8') == previous
    assert not list(in_dir.glob('hotsearch.json.tmp-*'))
    _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))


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


def test_b4_optional_brief_cannot_starve_reserved_build_budget(tmp_path):
    pid_file = tmp_path / 'brief.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.brief': ('normal', pid_file)})
    env.update(
        REBANG_REFRESH_TOTAL_TIMEOUT='2.2',
        REBANG_BUILD_RESERVE_SECONDS='1.0',
        REBANG_STEP_TIMEOUT_BRIEF='10',
        REBANG_STEP_TIMEOUT_BUILD='2',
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
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'WARN brief (degraded, timeout, see ' in result.stdout
    assert 'ok   build' in result.stdout
    assert (cwd / 'site-v11/index.html').read_text(encoding='utf-8') == 'fresh-site'
    _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))


def test_refresh_total_timeout_budget_caps_all_steps_when_reserve_zero(tmp_path):
    pid_file = tmp_path / 'tgmeta.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.tgmeta': ('normal', pid_file)})
    env.update(
        REBANG_REFRESH_TOTAL_TIMEOUT='0.6',
        REBANG_BUILD_RESERVE_SECONDS='0',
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


def test_b4_slow_probe_is_bounded_and_deducted_from_total_budget(tmp_path):
    cwd, env = _setup_refresh_fixture(tmp_path)
    slow_probe = tmp_path / 'slow-probe'
    slow_probe.write_text('#!/bin/sh\nexec sleep 10\n', encoding='utf-8')
    slow_probe.chmod(0o755)

    # 1) With tight 0.8s total budget, ~1s probe exhausts budget (proves probe is deducted from total budget).
    t0 = time.monotonic()
    exhausted = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish', '--no-fetch'],
        cwd=cwd,
        env={
            **env,
            'REBANG_TIMEOUT_PYTHON': str(slow_probe),
            'REBANG_REFRESH_TOTAL_TIMEOUT': '0.8',
            'REBANG_BUILD_RESERVE_SECONDS': '0',
            'REBANG_KILL_GRACE_SECONDS': '0.2',
        },
        timeout=15,
        capture_output=True,
        text=True,
    )
    elapsed_exhausted = time.monotonic() - t0
    assert elapsed_exhausted < 5.0, f'slow probe was not bounded: {elapsed_exhausted:.2f}s'
    assert exhausted.returncode != 0
    assert 'FAIL ingest (timeout, see ' in exhausted.stdout

    # 2) With 5s total budget, slow 10s probe is killed at ~1s, falls back to python3, and refresh succeeds.
    t1 = time.monotonic()
    recovered = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish', '--no-fetch'],
        cwd=cwd,
        env={
            **env,
            'REBANG_TIMEOUT_PYTHON': str(slow_probe),
            'REBANG_REFRESH_TOTAL_TIMEOUT': '5',
            'REBANG_BUILD_RESERVE_SECONDS': '0',
            'REBANG_KILL_GRACE_SECONDS': '0.2',
        },
        timeout=15,
        capture_output=True,
        text=True,
    )
    elapsed_recovered = time.monotonic() - t1
    assert elapsed_recovered < 5.0, f'slow probe was not bounded: {elapsed_recovered:.2f}s'
    assert recovered.returncode == 0, recovered.stdout + recovered.stderr


@pytest.mark.parametrize('var,bad_value', [
    ('REBANG_STEP_TIMEOUT_BLOGGERS', '0'),
    ('REBANG_STEP_TIMEOUT_BLOGGERS', '-5'),
    ('REBANG_STEP_TIMEOUT_BLOGGERS', 'abc'),
    ('REBANG_STEP_TIMEOUT_BLOGGERS', 'nan'),
    ('REBANG_STEP_TIMEOUT_BLOGGERS', 'inf'),
    ('REBANG_STEP_TIMEOUT_BLOGGERS', '3601'),
    ('REBANG_STEP_TIMEOUT_BLOGGERS', '1e300'),
    ('REBANG_REFRESH_TOTAL_TIMEOUT', '7201'),
    ('REBANG_KILL_GRACE_SECONDS', '-1'),
    ('REBANG_KILL_GRACE_SECONDS', '31'),
    ('REBANG_KILL_GRACE_SECONDS', '1e300'),
    ('REBANG_BUILD_RESERVE_SECONDS', '-1'),
    ('REBANG_BUILD_RESERVE_SECONDS', '1801'),
    ('REBANG_BUILD_RESERVE_SECONDS', '2400'),
])
def test_b4_refresh_enforces_strict_timeout_and_grace_bounds(tmp_path, var, bad_value):
    cwd, env = _setup_refresh_fixture(tmp_path)
    bad = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish', '--no-fetch'],
        cwd=cwd,
        env={**env, var: bad_value},
        timeout=15,
        capture_output=True,
        text=True,
    )
    assert bad.returncode != 0
    assert 'invalid timeout' in bad.stderr


def test_b4_empty_timeout_override_uses_production_defaults_above_slow_round(tmp_path):
    script = (ROOT / 'tools/rebang_refresh.sh').read_text(encoding='utf-8')
    defaults = {}
    for key in ('REBANG_REFRESH_TOTAL_TIMEOUT', 'REBANG_STEP_TIMEOUT_TGMETA',
                'REBANG_STEP_TIMEOUT_BLOGGERS', 'REBANG_STEP_TIMEOUT_INGEST',
                'REBANG_STEP_TIMEOUT_BRIEF', 'REBANG_STEP_TIMEOUT_BUILD',
                'REBANG_KILL_GRACE_SECONDS'):
        match = re.search(rf'\$\{{{key}:-([0-9.]+)\}}', script)
        assert match, f'missing default for {key}'
        defaults[key] = float(match.group(1))
    # 19-channel cold-start measured at 502.55s; tgmeta and total budget must stay comfortably above.
    assert defaults['REBANG_STEP_TIMEOUT_TGMETA'] >= 600
    assert defaults['REBANG_STEP_TIMEOUT_BLOGGERS'] >= 900
    assert defaults['REBANG_REFRESH_TOTAL_TIMEOUT'] >= 2400
    assert 0 < defaults['REBANG_KILL_GRACE_SECONDS'] <= 5

    cwd, env = _setup_refresh_fixture(tmp_path)
    empty_ok = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish', '--no-fetch'],
        cwd=cwd,
        env={**env, 'REBANG_STEP_TIMEOUT_BLOGGERS': '', 'REBANG_BUILD_RESERVE_SECONDS': ''},
        timeout=15,
        capture_output=True,
        text=True,
    )
    assert empty_ok.returncode == 0, empty_ok.stdout + empty_ok.stderr


@pytest.mark.parametrize('sig', [signal.SIGTERM, signal.SIGHUP])
def test_b2_direct_signal_to_refresh_shell_pid_cleans_all_descendants(tmp_path, sig):
    pid_file = tmp_path / 'bloggers.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.bloggers': ('ignore-term', pid_file)})
    env.update(REBANG_STEP_TIMEOUT_BLOGGERS='60', REBANG_KILL_GRACE_SECONDS='0.4')

    def _reset_signals():
        # Background test runners may ignore SIGHUP; POSIX sh cannot trap an inherited SIG_IGN.
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)

    proc = subprocess.Popen(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env=env,
        start_new_session=True,
        preexec_fn=_reset_signals,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        pids = _wait_for_pids(pid_file, 2, timeout=10.0)
        # Signal ONLY the shell PID (not -PGID) to prove shell trap forwards cleanup.
        os.kill(proc.pid, sig)
        proc.communicate(timeout=10)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)

    assert proc.returncode == 128 + sig
    _assert_all_dead(pids, wait_s=0.5)
    assert _lock_is_free(cwd / 'var/rebang/.refresh.lock')


def test_r2_b2_probe_wrapper_spawning_grandchild_is_killed_as_process_group_before_unlock(tmp_path):
    """PATH python3 wrapper spawns a grandchild sleeping 5s; probe must kill entire group before exit/unlock."""
    cwd, env = _setup_refresh_fixture(tmp_path)
    pid_file = tmp_path / 'probe-grandchild.pids'
    fake_bin = tmp_path / 'probe-bin'
    fake_bin.mkdir()
    wrapper = fake_bin / 'python3'
    wrapper.write_text(
        f'#!/bin/sh\n'
        f'{shlex.quote(sys.executable)} -c "import os, time; '
        f'open({str(pid_file)!r}, \'a\').write(str(os.getpid()) + \'\\n\'); time.sleep(5)" &\n'
        f'wait\n',
        encoding='utf-8',
    )
    wrapper.chmod(0o755)

    t0 = time.monotonic()
    result = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish', '--no-fetch'],
        cwd=cwd,
        env={**env, 'PATH': f'{fake_bin}:{env["PATH"]}'},
        timeout=15,
        capture_output=True,
        text=True,
    )
    elapsed = time.monotonic() - t0

    assert elapsed < 4.5, f'probe waited for 5s grandchild: {elapsed:.2f}s'
    assert result.returncode == 0, result.stdout + result.stderr
    pids = _wait_for_pids(pid_file, 1, timeout=1.0)
    # Grandchild MUST already be dead immediately upon refresh exit (not surviving until 5s).
    _assert_all_dead(pids, wait_s=0.1)
    assert _lock_is_free(cwd / 'var/rebang/.refresh.lock')


@pytest.mark.parametrize('sig', [signal.SIGTERM, signal.SIGHUP])
def test_r2_b2_direct_signal_to_refresh_shell_pid_during_brief_terminates_immediately(tmp_path, sig):
    """Direct TERM/HUP to outer refresh shell PID during brief must terminate immediately (no subshell delay)."""
    pid_file = tmp_path / 'brief-sig.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.brief': ('ignore-term', pid_file)})
    env.update(REBANG_STEP_TIMEOUT_BRIEF='60', REBANG_KILL_GRACE_SECONDS='0.4')

    def _reset_signals():
        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)

    proc = subprocess.Popen(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env=env,
        start_new_session=True,
        preexec_fn=_reset_signals,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        pids = _wait_for_pids(pid_file, 2, timeout=10.0)
        t0 = time.monotonic()
        os.kill(proc.pid, sig)
        proc.communicate(timeout=6)
        stop_elapsed = time.monotonic() - t0
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)

    assert stop_elapsed < 4.0, f'brief signal forwarding delayed: {stop_elapsed:.2f}s'
    assert proc.returncode == 128 + sig
    _assert_all_dead(pids, wait_s=0.1)
    assert _lock_is_free(cwd / 'var/rebang/.refresh.lock')


def test_r2_b4_brief_ignore_term_with_grace_1_67_cannot_starve_build_reserve(tmp_path):
    """Exact R2 repro: total=2.2s, reserve=1.0s, grace=1.66667s -> brief skipped cleanly & build succeeds."""
    pid_file = tmp_path / 'brief-r2.pids'
    cwd, env = _setup_refresh_fixture(tmp_path, hang_modules={'rebang.brief': ('ignore-term', pid_file)})

    # Case 1: total=2.2, reserve=1.0, grace=1.66667 -> pre_build_budget(1.2) - grace(1.67) <= 0 -> brief skipped.
    res1 = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env={
            **env,
            'REBANG_REFRESH_TOTAL_TIMEOUT': '2.2',
            'REBANG_BUILD_RESERVE_SECONDS': '1.0',
            'REBANG_KILL_GRACE_SECONDS': '1.66667',
            'REBANG_STEP_TIMEOUT_BRIEF': '10',
            'REBANG_STEP_TIMEOUT_BUILD': '2',
        },
        timeout=15,
        capture_output=True,
        text=True,
    )
    assert res1.returncode == 0, res1.stdout + res1.stderr
    assert 'WARN brief (degraded, timeout, see ' in res1.stdout
    assert 'ok   build' in res1.stdout
    assert (cwd / 'site-v11/index.html').read_text(encoding='utf-8') == 'fresh-site'
    assert not pid_file.exists(), 'brief should not even spawn when grace alone would eat build reserve'

    # Case 2: total=3.6, reserve=1.0, grace=1.66667 -> brief runs briefly, ignores TERM, killed via SIGKILL, build still ok.
    res2 = subprocess.run(
        ['sh', 'tools/rebang_refresh.sh', '--no-publish'],
        cwd=cwd,
        env={
            **env,
            'REBANG_REFRESH_TOTAL_TIMEOUT': '3.6',
            'REBANG_BUILD_RESERVE_SECONDS': '1.0',
            'REBANG_KILL_GRACE_SECONDS': '1.66667',
            'REBANG_STEP_TIMEOUT_BRIEF': '10',
            'REBANG_STEP_TIMEOUT_BUILD': '2',
        },
        timeout=15,
        capture_output=True,
        text=True,
    )
    assert res2.returncode == 0, res2.stdout + res2.stderr
    assert 'WARN brief (degraded, timeout, see ' in res2.stdout
    assert 'ok   build' in res2.stdout
    _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0), wait_s=0.1)


# ---------------------------------------------------------------------------
# B1: Telegram cross-page crash/timeout gap durability + graceful shutdown
# ---------------------------------------------------------------------------


def _tg_page(*ids: int, at: datetime) -> str:
    items = []
    for i in ids:
        items.append(
            f'<div class="tgme_widget_message" data-post="chan/{i}">'
            f'<time datetime="{at.isoformat()}"></time>'
            f'<div class="tgme_widget_message_text">Message {i}</div></div>'
        )
    return '<main class="tgme_channel_history">' + ''.join(items) + '</main>'


@pytest.mark.parametrize('kill_sig', [signal.SIGTERM, signal.SIGKILL])
def test_b1_telegram_second_page_hang_kill_persists_gap_and_next_run_backfills_101_102(tmp_path, kill_sig):
    """Reproduce 100 -> page1(104,103) -> page2 hangs & killed (SIGTERM or SIGKILL) -> next run recovers 101,102."""
    now = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)
    db_path = tmp_path / 'tg.db'
    page1_html = _tg_page(104, 103, at=now)
    page2_html = _tg_page(102, 101, 100, at=now)
    marker = tmp_path / 'entered_page2'

    # Round 1: real subprocess running scheduler.run + telegram.fetch; hangs on page 2 (?before=103).
    round1_code = f'''
import os, signal, sqlite3, sys, time
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
from shiguang.ingest import http, scheduler, telegram
import pipeline

telegram.D = {str(tmp_path)!r}
telegram.MEDIA = str(Path({str(tmp_path)!r}) / 'media')

def on_term(signum, _frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise pipeline.ShutdownRequested(signum)

signal.signal(signal.SIGTERM, on_term)

db, migrated = telegram.open_db(True)
db.execute("insert into msg values(?,?,?,?,?,?,?)", ("chan", 100, {now.isoformat()!r}, "old", "[]", "", "[]"))
db.commit()

page1 = {page1_html!r}.encode("utf-8")
def fake_request(url, headers=None):
    if "before=103" in url:
        Path({str(marker)!r}).write_text(str(os.getpid()), encoding="utf-8")
        time.sleep(60)
    return http.Response(200, {{}}, page1)

http.request = fake_request
source = {{"id": "chan", "type": "telegram", "channel": "chan", "name": "Chan", "visibility": "public"}}
try:
    scheduler.run(db, [source], images_migrated=migrated, clock=lambda: datetime.fromisoformat({now.isoformat()!r}).astimezone(timezone.utc))
except pipeline.ShutdownRequested as exc:
    db.close()
    sys.exit(128 + exc.signum)
finally:
    try:
        db.close()
    except Exception:
        pass
'''
    proc = subprocess.Popen(
        [sys.executable, '-c', round1_code],
        cwd=tmp_path,
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10.0
        while not marker.exists() and time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.05)
        assert marker.exists(), f'did not reach page 2; rc={proc.poll()} stderr={proc.stderr.read()}'
        os.kill(proc.pid, kill_sig)
        proc.communicate(timeout=10)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)

    # On graceful SIGTERM, no SQLite journal sidefile remains.
    if kill_sig == signal.SIGTERM:
        assert not Path(f'{db_path}-journal').exists()
        assert not Path(f'{db_path}-wal').exists()

    with sqlite3.connect(db_path) as db:
        ids = [r[0] for r in db.execute('select id from msg where ch="chan" order by id')]
        gaps = db.execute('select before, newest from gap where ch="chan"').fetchall()
        batch_status = db.execute('select status from source_fetch_batch where source_id="telegram:chan"').fetchone()
    assert ids == [100, 103, 104]
    assert gaps == [(103, 100)], f'gap missing after {kill_sig.name}: {gaps}'
    if kill_sig == signal.SIGTERM:
        assert batch_status == ('interrupted',)

    # Round 2 (next hour): page 1 returns 104/103, gap backfill (?before=103) returns 102/101/100 -> 101 & 102 recovered.
    next_now = now + timedelta(hours=1)
    round2_code = f'''
import sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
from shiguang.ingest import http, scheduler, telegram

telegram.D = {str(tmp_path)!r}
telegram.MEDIA = str(Path({str(tmp_path)!r}) / 'media')
db, migrated = telegram.open_db(True)
p1 = {page1_html!r}.encode("utf-8")
p2 = {page2_html!r}.encode("utf-8")
def fake_request(url, headers=None):
    return http.Response(200, {{}}, p2 if "before=103" in url else p1)
http.request = fake_request
source = {{"id": "chan", "type": "telegram", "channel": "chan", "name": "Chan", "visibility": "public"}}
scheduler.run(db, [source], images_migrated=migrated, clock=lambda: datetime.fromisoformat({next_now.isoformat()!r}).astimezone(timezone.utc))
db.commit()
db.close()
'''
    res2 = subprocess.run([sys.executable, '-c', round2_code], cwd=tmp_path, timeout=15, capture_output=True, text=True)
    assert res2.returncode == 0, res2.stdout + res2.stderr
    with sqlite3.connect(db_path) as db:
        ids = [r[0] for r in db.execute('select id from msg where ch="chan" order by id')]
        gaps = db.execute('select before, newest from gap where ch="chan"').fetchall()
        status = db.execute('select status from source_fetch_state where source_id="telegram:chan"').fetchone()
    assert ids == [100, 101, 102, 103, 104]
    assert gaps == []
    assert status == ('ok',)


# ---------------------------------------------------------------------------
# mac_publish.py tests (B1 journal safety, B2 signal overlap & grace, B3 fetch/checkpoint/push)
# ---------------------------------------------------------------------------


def _load_mac_publish():
    spec = importlib.util.spec_from_file_location('mac_publish_timeout_check', ROOT / 'tools/mac_publish.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_mac_publish_production_timeout_defaults_leave_headroom():
    mod = _load_mac_publish()
    assert mod.PUSH_TIMEOUT == 900
    assert mod.REFRESH_TIMEOUT > 2400
    assert mod.PIPELINE_TIMEOUT >= 600
    assert mod.PIPELINE_KILL_GRACE >= 10
    assert mod.BUILD_TIMEOUT >= 180
    assert mod.GIT_REMOTE_TIMEOUT >= 120
    assert mod.GIT_LOCAL_TIMEOUT >= 60
    assert mod.CURL_TIMEOUT >= 30
    assert mod.KILL_GRACE > 3
    assert mod.TERMINATE_KILL_GRACE > 3


def test_b2_popen_handoff_deferred_signal_terminates_child_immediately(tmp_path):
    mod = _load_mac_publish()
    pid_file = tmp_path / 'handoff.pids'
    helper = tmp_path / 'hang_helper.py'
    helper.write_text(HANG_HELPER, encoding='utf-8')

    real_popen = mod.subprocess.Popen

    def popen_with_signal(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        # Simulate SIGTERM arriving inside _defer_termination right after Popen returned.
        mod._deferred_signal = signal.SIGTERM
        return proc

    old_popen = mod.subprocess.Popen
    old_grace = mod.TERMINATE_KILL_GRACE
    try:
        mod.subprocess.Popen = popen_with_signal
        mod.TERMINATE_KILL_GRACE = 0.3
        with pytest.raises(mod.Terminated) as exc_info:
            mod.run_process(
                [sys.executable, str(helper), 'ignore-term', str(pid_file)],
                cwd=tmp_path,
                env=dict(os.environ),
                timeout=10,
            )
    finally:
        mod.subprocess.Popen = old_popen
        mod.TERMINATE_KILL_GRACE = old_grace
        mod._deferred_signal = None
        mod._defer_depth = 0

    assert exc_info.value.signum == signal.SIGTERM
    if pid_file.exists():
        pids = [int(x) for x in pid_file.read_text(encoding='utf-8').splitlines() if x.strip()]
        _assert_all_dead(pids, wait_s=1.0)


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

    def _driver_cmd(self, overrides: dict[str, float]) -> list[str]:
        assign = '; '.join(f'mac_publish.{k} = {v!r}' for k, v in overrides.items())
        driver = (
            "import sys; sys.path.insert(0, 'tools'); import mac_publish; "
            f"{assign}; "
            f"sys.argv = ['mac_publish.py', '--code-sha', '{self.code}']; "
            "sys.exit(mac_publish.main())"
        )
        return [sys.executable, '-c', driver]

    def run_with_overrides(self, overrides: dict[str, float], extra_env: dict[str, str] | None = None):
        env = self.env if extra_env is None else {**self.env, **extra_env}
        return subprocess.run(
            self._driver_cmd(overrides),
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

    def _install_hooked_bloggers(self, helper: Path, pid_file: Path) -> Path:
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
        return marker

    def _install_hooked_pipeline(self, helper: Path, pid_file: Path) -> Path:
        marker = self.checkout / '.git/hang-pipeline'
        marker.write_text(f'{helper}\n{pid_file}\n', encoding='utf-8')
        original = (self.checkout / 'pipeline.py').read_text(encoding='utf-8')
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
        return marker

    def test_pipeline_timeout_kills_process_group_releases_lock_without_halt(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'pipeline.pids'
        marker = self._install_hooked_pipeline(helper, pid_file)

        result = self.run_with_overrides({'PIPELINE_TIMEOUT': 0.8, 'PIPELINE_KILL_GRACE': 0.4})

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('timed out', result.stderr)
        self.assertFalse((self.state / 'HALT').exists())
        self.assertEqual(self.heads(), self.before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))

        # If an interrupted transaction ever left a tg.db-journal, next round fails closed safely.
        marker.unlink()
        (self.checkout / 'tg.db-journal').write_bytes(b'simulated-interrupted-journal')
        blocked = self.cycle()
        self.assertEqual(blocked.returncode, 1, blocked.stdout + blocked.stderr)
        self.assertIn('no SQLite journal/WAL/SHM', blocked.stderr)
        self.assertEqual(self.heads(), self.before)
        (self.checkout / 'tg.db-journal').unlink()
        self.assert_success(self.cycle())

    def test_b2_overlapping_sigterm_and_sighup_during_timeout_cleanup_never_leak_children(self):
        """Send SIGTERM & SIGHUP to mac_publish.py while it is inside TimeoutExpired cleanup."""
        helper = self._write_hang_helper()
        pid_file = self.root / 'overlap.pids'
        self._install_hooked_pipeline(helper, pid_file)

        proc = subprocess.Popen(
            self._driver_cmd({'PIPELINE_TIMEOUT': 0.6, 'PIPELINE_KILL_GRACE': 1.2, 'KILL_GRACE': 1.2}),
            cwd=self.checkout,
            env=self.env,
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            pids = _wait_for_pids(pid_file, 2, timeout=10.0)
            # Wait until TimeoutExpired cleanup has started (0.6s timeout + 0.2s into 1.2s grace).
            time.sleep(0.8)
            os.kill(proc.pid, signal.SIGTERM)
            time.sleep(0.05)
            os.kill(proc.pid, signal.SIGHUP)
            _, stderr = proc.communicate(timeout=15)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)

        self.assertNotEqual(proc.returncode, 0, stderr)
        # Immediately upon parent exit, BOTH child and grandchild MUST already be dead!
        _assert_all_dead(pids, wait_s=0.1)
        self.assertTrue(_lock_is_free(self.state / 'lock'))

    def test_b2_refresh_timeout_and_outer_sigterm_never_invert_grace_or_leak_leaf(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'refresh-bloggers.pids'
        marker = self._install_hooked_bloggers(helper, pid_file)

        # Even with tight outer KILL_GRACE / TERMINATE_KILL_GRACE, mac_publish clamps inner grace strictly smaller.
        result = self.run_with_overrides({'REFRESH_TIMEOUT': 1.0, 'KILL_GRACE': 1.5, 'TERMINATE_KILL_GRACE': 1.5})

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('timed out', result.stderr)
        self.assertFalse((self.state / 'HALT').exists())
        self.assertEqual(self.heads(), self.before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0), wait_s=0.1)
        self.assertTrue(_lock_is_free(self.state / 'lock'))
        self.assertTrue(_lock_is_free(self.checkout / 'var/rebang/.refresh.lock'))

        marker.unlink()
        self.assert_success(self.cycle())

    def test_b3_missing_remote_branch_then_fetch_timeout_preserves_stderr_and_halts(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'fetch-missing.pids'
        self.on_first(
            'fetch',
            "echo \"fatal: couldn't find remote ref refs/heads/gh-pages\" >&2\n"
            f"    exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} ignore-term {shlex.quote(str(pid_file))}",
        )

        result = self.run_with_overrides({'GIT_REMOTE_TIMEOUT': 0.8, 'KILL_GRACE': 0.4})

        self.assertIn("couldn't find remote ref", result.stderr)
        self.assertIn('lacks a branch', result.stderr)
        self.assert_halted(result)
        self.assertEqual(self.heads(), self.before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))

    def test_b3_fetch_timeout_with_reachable_remote_halts(self):
        """Per MAC-PUBLISH.md 15-18: fetch timed out while ls-remote still reaches remote -> conservative HALT."""
        helper = self._write_hang_helper()
        pid_file = self.root / 'fetch-reachable.pids'
        self.on_first(
            'fetch',
            f'exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} ignore-term {shlex.quote(str(pid_file))}',
        )

        result = self.run_with_overrides({'GIT_REMOTE_TIMEOUT': 0.8, 'KILL_GRACE': 0.4})

        self.assertIn('although the remote is reachable', result.stderr)
        self.assert_halted(result)
        self.assertEqual(self.heads(), self.before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))

    def test_b3_unreachable_network_fetch_and_ls_remote_timeout_retries_without_halt(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'fetch-net.pids'
        wrapper = self.fixture.bin / 'git'
        wrapper.write_text(
            f'#!/bin/sh\n'
            f'if [ "$1" = fetch ] || [ "$1" = ls-remote ]; then\n'
            f'    if [ ! -e {shlex.quote(str(self.root / "network-ok"))} ]; then\n'
            f'        exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} ignore-term {shlex.quote(str(pid_file))}\n'
            f'    fi\n'
            f'fi\n'
            f'exec {shlex.quote(_mac_publish_mod.GIT)} "$@"\n',
            encoding='utf-8',
        )
        wrapper.chmod(0o755)

        result = self.run_with_overrides({'GIT_REMOTE_TIMEOUT': 0.6, 'KILL_GRACE': 0.3})

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('remote unreachable', result.stderr)
        self.assertIn('no HALT', result.stderr)
        self.assertFalse((self.state / 'HALT').exists())
        _assert_all_dead(_wait_for_pids(pid_file, 4, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))

        (self.root / 'network-ok').touch()
        self.assert_success(self.cycle())

    def test_r2_b3_ls_remote_outputs_rewound_pages_then_times_out_triggers_halt(self):
        """If ls-remote already printed two refs showing rewound gh-pages before timing out, HALT must trigger."""
        self.assert_success(self.cycle())
        main1, pages1 = self.heads()
        rewound_pages = self.before[1]
        self.assertNotEqual(rewound_pages, pages1)

        helper = self._write_hang_helper()
        pid_file = self.root / 'lsremote-partial.pids'
        wrapper = self.fixture.bin / 'git'
        wrapper.write_text(
            f'#!/bin/sh\n'
            f'if [ "$1" = fetch ]; then\n'
            f'    echo "fatal: unable to access remote: transient error" >&2\n'
            f'    exit 128\n'
            f'fi\n'
            f'if [ "$1" = ls-remote ]; then\n'
            f'    printf "%s\\trefs/heads/main\\n%s\\trefs/heads/gh-pages\\n" {shlex.quote(main1)} {shlex.quote(rewound_pages)}\n'
            f'    exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} ignore-term {shlex.quote(str(pid_file))}\n'
            f'fi\n'
            f'exec {shlex.quote(_mac_publish_mod.GIT)} "$@"\n',
            encoding='utf-8',
        )
        wrapper.chmod(0o755)

        result = self.run_with_overrides({'GIT_REMOTE_TIMEOUT': 0.8, 'KILL_GRACE': 0.3})

        self.assertIn('differs from the checkpoint', result.stderr)
        self.assertIn('partial ls-remote output', result.stderr)
        self.assert_halted(result)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0), wait_s=0.1)
        self.assertTrue(_lock_is_free(self.state / 'lock'))

    def test_b3_checkpoint_rev_parse_timeout_does_not_falsely_halt(self):
        self.assert_success(self.cycle())
        checkpoint_before = (self.state / 'refs.json').read_text(encoding='utf-8')
        helper = self._write_hang_helper()
        pid_file = self.root / 'revparse.pids'
        wrapper = self.fixture.bin / 'git'
        fired = self.root / 'revparse-fired'
        wrapper.write_text(
            f'#!/bin/sh\n'
            f'if [ "$1" = rev-parse ] && [ "$2" = --verify ] && [ ! -e {shlex.quote(str(fired))} ]; then\n'
            f'    touch {shlex.quote(str(fired))}\n'
            f'    exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} ignore-term {shlex.quote(str(pid_file))}\n'
            f'fi\n'
            f'exec {shlex.quote(_mac_publish_mod.GIT)} "$@"\n',
            encoding='utf-8',
        )
        wrapper.chmod(0o755)

        result = self.run_with_overrides({'GIT_LOCAL_TIMEOUT': 0.6, 'KILL_GRACE': 0.3})

        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('timed out', result.stderr)
        self.assertFalse((self.state / 'HALT').exists(), 'transient rev-parse timeout must not write HALT')
        self.assertEqual((self.state / 'refs.json').read_text(encoding='utf-8'), checkpoint_before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))
        self.assert_success(self.cycle())

    def test_push_timeout_keeps_halt_and_kills_grandchildren(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'push.pids'
        self.on_first(
            'push',
            f'exec {shlex.quote(sys.executable)} {shlex.quote(str(helper))} ignore-term {shlex.quote(str(pid_file))}',
        )

        result = self.run_with_overrides({'PUSH_TIMEOUT': 0.8, 'KILL_GRACE': 0.4})

        self.assertIn('timed out', result.stderr)
        self.assert_halted(result)
        self.assertEqual(self.heads(), self.before)
        _assert_all_dead(_wait_for_pids(pid_file, 2, timeout=1.0))
        self.assertTrue(_lock_is_free(self.state / 'lock'))

    def test_sigterm_to_mac_publish_cleans_nested_refresh_children_and_releases_lock(self):
        helper = self._write_hang_helper()
        pid_file = self.root / 'sigterm-bloggers.pids'
        self._install_hooked_bloggers(helper, pid_file)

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
        _assert_all_dead(pids, wait_s=0.1)
        self.assertTrue(_lock_is_free(self.state / 'lock'))
        self.assertTrue(_lock_is_free(self.checkout / 'var/rebang/.refresh.lock'))


# ---------------------------------------------------------------------------
# B6: MAC-PUBLISH.md runbook check snippet fails closed on single sidefile & EACCES
# ---------------------------------------------------------------------------


def test_b6_runbook_recovery_verification_snippet_fails_closed(tmp_path):
    doc = (ROOT / 'docs/rebang-v1/MAC-PUBLISH.md').read_text(encoding='utf-8')
    match = re.search(r"python3 - <<'PY'\n(import errno, fcntl.*?)\nPY", doc, re.S)
    assert match, 'missing Python verification snippet in MAC-PUBLISH.md'
    snippet = match.group(1)

    base = tmp_path / 'base'
    co = base / 'checkout'
    (base / 'release-selection').mkdir(parents=True)
    (co / '.git/mac-publish').mkdir(parents=True)
    (co / 'var/rebang/translate').mkdir(parents=True)
    for rel in ('release-selection/lock', 'checkout/.git/mac-publish/lock',
                'checkout/var/rebang/translate/.translate.lock', 'checkout/tg.db'):
        (base / rel).write_text('', encoding='utf-8')

    adapted = snippet.replace("'/Users/kwin/projects/shiguang-news-publish'", repr(str(base)))

    # 1) Clean state: NO_HALT, all FREE, NO_SQLITE_SIDEFILES
    clean = subprocess.run([sys.executable, '-c', adapted], capture_output=True, text=True, timeout=10)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert 'NO_HALT' in clean.stdout
    assert 'NO_SQLITE_SIDEFILES' in clean.stdout
    assert 'gate_lock=FREE' in clean.stdout and 'publish_lock=FREE' in clean.stdout and 'translate_lock=FREE' in clean.stdout

    # 2) Single -journal sidefile MUST report SQLITE_SIDEFILES_EXISTS and NEVER NO_SQLITE_SIDEFILES
    journal = co / 'tg.db-journal'
    journal.write_bytes(b'x')
    with_journal = subprocess.run([sys.executable, '-c', adapted], capture_output=True, text=True, timeout=10)
    assert with_journal.returncode == 0, with_journal.stdout + with_journal.stderr
    assert 'SQLITE_SIDEFILES_EXISTS' in with_journal.stdout
    assert 'NO_SQLITE_SIDEFILES' not in with_journal.stdout
    journal.unlink()

    # 3) Permission error on .git/mac-publish MUST fail loudly (never masquerade as NO_HALT)
    if os.geteuid() != 0:
        mac_pub_dir = co / '.git/mac-publish'
        mac_pub_dir.chmod(0o000)
        try:
            denied = subprocess.run([sys.executable, '-c', adapted], capture_output=True, text=True, timeout=10)
        finally:
            mac_pub_dir.chmod(0o700)
        assert denied.returncode != 0
        assert 'NO_HALT' not in denied.stdout
        assert 'CHECK_ERROR' in denied.stderr


def test_r2_b6_runbook_proc_check_fails_closed_on_ps_error_and_residual_descendants(tmp_path):
    """Runbook process check must fail on ps errors and detect residual git push, curl, or probe processes."""
    doc = (ROOT / 'docs/rebang-v1/MAC-PUBLISH.md').read_text(encoding='utf-8')
    match = re.search(r"python3 - <<'PY'\n([ \t]*import os, re, shutil, subprocess, sys.*?)\n[ \t]*PY", doc, re.S)
    assert match, 'missing Python process verification snippet in MAC-PUBLISH.md'
    snippet = '\n'.join(line[2:] if line.startswith('  ') else line for line in match.group(1).splitlines())

    base = tmp_path / 'base'
    base.mkdir()
    adapted = snippet.replace("'/Users/kwin/projects/shiguang-news-publish'", repr(str(base)))

    fake_bin = tmp_path / 'fake-bin'
    fake_bin.mkdir()
    ps_script = fake_bin / 'ps'
    env = {'PATH': f'{fake_bin}:/usr/bin:/bin'}

    # 1) ps failure must exit non-zero with CHECK_ERROR and NEVER print NO_PUBLISHER_PROCS.
    ps_script.write_text('#!/bin/sh\necho "ps: permission denied" >&2\nexit 1\n', encoding='utf-8')
    ps_script.chmod(0o755)
    failed = subprocess.run([sys.executable, '-c', adapted], env=env, capture_output=True, text=True, timeout=10)
    assert failed.returncode != 0
    assert 'NO_PUBLISHER_PROCS' not in failed.stdout
    assert 'CHECK_ERROR ps failed' in failed.stderr

    # 2) Residual git push, curl, and probe descendants must all be caught (never NO_PUBLISHER_PROCS).
    for label, ps_line in (
        ('git-push', '41234 1 41234 S 0:00.10 00:30 git push --atomic --porcelain origin refs/heads/main'),
        ('curl', '41235 1 41235 S 0:00.05 00:25 curl -sL -m 25 https://t.me/s/chan'),
        ('probe', '41236 1 41236 S 0:00.01 00:05 /bin/sh /tmp/rebang-probe.abc'),
    ):
        ps_script.write_text(f'#!/bin/sh\nprintf "%s\\n" {shlex.quote(ps_line)}\n', encoding='utf-8')
        ps_script.chmod(0o755)
        found = subprocess.run([sys.executable, '-c', adapted], env=env, capture_output=True, text=True, timeout=10)
        assert found.returncode != 0, f'{label} was missed: {found.stdout + found.stderr}'
        assert 'NO_PUBLISHER_PROCS' not in found.stdout
        assert 'PUBLISHER_PROCS_FOUND:' in found.stdout

    # 3) Only unrelated processes -> clean NO_PUBLISHER_PROCS.
    ps_script.write_text('#!/bin/sh\nprintf "99999 1 99999 S 0:00.01 01:00 /sbin/launchd\\n"\n', encoding='utf-8')
    ps_script.chmod(0o755)
    clean = subprocess.run([sys.executable, '-c', adapted], env=env, capture_output=True, text=True, timeout=10)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert clean.stdout.strip() == 'NO_PUBLISHER_PROCS'
