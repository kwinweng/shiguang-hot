"""比较 pytest 会话前后已跟踪文件的状态。测试产物写临时目录，显式刷新留档除外。"""
import hashlib
import os
import stat
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from tests._tmp_isolation import ensure_session_isolation, snapshot_workspace_var
from tests.screenshot_evidence import EVIDENCE_DIR, SCREENSHOTS, refresh_directory, screenshot_path

ROOT = Path(__file__).resolve().parents[1]
_BEFORE = pytest.StashKey()
_VAR_BEFORE = pytest.StashKey()
_TMP_SESSION = pytest.StashKey()


def _entry(name):
    path = ROOT / name
    try:
        parent = path.parent.resolve()
        if not parent.is_relative_to(ROOT):
            return ('external-parent', str(parent))
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return ('missing',)
    if stat.S_ISLNK(info.st_mode):
        return ('symlink', os.readlink(path))
    if not stat.S_ISREG(info.st_mode):
        return ('other', stat.S_IFMT(info.st_mode))
    with path.open('rb') as contents:
        digest = hashlib.file_digest(contents, 'sha256').digest()
    return ('file', digest, stat.S_IMODE(info.st_mode))


def _tracked_state():
    # 独立比较暂存条目和实际文件，不依赖 git diff 的工作区判断。
    result = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '--stage', '-v', '-z'],
                            check=True, capture_output=True, timeout=30)
    index = {}
    for record in result.stdout.split(b'\0'):
        if record:
            entry, raw_name = record.split(b'\t', 1)
            index.setdefault(os.fsdecode(raw_name), []).append(entry)
    # ls-files 看不出 intent-to-add 标记；暂存区相对 HEAD 的差异单独记一份。
    staged = subprocess.run(['git', '-C', str(ROOT), 'diff', '--cached', '--no-renames', '--name-status', '-z'],
                            check=True, capture_output=True, timeout=30).stdout
    return (index, staged), {name: _entry(name) for name in index}


def _refresh_directory():
    try:
        return refresh_directory(ROOT)
    except ValueError:
        return None


def _refresh_allowed(directory, name, before, after):
    rel = PurePosixPath(name)
    if (directory is None or rel.parent != EVIDENCE_DIR or rel.name not in SCREENSHOTS
            or not before or not after or before[0] != 'file' or after[0] != 'file'
            or before[2] != after[2]):
        return False
    try:
        screenshot_path(directory, rel.name)
    except ValueError:
        return False
    return True


def _snapshot():
    if not (ROOT / '.git').exists():
        return None, '没有 Git 工作区'
    try:
        return _tracked_state(), None
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        return None, str(error)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    session = ensure_session_isolation(ROOT)
    config.stash[_TMP_SESSION] = session
    # 将 pytest 自身 cache_dir 与 basetemp 统一落到本次私有临时目录，不在工作区生成 .pytest_cache。
    if hasattr(config, '_inicache'):
        config._inicache['cache_dir'] = str(session.pytest_cache_dir)
    if getattr(config.option, 'basetemp', None) is None:
        config.option.basetemp = str(session.pytest_basetemp_dir)


def pytest_sessionstart(session):
    ensure_session_isolation(ROOT)
    git_at_start = (ROOT / '.git').exists()
    before, error = _snapshot()
    session.config.stash[_BEFORE] = before, error, _refresh_directory(), git_at_start
    session.config.stash[_VAR_BEFORE] = snapshot_workspace_var(ROOT)


def _diff_var_snapshot(before, after):
    if before == after:
        return []
    if before is None and after is not None:
        return sorted(after.keys())
    if before is not None and after is None:
        return ['var/（被删除）']
    keys = sorted((before or {}).keys() | (after or {}).keys())
    return [k for k in keys if (before or {}).get(k) != (after or {}).get(k)]


def pytest_sessionfinish(session):
    reporter = session.config.pluginmanager.get_plugin('terminalreporter')
    var_before = session.config.stash.get(_VAR_BEFORE, None)
    var_after = snapshot_workspace_var(ROOT)
    var_changed = _diff_var_snapshot(var_before, var_after)
    if var_changed:
        if reporter:
            preview = '、'.join(var_changed[:10])
            suffix = f' 等 {len(var_changed)} 项' if len(var_changed) > 10 else ''
            reporter.write_line(f'测试期间改动或生成了工作区 var/ 内容：{preview}{suffix}', red=True)
        if session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    before, start_error, refresh, git_at_start = session.config.stash[_BEFORE]
    git_at_end = (ROOT / '.git').exists()
    after, end_error = _snapshot()
    if before is None or after is None:
        if reporter:
            reporter.write_line(f'本次未能检查已跟踪文件：{start_error or end_error}', yellow=True)
        # 只有开始和结束都没有 .git 的源码包可以放行；其余取样失败都判失败。
        if (git_at_start or git_at_end) and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        return
    directory = refresh if refresh == _refresh_directory() else None
    (old_index, old_staged), old_tree = before
    (new_index, new_staged), new_tree = after
    changed = ['（暂存区）'] if old_staged != new_staged else []
    changed += [name for name in sorted(old_index.keys() | new_index.keys())
               if old_index.get(name) != new_index.get(name)
               or (old_tree.get(name) != new_tree.get(name)
                   and not _refresh_allowed(directory, name, old_tree.get(name), new_tree.get(name)))]
    if changed:
        if reporter:
            reporter.write_line('测试改动了仓库里已跟踪的文件：' + '、'.join(changed), red=True)
        if session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    tmp_session = config.stash.get(_TMP_SESSION, None)
    if tmp_session is not None:
        tmp_session.verify_and_cleanup(wait_children=True)
